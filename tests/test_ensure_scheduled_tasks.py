from datetime import datetime, timedelta
from pathlib import Path

import ensure_scheduled_tasks as est

NAME = "OzonSales_ProductDetails"
NOW = datetime(2026, 12, 21, 10, 35)


class Res:
    def __init__(self, returncode, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def task_xml(enabled=True, element=True):
    settings = f"<Enabled>{'true' if enabled else 'false'}</Enabled>" if element else ""
    return ('<?xml version="1.0" encoding="UTF-16"?>\r\r\n'
            '<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
            '<Triggers><TimeTrigger><Enabled>true</Enabled></TimeTrigger></Triggers>'
            f'<Settings><StartWhenAvailable>true</StartWhenAvailable>{settings}</Settings></Task>')


class FakeRun:
    def __init__(self, query_rc=1, install_rc=0, install_out=b"", raise_on=None, run_rc=0, xml=None, xml_rc=0,
                 change_rc=0, csv_out=b"", csv_rc=0):
        self.calls = []
        self.query_rc, self.install_rc, self.install_out, self.raise_on = query_rc, install_rc, install_out, raise_on
        self.run_rc = run_rc
        self.xml = task_xml().encode() if xml is None else xml
        self.xml_rc, self.change_rc = xml_rc, change_rc
        self.csv_out, self.csv_rc = csv_out, csv_rc

    def __call__(self, args, timeout=None, cwd=None):
        self.calls.append(list(args))
        if args[0] == "schtasks":
            kind = {"/run": "start", "/change": "change"}.get(args[1], "query")
            if kind == "query" and "/xml" in args:
                kind = "xml"
            elif kind == "query" and "/fo" in args:
                kind = "csv"
        else:
            kind = "install"
        if self.raise_on == kind:
            raise TimeoutError("took too long")
        if kind == "xml":
            return Res(self.xml_rc, stdout=self.xml)
        if kind == "csv":
            return Res(self.csv_rc, stdout=self.csv_out)
        if kind == "change":
            return Res(self.change_rc, stdout=b"SUCCESS: The parameters of scheduled task have been changed."
                       if self.change_rc == 0 else b"", stderr=b"" if self.change_rc == 0 else b"ERROR: Access is denied.")
        if kind == "query":
            return Res(self.query_rc, stderr=b"ERROR: The system cannot find the file specified.")
        if kind == "start":
            return Res(self.run_rc, stdout=b"SUCCESS: Attempted to run the scheduled task." if self.run_rc == 0
                       else b"", stderr=b"" if self.run_rc == 0 else b"ERROR: Access is denied.")
        return Res(self.install_rc, stdout=self.install_out)


def _go(tmp_path, run, now=NOW, dry_run=False, entries=None):
    lines = []
    res = est.ensure(run=run, out=lines.append, now=now, dry_run=dry_run, state_path=tmp_path / "s.json",
                     repo=tmp_path, platform="win32", executable="python",
                     entries=entries if entries is not None else [(NAME, "install_product_details_task.py")])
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


# --- task #450: the weekly product check registers itself and runs once while its report is missing ----------

WEEKLY = "OzonSales_WeeklyProductCheck"
WEEKLY_ENTRY = [(WEEKLY, "install_product_weekly_task.py")]


def starts(run):
    return [c for c in run.calls if c[:2] == ["schtasks", "/run"]]


def test_weekly_task_in_ensure_with_first_run_file():
    assert (WEEKLY, "install_product_weekly_task.py") in est.ENSURE
    assert est.FIRST_RUN[WEEKLY] == "product_weekly_report.json"
    assert NAME not in est.FIRST_RUN


def test_weekly_registered_and_first_run_started(tmp_path):
    run = FakeRun(install_out=f"Registered {WEEKLY}: weekly, Sunday 12:00, hidden -> x\n".encode())
    res, lines = _go(tmp_path, run, entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "registered"), (WEEKLY, "first_run")]
    assert installs(run) == [["python", str(tmp_path / "install_product_weekly_task.py"), "--repo", str(tmp_path)]]
    assert starts(run) == [["schtasks", "/run", "/tn", WEEKLY]]
    assert lines[1] == f"Scheduled tasks: {WEEKLY} first run started (product_weekly_report.json missing)"
    state = est.load_state(tmp_path / "s.json")
    assert state["tasks"][WEEKLY]["first_run_at"] == NOW.isoformat(timespec="seconds")
    assert "registered_at" in state["tasks"][WEEKLY]


