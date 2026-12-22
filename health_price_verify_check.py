"""
Health check `price-verify` (owner 2026-12-15: "i want to see results all good for every product, no mistake
or forgotten product"): did tonight's price check (price_verify.py, run by run_price_update.bat after the 05:00
push) find every priced offer on Ozon as sent, every planned offer in the Elastic Boosting campaign, and no
forgotten live offer?

Reads the newest line of price_verify_history.jsonl (no Ozon call, no writes; --history PATH, --date). Fails
when there is no line for today, or its `problems` > 0 (the types are named; the offers are in
price_verify_<date>.json). The offers the job does not price (no cost, cost too old, ...) are listed as a note
with their reasons. Last line `Price verify OK` or `Price verify: N problem(s)`; exit 1 on a problem.
Task #418: products created in the last 36 h that the price job's follow-up entered or repriced, but whose
campaign range Ozon moved again (`campaign_pending_new`, not counted in `problems`), are a note; one still
missing in the next day's check is a campaign_missing problem there.
Task #447: products Ozon did not take into the campaign (the follow-up re-entered them at their price, Ozon
answered "no changes" while they were out; `campaign_not_taken`, not counted in `problems`) are a note the first
day; one still out in the next day's check is a campaign_missing problem there.
Task #462 (Oysho priced like H&M): also reads today's newest line of price_update_history.jsonl (--price-history
PATH): Oysho in its skipped_brands is a PROBLEM (the reason is named, e.g. "only 40% of Oysho costs captured
today" or "oysho_daily.py (00:30) has not captured Oysho costs yet"); Oysho neither pushed nor skipped (no live
Oysho offer, or --exclude-oysho) is a note. No price_update line for today adds nothing here.
"""
import argparse
import json
import sys
from datetime import date

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HISTORY = "price_verify_history.jsonl"
PRICE_HISTORY = "price_update_history.jsonl"     # daily_price_update.HISTORY_FILE
TYPES = ("price", "old_price", "min_price", "campaign_missing", "campaign_rejected", "forgotten")


def newest(path, day):
    rec = None
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("date") == day:
                    rec = r
    except OSError:
        return None
    return rec


def oysho_check(price_rec):
    """(notes, problems) about Oysho from today's price_update_history.jsonl line (task #462). Pure."""
    if not isinstance(price_rec, dict):
        return [], []
    skipped = price_rec.get("skipped_brands") if isinstance(price_rec.get("skipped_brands"), dict) else {}
    if "Oysho" in skipped:
        return [], [f"Oysho prices not pushed today: {skipped['Oysho']} (price_update_history.jsonl)"]
    by_brand = price_rec.get("by_brand") if isinstance(price_rec.get("by_brand"), dict) else {}
    if "Oysho" not in by_brand:
        return ["Oysho: no Oysho offer priced today (no live Oysho offer, or --exclude-oysho)"], []
    return [], []


def check(rec, day, price_rec=None):
    """-> (lines, notes, problems). Pure. price_rec: today's price_update_history.jsonl line (task #462: Oysho)."""
    o_notes, o_problems = oysho_check(price_rec)
    lines, notes, problems = _check(rec, day)
    return lines, notes + o_notes, problems + o_problems


def _check(rec, day):
    if rec is None:
        return [], [], [f"no price check for {day} in {HISTORY} (the 05:00 price job's price_verify.py step "
                        f"did not run or could not read Ozon - see price_update_daily_{day}.log)"]
    lines = [f"{day} {rec.get('at', '')[11:16]}: priced {rec.get('priced', 0):,}, checked {rec.get('checked', 0):,}, "
             f"in the campaign {rec.get('campaign_in', 0):,} of {rec.get('campaign_planned', 0):,} planned"]
    notes = []
    if rec.get("not_priced"):
        notes.append(f"not priced by the job: {rec['not_priced']:,} - "
                     + ", ".join(f"{n:,} {why}" for why, n in (rec.get("not_priced_reasons") or {}).items()))
    if rec.get("campaign_pending_new"):
        notes.append(f"{rec['campaign_pending_new']:,} new product(s) created in the last 36 h waiting for Ozon's "
                     f"campaign range (the follow-up handled them; missing two runs in a row is a problem)")
    if rec.get("campaign_not_taken"):
        notes.append(f"{rec['campaign_not_taken']:,} product(s) Ozon did not take into the campaign (re-entered at "
                     f"their price, Ozon answered 'no changes' while out of it; still out tomorrow is a problem)")
    problems = [f"{rec.get('problem_' + t, 0):,} offer(s): {t.replace('_', ' ')}" for t in TYPES
                if rec.get("problem_" + t)]
    if rec.get("problems") and not problems:
        problems.append(f"{rec['problems']:,} problem(s)")
    if problems:
        problems = [p + f" (details in price_verify_{day}.json)" for p in problems]
    return lines, notes, problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--history", default=HISTORY)
    ap.add_argument("--price-history", default=PRICE_HISTORY)
    ap.add_argument("--date", default=date.today().isoformat())
    args = ap.parse_args(argv)
    lines, notes, problems = check(newest(args.history, args.date), args.date,
                                   newest(args.price_history, args.date))
    for x in lines + notes:
        print(x)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Price verify OK" if not problems else f"Price verify: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
