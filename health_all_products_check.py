"""
Health check `new-products-all-products` (see health_checks.json and CLAUDE.md "Health checks"): did the
03:00 new-products job read the two all-products pages it takes its products from?

Since 2026-12-14 (owner) run_new_products.py reads M&S https://www.marksandspencer.com.tr/tum-urunler/ and
H&M women https://www2.hm.com/tr_tr/kadin/urune-gore-satin-al/view-all.html first and saves what it found
to new_products_listing.json (product_rules.LISTING_FILE). If a site changes its page layout, or blocks us,
the read finds nothing or stops early and that brand quietly gets no new products: this check makes it
visible.

Reads new_products_listing.json and new_products_status.json (local files only; no M&S, H&M or Ozon call, no
writes). Per brand:
  - never read, or last read more than MAX_AGE_HOURS ago     -> PROBLEM
  - the read did not finish (complete false)                   -> PROBLEM
  - fewer than MIN_PRODUCTS products read (9,438 M&S and ~9,970 H&M on 2026-12-14) -> PROBLEM
A day the job had nothing to do (status "nothing_planned" today) is OK: the pages are not read then.
One line per brand; exit 1 if any PROBLEM, else 0.

  python health_all_products_check.py [--dir PATH] [--now 2026-12-15T11:00:00]
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
LISTING_FILE = "new_products_listing.json"
STATUS_FILE = "new_products_status.json"
BRANDS = ("M&S", "H&M")
MAX_AGE_HOURS = 30
MIN_PRODUCTS = 2000

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _when(text):
    try:
        dt = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def brand_line(brand, entry, now):
    """-> (ok, line) for one brand's entry of new_products_listing.json. Pure; never raises."""
    if not isinstance(entry, dict):
        return False, f"PROBLEM: {brand} all-products page never read (no entry in {LISTING_FILE})"
    when = _when(entry.get("read_at"))
    if when is None:
        return False, f"PROBLEM: {brand} all-products read has no time in {LISTING_FILE}"
    age_h = (now - when).total_seconds() / 3600
    read = entry.get("products_read") or 0
    pages = f"{entry.get('pages_read', '?')}/{entry.get('total_pages') or '?'} pages"
    head = f"{brand} all-products page read {when:%Y-%m-%d %H:%M}"
    if age_h > MAX_AGE_HOURS:
        return False, (f"PROBLEM: {head}, {age_h:.0f} h ago (limit {MAX_AGE_HOURS} h): the 03:00 job did not read "
                       f"it since, so {brand} new products come from old data")
    if not entry.get("complete"):
        return False, (f"PROBLEM: {head} only partly ({pages}, {read:,} products; stopped: "
                       f"{entry.get('stopped') or 'unreadable pages'})")
    if read < MIN_PRODUCTS:
        return False, (f"PROBLEM: {head}: only {read:,} products ({pages}, limit {MIN_PRODUCTS:,}) -- the page "
                       f"layout may have changed")
    return True, (f"OK: {head}: {read:,} products on {pages}, {len(entry.get('candidates') or [])} not on Ozon yet")


def check(folder=HERE, now=None):
    """-> (exit code, lines)."""
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d") if now is None else now.strftime("%Y-%m-%d")
    now = now or datetime.now()
    status = _load(os.path.join(folder, STATUS_FILE)) or {}
    if status.get("state") == "nothing_planned" and status.get("date") == today_utc:
        return 0, [f"OK: the new-products job had nothing to do on {today_utc}, the all-products pages were not read"]
    listing = _load(os.path.join(folder, LISTING_FILE)) or {}
    results = [brand_line(b, listing.get(b), now) for b in BRANDS]
    return (0 if all(ok for ok, _l in results) else 1), [line for _ok, line in results]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: the new-products job read the M&S and H&M "
                                             "all-products pages (2026-12-14).")
    ap.add_argument("--dir", default=HERE, metavar="PATH", help=f"folder of {LISTING_FILE} (default: here)")
    ap.add_argument("--now", type=datetime.fromisoformat, help="pretend it is this local time (tests)")
    args = ap.parse_args(argv)
    rc, lines = check(args.dir, args.now)
    for line in lines:
        print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
