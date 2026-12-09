"""Offline tests for install_resume_task.py, the app's display name and the two health checks of
OzonSales_ResumeCutOffJobs (task #351, Dev Manager #348). schtasks is never really called: `run` is a
fake everywhere, so no task is created, run or changed."""
import importlib.machinery
import importlib.util
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import install_resume_task as irt
import resume_cut_off_jobs as rc

ROOT = Path(__file__).resolve().parent.parent
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
TASK = "OzonSales_ResumeCutOffJobs"


class _Res:
    def __init__(self, returncode, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _xml_root(xml):
    return ET.fromstring(xml.encode("utf-16"))


def _parse_duration_s(text):
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", text)
    assert m, text
    return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60


# ---------------------------------------------------------------- build_task_xml

def test_build_task_xml_values():
    xml = irt.build_task_xml(r"C:\Git\mands-product-crawl", r"PC\Tugberk")
    root = _xml_root(xml)
    cal = root.find("t:Triggers/t:CalendarTrigger", NS)
    assert cal.find("t:StartBoundary", NS).text.endswith("T01:15:00")
    assert cal.find("t:ScheduleByDay/t:DaysInterval", NS).text == "1"
    assert cal.find("t:Repetition/t:Interval", NS).text == "PT30M"
    assert cal.find("t:Repetition/t:Duration", NS).text == "PT21H"        # 01:15 -> 22:15
    logon = root.find("t:Triggers/t:LogonTrigger", NS)
    assert logon.find("t:UserId", NS).text == r"PC\Tugberk"              # this user only: no admin
    assert logon.find("t:Delay", NS).text == "PT2M"
    assert len(list(root.find("t:Triggers", NS))) == 2
    settings = root.find("t:Settings", NS)
    assert settings.find("t:StartWhenAvailable", NS).text == "true"
    assert settings.find("t:MultipleInstancesPolicy", NS).text == "IgnoreNew"
    assert settings.find("t:ExecutionTimeLimit", NS).text == "PT10H"
    assert settings.find("t:DisallowStartIfOnBatteries", NS).text == "false"
    principal = root.find("t:Principals/t:Principal", NS)
    assert principal.find("t:UserId", NS).text == r"PC\Tugberk"
    assert principal.find("t:LogonType", NS).text == "InteractiveToken"
    assert principal.find("t:RunLevel", NS).text == "LeastPrivilege"
    ex = root.find("t:Actions/t:Exec", NS)
    assert ex.find("t:Command", NS).text == r"C:\Git\mands-product-crawl\run_resume_cut_off_jobs.bat"
    assert ex.find("t:WorkingDirectory", NS).text == r"C:\Git\mands-product-crawl"
    assert root.find("t:RegistrationInfo/t:URI", NS).text == "\\" + TASK
    # escaped, still valid XML
    _xml_root(irt.build_task_xml(r"C:\A&B", "PC\\<x>"))


def test_time_limit_covers_two_waits_of_the_resume_helper():
    # resume_cut_off_jobs.py waits up to WAIT_MAX_S for each resumed job before it starts the next one
    limit = _parse_duration_s(irt.TIME_LIMIT)
    assert limit >= 2 * rc.WAIT_MAX_S + rc.START_GRACE_S
    # and the ticks end after the last resume start (21:59): 01:15 + 21 h = 22:15
    assert _parse_duration_s(irt.REPEAT_DURATION) == 21 * 3600 and irt.START_BOUNDARY.endswith("T01:15:00")


def test_installer_points_at_the_resume_bat():
    assert irt.BAT_NAME == "run_resume_cut_off_jobs.bat" and (ROOT / irt.BAT_NAME).is_file()
    assert irt.DEFAULT_REPO == r"C:\Git\mands-product-crawl"
    assert irt.TASK_NAME == TASK


# ---------------------------------------------------------------- main()

def test_install_dry_run_prints_xml_and_calls_nothing(tmp_path):
    calls, lines = [], []
    code = irt.main(["--dry-run", "--repo", str(tmp_path)], run=lambda a: calls.append(a), out=lines.append)
    assert code == 0 and calls == []
    _xml_root(lines[0])


def test_install_registers_only_its_own_task(tmp_path):
    (tmp_path / irt.BAT_NAME).write_text("@echo off\n", encoding="utf-8")
    calls, seen_xml = [], []

    def run(args):
        calls.append(list(args))
        if "/create" in args:
            seen_xml.append(Path(args[args.index("/xml") + 1]).read_text(encoding="utf-16"))
            return _Res(0, b"SUCCESS: The scheduled task has successfully been created.")
        return _Res(0, b"TaskName: \\OzonSales_ResumeCutOffJobs")

    lines = []
    code = irt.main(["--repo", str(tmp_path)], run=run, out=lines.append)
    assert code == 0
    assert calls[0][:4] == ["schtasks", "/create", "/tn", TASK]
    assert calls[0][4] == "/xml" and calls[0][6:] == ["/f"]
    assert not Path(calls[0][5]).exists()     # temp file removed
    assert calls[1:] == [["schtasks", "/query", "/tn", TASK, "/fo", "LIST"]]
    for c in calls:
        assert c[c.index("/tn") + 1] == TASK
        assert not {"/run", "/end", "/change", "/delete"} & set(c)
    root = _xml_root(seen_xml[0])
    assert root.find("t:Actions/t:Exec/t:Command", NS).text == str(tmp_path / irt.BAT_NAME)
    assert lines[0].startswith(f"Registered {TASK}: at sign-in and every 30 min 01:15-22:15")


def test_install_refused_prints_owner_hint(tmp_path):
    (tmp_path / irt.BAT_NAME).write_text("@echo off\n", encoding="utf-8")
    lines = []
    code = irt.main(["--repo", str(tmp_path)], run=lambda a: _Res(1, b"", b"ERROR: Access is denied."),
                    out=lines.append)
    assert code == 1
    assert "Access is denied" in lines[0] and "python install_resume_task.py" in lines[1]


def test_install_without_the_bat_registers_nothing(tmp_path):
    calls, lines = [], []
    code = irt.main(["--repo", str(tmp_path)], run=lambda a: calls.append(a), out=lines.append)
    assert code == 1 and calls == [] and "not found" in lines[0]


def test_install_source_has_no_other_scheduler_write():
    src = (ROOT / "install_resume_task.py").read_text(encoding="utf-8").lower()
    for word in ('"/run"', '"/change"', '"/end"', '"/delete"'):
        assert word not in src, word


# ---------------------------------------------------------------- app, task_status

def _load_ui():
    path = ROOT / "planner_ui.pyw"
    loader = importlib.machinery.SourceFileLoader("planner_ui_resume_test", str(path))
    spec = importlib.util.spec_from_loader("planner_ui_resume_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_display_name_for_the_new_task():
    ui = _load_ui()
    assert ui.TASK_DISPLAY_NAMES[TASK] == "Resume cut-off jobs"
    assert ui.task_display_name("\\OzonSales_ResumeCutOffJobs") == "Resume cut-off jobs"


def test_app_and_task_status_do_not_import_the_resume_helper():
    for name in ("planner_ui.pyw", "task_status.py"):
        src = (ROOT / name).read_text(encoding="utf-8")
        assert "resume_cut_off_jobs" not in src, name
        assert "install_resume_task" not in src, name


# ---------------------------------------------------------------- health checks

def _checks():
    return json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]


def test_health_checks_for_the_resume_task():
    by_id = {c["id"]: c for c in _checks()}
    job = by_id["job-resume-cut-off"]
    assert job["kind"] == "scheduled_task" and job["task"] == TASK
    assert "2026-12-09 03:59" in job["why"]
    log = by_id["log-resume-cut-off"]
    assert log["kind"] == "log" and log["task"] == TASK
    assert log["must_match"] == ["^Done\\. \\d+ cut-off job", "Finished with exit code 0\\s*$"]
    assert log["must_not_match"] == ["Traceback \\(most recent call last\\)"]
    for c in (job, log):
        assert not c.get("pre_merge") and c.get("enabled", True) is not False and c["why"].strip()
    # the glob is the log the .bat writes
    bat = (ROOT / "run_resume_cut_off_jobs.bat").read_text(encoding="utf-8")
    bat_log = re.search(r"^set LOG=(\S+)$", bat, re.M).group(1)
    assert log["glob"] == bat_log.replace("%D%", "{date}") == "resume_cut_off_jobs_{date}.log"
    # the job checks of the daily jobs stay as they were
    assert by_id["log-new-products"]["must_match"] == ["^Done\\.", "Finished with exit code 0\\s*$"]
    assert by_id["job-new-products"]["task"] == "OzonSales_DailyNewProducts"


def test_done_lines_of_the_resume_helper_match_the_log_check(tmp_path):
    pattern = {c["id"]: c for c in _checks()}["log-resume-cut-off"]["must_match"][0]
    lines = []
    code = rc.main(["--repo-dir", str(tmp_path)], runner=lambda a: (0, ""), query=lambda: ([], None),
                   sleep=lambda s: None, out=lines.append)
    assert code == 0
    assert re.search(pattern, "\n".join(lines), re.M)          # N = 0
    assert re.search(pattern, "Done. 2 cut-off job(s) resumed, 0 skipped (2026-12-09).", re.M)
    assert not re.search(pattern, "Done (dry run). 1 cut-off job(s) would be resumed, 0 skipped (x).",
                         re.M)