def test_weekly_present_first_run_once_per_24h(tmp_path):
    run = FakeRun(query_rc=0)
    res, _ = _go(tmp_path, run, entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "present"), (WEEKLY, "first_run")] and len(starts(run)) == 1
    run2 = FakeRun(query_rc=0)
    res, _ = _go(tmp_path, run2, now=NOW + timedelta(hours=23), entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "present")] and starts(run2) == []
    run3 = FakeRun(query_rc=0)
    res, _ = _go(tmp_path, run3, now=NOW + timedelta(hours=24, minutes=1), entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "present"), (WEEKLY, "first_run")] and len(starts(run3)) == 1


def test_weekly_no_first_run_at_night(tmp_path):
    for hour in (0, 3, 7, 22, 23):
        run = FakeRun(query_rc=0)
        sub = tmp_path / str(hour)
        sub.mkdir()
        res, _ = _go(sub, run, now=NOW.replace(hour=hour), entries=WEEKLY_ENTRY)
        assert res == [(WEEKLY, "present")] and starts(run) == []
    run = FakeRun(query_rc=0)
    res, _ = _go(tmp_path, run, now=NOW.replace(hour=8, minute=0), entries=WEEKLY_ENTRY)
    assert res[-1] == (WEEKLY, "first_run")


def test_weekly_no_first_run_when_report_exists(tmp_path):
    (tmp_path / "product_weekly_report.json").write_text("{}", encoding="utf-8")
    run = FakeRun(query_rc=0)
    res, lines = _go(tmp_path, run, entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "present")] and starts(run) == []
    assert lines == [f"Scheduled tasks: {WEEKLY} present"]
    assert not (tmp_path / "s.json").exists()


def test_weekly_first_run_failure_logged_and_waits(tmp_path):
    run = FakeRun(query_rc=0, run_rc=1)
    res, lines = _go(tmp_path, run, entries=WEEKLY_ENTRY)
    assert res[-1] == (WEEKLY, "first_run_failed")
    assert lines[-1] == (f"Scheduled tasks: {WEEKLY} first run could not be started "
                         f"(exit 1: ERROR: Access is denied.)")
    run2 = FakeRun(query_rc=0)
    res, _ = _go(tmp_path, run2, now=NOW + timedelta(hours=1), entries=WEEKLY_ENTRY)
    assert starts(run2) == []
    run3 = FakeRun(query_rc=0, raise_on="start")
    res, _ = _go(tmp_path, run3, now=NOW + timedelta(hours=25), entries=WEEKLY_ENTRY)
    assert res[-1] == (WEEKLY, "first_run_failed")


def test_weekly_dry_run_starts_nothing(tmp_path):
    run = FakeRun()
    res, lines = _go(tmp_path, run, dry_run=True, entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "would_register"), (WEEKLY, "would_first_run")]
    assert lines == [f"Scheduled tasks: {WEEKLY} missing - would register {WEEKLY} by install_product_weekly_task.py",
                     f"Scheduled tasks: {WEEKLY} - would start the first run (product_weekly_report.json missing)"]
    assert installs(run) == [] and starts(run) == [] and not (tmp_path / "s.json").exists()
    run2 = FakeRun(query_rc=0)
    res, _ = _go(tmp_path, run2, dry_run=True, entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "present"), (WEEKLY, "would_first_run")]
    assert starts(run2) == [] and not (tmp_path / "s.json").exists()


def test_default_entries_cover_both_tasks(tmp_path):
    run = FakeRun(query_rc=0)
    lines = []
    res = est.ensure(run=run, out=lines.append, now=NOW, state_path=tmp_path / "s.json", repo=tmp_path,
                     platform="win32", executable="python")
    assert [r for r in res if r[1] == "present"] == [(NAME, "present"), (WEEKLY, "present")]
    assert starts(run) == [["schtasks", "/run", "/tn", WEEKLY]]


