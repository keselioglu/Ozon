"""
Registers (or refreshes) the scheduled task OzonSales_WeeklyProductCheck (task #442, epic #435 phase 7): the
weekly product check (product_weekly_check.py through run_product_weekly.bat, started by pythonw.exe
hidden_launch.pyw, no window on screen), once a week on Sunday at 12:00 (away from the night jobs).

The task: the current user, InteractiveToken (like the other OzonSales_* jobs: runs only while the owner is
logged on), LeastPrivilege (no administrator); a weekly trigger, Sunday 12:00; start when available (a Sunday
the PC was off runs at the next logon); IgnoreNew; 1 h time limit; runs on battery. Action: pythonw.exe (next
to the Python running this script) with "<repo>\\hidden_launch.pyw" "<repo>\\run_product_weekly.bat", working
directory the repo. The check itself reads no site and calls no Ozon; it writes the product database (re-read
marks), its report / history files and sends one Telegram message.

    python install_product_weekly_task.py              # register the task
    python install_product_weekly_task.py --dry-run    # print the XML and the command; register nothing
    python install_product_weekly_task.py --repo PATH  # another checkout (default: the live folder)

Its only scheduler write: `schtasks /create /tn OzonSales_WeeklyProductCheck /xml <temp file> /f` (idempotent:
/f rewrites the same task). Then a read-only query. No administrator needed; it never elevates.

Undo: schtasks /delete /tn OzonSales_WeeklyProductCheck /f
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

TASK_NAME = "OzonSales_WeeklyProductCheck"
BAT_NAME = "run_product_weekly.bat"
LAUNCHER_NAME = "hidden_launch.pyw"
DEFAULT_REPO = r"C:\Git\mands-product-crawl"       # the live folder, not a worktree
START_BOUNDARY = "2026-12-27T12:00:00"             # a Sunday, local time; the trigger repeats weekly from here
WEEK_DAY = "Sunday"
TIME_LIMIT = "PT1H"
DESCRIPTION = ("Sunday 12:00: weekly product check - new, reopened and gone products per brand from the "
               "product database, stale details queued for re-reading, report + Telegram, no window on screen "
               "(product_weekly_check.py, task #442).")
SCHTASKS_TIMEOUT = 60
UNDO = f"schtasks /delete /tn {TASK_NAME} /f"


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


def pythonw_path(executable=None):
    """pythonw.exe next to the Python running this script (no console window)."""
    exe = Path(executable or sys.executable)
    return str(exe.with_name("pythonw.exe"))


def task_arguments(repo):
    repo = str(repo).rstrip("\\/")
    return f'"{repo}\\{LAUNCHER_NAME}" "{repo}\\{BAT_NAME}"'


def build_task_xml(repo, user, pythonw=None):
    """Pure: the Task Scheduler XML for OzonSales_WeeklyProductCheck."""
    repo = str(repo).rstrip("\\/")
    command = pythonw or pythonw_path()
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
    <CalendarTrigger>
      <StartBoundary>{START_BOUNDARY}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek>
          <{WEEK_DAY} />
        </DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(task_arguments(repo))}</Arguments>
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


def _msg(res):
    return " ".join((_text(res.stdout) + " " + _text(res.stderr)).split())


def register(xml, run=_run):
    """schtasks /create from a temp UTF-16 XML file. -> (ok, message). Never raises."""
    fd, tmp = tempfile.mkstemp(prefix="ozon_product_weekly_task_", suffix=".xml")
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-16") as f:
            f.write(xml)
        try:
            res = run(["schtasks", "/create", "/tn", TASK_NAME, "/xml", tmp, "/f"])
        except Exception as e:
            return False, f"schtasks failed: {type(e).__name__}: {e}"
        return res.returncode == 0, _msg(res)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def main(argv=None, *, run=_run, out=print, executable=None):
    ap = argparse.ArgumentParser(description=f"Register the {TASK_NAME} scheduled task (the weekly product "
                                             "check, Sunday 12:00, hidden).")
    ap.add_argument("--repo", default=DEFAULT_REPO,
                    help=f"folder that holds {BAT_NAME} (default: {DEFAULT_REPO}, the live folder)")
    ap.add_argument("--dry-run", action="store_true", help="print the XML and the command; register nothing")
    args = ap.parse_args(argv)

    repo = Path(args.repo)
    pythonw = pythonw_path(executable)
    xml = build_task_xml(str(repo), current_user(), pythonw)
    if args.dry_run:
        out(xml)
        out(f"Would run: schtasks /create /tn {TASK_NAME} /xml <this XML> /f")
        out(f"Undo: {UNDO}")
        out("Nothing registered (--dry-run).")
        return 0
    missing = [str(repo / n) for n in (BAT_NAME, LAUNCHER_NAME) if not (repo / n).is_file()]
    if missing:
        out(f"{', '.join(missing)} not found: merge task #442 into {repo} first (nothing registered).")
        return 1
    if not Path(pythonw).is_file():
        out(f"{pythonw} not found: run this with the Python the daily jobs use (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    if not ok:
        out(f"Could not register {TASK_NAME}: {msg}")
        out("Don't run this as administrator: the task must run as you. If Windows says access is denied, "
            "the owner runs `python install_product_weekly_task.py` from the project folder once.")
        return 1
    out(f"Registered {TASK_NAME}: weekly, Sunday 12:00, hidden -> {repo / BAT_NAME} ({msg})")
    out(f"Undo: {UNDO}")
    try:
        res = run(["schtasks", "/query", "/tn", TASK_NAME, "/fo", "LIST"])
        if res.returncode == 0:
            out(_text(res.stdout).strip())
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
