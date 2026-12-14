"""
Health check `stock-levels` (task #394, see health_checks.json and CLAUDE.md "Health checks"): is every
stock the daily stock jobs push to Ozon only 0, 1 or 2?

Owner rule 2026-12-14 (stock urgency): 2 or more at M&S / H&M -> 2, 1 -> 1, sold out -> 0, so a product
can only show 3 stock numbers on Ozon. refresh_live_stock.py (M&S, 01:00) and refresh_hm_stock.py (H&M,
02:00) apply the rule (stock_urgency.py) and write stock_cap, stock_levels and max_stock_pushed to their
run-history lines; this check alarms when a run pushed more than 2 anyway (e.g. a new code path that
bypasses the rule).

Reads the last valid line of each run-history file (no Ozon, M&S or H&M call, no file writes):
  - M&S: stock_update_history.jsonl     (--ms-history PATH)
  - H&M: hm_stock_update_history.jsonl  (--hm-history PATH)
  - H&M rolling (task #401, every 30 min): the last line of hm_rolling_stock_history.jsonl that pushed
    (apply true, not skipped) (--hm-rolling-history PATH). A missing file, or one without such a line,
    is a note ("H&M rolling stock: no run recorded - not checked"), not a failure: the job may not be
    registered or live yet.
A line WITH stock_cap fails when:
  - max_stock_pushed > STOCK_CAP (2),
  - stock_levels has a key other than "0", "1", "2" with a count above 0,
  - an examples[*].stock_after is a number above STOCK_CAP.
A line WITHOUT stock_cap was written before task #394: it passes with the note "<brand> stock <date>: run
from before the 0/1/2 rule - not checked" (no false alarm on the merge day). A file with no valid line
fails ("no line in <file>").

Prints one line per brand (date, stock_levels, max_stock_pushed), the notes, one PROBLEM: line per problem,
then "Stock levels OK" or "Stock levels: N problem(s)"; exit 1 if there is any problem, 0 otherwise.
  python health_stock_levels_check.py
  python health_stock_levels_check.py --ms-history PATH --hm-history PATH
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MS_HISTORY = os.path.join(HERE, "stock_update_history.jsonl")      # refresh_live_stock.py, 01:00
HM_HISTORY = os.path.join(HERE, "hm_stock_update_history.jsonl")   # refresh_hm_stock.py, 02:00
HM_ROLLING_HISTORY_NAME = "hm_rolling_stock_history.jsonl"                  # hm_rolling_stock.py (task #401)
HM_ROLLING_HISTORY = os.path.join(HERE, HM_ROLLING_HISTORY_NAME)
ROLLING_BRAND = "H&M rolling"
STOCK_CAP = 2                    # the owner's rule; equal to stock_urgency.STOCK_CAP (a test keeps them in step)
LEVEL_KEYS = ("0", "1", "2")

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


def last_pushed_record(path):
    """The last line of the rolling job's history that pushed (apply true, not skipped, no error); None when
    the file is missing / unreadable or has no such line."""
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
        if isinstance(rec, dict) and rec.get("apply") is True and not rec.get("skipped") and not rec.get("error"):
            return rec
    return None


def check_rolling(rec, name="hm_rolling_stock_history.jsonl"):
    """(problems, notes) for the rolling job's latest pushing run (task #401); no record -> a note only."""
    if not isinstance(rec, dict):
        return [], [f"{ROLLING_BRAND} stock: no run recorded in {name} - not checked"]
    return check_record(ROLLING_BRAND, rec, name)


def _number(value):
    """value as a number, or None for a missing value, a bool or anything that isn't a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _date(rec):
    return rec.get("date") or rec.get("finished_at") or "(no date)"


def is_pre_rule(rec):
    """True for a run-history line written before task #394 (no stock_cap key)."""
    return isinstance(rec, dict) and "stock_cap" not in rec


