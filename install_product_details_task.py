"""
Registers (or refreshes) the scheduled task OzonSales_ProductDetails (task #438, epic #435): the slow detail
reader every 30 minutes, 24 hours a day, with no window on screen (product_details_reader.py through
run_product_details.bat, started by pythonw.exe hidden_launch.pyw).

The task: the current user, InteractiveToken (like the other OzonSales_* jobs: runs only while the owner is
logged on), LeastPrivilege (no administrator); a daily trigger from 00:20 repeating every 30 min for 1 day
(so 00:20, 00:50, ... 23:50 every day: between the H&M rolling stock job's :05 / :35 starts); start when
available; IgnoreNew (never two at once); 28 min time limit (an H&M group takes about 7 min, the M&S part at
most 12); runs on battery. Action: pythonw.exe (next to the Python running this script) with
"<repo>\\hidden_launch.pyw" "<repo>\\run_product_details.bat", working directory the repo.

    python install_product_details_task.py              # register the task
    python install_product_details_task.py --dry-run    # print the XML and the command; register nothing
    python install_product_details_task.py --repo PATH  # another checkout (default: the live folder)

Its only scheduler write: `schtasks /create /tn OzonSales_ProductDetails /xml <temp file> /f` (idempotent: /f
rewrites the same task). Then a read-only query. No administrator needed; it never elevates. If Windows
refuses, it prints why and exits 1.

Undo: schtasks /delete /tn OzonSales_ProductDetails /f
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

TASK_NAME = "OzonSales_ProductDetails"
BAT_NAME = "run_product_details.bat"
LAUNCHER_NAME = "hidden_launch.pyw"
DEFAULT_REPO = r"C:\Git\mands-product-crawl"       # the live folder, not a worktree
START_BOUNDARY = "2026-12-20T00:20:00"             # local time; the trigger repeats daily from here
REPEAT_INTERVAL = "PT30M"
REPEAT_DURATION = "P1D"
TIME_LIMIT = "PT28M"
DESCRIPTION = ("Every 30 min, 24 h: product pages of products not on Ozon yet are read into the product "
               "database, slowly, no window on screen (product_details_reader.py, task #438).")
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
    """Pure: the Task Scheduler XML for OzonSales_ProductDetails."""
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
    fd, tmp = tempfile.mkstemp(prefix="ozon_product_details_task_", suffix=".xml")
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
    ap = argparse.ArgumentParser(description=f"Register the {TASK_NAME} scheduled task (the slow product "
                                             "detail reader every 30 min, 24 h, hidden).")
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
        out(f"{', '.join(missing)} not found: merge task #438 into {repo} first (nothing registered).")
        return 1
    if not Path(pythonw).is_file():
        out(f"{pythonw} not found: run this with the Python the daily jobs use (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    if not ok:
        out(f"Could not register {TASK_NAME}: {msg}")
        out("Don't run this as administrator: the task must run as you. If Windows says access is denied, "
            "the owner runs `python install_product_details_task.py` from the project folder once.")
        return 1
    out(f"Registered {TASK_NAME}: every 30 min at :20 / :50, 24 h, hidden -> {repo / BAT_NAME} ({msg})")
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
