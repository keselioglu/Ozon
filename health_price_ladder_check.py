"""
Health check `price-ladder` (see health_checks.json and CLAUDE.md "Health checks"): does the 05:00 price
job lower prices on time?

Owner 2026-12-14: "of course calendar days, don't be late reducing prices, it is important". The markdown
ladder (daily_price_update.py) steps an offer down after 7 / 5 / 5 CALENDAR days in stock without an order
(days at 4x / 3x / 2.7x, owner 2026-12-17; STEP_DAYS_BY_STAGE), or 7 / 7 / 5 while Ozon lists it in Elastic
Boosting (entry["on_elastic"], ELASTIC_STEP_DAYS_BY_STAGE; an entry without the key counts as not); every
run records checked_on / was_in_stock on the offer's entry in price_ladder_state.json. After a run, an
entry that run looked at (checked_on = its brand's newest checked_on) and that was in stock, below the last
step, can never still have in_stock_days >= its step's days: the run should have dropped it. Such an entry means the
ladder is late again (e.g. a code change that went back to counting runs, or a step that no longer fires).

Reads price_ladder_state.json only (no Ozon call, no writes; --ladder PATH overrides it). Per brand
(entry["brand"], else from the offer_id prefix: H&M = HM-/HM1-/1-HM-..., the rest M&S) it prints the newest
check day, the entries checked that day and the overdue ones. A file without any checked_on was written
before 2026-12-14's calendar-day change: it passes with the note "run from before the calendar-day rule -
not checked". A missing or unreadable file fails.

Prints one line per brand, the notes, one PROBLEM: line per brand with overdue entries (first 5 offer_ids),
then "Price ladder OK" or "Price ladder: N problem(s)"; exit 1 if there is any problem, 0 otherwise.
  python health_price_ladder_check.py
  python health_price_ladder_check.py --ladder PATH
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LADDER = os.path.join(HERE, "price_ladder_state.json")
STEP_DAYS = 14          # equal to daily_price_update.STEP_DAYS (a test keeps them in step)
STEP_DAYS_BY_STAGE = (7, 5, 5)    # equal to daily_price_update.STEP_DAYS_BY_STAGE (same test)
ELASTIC_STEP_DAYS_BY_STAGE = (7, 7, 5)   # equal to daily_price_update.ELASTIC_STEP_DAYS_BY_STAGE (same test)
LAST_STAGE = 3          # len(daily_price_update.LADDER) - 1: the final step, never dropped further
HM_RE = re.compile(r"^(?:\d+-)?HM\d*-")

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def brand(offer_id, entry):
    return entry.get("brand") or ("H&M" if HM_RE.match(offer_id) else "M&S")


def step_days(stage, on_elastic=False):
    days = ELASTIC_STEP_DAYS_BY_STAGE if on_elastic else STEP_DAYS_BY_STAGE
    return days[min(max(int(stage), 0), len(days) - 1)]


def check(ladder):
    """-> (lines, notes, problems). Pure."""
    by_brand = {}
    for oid, e in ladder.items():
        if isinstance(e, dict):
            by_brand.setdefault(brand(oid, e), []).append((oid, e))
    lines, notes, problems = [], [], []
    if not any(isinstance(e, dict) and e.get("checked_on") for e in ladder.values()):
        notes.append("price ladder: run from before the calendar-day rule - not checked")
        return lines, notes, problems
    for b in sorted(by_brand):
        rows = by_brand[b]
        newest = max((e.get("checked_on") or "" for _, e in rows), default="")
        if not newest:
            notes.append(f"{b}: no entry checked by the calendar-day rule yet - not checked")
            continue
        checked = [(o, e) for o, e in rows if e.get("checked_on") == newest]
        overdue = [o for o, e in checked if e.get("was_in_stock") and int(e.get("stage", 0)) < LAST_STAGE
                   and int(e.get("in_stock_days", 0)) >= step_days(e.get("stage", 0), e.get("on_elastic"))]
        lines.append(f"{b}: newest check {newest}, {len(checked):,} entries checked that day, "
                     f"{len(overdue):,} overdue")
        if overdue:
            problems.append(f"{b}: {len(overdue):,} in-stock offer(s) checked on {newest} have their step's "
                            f"days (7 / 5 / 5, on Elastic Boosting 7 / 7 / 5) in stock without a sale but were not lowered: "
                            f"{', '.join(sorted(overdue)[:5])}")
    return lines, notes, problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ladder", default=LADDER)
    args = ap.parse_args(argv)
    try:
        with open(args.ladder, encoding="utf-8") as f:
            ladder = json.load(f)
        if not isinstance(ladder, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as e:
        print(f"PROBLEM: cannot read {args.ladder}: {e}")
        print("Price ladder: 1 problem(s)")
        return 1
    lines, notes, problems = check(ladder)
    for line in lines + notes:
        print(line)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Price ladder OK" if not problems else f"Price ladder: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
