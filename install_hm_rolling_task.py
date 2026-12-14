"""
Registers (or refreshes) the scheduled task OzonSales_HMRollingStock (task #401): the H&M stock check every
30 minutes, 24 hours a day, with no window on screen (hm_rolling_stock.py through run_hm_rolling_stock.bat,
started by pythonw.exe hidden_launch.pyw).

The task: the current user, InteractiveToken (like the other OzonSales_* jobs: runs only while the owner is
logged on), LeastPrivilege (no administrator); a daily trigger from 00:05 repeating every 30 min for 1 day
(so 00:05, 00:35, ... 23:35 every day); start when available; IgnoreNew (never two at once); 45 min time
limit (a run reads for at most 20 min); runs on battery. Action: pythonw.exe (next to the Python running
this script) with "<repo>\\hidden_launch.pyw" "<repo>\\run_hm_rolling_stock.bat" dryrun|apply, working
directory the repo.

    python install_hm_rolling_task.py              # register in dry-run mode (reads, records, pushes nothing)
    python install_hm_rolling_task.py --go-live    # register with apply AND disable OzonSales_DailyHMStockUpdate
    python install_hm_rolling_task.py --dry-run    # print the XML and the commands; register nothing
    python install_hm_rolling_task.py --repo PATH  # another checkout (default: the live folder)

Its only scheduler writes: `schtasks /create /tn OzonSales_HMRollingStock /xml <temp file> /f` (idempotent:
/f rewrites the same task) and, with --go-live, `schtasks /change /tn OzonSales_DailyHMStockUpdate /disable`
(the 02:00 burst it replaces; it prints the undo). Then a read-only query. No administrator needed; it never
elevates. If Windows refuses, it prints why and exits 1.

Undo: schtasks /delete /tn OzonSales_HMRollingStock /f
      schtasks /change /tn OzonSales_DailyHMStockUpdate /enable      (after --go-live)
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

TASK_NAME = "OzonSales_HMRollingStock"
OLD_TASK = "OzonSales_DailyHMStockUpdate"          # the 02:00 burst, disabled at go-live
BAT_NAME = "run_hm_rolling_stock.bat"
LAUNCHER_NAME = "hidden_launch.pyw"
DEFAULT_REPO = r"C:\Git\mands-product-crawl"       # the live folder, not a worktree
START_BOUNDARY = "2026-12-14T00:05:00"             # local time; the trigger repeats daily from here
REPEAT_INTERVAL = "PT30M"
REPEAT_DURATION = "P1D"
TIME_LIMIT = "PT45M"
MODES = ("dryrun", "apply")
DESCRIPTION = ("Every 30 min, 24 h: H&M stock on Ozon follows the H&M site, every product at least once every "
               "72 h, no window on screen (hm_rolling_stock.py, task #401).")
SCHTASKS_TIMEOUT = 60
DISABLE_ARGS = ["schtasks", "/change", "/tn", OLD_TASK, "/disable"]
ENABLE_ARGS = ["schtasks", "/change", "/tn", OLD_TASK, "/enable"]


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


def task_arguments(repo, mode):
    repo = str(repo).rstrip("\\/")
    return f'"{repo}\\{LAUNCHER_NAME}" "{repo}\\{BAT_NAME}" {mode}'


def build_task_xml(repo, user, mode="dryrun", pythonw=None):
    """Pure: the Task Scheduler XML for OzonSales_HMRollingStock in `mode` (dryrun | apply)."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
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
      <Arguments>{escape(task_arguments(repo, mode))}</Arguments>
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
    fd, tmp = tempfile.mkstemp(prefix="ozon_hm_rolling_task_", suffix=".xml")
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


def disable_old_task(run=_run):
    """schtasks /change /tn OzonSales_DailyHMStockUpdate /disable -> (ok, message). Never raises."""
    try:
        res = run(list(DISABLE_ARGS))
    except Exception as e:
        return False, f"schtasks failed: {type(e).__name__}: {e}"
    return res.returncode == 0, _msg(res)


def main(argv=None, *, run=_run, out=print, executable=None):
    ap = argparse.ArgumentParser(description=f"Register the {TASK_NAME} scheduled task (the H&M stock check "
                                             "every 30 min, 24 h, hidden).")
    ap.add_argument("--repo", default=DEFAULT_REPO,
                    help=f"folder that holds {BAT_NAME} (default: {DEFAULT_REPO}, the live folder)")
    ap.add_argument("--go-live", action="store_true",
                    help=f"register with apply (push to Ozon) and disable {OLD_TASK} (the 02:00 burst)")
    ap.add_argument("--dry-run", action="store_true", help="print the XML and the commands; register nothing")
    args = ap.parse_args(argv)

    repo = Path(args.repo)
    mode = "apply" if args.go_live else "dryrun"
    pythonw = pythonw_path(executable)
    xml = build_task_xml(str(repo), current_user(), mode, pythonw)
    create = f"schtasks /create /tn {TASK_NAME} /xml <this XML> /f"
    if args.dry_run:
        out(xml)
        out(f"Would run: {create}  (mode {mode})")
        if args.go_live:
            out(f"Would run: {' '.join(DISABLE_ARGS)}")
            out(f"Undo: {' '.join(ENABLE_ARGS)}")
        out("Nothing registered (--dry-run).")
        return 0
    missing = [str(repo / n) for n in (BAT_NAME, LAUNCHER_NAME) if not (repo / n).is_file()]
    if missing:
        out(f"{', '.join(missing)} not found: merge task #401 into {repo} first (nothing registered).")
        return 1
    if not Path(pythonw).is_file():
        out(f"{pythonw} not found: run this with the Python the daily jobs use (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    if not ok:
        out(f"Could not register {TASK_NAME}: {msg}")
        out("Don't run this as administrator: the task must run as you. If Windows says access is denied, "
            "the owner runs `python install_hm_rolling_task.py` from the project folder once.")
        return 1
    out(f"Registered {TASK_NAME} ({'apply: pushes to Ozon' if args.go_live else 'dry run: pushes nothing'}): "
        f"every 30 min, 24 h, hidden -> {repo / BAT_NAME} ({msg})")
    code = 0
    if args.go_live:
        ok, msg = disable_old_task(run=run)
        if ok:
            out(f"Disabled {OLD_TASK} (the 02:00 H&M stock burst): {msg}")
        else:
            out(f"Could not disable {OLD_TASK}: {msg}")
            code = 1
        out(f"Undo: {' '.join(ENABLE_ARGS)}  (and `python install_hm_rolling_task.py` for the dry-run mode)")
    try:
        res = run(["schtasks", "/query", "/tn", TASK_NAME, "/fo", "LIST"])
        if res.returncode == 0:
            out(_text(res.stdout).strip())
    except Exception:
        pass
    return code


if __name__ == "__main__":
    sys.exit(main())
