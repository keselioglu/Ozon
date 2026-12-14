"""Offline tests for install_hm_rolling_task.py (task #401): the OzonSales_HMRollingStock task XML (pythonw.exe
running hidden_launch.pyw with run_hm_rolling_stock.bat, every 30 min for 24 h, IgnoreNew), its dry-run and
go-live modes, and its only scheduler writes. schtasks is never really called: `run` is a fake everywhere.
Also hidden_launch.pyw (CREATE_NO_WINDOW, the .bat's exit code) and run_hm_rolling_stock.bat."""
import importlib.machinery
import importlib.util
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import install_hm_rolling_task as iht

ROOT = Path(__file__).resolve().parent.parent
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
REPO = r"C:\Git\mands-product-crawl"
PYW = r"C:\Py\pythonw.exe"


class _Res:
    def __init__(self, returncode, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeRun:
    def __init__(self, codes=None):
        self.calls = []
        self.codes = codes or {}
        self.xml = None

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["schtasks", "/create"]:
            self.xml = Path(args[args.index("/xml") + 1]).read_text(encoding="utf-16")
        verb = args[1]
        return _Res(self.codes.get(verb, 0), b"SUCCESS: ok.", b"")


def _root(xml):
    return ET.fromstring(xml.encode("utf-16"))


def _repo(tmp_path):
    for name in (iht.BAT_NAME, iht.LAUNCHER_NAME):
        (tmp_path / name).write_text("x", encoding="utf-8")
    exe = tmp_path / "py" / "python.exe"
    exe.parent.mkdir()
    exe.write_text("x", encoding="utf-8")
    (exe.parent / "pythonw.exe").write_text("x", encoding="utf-8")
    return tmp_path, str(exe)


# --- the XML ----------------------------------------------------------------------------------------------

def test_xml_every_30_min_for_24_h_hidden_dry_run_by_default():
    root = _root(iht.build_task_xml(REPO, r"PC\Tugberk", pythonw=PYW))
    cal = root.find("t:Triggers/t:CalendarTrigger", NS)
    assert cal.find("t:StartBoundary", NS).text.endswith("T00:05:00")
    assert cal.find("t:ScheduleByDay/t:DaysInterval", NS).text == "1"
    assert cal.find("t:Repetition/t:Interval", NS).text == "PT30M"
    assert cal.find("t:Repetition/t:Duration", NS).text == "P1D"
    assert len(list(root.find("t:Triggers", NS))) == 1
    s = root.find("t:Settings", NS)
    assert s.find("t:MultipleInstancesPolicy", NS).text == "IgnoreNew"
    assert s.find("t:StartWhenAvailable", NS).text == "true"
    assert s.find("t:ExecutionTimeLimit", NS).text == "PT45M"
    assert s.find("t:DisallowStartIfOnBatteries", NS).text == "false"
    assert s.find("t:StopIfGoingOnBatteries", NS).text == "false"
    p = root.find("t:Principals/t:Principal", NS)
    assert (p.find("t:UserId", NS).text, p.find("t:LogonType", NS).text, p.find("t:RunLevel", NS).text) == \
        (r"PC\Tugberk", "InteractiveToken", "LeastPrivilege")
    ex = root.find("t:Actions/t:Exec", NS)
    assert ex.find("t:Command", NS).text == PYW
    assert ex.find("t:Arguments", NS).text == (rf'"{REPO}\hidden_launch.pyw" "{REPO}\run_hm_rolling_stock.bat" '
                                               "dryrun")
    assert ex.find("t:WorkingDirectory", NS).text == REPO
    assert root.find("t:RegistrationInfo/t:URI", NS).text == "\\OzonSales_HMRollingStock"
    go = _root(iht.build_task_xml(REPO + "\\", "u", "apply", PYW)).find("t:Actions/t:Exec/t:Arguments", NS).text
    assert go.endswith('run_hm_rolling_stock.bat" apply') and "\\\\" not in go
    _root(iht.build_task_xml(r"C:\A&B", "PC\\<x>", pythonw=PYW))          # escaped, still valid XML


def test_pythonw_next_to_the_interpreter():
    assert iht.pythonw_path(r"C:\Py\python.exe") == str(Path(r"C:\Py\pythonw.exe"))
    assert iht.TASK_NAME == "OzonSales_HMRollingStock" and iht.OLD_TASK == "OzonSales_DailyHMStockUpdate"
    assert iht.DEFAULT_REPO == REPO and (ROOT / iht.BAT_NAME).is_file() and (ROOT / iht.LAUNCHER_NAME).is_file()


# --- main() -------------------------------------------------------------------------------------------------

def test_dry_run_prints_the_xml_and_registers_nothing():
    run, lines = FakeRun(), []
    assert iht.main(["--dry-run"], run=run, out=lines.append, executable=r"C:\Py\python.exe") == 0
    assert run.calls == []
    text = "\n".join(lines)
    assert "<Interval>PT30M</Interval>" in text and "<Duration>P1D</Duration>" in text
    assert "IgnoreNew" in text and "hidden_launch.pyw" in text and "run_hm_rolling_stock.bat" in text
    assert "pythonw.exe" in text and "dryrun</Arguments>" in text
    assert "schtasks /change /tn OzonSales_DailyHMStockUpdate /disable" not in text
    assert lines[-1] == "Nothing registered (--dry-run)."
    run, lines = FakeRun(), []
    assert iht.main(["--go-live", "--dry-run"], run=run, out=lines.append) == 0
    text = "\n".join(lines)
    assert run.calls == [] and "apply</Arguments>" in text
    assert "Would run: schtasks /change /tn OzonSales_DailyHMStockUpdate /disable" in lines
    assert "Undo: schtasks /change /tn OzonSales_DailyHMStockUpdate /enable" in lines


def test_default_registers_in_dry_run_mode_only(tmp_path):
    repo, exe = _repo(tmp_path)
    run, lines = FakeRun(), []
    assert iht.main(["--repo", str(repo)], run=run, out=lines.append, executable=exe) == 0
    assert [c[:4] for c in run.calls] == [["schtasks", "/create", "/tn", "OzonSales_HMRollingStock"],
                                          ["schtasks", "/query", "/tn", "OzonSales_HMRollingStock"]]
    assert run.calls[0][-1] == "/f"
    ex = _root(run.xml).find("t:Actions/t:Exec", NS)
    assert ex.find("t:Arguments", NS).text.endswith(" dryrun")
    assert ex.find("t:Command", NS).text == str(Path(exe).with_name("pythonw.exe"))
    assert any(x.startswith("Registered OzonSales_HMRollingStock (dry run: pushes nothing)") for x in lines)


def test_go_live_registers_apply_and_disables_the_02_00_task(tmp_path):
    repo, exe = _repo(tmp_path)
    run, lines = FakeRun(), []
    assert iht.main(["--repo", str(repo), "--go-live"], run=run, out=lines.append, executable=exe) == 0
    assert run.calls[1] == ["schtasks", "/change", "/tn", "OzonSales_DailyHMStockUpdate", "/disable"]
    assert _root(run.xml).find("t:Actions/t:Exec/t:Arguments", NS).text.endswith(" apply")
    assert any(x.startswith("Disabled OzonSales_DailyHMStockUpdate") for x in lines)
    assert any(x.startswith("Undo: schtasks /change /tn OzonSales_DailyHMStockUpdate /enable") for x in lines)
    # its only scheduler writes: /create of its own task and /change /disable of the 02:00 one
    writes = [c for c in run.calls if c[1] not in ("/query",)]
    assert writes == [run.calls[0], run.calls[1]]
    assert all(c[1] in ("/create", "/change", "/query") for c in run.calls)


def test_failures_exit_1(tmp_path):
    repo, exe = _repo(tmp_path)
    lines = []
    assert iht.main(["--repo", str(repo)], run=FakeRun({"/create": 1}), out=lines.append, executable=exe) == 1
    assert lines[0].startswith("Could not register OzonSales_HMRollingStock")
    lines = []
    assert iht.main(["--repo", str(repo), "--go-live"], run=FakeRun({"/change": 1}), out=lines.append,
                    executable=exe) == 1
    assert any(x.startswith("Could not disable OzonSales_DailyHMStockUpdate") for x in lines)
    lines = []
    assert iht.main(["--repo", str(tmp_path / "nope")], run=FakeRun(), out=lines.append, executable=exe) == 1
    assert "nothing registered" in lines[0]
    lines = []
    assert iht.main(["--repo", str(repo)], run=FakeRun(), out=lines.append,
                    executable=str(tmp_path / "other" / "python.exe")) == 1
    assert "pythonw.exe not found" in lines[0]


def test_installer_never_elevates_or_touches_other_tasks():
    src = (ROOT / "install_hm_rolling_task.py").read_text(encoding="utf-8")
    for bad in ("runas", "ShellExecute", "/delete", "/end", "/run ", "Start-Process", "HighestAvailable"):
        assert bad not in src.replace("schtasks /delete /tn OzonSales_HMRollingStock /f", ""), bad


# --- hidden_launch.pyw and the .bat -------------------------------------------------------------------------

def _launcher():
    loader = importlib.machinery.SourceFileLoader("hidden_launch", str(ROOT / "hidden_launch.pyw"))
    spec = importlib.util.spec_from_loader("hidden_launch", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_hidden_launch_runs_cmd_with_no_window_and_returns_its_code():
    hl = _launcher()
    calls = []

    def call(cmd, **kw):
        calls.append((cmd, kw))
        return 3
    assert hl.main([str(ROOT / "run_hm_rolling_stock.bat"), "apply"], call=call) == 3
    (cmd, kw), = calls
    assert cmd == ["cmd.exe", "/d", "/c", str(ROOT / "run_hm_rolling_stock.bat"), "apply"]
    assert kw["cwd"] == str(ROOT) and kw["creationflags"] == hl.CREATE_NO_WINDOW == 0x08000000
    assert hl.main([], call=call) == 2
    assert hl.command("run_hm_rolling_stock.bat")[3] == str(ROOT / "run_hm_rolling_stock.bat")
    src = (ROOT / "hidden_launch.pyw").read_text(encoding="utf-8")
    assert "print(" not in src                                          # pythonw has no stdout


def test_the_bat_logs_and_passes_the_mode():
    bat = (ROOT / "run_hm_rolling_stock.bat").read_text(encoding="utf-8")
    cmds = [ln.strip() for ln in bat.splitlines() if ln.strip() and not ln.strip().upper().startswith("REM")]
    assert cmds[0] == "@echo off" and 'cd /d "%~dp0"' in cmds
    assert "set LOG=hm_rolling_stock_%D%.log" in cmds
    assert "set ARGS=--cross-check 3" in cmds and 'if /i "%~1"=="apply" set ARGS=--apply' in cmds
    assert "echo [%date% %time%] Starting H^&M rolling stock check >> %LOG%" in cmds
    assert "%PY% -u hm_rolling_stock.py %ARGS% >> %LOG% 2>&1" in cmds
    assert cmds[-3:] == ["set RC=%errorlevel%", "echo [%date% %time%] Finished with exit code %RC% >> %LOG%",
                         "exit /b %RC%"]
    other = (ROOT / "run_resume_cut_off_jobs.bat").read_text(encoding="utf-8")
    assert re.search(r"^set PY=.*$", other, re.M).group(0) in bat     # the daily jobs' Python
    for line in bat.splitlines():
        if line.lower().startswith("echo"):
            assert not re.search(r"(?<!\^)&", line.split(">>")[0]), line
    import hm_rolling_stock
    assert hm_rolling_stock.LOG_NAME.replace("{date}", "%D%") == "hm_rolling_stock_%D%.log"


def test_the_bat_runs_in_cmd_with_the_mode(tmp_path):
    """The real .bat in cmd.exe with a stand-in python that prints its arguments."""
    import shutil
    import sys
    if sys.platform != "win32":
        return
    bat = (ROOT / "run_hm_rolling_stock.bat").read_text(encoding="utf-8")
    fake_py = tmp_path / "fakepy.bat"
    fake_py.write_text("@echo args: %*\r\n@exit /b 4\r\n", encoding="utf-8")
    # a .bat stand-in must run in its own cmd (calling a .bat directly would never come back)
    bat = re.sub(r"^set PY=.*$", lambda m: f'set PY=cmd /d /c "{fake_py}"', bat, flags=re.M)
    (tmp_path / "run_hm_rolling_stock.bat").write_text(bat, encoding="utf-8")
    for mode, expect in (("apply", "--apply"), ("dryrun", "--cross-check 3")):
        res = subprocess.run(["cmd.exe", "/d", "/c", str(tmp_path / "run_hm_rolling_stock.bat"), mode],
                             capture_output=True, timeout=120)
        assert res.returncode == 4
        log = next(tmp_path.glob("hm_rolling_stock_*.log")).read_text(encoding="utf-8", errors="replace")
        assert f"args: -u hm_rolling_stock.py {expect}" in log
        assert "Starting H&M rolling stock check" in log and "Finished with exit code 4" in log
        for f in tmp_path.glob("hm_rolling_stock_*.log"):
            f.unlink()
    shutil.rmtree(tmp_path, ignore_errors=True)
