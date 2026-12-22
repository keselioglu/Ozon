"""
Health check `price-management` (owner 2026-12-15; task #423 rule of 2026-12-17): is the app's Price Management
tab showing today's numbers?

Reads price_management.json (written by price_management.py: the 05:00 run_price_update.bat after the price
push, and the tab's Refresh). No Ozon call, no writes. Fails when the file is missing or unreadable, its
built_at is older than 26 h, a row of price_management.ROWS is missing, a group row (ladder price, Elastic
Boosting price, other campaigns' limit) isn't the sum of its parts for a brand, ladder + Elastic + not priced
isn't the live offers of M&S / H&M / Oysho (price_management.LADDER_BRANDS; Oysho since task #462), the ladder and Elastic groups price no offer at all, or the tab's own
helpers (planner_ui.price_mgmt_cells / price_mgmt_row_tag / price_mgmt_asof / price_mgmt_needs_refresh /
price_mgmt_summary / price_mgmt_plan_note / price_mgmt_campaign_cells / price_mgmt_campaign_note, and since task
#430 not_in_campaign_rows / elastic_summary_rows / other_campaign_in_rows / price_mgmt_line) raise.
Campaign summary (owner 2026-12-16): fails when the file has no campaign_rows, or, with an Elastic Boosting
summary, a CAMPAIGN_ROWS row is missing, a group's parts don't add up to it, the boost group differs from "in",
or in + not in differs from the live offers of a brand (every brand of price_management.BRANDS, Oysho too). No Elastic Boosting campaign on Ozon is a note. Prints
the tables, then `Price management OK` or `Price management: N problem(s)`; exit 1 on a problem.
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
    problems += price_problems(doc)
    problems += campaign_problems(doc)
    try:
        import planner_ui as ui
        for r in doc.get("rows") or []:
            ui.price_mgmt_cells(r)
            ui.price_mgmt_row_tag(r)
        ui.price_mgmt_asof(doc)
        ui.price_mgmt_needs_refresh(doc)
        ui.price_mgmt_summary(doc)
        ui.price_mgmt_plan_note(doc)
        for r in doc.get("campaign_rows") or []:
            ui.price_mgmt_campaign_cells(r)
        ui.price_mgmt_campaign_note(doc)
        ui.not_in_campaign_rows(doc)              # task #430: the tab's two tables and its one line
        ui.elastic_summary_rows(doc)
        ui.other_campaign_in_rows(doc)
        ui.price_mgmt_line(doc)
    except Exception as e:
        problems.append(f"the Price Management tab's helpers fail: {e}")
    return problems


def price_problems(doc):
    """The "Prices today" table's problems (list of str). Pure."""
    by = {r.get("key"): r for r in doc.get("rows") or [] if isinstance(r, dict)}
    missing = [k for k, _, _ in pm.ROWS if k not in by]
    if missing:
        return [f"rows missing: {', '.join(missing)} (an older price_management.json: run python "
                f"price_management.py)"]

    def n(key, b):
        try:
            return int(by[key].get(b) or 0)
        except (TypeError, ValueError):
            return 0

    problems = []
    for group, parts in pm.ROW_GROUPS.items():
        for b in pm.BRANDS:
            if n(group, b) != sum(n(k, b) for k in parts):
                problems.append(f"{b}: '{by[group].get('label')}' is {n(group, b):,} but its rows add up to "
                                f"{sum(n(k, b) for k in parts):,}")
    priced = 0
    for b in pm.LADDER_BRANDS:
        total = sum(n(g, b) for g in pm.PRICED_GROUPS)
        live = int((doc.get("live") or {}).get(b) or 0)
        if total != live:
            problems.append(f"{b}: ladder {n('ladder', b):,} + Elastic {n('elastic', b):,} + not priced "
                            f"{n('not_priced', b):,} is not the {live:,} live offers (an offer is missing or "
                            f"counted twice)")
        priced += n("ladder", b) + n("elastic", b)
    if not priced:
        problems.append("the ladder and Elastic Boosting price rows count 0 offers (no price plan and an empty "
                        "price_ladder_state.json, or no live offer priced)")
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