def test_weekly_installer_result_line_matches(tmp_path):
    """The real installer's success line is what result_line() picks up, and it exits 0 / 1."""
    import install_product_weekly_task as ipw
    out = []

    class R:
        returncode = 0
        stdout = b"SUCCESS"
        stderr = b""
    (tmp_path / "run_product_weekly.bat").write_text("", encoding="utf-8")
    (tmp_path / "hidden_launch.pyw").write_text("", encoding="utf-8")
    exe = tmp_path / "python.exe"
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    rc = ipw.main(["--repo", str(tmp_path)], run=lambda a: R(), out=out.append, executable=str(exe))
    assert rc == 0
    assert est.result_line(Res(0, stdout="\n".join(out).encode())).startswith(f"Registered {WEEKLY}: weekly")

    class F(R):
        returncode = 1
    out2 = []
    assert ipw.main(["--repo", str(tmp_path)], run=lambda a: F(), out=out2.append, executable=str(exe)) == 1
    assert est.result_line(Res(1, stdout="\n".join(out2).encode())).startswith(f"Could not register {WEEKLY}")


# --- task #468: a disabled ENSURE task is enabled again ---------------------------------------------------------

def changes(run):
    return [c for c in run.calls if c[:2] == ["schtasks", "/change"]]


def test_task_enabled_parser():
    assert est.task_enabled(task_xml(True).encode()) is True
    assert est.task_enabled(task_xml(False).encode()) is False
    assert est.task_enabled(task_xml(element=False).encode()) is True      # Task Scheduler's default
    assert est.task_enabled(task_xml(False)) is False                        # str too
    utf16 = task_xml(False).encode("utf-16")                                 # BOM + UTF-16LE
    assert utf16.startswith(b"\xff\xfe") and est.task_enabled(utf16) is False
    assert est.task_enabled(task_xml(True).encode("utf-16-le")) is True      # no BOM
    assert est.task_enabled(("\ufeff" + task_xml(False)).encode("utf-8")) is False
    for junk in (b"", b"garbage", b"<Other/>", "<Task><Settings><Enabled>maybe</Enabled></Settings></Task>",
                 None, 42, b"<Task><Settings>"):
        assert est.task_enabled(junk) is None


def test_enabled_task_no_change(tmp_path):
    run = FakeRun(query_rc=0)
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "present")] and changes(run) == []
    assert ["schtasks", "/query", "/tn", NAME, "/xml"] in run.calls
    assert lines == [f"Scheduled tasks: {NAME} present"]


def test_disabled_task_enabled_again(tmp_path):
    run = FakeRun(query_rc=0, xml=task_xml(False).encode("utf-16"))
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "enabled")]
    assert changes(run) == [["schtasks", "/change", "/tn", NAME, "/enable"]]
    assert lines == [f"Scheduled tasks: {NAME} was disabled - enabled again "
                     f"(it is in ENSURE; to keep it off, set keep_disabled in ensure_scheduled_tasks_state.json "
                     f"or remove it from ENSURE)"]
    assert est.load_state(tmp_path / "s.json")["tasks"][NAME]["enabled_at"] == NOW.isoformat(timespec="seconds")
    assert installs(run) == []


def test_enable_failure_waits_6_hours(tmp_path):
    run = FakeRun(query_rc=0, xml=task_xml(False).encode(), change_rc=1)
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "enable_failed")]
    assert lines == [f"Scheduled tasks: {NAME} was disabled - could not enable it (exit 1: ERROR: Access is denied.)"]
    run2 = FakeRun(query_rc=0, xml=task_xml(False).encode())
    res, lines = _go(tmp_path, run2, now=NOW + timedelta(hours=5))
    assert res == [(NAME, "enable_waiting")] and changes(run2) == []
    assert "last enable failed at 2026-12-21 10:35, next try after 6 h" in lines[0]
    run3 = FakeRun(query_rc=0, xml=task_xml(False).encode())
    res, _ = _go(tmp_path, run3, now=NOW + timedelta(hours=6, minutes=1))
    assert res == [(NAME, "enabled")] and len(changes(run3)) == 1
    assert "enable_failed_at" not in est.load_state(tmp_path / "s.json")["tasks"][NAME]
    run4 = FakeRun(query_rc=0, xml=task_xml(False).encode(), raise_on="change")
    sub = tmp_path / "raise"
    sub.mkdir()
    res, _ = _go(sub, run4)
    assert res == [(NAME, "enable_failed")]


