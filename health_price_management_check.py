"""
Health check `price-management` (owner 2026-12-15): is the app's Price Management tab showing today's numbers?

Reads price_management.json (written by price_management.py: the 05:00 run_price_update.bat after the price
push, and the tab's Refresh). No Ozon call, no writes. Fails when the file is missing or unreadable, its
built_at is older than 26 h, a row of price_management.ROWS is missing, the ladder rows count no offer at
all, or the tab's own helpers (planner_ui.price_mgmt_cells / price_mgmt_asof / price_mgmt_campaign_cells /
price_mgmt_campaign_note) raise. Campaign summary (owner 2026-12-16): fails when the file has no
campaign_rows, or, with an Elastic Boosting summary, a CAMPAIGN_ROWS row is missing, a group's parts don't add
up to it, the boost group differs from "in", or in + not in differs from the live offers of a brand. No Elastic
Boosting campaign on Ozon is a note. Prints the tables, then `Price management OK` or
`Price management: N problem(s)`; exit 1 on a problem.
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
    problems += campaign_problems(doc)
    try:
        import planner_ui as ui
        for r in doc.get("rows") or []:
            ui.price_mgmt_cells(r)
        ui.price_mgmt_asof(doc)
        for r in doc.get("campaign_rows") or []:
            ui.price_mgmt_campaign_cells(r)
        ui.price_mgmt_campaign_note(doc)
    except Exception as e:
        problems.append(f"the Price Management tab's helpers fail: {e}")
    return problems


GROUPS = {"el_in": ("el_in_step_24", "el_in_step_23", "el_in_step_22", "el_in_deep", "el_in_floor", "el_in_own",
                   "el_in_kept"),
          "el_boost": ("el_boost_55", "el_boost_25_54", "el_boost_under_25"),
          "el_out": ("el_out_not_priced", "el_out_floor", "el_out_above", "el_out_in_range", "el_out_no_stock",
                     "el_out_not_offered")}


def campaign_problems(doc):
    """The campaign summary's problems (list of str). Pure."""
    rows = doc.get("campaign_rows")
    if not isinstance(rows, list):
        return ["no campaign summary in price_management.json (campaign_rows): run python price_management.py"]
    if not doc.get("elastic"):
        return []                                   # no Elastic Boosting campaign on Ozon: a note in main()
    by = {r.get("key"): r for r in rows if isinstance(r, dict)}
    missing = [k for k, _, _ in pm.CAMPAIGN_ROWS if k not in by]
    if missing:
        return [f"campaign rows missing: {', '.join(missing)}"]
    n = lambda key, b: int(by[key].get(b) or 0)    # noqa: E731
    problems = []
    for b in pm.BRANDS:
        for group, parts in GROUPS.items():
            if n(group, b) != sum(n(k, b) for k in parts):
                problems.append(f"{b}: '{by[group].get('label')}' is {n(group, b):,} but its rows add up to "
                                f"{sum(n(k, b) for k in parts):,}")
        if n("el_boost", b) != n("el_in", b):
            problems.append(f"{b}: boost rows count {n('el_boost', b):,}, in the campaign {n('el_in', b):,}")
        live = int((doc.get("live") or {}).get(b) or 0)
        if n("el_in", b) + n("el_out", b) != live:
            problems.append(f"{b}: in {n('el_in', b):,} + not in {n('el_out', b):,} is not the "
                            f"{live:,} live offers (an offer is missing from the summary)")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--file", default=pm.OUT_FILE)
    args = ap.parse_args(argv)
    doc = pm.load(args.file)
    if doc:
        print(pm.table_text(doc))
        if doc.get("campaign_rows"):
            print()
            print(pm.campaign_table_text(doc))
        if isinstance(doc.get("campaign_rows"), list) and not doc.get("elastic"):
            print("Note: no Elastic Boosting campaign active on Ozon at the last refresh - its summary is empty.")
    problems = check(doc)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Price management OK" if not problems else f"Price management: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