def check_record(brand, rec, name, limit=STOCK_CAP):
    """(problems, notes) for one brand's latest run-history line. Pure; never raises."""
    try:
        if not isinstance(rec, dict):
            return [f"no line in {name}"], []
        day = _date(rec)
        if is_pre_rule(rec):
            return [], [f"{brand} stock {day}: run from before the 0/1/2 rule - not checked"]
        problems = []
        top = _number(rec.get("max_stock_pushed"))
        if top is not None and top > limit:
            problems.append(f"{brand} stock {day}: max_stock_pushed {top} (at most {limit})")
        levels = rec.get("stock_levels")
        if isinstance(levels, dict):
            extra = {k: v for k, v in levels.items()
                     if str(k) not in LEVEL_KEYS and (_number(v) or 0) > 0}
            if extra:
                shown = ", ".join(f"{k}: {v}" for k, v in sorted(extra.items(), key=lambda kv: str(kv[0])))
                problems.append(f"{brand} stock {day}: stock_levels has levels other than 0/1/2 ({shown})")
        examples = rec.get("examples")
        if isinstance(examples, list):
            over = []
            for ex in examples:
                if not isinstance(ex, dict):
                    continue
                after = _number(ex.get("stock_after"))
                if after is not None and after > limit:
                    over.append(f"{ex.get('offer_id')} {after}")
            if over:
                problems.append(f"{brand} stock {day}: example(s) pushed more than {limit}: " + ", ".join(over))
        return problems, []
    except Exception as e:  # a strange line is a problem, never a crash
        return [f"{brand} stock: could not check the line in {name} ({type(e).__name__}: {e})"], []


def check_records(ms_rec, hm_rec, ms_name="stock_update_history.jsonl", hm_name="hm_stock_update_history.jsonl"):
    """(problems, notes) for the latest M&S and H&M stock run-history lines. Pure; never raises."""
    problems, notes = [], []
    for brand, rec, name in (("M&S", ms_rec, ms_name), ("H&M", hm_rec, hm_name)):
        p, n = check_record(brand, rec, name)
        problems += p
        notes += n
    return problems, notes


def _describe(brand, rec):
    if not isinstance(rec, dict):
        return f"{brand} stock: no record"
    finished = f" (finished {rec['finished_at']})" if rec.get("finished_at") else ""
    levels = rec.get("stock_levels", "n/a")
    if isinstance(levels, dict):
        levels = json.dumps(levels, ensure_ascii=False, sort_keys=True)
    top = rec["max_stock_pushed"] if "max_stock_pushed" in rec else "n/a"
    return f"{brand} stock {_date(rec)}{finished}: stock_levels {levels}, max_stock_pushed {top}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: is every stock the daily stock jobs push to "
                                             "Ozon only 0, 1 or 2 (task #394)?")
    ap.add_argument("--ms-history", default=MS_HISTORY, metavar="PATH",
                    help="refresh_live_stock.py's run history (default: stock_update_history.jsonl here)")
    ap.add_argument("--hm-history", default=HM_HISTORY, metavar="PATH",
                    help="refresh_hm_stock.py's run history (default: hm_stock_update_history.jsonl here)")
    ap.add_argument("--hm-rolling-history", default=None, metavar="PATH",
                    help="hm_rolling_stock.py's run history (default: hm_rolling_stock_history.jsonl here)")
    args = ap.parse_args(argv)
    rolling_path = args.hm_rolling_history or HM_ROLLING_HISTORY
    ms_rec = last_record(args.ms_history)
    hm_rec = last_record(args.hm_history)
    rolling_rec = last_pushed_record(rolling_path)
    print(_describe("M&S", ms_rec))
    print(_describe("H&M", hm_rec))
    if rolling_rec is not None:
        print(_describe(ROLLING_BRAND, rolling_rec))
    problems, notes = check_records(ms_rec, hm_rec, ms_name=os.path.basename(args.ms_history),
                                    hm_name=os.path.basename(args.hm_history))
    p, n = check_rolling(rolling_rec, os.path.basename(rolling_path))
    problems += p
    notes += n
    for n in notes:
        print(n)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Stock levels OK" if not problems else f"Stock levels: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