def test_disabled_dry_run_changes_nothing(tmp_path):
    run = FakeRun(query_rc=0, xml=task_xml(False).encode())
    res, lines = _go(tmp_path, run, dry_run=True)
    assert res == [(NAME, "would_enable")]
    assert lines == [f"Scheduled tasks: {NAME} disabled - would enable it"]
    assert changes(run) == [] and not (tmp_path / "s.json").exists()


def test_xml_query_problem_keeps_present(tmp_path):
    for kw in ({"xml_rc": 1}, {"xml": b"not xml"}, {"raise_on": "xml"}):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        sub.mkdir()
        run = FakeRun(query_rc=0, **kw)
        res, lines = _go(sub, run)
        assert res == [(NAME, "present")] and changes(run) == []
        assert lines[0] == f"Scheduled tasks: {NAME} present"
        assert lines[1].startswith(f"Scheduled tasks: note: could not tell whether {NAME} is enabled")
        assert len(lines) == 2


def test_weekly_disabled_enabled_then_first_run(tmp_path):
    run = FakeRun(query_rc=0, xml=task_xml(False).encode())
    res, _ = _go(tmp_path, run, entries=WEEKLY_ENTRY)
    assert res == [(WEEKLY, "enabled"), (WEEKLY, "first_run")]
    assert changes(run) == [["schtasks", "/change", "/tn", WEEKLY, "/enable"]] and len(starts(run)) == 1
    state = est.load_state(tmp_path / "s.json")["tasks"][WEEKLY]
    assert "enabled_at" in state and "first_run_at" in state


# --- task #469: the CSV status column and keep_disabled -----------------------------------------------------------

def csv_line(status):
    return f'"\\{NAME}","N/A","{status}"\r\n'.encode("utf-8")


def test_task_enabled_csv_parser():
    assert est.task_enabled_csv(csv_line("Disabled")) is False
    assert est.task_enabled_csv(csv_line("Devre dışı")) is False
    assert est.task_enabled_csv(csv_line("DEVRE DIŞI")) is False
    assert est.task_enabled_csv(csv_line("Ready")) is True
    assert est.task_enabled_csv(csv_line("Running")) is True
    assert est.task_enabled_csv(csv_line("Hazır")) is True
    for junk in (b"", b"garbage", b'"a","b"', csv_line(""), None, 42):
        assert est.task_enabled_csv(junk) is None


def test_csv_disabled_enabled_again_when_xml_unreadable(tmp_path):
    run = FakeRun(query_rc=0, xml=b"not xml", csv_out=csv_line("Disabled"))
    res, lines = _go(tmp_path, run)
    assert res == [(NAME, "enabled")]
    assert changes(run) == [["schtasks", "/change", "/tn", NAME, "/enable"]]
    assert lines[0].startswith(f"Scheduled tasks: {NAME} was disabled - enabled again")
    assert ["schtasks", "/query", "/tn", NAME, "/fo", "CSV", "/nh"] in run.calls


def test_csv_ready_or_unreadable_no_change(tmp_path):
    for out in (csv_line("Ready"), b"garbage"):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        sub.mkdir()
        run = FakeRun(query_rc=0, xml=b"not xml", csv_out=out)
        res, lines = _go(sub, run)
        assert res == [(NAME, "present")] and changes(run) == []
        assert lines[0] == f"Scheduled tasks: {NAME} present"


def test_keep_disabled_left_off(tmp_path):
    import json
    for keep in (True, "owner: H&M Chrome needed by hand"):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        sub.mkdir()
        (sub / "s.json").write_text(json.dumps({"version": 1, "tasks": {NAME: {"keep_disabled": keep}}}),
                                    encoding="utf-8")
        before = (sub / "s.json").read_text(encoding="utf-8")
        for dry in (False, True):
            run = FakeRun(query_rc=0, xml=task_xml(False).encode())
            res, lines = _go(sub, run, dry_run=dry)
            assert res == [(NAME, "kept_disabled")] and changes(run) == []
            assert lines[0].startswith(f"Scheduled tasks: {NAME} disabled on purpose (keep_disabled in "
                                       f"ensure_scheduled_tasks_state.json")
            assert lines[0].endswith(") - left off")
        assert (sub / "s.json").read_text(encoding="utf-8") == before
    run = FakeRun(query_rc=0, xml=task_xml(True).encode())       # enabled + keep_disabled: nothing to do
    res, _ = _go(sub, run)
    assert res == [(NAME, "present")] and changes(run) == []
