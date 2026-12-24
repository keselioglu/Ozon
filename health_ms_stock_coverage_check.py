"""
Health check `ms-stock-coverage` (task #471, see health_checks.json and CLAUDE.md "Health checks"): did the
01:00 M&S stock job read (nearly) every page?

2026-12-24: on a slow-network night refresh_live_stock.py read pages for 10+ hours and Task Scheduler stopped it
at its PT5H limit before it pushed anything. The job now stops reading at MAX_READ_MINUTES (255), pushes what it
read and leaves the offers of the pages not read at their Ozon stock (read first the next run). This check says
how many pages that left out.

Reads the last valid line of stock_update_history.jsonl (no Ozon or M&S call, no writes):
  - pages_not_read_time_limit > MAX_SHARE (20%) of (pages_checked + pages_not_read_time_limit) -> PROBLEM,
  - above 0 but within 20% -> a note,
  - no valid line -> PROBLEM.
A missing key counts 0 (lines from before task #471).
  python health_ms_stock_coverage_check.py [--stock-history PATH]
"""
import argparse
import os
import sys

from health_ms_identity_check import _count, _date, last_record

HERE = os.path.dirname(os.path.abspath(__file__))
STOCK_HISTORY = os.path.join(HERE, "stock_update_history.jsonl")
MAX_SHARE = 0.20

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def check_record(rec, max_share=MAX_SHARE, name="stock_update_history.jsonl"):
    """(problems, notes) for the latest stock history line. Pure; never raises."""
    if not isinstance(rec, dict):
        return [f"no line in {name}"], []
    day = _date(rec)
    read = _count(rec, "pages_checked")
    not_read = _count(rec, "pages_not_read_time_limit")
    total = read + not_read
    if not_read <= 0:
        return [], []
    share = not_read / total if total else 1.0
    text = (f"M&S stock {day}: {not_read:,} of {total:,} page(s) not read ({share:.0%}) - the run hit its read "
            f"time limit ({rec.get('read_limit_minutes')} min); their offers kept their Ozon stock")
    if share > max_share:
        return [f"{text} (max {max_share:.0%})"], []
    return [], [text + "; read first next run"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: did the M&S stock job read every page?")
    ap.add_argument("--stock-history", default=STOCK_HISTORY, metavar="PATH")
    args = ap.parse_args(argv)
    rec = last_record(args.stock_history)
    if isinstance(rec, dict):
        print(f"M&S stock {_date(rec)}: pages read {rec.get('pages_checked', 'n/a')}, not read (time limit) "
              f"{rec.get('pages_not_read_time_limit', 'n/a')}, read {rec.get('read_minutes', 'n/a')} min of "
              f"{rec.get('read_limit_minutes', 'n/a')}, carried over and read first "
              f"{rec.get('pages_read_carried_over', 'n/a')}")
    problems, notes = check_record(rec, name=os.path.basename(args.stock_history))
    for n in notes:
        print(f"NOTE: {n}")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("M&S stock coverage OK" if not problems else f"M&S stock coverage: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
