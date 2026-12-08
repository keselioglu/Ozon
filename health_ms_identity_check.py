"""
Health check `ms-identity` (task #346, see health_checks.json and CLAUDE.md "Health checks"): could the M&S
stock and price jobs tell which product each M&S page is?

2026-12-02..07: about 510 M&S pages lost data-unique-product-id, the 01:00 stock job (refresh_live_stock.py)
read "page is article None" and pushed their ~1,800 offers as stock 0 ("wrong URL"), and the 05:00
refresh_prices.py counted the same pages as failed (516 a day). Ozon showed those products as sold out for
6 days and nothing alerted: both jobs still exited 0 and wrote their "Done." line. Tasks #343-#345 fixed the
cause (fallback article code, "unverifiable" pages left unchanged); this check alarms when it happens again.

Reads the last valid line of each run-history file (no Ozon or M&S call, no file writes) and fails when:
  - stock (stock_update_history.jsonl): wrong_url_set_to_zero + unverifiable_left_unchanged > MAX_BAD,
  - stock: pages_failed > MAX_BAD,
  - prices (price_refresh_history.jsonl): urls_failed + urls_unverifiable > MAX_BAD,
  - a file has no valid line at all.
A missing key counts 0 (lines from before task #344/#345 have no unverifiable key). Exactly MAX_BAD passes.

Prints the date and values it read and one PROBLEM: line per problem; exit 1 if there is any, 0 otherwise.
  python health_ms_identity_check.py
  python health_ms_identity_check.py --stock-history PATH --price-history PATH
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STOCK_HISTORY = os.path.join(HERE, "stock_update_history.jsonl")     # refresh_live_stock.py, 01:00
PRICE_HISTORY = os.path.join(HERE, "price_refresh_history.jsonl")    # refresh_prices.py, 05:00
MAX_BAD = 50  # a normal day has 0-10; 2026-12-02..07 had ~1,800 wrong URLs / 516 failed URLs

STOCK_KEYS = ("pages_checked", "pages_failed", "wrong_url_set_to_zero", "unverifiable_left_unchanged")
PRICE_KEYS = ("urls_checked", "urls_failed", "urls_unverifiable")

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def last_record(path):
    """The last line of a .jsonl file that parses to a dict; None for a missing/empty/unreadable file or
    one with no such line (corrupt trailing lines are skipped)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return None
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            return rec
    return None


def _count(rec, key):
    """rec[key] as an int; a missing key or a non-number counts 0."""
    value = rec.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _date(rec):
    return rec.get("date") or rec.get("finished_at") or "(no date)"


def check_records(stock_rec, price_rec, limit=MAX_BAD, stock_name="stock_update_history.jsonl",
                  price_name="price_refresh_history.jsonl"):
    """Problems (list of text) in the latest stock and price run-history lines. Pure; never raises."""
    problems = []
    if not isinstance(stock_rec, dict):
        problems.append(f"no line in {stock_name}")
    else:
        day = _date(stock_rec)
        wrong = _count(stock_rec, "wrong_url_set_to_zero")
        unverifiable = _count(stock_rec, "unverifiable_left_unchanged")
        if wrong + unverifiable > limit:
            problems.append(f"M&S stock {day}: {wrong} offer(s) set to 0 as wrong URL + {unverifiable} left "
                            f"unchanged without an article code (max {limit})")
        failed = _count(stock_rec, "pages_failed")
        if failed > limit:
            problems.append(f"M&S stock {day}: {failed} page(s) failed (max {limit})")
    if not isinstance(price_rec, dict):
        problems.append(f"no line in {price_name}")
    else:
        day = _date(price_rec)
        failed = _count(price_rec, "urls_failed")
        unverifiable = _count(price_rec, "urls_unverifiable")
        if failed + unverifiable > limit:
            problems.append(f"M&S prices {day}: {failed} URL(s) failed + {unverifiable} unverifiable without an "
                            f"article code (max {limit})")
    return problems


def _describe(label, rec, keys):
    if not isinstance(rec, dict):
        return f"{label}: no record"
    values = ", ".join(f"{k} {rec[k] if k in rec else 'n/a'}" for k in keys)
    finished = f" (finished {rec['finished_at']})" if rec.get("finished_at") else ""
    return f"{label} {_date(rec)}{finished}: {values}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: could the M&S stock/price jobs tell which "
                                             "product each page is?")
    ap.add_argument("--stock-history", default=STOCK_HISTORY, metavar="PATH",
                    help="refresh_live_stock.py's run history (default: stock_update_history.jsonl here)")
    ap.add_argument("--price-history", default=PRICE_HISTORY, metavar="PATH",
                    help="refresh_prices.py's run history (default: price_refresh_history.jsonl here)")
    args = ap.parse_args(argv)
    stock_rec = last_record(args.stock_history)
    price_rec = last_record(args.price_history)
    print(_describe("M&S stock", stock_rec, STOCK_KEYS))
    print(_describe("M&S prices", price_rec, PRICE_KEYS))
    problems = check_records(stock_rec, price_rec, stock_name=os.path.basename(args.stock_history),
                             price_name=os.path.basename(args.price_history))
    for p in problems:
        print(f"PROBLEM: {p}")
    print("M&S identity OK" if not problems else f"M&S identity: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
