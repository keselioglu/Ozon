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
Task #472 (health check log-ms-stock 2026-12-24, same night) adds:
  - the last line dated before yesterday -> PROBLEM (no M&S stock run since then),
  - the last two lines both stopped at the read limit -> PROBLEM (cut short two nights in a row).
  python health_ms_stock_coverage_check.py [--stock-history PATH] [--date YYYY-MM-DD]
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta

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


def last_records(path, n=2):
    """The last n lines of a .jsonl file that parse to a dict, newest first; [] on any problem."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
            if len(out) >= n:
                break
    return out


def stopped(rec):
    """True when a history line says the run stopped at its read limit (task #472 key, else task #471's)."""
    if not isinstance(rec, dict):
        return False
    if "read_stopped" in rec:
        return rec.get("read_stopped") is True
    return _count(rec, "pages_not_read_time_limit") > 0


def check_runs(recs, today=None):
    """(problems, notes) from the newest history lines (newest first), task #472's rules. Pure; never raises."""
    problems, notes = [], []
    try:
        today = today if isinstance(today, date) else date.today()
        rec = recs[0] if recs else None
        if not isinstance(rec, dict):
            return problems, notes
        day = str(rec.get("date") or "")[:10]
        try:
            run_day = datetime.strptime(day, "%Y-%m-%d").date()
        except ValueError:
            notes.append("the last M&S stock line has no date - its age not checked")
            run_day = None
        if run_day is not None and run_day < today - timedelta(days=1):
            problems.append(f"no M&S stock run since {day} (expected one today or yesterday)")
        if "read_stopped" not in rec and "pages_not_read_time_limit" not in rec:
            notes.append(f"M&S stock {day or '(no date)'}: run from before the read limit - not checked")
        if len(recs) >= 2 and stopped(recs[0]) and stopped(recs[1]):
            problems.append(f"M&S stock: the last two runs ({_date(recs[1])}, {_date(recs[0])}) both stopped at "
                            f"the read limit - pages are left unread night after night")
    except Exception as e:  # never raise
        notes.append(f"run checks skipped ({type(e).__name__}: {e})")
    return problems, notes


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: did the M&S stock job read every page?")
    ap.add_argument("--stock-history", "--history", dest="stock_history", default=STOCK_HISTORY, metavar="PATH")
    ap.add_argument("--date", default=None, metavar="YYYY-MM-DD", help="the day to check (default today)")
    args = ap.parse_args(argv)
    today = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else None
    rec = last_record(args.stock_history)
    if isinstance(rec, dict):
        print(f"M&S stock {_date(rec)}: pages read {rec.get('pages_checked', 'n/a')}, not read (time limit) "
              f"{rec.get('pages_not_read_time_limit', 'n/a')}, read {rec.get('read_minutes', 'n/a')} min of "
              f"{rec.get('read_limit_minutes', 'n/a')}, carried over and read first "
              f"{rec.get('pages_read_carried_over', 'n/a')}")
    problems, notes = check_record(rec, name=os.path.basename(args.stock_history))
    more_problems, more_notes = check_runs(last_records(args.stock_history), today)
    problems += more_problems
    notes += more_notes
    for n in notes:
        print(f"NOTE: {n}")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("M&S stock coverage OK" if not problems else f"M&S stock coverage: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
