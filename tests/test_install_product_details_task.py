"""Offline tests for install_product_details_task.py (task #438): the OzonSales_ProductDetails task XML
(pythonw.exe running hidden_launch.pyw with run_product_details.bat, every 30 min from 00:20, IgnoreNew), its
dry run and its only scheduler write. schtasks is never really called: `run` is a fake everywhere."""
import xml.etree.ElementTree as ET
from pathlib import Path

import install_hm_rolling_task as rolling
import install_product_details_task as ipd

ROOT = Path(__file__).resolve().parent.parent
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
REPO = r"C:\Git\mands-product-crawl"
PYW = r"C:\Py\pythonw.exe"


class _Res:
    def __init__(self, returncode, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeRun:
    def __init__(self, codes=None):
        self.calls, self.codes, self.xml = [], codes or {}, None

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["schtasks", "/create"]:
            self.xml = Path(args[args.index("/xml") + 1]).read_text(encoding="utf-16")
        return _Res(self.codes.get(args[1], 0), b"SUCCESS: ok.", b"")


def _root(xml):
    return ET.fromstring(xml.encode("utf-16"))


def _repo(tmp_path):
    for name in (ipd.BAT_NAME, ipd.LAUNCHER_NAME):
        (tmp_path / name).write_text("x", encoding="utf-8")
    exe = tmp_path / "py" / "python.exe"
    exe.parent.mkdir()
    exe.write_text("x", encoding="utf-8")
    (exe.parent / "pythonw.exe").write_text("x", encoding="utf-8")
    return tmp_path, str(exe)


def test_xml_every_30_min_at_20_and_50_hidden():
    root = _root(ipd.build_task_xml(REPO, r"PC\Tugberk", pythonw=PYW))
    cal = root.find("t:Triggers/t:CalendarTrigger", NS)
    assert cal.find("t:StartBoundary", NS).text.endswith("T00:20:00")
    assert cal.find("t:ScheduleByDay/t:DaysInterval", NS).text == "1"
    assert cal.find("t:Repetition/t:Interval", NS).text == "PT30M"
    assert cal.find("t:Repetition/t:Duration", NS).text == "P1D"
    assert len(list(root.find("t:Triggers", NS))) == 1
    s = root.find("t:Settings", NS)
    assert s.find("t:MultipleInstancesPolicy", NS).text == "IgnoreNew"
    assert s.find("t:StartWhenAvailable", NS).text == "true"
    assert s.find("t:ExecutionTimeLimit", NS).text == "PT28M"
    assert s.find("t:DisallowStartIfOnBatteries", NS).text == "false"
    p = root.find("t:Principals/t:Principal", NS)
    assert (p.find("t:UserId", NS).text, p.find("t:LogonType", NS).text, p.find("t:RunLevel", NS).text) == \
        (r"PC\Tugberk", "InteractiveToken", "LeastPrivilege")
    ex = root.find("t:Actions/t:Exec", NS)
    assert ex.find("t:Command", NS).text == PYW
    assert ex.find("t:Arguments", NS).text == rf'"{REPO}\hidden_launch.pyw" "{REPO}\run_product_details.bat"'
    assert ex.find("t:WorkingDirectory", NS).text == REPO
    assert root.find("t:RegistrationInfo/t:URI", NS).text == "\\OzonSales_ProductDetails"
    _root(ipd.build_task_xml(r"C:\A&B", "PC\\<x>", pythonw=PYW))          # escaped, still valid XML
    # between the rolling stock job's :05 / :35 starts
    assert rolling.START_BOUNDARY.endswith("T00:05:00") and rolling.REPEAT_INTERVAL == ipd.REPEAT_INTERVAL
    assert ipd.TASK_NAME == "OzonSales_ProductDetails" and ipd.DEFAULT_REPO == REPO
    assert (ROOT / ipd.BAT_NAME).is_file() and (ROOT / ipd.LAUNCHER_NAME).is_file()


def test_dry_run_prints_the_xml_and_registers_nothing():
    run, lines = FakeRun(), []
    assert ipd.main(["--dry-run"], run=run, out=lines.append, executable=r"C:\Py\python.exe") == 0
    assert run.calls == []
    text = "\n".join(lines)
    assert "<Interval>PT30M</Interval>" in text and "IgnoreNew" in text and "InteractiveToken" in text
    assert "pythonw.exe" in text and "hidden_launch.pyw" in text and "run_product_details.bat" in text
    assert "Undo: schtasks /delete /tn OzonSales_ProductDetails /f" in lines
    assert lines[-1] == "Nothing registered (--dry-run)."


def test_register_is_the_only_scheduler_write(tmp_path):
    repo, exe = _repo(tmp_path)
    run, lines = FakeRun(), []
    assert ipd.main(["--repo", str(repo)], run=run, out=lines.append, executable=exe) == 0
    assert [c[:4] for c in run.calls] == [["schtasks", "/create", "/tn", "OzonSales_ProductDetails"],
                                          ["schtasks", "/query", "/tn", "OzonSales_ProductDetails"]]
    assert run.calls[0][-1] == "/f"
    ex = _root(run.xml).find("t:Actions/t:Exec", NS)
    assert ex.find("t:Command", NS).text == str(Path(exe).with_name("pythonw.exe"))
    assert ex.find("t:Arguments", NS).text.endswith('run_product_details.bat"')
    assert any(x.startswith("Registered OzonSales_ProductDetails: every 30 min at :20 / :50") for x in lines)


def test_failures_exit_1(tmp_path):
    repo, exe = _repo(tmp_path)
    lines = []
    assert ipd.main(["--repo", str(repo)], run=FakeRun({"/create": 1}), out=lines.append, executable=exe) == 1
    assert lines[0].startswith("Could not register OzonSales_ProductDetails")
    run, lines = FakeRun(), []
    assert ipd.main(["--repo", str(tmp_path / "nowhere")], run=run, out=lines.append, executable=exe) == 1
    assert run.calls == [] and "not found" in lines[0]
