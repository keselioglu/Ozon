"""
Registers (or refreshes) the scheduled task OzonSales_DailyNewProducts (owner 2026-12-16: "start the job at
00.10 and run till 08:00 and check HM site slowly so it doesnt block"): run_new_products.bat daily at 00:10,
hidden, with a 7h50m time limit (08:00). The job first builds the local product list (the separate 00:15 task
OzonSales_ProductList is retired), reads H&M slowly, then M&S, and uploads after 03:00, when Ozon's day begins.

Current user, InteractiveToken, LeastPrivilege (like the other OzonSales_* jobs), start when available,
IgnoreNew, runs on battery. Action: pythonw.exe "<repo>\\hidden_launch.pyw" "<repo>\\run_new_products.bat".

    python install_new_products_task.py            # register (replaces the 03:00 / PT4H definition)
    python install_new_products_task.py --dry-run  # print the XML; register nothing
Its only scheduler write: schtasks /create /tn OzonSales_DailyNewProducts /xml <temp file> /f.
Undo (back to 03:00 with a 4 h limit): schtasks /change /tn OzonSales_DailyNewProducts /st 03:00, and set the
time limit back in Task Scheduler; the job itself works from any start time.
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

import install_hm_rolling_task as base

TASK_NAME = "OzonSales_DailyNewProducts"
BAT_NAME = "run_new_products.bat"
START_BOUNDARY = "2026-12-16T00:10:00"
TIME_LIMIT = "PT7H50M"
DESCRIPTION = ("Daily 00:10, until 08:00 at the latest: add new M&S + H&M products to Ozon (run_new_products.py): "
               "product list, H&M read slowly, M&S, upload after 03:00. Owner 2026-12-16.")


def build_task_xml(repo, user, pythonw=None):
    repo = str(repo).rstrip("\\/")
    args = f'"{repo}\\{base.LAUNCHER_NAME}" "{repo}\\{BAT_NAME}"'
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
      <Command>{escape(pythonw or base.pythonw_path())}</Command>
      <Arguments>{escape(args)}</Arguments>
      <WorkingDirectory>{escape(repo)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def register(xml, run=base._run):
    fd, tmp = tempfile.mkstemp(prefix="ozon_new_products_task_", suffix=".xml")
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-16") as f:
            f.write(xml)
        try:
            res = run(["schtasks", "/create", "/tn", TASK_NAME, "/xml", tmp, "/f"])
        except Exception as e:
            return False, f"schtasks failed: {type(e).__name__}: {e}"
        return res.returncode == 0, base._msg(res)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def main(argv=None, *, run=base._run, out=print):
    ap = argparse.ArgumentParser(description=f"Register the {TASK_NAME} scheduled task.")
    ap.add_argument("--repo", default=base.DEFAULT_REPO)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    repo = Path(a.repo)
    xml = build_task_xml(str(repo), base.current_user())
    if a.dry_run:
        out(xml)
        out("Nothing registered (--dry-run).")
        return 0
    missing = [str(repo / n) for n in (BAT_NAME, base.LAUNCHER_NAME, "run_new_products.py", "site_products.py") if not (repo / n).is_file()]
    if missing:
        out(f"{', '.join(missing)} not found (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    out(f"Registered {TASK_NAME}: daily 00:10, at most 7h50m, hidden -> {repo / BAT_NAME} ({msg})" if ok
        else f"Could not register {TASK_NAME}: {msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
