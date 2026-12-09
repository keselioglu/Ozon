"""
Registers (or refreshes) the scheduled task OzonSales_ResumeCutOffJobs (task #351, Dev Manager #348):
at sign-in and every 30 min from 01:15 to 22:15 it runs run_resume_cut_off_jobs.bat, which starts a
daily job again when a restart or sign-out cut it off (resume_cut_off_jobs.py, task #353 / Dev Manager
#347: this is the scheduled task that file refers to; there is no other one).

The task: the current user, InteractiveToken (like the other OzonSales_* jobs: runs only while the
owner is logged on), LeastPrivilege (no administrator); two triggers: at the current user's sign-in
(2 min delay) and daily at 01:15 repeating every 30 min for 21 h; start when available; IgnoreNew (never
two at once: the ticks are skipped while one waits); 10 h time limit (resume_cut_off_jobs.py waits up
to 4.5 h for a resumed job before it starts the next one, so two waits fit); runs on battery.

Registers through `schtasks /create /tn OzonSales_ResumeCutOffJobs /xml <temp file> /f` (idempotent:
/f rewrites the same task) and then queries it read-only. It creates, changes, runs or ends no other
task. No administrator needed; if Windows refuses, it prints why and exits 1 (never elevates).

    python install_resume_task.py              # task runs C:\\Git\\mands-product-crawl\\run_resume_cut_off_jobs.bat
    python install_resume_task.py --repo PATH  # another checkout
    python install_resume_task.py --dry-run    # print the task XML; registers nothing

Undo: schtasks /delete /tn OzonSales_ResumeCutOffJobs /f
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (ValueError, OSError):
        pass

TASK_NAME = "OzonSales_ResumeCutOffJobs"
BAT_NAME = "run_resume_cut_off_jobs.bat"
DEFAULT_REPO = r"C:\Git\mands-product-crawl"   # the live folder, not a worktree
START_BOUNDARY = "2026-12-09T01:15:00"           # local time; the trigger repeats daily from here
REPEAT_INTERVAL = "PT30M"
REPEAT_DURATION = "PT21H"                        # 01:15 -> 22:15
LOGON_DELAY = "PT2M"                             # after sign-in, let the desktop settle first
TIME_LIMIT = "PT10H"                             # two of resume_cut_off_jobs.WAIT_MAX_S (4.5 h) waits
DESCRIPTION = ("At sign-in and every 30 min 01:15-22:15: start a daily OzonSales_* job again when a "
               "restart or sign-out cut it off (resume_cut_off_jobs.py, tasks #351/#353; 2026-12-09 "
               "03:59 Windows Update restart).")
SCHTASKS_TIMEOUT = 60


def current_user():
    """DOMAIN\\user of the user running this script (the task's principal)."""
    user = os.environ.get("USERNAME") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    if not user:
        try:
            user = os.getlogin()
        except OSError:
            user = ""
    return f"{domain}\\{user}" if domain and user else user


def build_task_xml(repo, user):
    """Pure: the Task Scheduler XML for OzonSales_ResumeCutOffJobs running <repo>\\run_resume_cut_off_jobs.bat."""
    repo = str(repo).rstrip("\\/")
    bat = repo + "\\" + BAT_NAME
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(DESCRIPTION)}</Description>
    <URI>\\{TASK_NAME}</URI>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>{TIME_LIMIT}</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
      <Delay>{LOGON_DELAY}</Delay>
    </LogonTrigger>
    <CalendarTrigger>
      <Repetition>
        <Interval>{REPEAT_INTERVAL}</Interval>
        <Duration>{REPEAT_DURATION}</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>{START_BOUNDARY}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(bat)}</Command>
      <WorkingDirectory>{escape(repo)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _run(args):
    kwargs = {"capture_output": True, "timeout": SCHTASKS_TIMEOUT}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(args, **kwargs)


def _text(data):
    if isinstance(data, str):
        return data
    data = data or b""
    for enc in ("utf-8", "mbcs", "cp1254"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1", errors="replace")


def register(xml, run=_run):
    """schtasks /create from a temp UTF-16 XML file. -> (ok, message). Never raises."""
    fd, tmp = tempfile.mkstemp(prefix="ozon_resume_task_", suffix=".xml")
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-16") as f:
            f.write(xml)
        try:
            res = run(["schtasks", "/create", "/tn", TASK_NAME, "/xml", tmp, "/f"])
        except Exception as e:
            return False, f"schtasks failed: {type(e).__name__}: {e}"
        msg = " ".join((_text(res.stdout) + " " + _text(res.stderr)).split())
        return res.returncode == 0, msg
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def main(argv=None, *, run=_run, out=print):
    ap = argparse.ArgumentParser(description=f"Register the {TASK_NAME} scheduled task (at sign-in and "
                                             "every 30 min 01:15-22:15: starts a daily job again when a "
                                             "restart or sign-out cut it off).")
    ap.add_argument("--repo", default=DEFAULT_REPO,
                    help=f"folder that holds {BAT_NAME} (default: {DEFAULT_REPO}, the live folder)")
    ap.add_argument("--dry-run", action="store_true", help="print the task XML; register nothing")
    args = ap.parse_args(argv)

    repo = Path(args.repo)
    xml = build_task_xml(str(repo), current_user())
    if args.dry_run:
        out(xml)
        return 0
    bat = repo / BAT_NAME
    if not bat.is_file():
        out(f"{bat} not found: merge task #353 into {repo} first (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    if not ok:
        out(f"Could not register {TASK_NAME}: {msg}")
        out("Don't run this as administrator: the task must run as you. If Windows says access is denied, "
            "the owner runs `python install_resume_task.py` from the project folder once.")
        return 1
    out(f"Registered {TASK_NAME}: at sign-in and every 30 min 01:15-22:15 -> {bat} ({msg})")
    try:
        res = run(["schtasks", "/query", "/tn", TASK_NAME, "/fo", "LIST"])
        if res.returncode == 0:
            out(_text(res.stdout).strip())
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
