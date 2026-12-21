from datetime import datetime, timedelta
from pathlib import Path

import ensure_scheduled_tasks as est

NAME = "OzonSales_ProductDetails"
NOW = datetime(2026, 12, 21, 10, 35)


class Res:
    def __init__(self, returncode, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeRun:
    def __init__(self, query_rc=1, install_rc=0, install_out=b"", raise_on=None):
        self.calls = []
        self.query_rc, self.install_rc, self.install_out, self.raise_on = query_rc, install_rc, install_out, raise_on

    def __call__(self, args, timeout=None, cwd=None):
        self.calls.append(list(args))
        kind = "query" if args[0] == "schtasks" else "install"
        if self.raise_on == kind:
            raise TimeoutError("took too long")
        if kind == "query":
            return Res(self.query_rc, stderr=b"ERROR: The system cannot find the file specified.")
        return Res(self.install_rc, stdout=self.install_out)


def _go(tmp_path, run, now=NOW, dry_run=False):
    lines = []
    res = est.ensure(run=run, out=lines.append, now=now, dry_run=dry_run, state_path=tmp_path / "s.json",
                     repo=tmp_path, platform="win32", executable="python")
    return res, lines


def installs(run):
    return [c for c in run.calls if c[0] != "schtasks"]


def test_present_runs_no_installer(tmp_path):
    run = FakeRun(query_rc=0)
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "present")]
    assert installs(run) == []
    assert lines == [f"Scheduled tasks: {NAME} present"]
    assert not (tmp_path / "s.json").exists()


def test_missing_runs_installer_once(tmp_path):
    run = FakeRun(install_out=f"Registered {NAME}: every 30 min\nUndo: x\nTaskName: \\{NAME}\n".encode())
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "registered")]
    assert installs(run) == [["python", str(tmp_path / "install_product_details_task.py"), "--repo", str(tmp_path)]]
    assert lines == [f"Scheduled tasks: {NAME} was missing - registered by install_product_details_task.py "
                     f"(Registered {NAME}: every 30 min)"]


def test_failure_waits_6_hours(tmp_path):
    run = FakeRun(install_rc=1, install_out=b"Could not register OzonSales_ProductDetails: Access is denied.\n")
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "failed")]
    assert "registration failed (exit 1: Could not register OzonSales_ProductDetails: Access is denied.)" in lines[0]
    run2 = FakeRun(install_rc=1)
    res, lines = _go(tmp_path, run2, now=NOW + timedelta(hours=5))
    assert res == [(NAME, "waiting")] and installs(run2) == []
    run3 = FakeRun()
    res, _ = _go(tmp_path, run3, now=NOW + timedelta(hours=6, minutes=1))
    assert res == [(NAME, "registered")] and len(installs(run3)) == 1


def test_timeouts_never_raise(tmp_path):
    for kind in ("query", "install"):
        run = FakeRun(raise_on=kind)
        (tmp_path / kind).mkdir()
        res, lines = _go(tmp_path / kind, run)
        assert res and lines
        assert res[0][1] == ("query_error" if kind == "query" else "failed")
    assert est.main(["--bogus"]) == 0


def test_broken_state_file(tmp_path):
    (tmp_path / "s.json").write_text("{not json", encoding="utf-8")
    run = FakeRun()
    res, _ = _go(tmp_path, run)
    assert res == [(NAME, "registered")]


def test_dry_run_writes_nothing(tmp_path):
    run = FakeRun()
    res, lines = _go(tmp_path, run, dry_run=True)
    assert res == [(NAME, "would_register")]
    assert "would register OzonSales_ProductDetails" in lines[0]
    assert installs(run) == [] and not (tmp_path / "s.json").exists()


def test_off_windows_and_no_schtasks(tmp_path):
    run = FakeRun()
    assert est.ensure(run=run, out=lambda *_: None, platform="linux") == [] and run.calls == []

    def missing(*a, **k):
        raise FileNotFoundError("schtasks")
    assert est.ensure(run=missing, out=lambda *_: None, platform="win32", state_path=tmp_path / "s.json") == []


def test_bat_calls_ensure_before_start_and_keeps_rc():
    lines = [ln.strip() for ln in (Path(est.__file__).parent / "run_hm_rolling_stock.bat")
             .read_text(encoding="utf-8").splitlines()]
    ensure_i = next(i for i, ln in enumerate(lines) if "ensure_scheduled_tasks.py" in ln and not ln.startswith("REM"))
    start_i = next(i for i, ln in enumerate(lines) if "Starting H^&M" in ln)
    job_i = next(i for i, ln in enumerate(lines) if "hm_rolling_stock.py" in ln and not ln.startswith("REM"))
    assert ensure_i < start_i < job_i
    assert lines[job_i + 1] == "set RC=%errorlevel%"
    assert lines[-1] == "exit /b %RC%"
    assert ("OzonSales_ProductDetails", "install_product_details_task.py") in est.ENSURE
