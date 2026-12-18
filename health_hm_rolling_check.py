"""
Health check `hm-rolling-stock` (task #401, see health_checks.json and CLAUDE.md "Health checks"): is H&M stock
checked around the clock, every live H&M product within the cycle + 12 h, and did today's price run price H&M?

Owner 2026-12-14: every live H&M product's stock is checked at least once every 72 hours by the every-30-min
job (hm_rolling_stock.py, OzonSales_HMRollingStock), and the 05:00 price job prices H&M on costs no older than
84 h. Read-only, stdlib only (product_register.py is stdlib too): no Ozon, H&M or M&S call, no file writes.
Fails when:
  a. the newest line of hm_rolling_stock_history.jsonl finished more than 2 h ago (or there is none);
  b. a live H&M row of product_register.json has its checks.stock.last_good_at (or, never checked, its
     first_seen) older than cycle_hours + 12 h (84 h; the first 5 are named), or the list is missing;
  c. today's price_update_history.jsonl line (the newest dated today) has no pushed H&M (by_brand["H&M"])
     or its H&M fresh_share is below 0.80, or there is no line for today;
  d. (task #422, owner 2026-12-17: "Chrome windows opens on top of everything") the newest run line that is
     not skipped, has no error and has a chrome_window dict (hm_site.HMBrowser.window_stats) says the hidden H&M
     Chrome took the foreground (foreground_taken) or still showed a window at the end (visible_at_close > 0).
     No such line (runs from before task #422, or an older window mode) is a note in its line, never a failure.
Prints one line per part, one PROBLEM: line per problem, then "H&M rolling stock OK" or "H&M rolling stock: N
problem(s)"; exit 1 on a problem, 0 otherwise.
  python health_hm_rolling_check.py [--history PATH] [--register PATH] [--price-history PATH] [--now ISO]
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta

import product_register as pr

HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY = os.path.join(HERE, "hm_rolling_stock_history.jsonl")      # hm_rolling_stock.py
REGISTER = os.path.join(HERE, pr.REGISTER_FILE)                       # product_register.json
PRICE_HISTORY = os.path.join(HERE, "price_update_history.jsonl")     # daily_price_update.py (05:00)
MAX_RUN_AGE_HOURS = 2
EXTRA_HOURS = 12                 # a product's last good check may be cycle_hours + 12 h old
MIN_FRESH_SHARE = 0.80           # = daily_price_update.MIN_FRESH_SHARE (a test keeps them in step)
NAMED = 5

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def read_jsonl(path):
    """Every line of a .jsonl file that parses to a dict ([] for a missing or unreadable file)."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def check_runs(records, now, max_age_hours=MAX_RUN_AGE_HOURS):
    """(problems, line) for part a: the newest history line's finished_at (else at)."""
    if not records:
        return ["no run of hm_rolling_stock.py recorded (is OzonSales_HMRollingStock registered?)"], \
            "H&M rolling runs: none recorded"
    rec = records[-1]
    when = pr.parse_time(rec.get("finished_at")) or pr.parse_time(rec.get("at"))
    mode = "apply" if rec.get("apply") else "dry run"
    state = f"skipped ({rec['skipped']})" if rec.get("skipped") else ("failed" if rec.get("error") else "done")
    line = f"H&M rolling runs: newest {pr.iso(when) if when else '?'} ({mode}, {state})"
    if when is None:
        return ["the newest H&M rolling run has no readable finished_at"], line
    age = (now - when).total_seconds() / 3600
    if age > max_age_hours:
        return [f"the newest H&M rolling run finished {age:.1f} h ago (more than {max_age_hours} h)"], line
    return [], line


def check_register(reg, now, cfg=None):
    """(problems, line) for part b."""
    if not pr.is_register(reg):
        return [f"{pr.REGISTER_FILE} missing or corrupt"], "H&M products: no list"
    limit_h = pr.cycle_hours("H&M", cfg) + EXTRA_HOURS
    limit = now - timedelta(hours=limit_h)
    rows = [(k, r) for k, r in reg["products"].items() if isinstance(r, dict) and r.get("brand") == "H&M"]
    late = []
    for key, row in rows:
        chk = (row.get("checks") or {}).get("stock")
        last = pr.parse_time(chk.get("last_good_at")) if isinstance(chk, dict) else None
        ref = last or pr.parse_time(row.get("first_seen"))
        if ref is None or ref < limit:
            late.append((ref or datetime.min, row.get("code") or key))
    line = f"H&M products: {len(rows):,} live, {len(late):,} without a good check in the last {limit_h:g} h"
    if not rows:
        return ["no live H&M row in the products list"], line
    if late:
        names = ", ".join(code for _, code in sorted(late)[:NAMED])
        return [f"{len(late):,} live H&M product(s) without a good stock check in {limit_h:g} h (e.g. {names})"], line
    return [], line


