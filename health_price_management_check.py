"""
Health check `price-management` (owner 2026-12-15): is the app's Price Management tab showing today's numbers?

Reads price_management.json (written by price_management.py: the 05:00 run_price_update.bat after the price
push, and the tab's Refresh). No Ozon call, no writes. Fails when the file is missing or unreadable, its
built_at is older than 26 h, a row of price_management.ROWS is missing, the ladder rows count no offer at
all, or the tab's own helpers (planner_ui.price_mgmt_cells / price_mgmt_asof) raise. Prints the table, then
`Price management OK` or `Price management: N problem(s)`; exit 1 on a problem.
  python health_price_management_check.py [--file PATH]
"""
import argparse
import sys
from datetime import datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import price_management as pm


def check(doc, now=None):
    """-> problems (list of str). Pure apart from importing planner_ui."""
    if not doc:
        return [f"cannot read {pm.OUT_FILE} (run python price_management.py)"]
    problems = []
    now = now or datetime.now()
    try:
        built = datetime.fromisoformat(str(doc.get("built_at")))
        if built.tzinfo is not None:
            built = built.astimezone().replace(tzinfo=None)
        age_h = (now - built).total_seconds() / 3600
        if age_h > pm.MAX_AGE_HOURS:
            problems.append(f"price_management.json is {age_h:.0f} h old (built {doc.get('built_at')}); "
                            f"the 05:00 price job should refresh it daily")
    except (TypeError, ValueError):
        problems.append(f"price_management.json has no readable built_at ({doc.get('built_at')!r})")
    keys = [r.get("key") for r in doc.get("rows") or [] if isinstance(r, dict)]
    missing = [k for k, _, _ in pm.ROWS if k not in keys]
    if missing:
        problems.append(f"rows missing: {', '.join(missing)}")
    ladder = sum(int(r.get(b) or 0) for r in doc.get("rows") or [] if str(r.get("key", "")).startswith("stage_")
                 for b in pm.LADDER_BRANDS)
    if not ladder:
        problems.append("the ladder rows count 0 offers (price_ladder_state.json empty or no live offer on it)")
    try:
        import planner_ui as ui
        for r in doc.get("rows") or []:
            ui.price_mgmt_cells(r)
        ui.price_mgmt_asof(doc)
    except Exception as e:
        problems.append(f"the Price Management tab's helpers fail: {e}")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--file", default=pm.OUT_FILE)
    args = ap.parse_args(argv)
    doc = pm.load(args.file)
    if doc:
        print(pm.table_text(doc))
    problems = check(doc)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Price management OK" if not problems else f"Price management: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
