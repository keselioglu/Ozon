"""
Health check `new-products-hm-flood` (task #367, see health_checks.json and CLAUDE.md "Health checks"): did
the new-products job stop reading H&M when H&M blocked it?

2026-12-09 14:54-00:11 the H&M part of run_new_products.py kept reading product pages while H&M answered
403 (1,817 products logged as unreadable, three requests each), and 2026-12-10 from 04:07 again (1,397+).
That kept our IP flagged: the 02:00 H&M stock job was blocked, aborted and pushed no stock, the 05:00 price
job skipped H&M, and the Overview showed H&M stock and price up to date 0. Since task #367 the H&M part
stops after 10 blocked reads in a row, one fresh session and 10 more (at most 20 per run); a normal day has
0-12 such lines.

Reads the local day's new_products_daily_<date>.log (written by run_new_products.bat; no H&M or Ozon call,
no writes) and counts the lines of a blocked read: run_new_products logs each one as
"  ! H&M product <article> unreadable: ...{'status': 403}" or "  ! H&M <section> page N unreadable, ...
{'status': 403}" (429 counts too). It reads the log, not the run history, so a run still going at 11:00
counts as well.
  more than MAX_BLOCKED_READS -> PROBLEM line, exit 1
  otherwise, or no log for that day (log-new-products reports a missing run) -> OK line, exit 0

  python health_hm_flood_check.py
  python health_hm_flood_check.py --date 2026-12-09 [--log-dir PATH]
"""
import argparse
import os
import re
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_NAME = "new_products_daily_{date}.log"     # run_new_products.bat, local date
MAX_BLOCKED_READS = 40   # 2 runs x 20 (the stop rule's most); normal days 0-12, 2026-12-09 had 1,817
BLOCKED_RE = re.compile(r"! H&M .*unreadable.*\b(?:403|429)\b")

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def count_blocked(lines):
    """Number of lines that log an H&M read answered 403/429. Pure; never raises."""
    n = 0
    for line in lines:
        if isinstance(line, str) and BLOCKED_RE.search(line):
            n += 1
    return n


def log_path(day, log_dir=HERE):
    return os.path.join(log_dir, LOG_NAME.format(date=day))


def check(day, log_dir=HERE, limit=MAX_BLOCKED_READS):
    """-> (exit code, the one line to print) for the new-products log of day (YYYY-MM-DD)."""
    path = log_path(day, log_dir)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            n = count_blocked(f)
    except FileNotFoundError:
        return 0, f"OK: no new-products log for {day} (log-new-products reports a missing run)"
    except OSError as e:
        return 1, f"PROBLEM: could not read {os.path.basename(path)}: {type(e).__name__}: {e}"
    if n > limit:
        return 1, (f"PROBLEM: the new-products run sent {n} H&M read(s) that H&M answered 403 on {day} "
                   f"(limit {limit}): the H&M block stop didn't work, and a flood like this got the 02:00 H&M "
                   f"stock job blocked (2026-12-10)")
    return 0, f"OK: {n} H&M read(s) answered 403 in the new-products log of {day} (limit {limit})"


def _day(text):
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: the new-products job stops reading H&M when "
                                             "H&M blocks it (task #367).")
    ap.add_argument("--date", type=_day, help="log date YYYY-MM-DD (default: today, local)")
    ap.add_argument("--log-dir", default=HERE, metavar="PATH",
                    help="folder of new_products_daily_<date>.log (default: next to this script)")
    args = ap.parse_args(argv)
    day = args.date or datetime.now().strftime("%Y-%m-%d")
    rc, line = check(day, args.log_dir)
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