def check_price(records, now, min_share=MIN_FRESH_SHARE):
    """(problems, line) for part c: the newest price_update_history line dated today."""
    day = now.strftime("%Y-%m-%d")
    today = [r for r in records if r.get("date") == day]
    if not today:
        return [f"no price run recorded for {day} in price_update_history.jsonl"], f"H&M prices {day}: no run"
    rec = today[-1]
    hm = (rec.get("by_brand") or {}).get("H&M") if isinstance(rec.get("by_brand"), dict) else None
    skipped = (rec.get("skipped_brands") or {}).get("H&M") if isinstance(rec.get("skipped_brands"), dict) else None
    if not isinstance(hm, dict):
        why = f" ({skipped})" if skipped else ""
        return [f"today's price run did not push H&M{why}"], f"H&M prices {day}: not pushed"
    share = hm.get("fresh_share")
    ok = isinstance(share, (int, float)) and not isinstance(share, bool)
    line = (f"H&M prices {day}: pushed {hm.get('pushed_ok', '?')}, fresh_share {share if ok else '?'}"
            + (f", cost max age {hm['cost_max_age_hours']:g} h" if isinstance(hm.get("cost_max_age_hours"),
                                                                             (int, float)) else ""))
    if not ok or share < min_share:
        return [f"today's H&M fresh_share {share} is below {min_share:.2f}"], line
    return [], line


def check_window(records):
    """(problems, line) for part d: the newest done run's chrome_window stats (task #422)."""
    rec = next((r for r in reversed(records) if not r.get("skipped") and not r.get("error")
                and isinstance(r.get("chrome_window"), dict)), None)
    if rec is None:
        return [], "H&M Chrome window: no run with window data yet (runs from before task #422) - not checked"
    w = rec["chrome_window"]
    at = rec.get("at") or "?"
    fg = bool(w.get("foreground_taken"))
    left = w.get("visible_at_close")
    left = left if isinstance(left, int) and not isinstance(left, bool) else 0
    line = (f"H&M Chrome window: {w.get('mode') or '?'} in the {at} run ({w.get('windows_hidden', '?')} window(s) "
            f"hidden, foreground taken: {'YES' if fg else 'no'}, visible at close: {left})")
    if w.get("desktop"):
        line = line[:-1] + f", desktop: {w['desktop']})"   # task #425: private / shared desktop
    if w.get("watched") is False:
        line += " - not watched (no Win32)"
    problems = []
    if fg:
        problems.append(f"H&M Chrome window took the focus in the {at} run (foreground_taken)")
    if left > 0:
        problems.append(f"H&M Chrome window showed on screen in the {at} run ({left} still visible at close)")
    return problems, line


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: H&M stock checked around the clock (task #401).")
    ap.add_argument("--history", default=HISTORY, metavar="PATH")
    ap.add_argument("--register", default=REGISTER, metavar="PATH")
    ap.add_argument("--price-history", default=PRICE_HISTORY, metavar="PATH")
    ap.add_argument("--now", default=None, help="check as of this local time (ISO; default: now)")
    args = ap.parse_args(argv)
    now = pr.parse_time(args.now) or datetime.now()
    problems = []
    reg, _status = pr.load_with_status(path=args.register)
    for p, line in (check_runs(read_jsonl(args.history), now),
                    check_register(reg, now, pr.settings(os.path.dirname(os.path.abspath(args.register)))),
                    check_price(read_jsonl(args.price_history), now),
                    check_window(read_jsonl(args.history))):
        print(line)
        problems += p
    for p in problems:
        print(f"PROBLEM: {p}")
    print("H&M rolling stock OK" if not problems else f"H&M rolling stock: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
