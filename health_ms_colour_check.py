"""
Health check `ms-stock-colour` (owner 2026-12-22, see health_checks.json and CLAUDE.md "M&S colour check"): did
the last 01:00 M&S stock run apply the colour check, and could it read the pages' colour data?

On 2026-12-22 four Ozon orders came in for M&S colours that were sold out: a colour page's size buttons show a
size that colour lacks with ANOTHER colour's stock, and products.csv gave every colour of a product one page.
refresh_live_stock.COLOUR_CHECK reads each page's data view (?format=json) and writes `colour_check` {on, zeroed,
moved, not_pushed} to the run-history line. Reads the last valid line of stock_update_history.jsonl (no Ozon or
M&S call, no file writes). Fails when:
  - the line has `colour_check` with on false (the switch was turned off) or no `colour_check` while the code
    has the switch on (a code path that bypasses it),
  - not_pushed > MAX_NOT_PUSHED (300): the pages' colour data could not be read for many offers (M&S changed
    its data view), so those offers keep a stale Ozon stock.
A line without `colour_check` written before the switch went on (date < 2026-12-23) passes with a note.
Prints one line, the notes, PROBLEM: lines, then "M&S colour check OK" or "M&S colour check: N problem(s)";
exit 1 on a problem.
  python health_ms_colour_check.py [--history PATH]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY = os.path.join(HERE, "stock_update_history.jsonl")
MAX_NOT_PUSHED = 300
SWITCHED_ON = "2026-12-23"   # the first 01:00 run with the colour check


def last_line(path):
    try:
        with open(path, encoding="utf-8") as f:
            lines = [l for l in f if l.strip()]
    except OSError:
        return None
    for l in reversed(lines):
        try:
            d = json.loads(l)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return None


def check(rec, switch_on=True):
    """-> (summary line, notes, problems). Pure, never raises."""
    notes, problems = [], []
    try:
        if not rec:
            return "M&S stock: no run recorded", notes, ["no line in stock_update_history.jsonl"]
        date = str(rec.get("date") or "?")
        cc = rec.get("colour_check")
        if not isinstance(cc, dict):
            if date < SWITCHED_ON:
                notes.append(f"M&S stock {date}: run from before the colour check - not checked")
            elif switch_on:
                problems.append(f"M&S stock {date}: no colour_check counts on the run line")
            return f"M&S stock {date}: no colour check counts", notes, problems
        line = (f"M&S stock {date}: colour check {'on' if cc.get('on') else 'OFF'}, {cc.get('zeroed')} at 0 "
                f"(size only in another colour), {cc.get('moved')} read on their own colour page, "
                f"{cc.get('not_pushed')} not pushed")
        if not cc.get("on"):
            problems.append(f"M&S stock {date}: the colour check was off (refresh_live_stock.COLOUR_CHECK)")
        try:
            np_ = int(cc.get("not_pushed") or 0)
        except (TypeError, ValueError):
            np_ = 0
        if np_ > MAX_NOT_PUSHED:
            problems.append(f"M&S stock {date}: {np_} offer(s) not pushed because their page's colour data "
                            f"could not be read (over {MAX_NOT_PUSHED}) - M&S may have changed its ?format=json view")
        return line, notes, problems
    except Exception as e:
        return "M&S colour check", notes, [f"check failed: {type(e).__name__}: {e}"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", default=HISTORY)
    a = ap.parse_args(argv)
    try:
        import refresh_live_stock
        switch_on = bool(refresh_live_stock.COLOUR_CHECK)
    except Exception:
        switch_on = True
    line, notes, problems = check(last_line(a.history), switch_on)
    print(line)
    for n in notes:
        print(f"note: {n}")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("M&S colour check OK" if not problems else f"M&S colour check: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
