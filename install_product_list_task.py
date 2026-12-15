"""
Registers (or refreshes) the scheduled task OzonSales_ProductList (owner 2026-12-15): the local product list of
the M&S and H&M sites (site_products.py), daily at 00:15, hidden, so the 03:00 new-products job finds its
products in site_products.json / new_products_listing.json instead of reading the sites.

Current user, InteractiveToken, LeastPrivilege (like the other OzonSales_* jobs), daily 00:15, start when
available, IgnoreNew, 2 h time limit (a run takes ~30 min: M&S ~7 min, H&M ~20 min), runs on battery.
Action: pythonw.exe "<repo>\\hidden_launch.pyw" "<repo>\\run_product_list.bat".

    python install_product_list_task.py            # register
    python install_product_list_task.py --dry-run  # print the XML; register nothing
Its only scheduler write: schtasks /create /tn OzonSales_ProductList /xml <temp file> /f.
Undo: schtasks /delete /tn OzonSales_ProductList /f
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

import install_hm_rolling_task as base

TASK_NAME = "OzonSales_ProductList"
BAT_NAME = "run_product_list.bat"
START_BOUNDARY = "2026-12-16T00:15:00"
TIME_LIMIT = "PT2H"
DESCRIPTION = ("Daily 00:15: every product on the M&S all-products page and 6 H&M all-products pages (listing "
               "pages only) saved locally for the 03:00 new products job and the app (site_products.py).")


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
    fd, tmp = tempfile.mkstemp(prefix="ozon_product_list_task_", suffix=".xml")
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
    missing = [str(repo / n) for n in (BAT_NAME, base.LAUNCHER_NAME, "site_products.py") if not (repo / n).is_file()]
    if missing:
        out(f"{', '.join(missing)} not found (nothing registered).")
        return 1
    ok, msg = register(xml, run=run)
    out(f"Registered {TASK_NAME}: daily 00:15, hidden -> {repo / BAT_NAME} ({msg})" if ok
        else f"Could not register {TASK_NAME}: {msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
