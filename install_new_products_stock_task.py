"""
Registers (or refreshes) the scheduled task OzonSales_NewProductsStock (owner 2026-12-18): the follow-up stock
push for the day's new M&S offers (push_new_products_stock.py through run_new_products_stock.bat), daily at 08:30
(after the 00:10-08:00 new products window, once Ozon has moderated the cards), started hidden by pythonw.exe
hidden_launch.pyw. Current user, InteractiveToken, LeastPrivilege, start when available, IgnoreNew, 1 h limit,
runs on battery.

    python install_new_products_stock_task.py --go-live    # register with apply (pushes stock on Ozon)
    python install_new_products_stock_task.py              # register in dry-run mode (reads pages, pushes nothing)
    python install_new_products_stock_task.py --dry-run    # print the XML; register nothing

Its only scheduler write: schtasks /create /tn OzonSales_NewProductsStock /xml <tmp> /f. Never elevates.
Undo: schtasks /delete /tn OzonSales_NewProductsStock /f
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

TASK_NAME = "OzonSales_NewProductsStock"
BAT_NAME = "run_new_products_stock.bat"
LAUNCHER_NAME = "hidden_launch.pyw"
DEFAULT_REPO = r"C:\Git\mands-product-crawl"       # the live folder, not a worktree
START_BOUNDARY = "2026-12-19T08:30:00"             # local time; the trigger repeats daily from here
TIME_LIMIT = "PT1H"
MODES = ("dryrun", "apply")
DESCRIPTION = ("Daily 08:30: stock for the day's new M&S offers that Ozon refused while moderating "
               "(push_new_products_stock.py, owner 2026-12-18), no window on screen.")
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


def pythonw_path(executable=None):
    """pythonw.exe next to the Python running this script (no console window)."""
    exe = Path(executable or sys.executable)
    return str(exe.with_name("pythonw.exe"))


def task_arguments(repo, mode):
    repo = str(repo).rstrip("\\/")
    return f'"{repo}\\{LAUNCHER_NAME}" "{repo}\\{BAT_NAME}" {mode}'


def build_task_xml(repo, user, mode="dryrun", pythonw=None):
    """Pure: the Task Scheduler XML for OzonSales_NewProductsStock in `mode` (dryrun | apply)."""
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
    fd, tmp = tempfile.mkstemp(prefix="ozon_new_products_stock_task_", suffix=".xml")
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
    ap = argparse.ArgumentParser(description=f"Register the {TASK_NAME} scheduled task (08:30 stock for new M&S offers, hidden).")
    ap.add_argument("--repo", default=DEFAULT_REPO,
                    help=f"folder that holds {BAT_NAME} (default: {DEFAULT_REPO}, the live folder)")
    ap.add_argument("--go-live", action="store_true", help="register with apply (pushes stock on Ozon)")
    ap.add_argument("--dry-run", action="store_true", help="print the XML and the command; register nothing")
    args = ap.parse_args(argv)

    repo = Path(args.repo)
    mode = "apply" if args.go_live else "dryrun"
    pythonw = pythonw_path(executable)
    xml = build_task_xml(str(repo), current_user(), mode, pythonw)
    if args.dry_run:
        out(xml)
        out(f"Would run: schtasks /create /tn {TASK_NAME} /xml <this XML> /f  (mode {mode})")
        out("Nothing registered (--dry-run).")
        return 0
    missing = [str(repo / n) for n in (BAT_NAME, LAUNCHER_NAME) if not (repo / n).is_file()]
    if missing:
        out(f"{', '.join(missing)} not found: put the follow-up stock push into {repo} first (nothing registered).")
        return 1
    if not Path(pythonw).is_file():
        out(f"{pythonw} not found: run this with the Python the daily jobs use (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    if not ok:
        out(f"Could not register {TASK_NAME}: {msg}")
        out("Don't run this as administrator: the task must run as you.")
        return 1
    out(f"Registered {TASK_NAME} ({'apply: pushes stock on Ozon' if args.go_live else 'dry run: pushes nothing'}): "
        f"daily 08:30, hidden -> {repo / BAT_NAME} ({msg})")
    try:
        res = run(["schtasks", "/query", "/tn", TASK_NAME, "/fo", "LIST"])
        if res.returncode == 0:
            out(_text(res.stdout).strip())
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
