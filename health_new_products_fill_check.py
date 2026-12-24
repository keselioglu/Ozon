"""
Health check `new-products-day-filled` (owner 2026-12-16, see health_checks.json and CLAUDE.md "Health checks"):
did the night's new-products run create the day's number, and did H&M let the slow read through?

2026-12-16 the 03:00 run created 1,323 of the 1,800 offers the owner had set: H&M answered 403 after about 100
product pages read at full speed, delivered 272 of its 945 offers, and nothing made up for it. Since then the
job starts at 00:10, reads H&M slowly (15 product pages a group, a group every 20 min), H&M gets at most the
owner's "H&M max per day", and M&S makes up what H&M does not deliver. This check says when that stops working.

Reads the last real (not dry-run) line of new_products_history.jsonl for the day (local date; no Ozon, H&M or
M&S call, no writes):
  no line for the day                         -> OK (log-new-products / job-new-products report a missing run)
  state nothing_planned                        -> OK
  created < MIN_SHARE (85%) of the day's number -> PROBLEM (the number = plan total, or Ozon's quota left at the
                                                 upload when that was lower), with what the run recorded about
                                                 why: first H&M's shortfall against the H&M part of the plan
                                                 ("H&M delivered C of its S, M&S top-up added T" / ", nothing
                                                 made up for it", task #413), then building stopped, over the
                                                 quota, the drops at build
  a product-database night (task #441: the line has source "product_db") under 85% whose WHOLE gap is
  explained by the categories that ran out of ready products (db.ran_out_detail: wanted - ready offers,
  summed, >= the day's number - created)        -> a NOTE naming them, not a problem (the database had no
                                                 more ready products: the details reader / the mapping are
                                                 the work, and the app and Telegram name the same
                                                 categories); any other shortfall stays a PROBLEM, with
                                                 "ran out: ..." among its reasons
  hm_blocked set (H&M answered 403 in 3 groups in a row, or the H&M Chrome would not start)
                                               -> PROBLEM: the slow read is still too fast, or H&M is down
                                                 (a run from before the slow read, without hm_slow: "H&M blocked
                                                 the read: ... (N product page(s) requested, run from before the
                                                 slow read)", N = hm_reads.product_reads, task #413)
Prints one summary line, then the PROBLEM lines, then `New products day OK` or `New products day: N problem(s)`.

  python health_new_products_fill_check.py
  python health_new_products_fill_check.py --date 2026-12-17 [--history PATH]
"""
import argparse
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = "new_products_history.jsonl"
MIN_SHARE = 0.85   # whole products, sold-out sizes and Ozon refusals cost a few percent on a good night

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def last_line(path, day):
    """The last real run's history line for `day`, or None. Raises OSError when the file can't be read."""
    found = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if (isinstance(rec, dict) and rec.get("date") == day and not rec.get("dry_run")
                    and rec.get("state") != "interrupted"):
                found = rec
    return found


def created_by_brand(rec):
    out = {"M&S": 0, "H&M": 0}
    for key, n in (rec.get("created") or {}).items():
        brand = str(key).split("/", 1)[0]
        out[brand] = out.get(brand, 0) + _int(n)
    return out


def hm_planned(plan):
    """The H&M part of the day's plan: the sum of plan.allocations' "H&M/<label>" values (0 when none)."""
    allocations = plan.get("allocations") if isinstance(plan.get("allocations"), dict) else {}
    return sum(_int(n) for key, n in allocations.items() if str(key).split("/", 1)[0] == "H&M")


def _hm_blocked_problems(rec, slow):
    problems = []
    if rec.get("hm_blocked") and isinstance(rec.get("hm_slow"), dict):
        problems.append(f"PROBLEM: H&M stopped the slow read: {str(rec['hm_blocked'])[:200]} "
                        f"({_int(slow.get('product_pages'))} product page(s) read before)")
    elif rec.get("hm_blocked"):
        # a run from before the slow read (no hm_slow): its own count of H&M product pages, not "0 read"
        reads = rec.get("hm_reads") if isinstance(rec.get("hm_reads"), dict) else {}
        problems.append(f"PROBLEM: H&M blocked the read: {str(rec['hm_blocked'])[:200]} "
                        f"({_int(reads.get('product_reads'))} product page(s) requested, run from before the "
                        f"slow read)")
    return problems


def ran_out(rec):
    """A product-database line's categories that ran out of ready products -> ([text per category], the
    offers they explain: sum of wanted - ready). ([], 0) for any other line. Never raises."""
    try:
        db = rec.get("db")
        if rec.get("source") != "product_db" or not isinstance(db, dict):
            return [], 0
        detail = db.get("ran_out_detail") if isinstance(db.get("ran_out_detail"), dict) else {}
        texts, gap = [], 0
        for key in db.get("ran_out") or []:
            d = detail.get(key) if isinstance(detail.get(key), dict) else {}
            texts.append(f"{key} (wanted {_int(d.get('wanted')):,}, ready {_int(d.get('ready')):,})")
            gap += max(0, _int(d.get("wanted")) - _int(d.get("ready")))
        return texts, gap
    except Exception:
        return [], 0


def check(rec, day, min_share=MIN_SHARE):
    """-> (lines, problems) for one history line (None = no run recorded). Pure; never raises."""
    if not isinstance(rec, dict):
        return [f"New products {day}: no run recorded (log-new-products reports a missing run)"], []
    state = rec.get("state")
    plan = rec.get("plan") if isinstance(rec.get("plan"), dict) else {}
    if state == "nothing_planned":
        return [f"New products {day}: nothing planned"], []
    total = _int(plan.get("left")) or _int(plan.get("total"))
    at_upload = plan.get("quota_left_at_upload")
    if isinstance(at_upload, int) and not isinstance(at_upload, bool) and 0 <= at_upload < total:
        total = at_upload
    by = created_by_brand(rec)
    created = sum(by.values())
    slow = rec.get("hm_slow") if isinstance(rec.get("hm_slow"), dict) else {}
    top = rec.get("ms_top_up") if isinstance(rec.get("ms_top_up"), dict) else {}
    share = f" ({100 * created / total:.0f}%)" if total else ""
    line = (f"New products {day}: {state}, created {created:,} of {total:,}{share} - M&S {by.get('M&S', 0):,}, "
            f"H&M {by.get('H&M', 0):,}")
    if slow:
        line += f"; H&M slow read {_int(slow.get('product_pages'))} page(s) in {_int(slow.get('groups'))} group(s)"
    if top:
        line += (f"; H&M {_int(top.get('hm_short'))} short of its share, M&S added "
                 f"{sum(_int(n) for n in (top.get('added') or {}).values())}")
    rs = rec.get("reserve") if isinstance(rec.get("reserve"), dict) else {}
    if rs:   # owner 2026-12-18: the reserve is 100% of the day (2,000 + 2,000 spare)
        line += (f"; reserve built {_int(rs.get('built')):,} of {_int(rs.get('planned')):,}, used "
                 f"{_int(rs.get('used_for_shortfall')):,} for short categories")
    if rec.get("source") == "product_db" and isinstance(rec.get("db"), dict):   # task #441
        db = rec["db"]
        dropped = db.get("dropped_at_refresh") if isinstance(db.get("dropped_at_refresh"), dict) else {}
        line += (f"; from the product database (picked {_int(db.get('picked')):,}, dropped "
                 f"{sum(_int(n) for n in dropped.values()):,} at refresh)")
    rer = rec.get("run_end_reached") if isinstance(rec.get("run_end_reached"), dict) else {}
    if rer:   # task #473: the run reached its hard end; these steps were skipped or cut short
        line += (f"; run end {rer.get('end') or '?'} reached (skipped {', '.join(rer.get('skipped') or []) or '-'}"
                 f"; shortened {', '.join(rer.get('shortened') or []) or '-'})")
    bt = rec.get("build_timing") if isinstance(rec.get("build_timing"), dict) else {}
    if bt:   # task #475: where the build time went (summary text only; the rules below are unchanged)
        try:
            line += (f"; build {_int(bt.get('products')):,} product(s) in {float(bt.get('minutes') or 0):.0f} min "
                     f"(translations {float(bt.get('translation_wait_min') or 0):.0f} min, size charts "
                     f"{float(bt.get('chart_min') or 0):.0f} min, other {float(bt.get('other_min') or 0):.0f} min)")
        except (TypeError, ValueError):
            pass
    problems = []
    out_texts, out_gap = ran_out(rec)
    if total and created < min_share * total and out_texts and out_gap >= total - created:
        # the whole gap is ready products the database did not have: named, not a failure of the run
        return [line, f"NOTE: created {created:,} of {total:,} - ready products ran out in: "
                      + ", ".join(out_texts)], _hm_blocked_problems(rec, slow)
    if total and created < min_share * total:
        why = []
        if out_texts:
            why.append("ran out: " + ", ".join(out_texts))
        hm_share = hm_planned(plan)
        if hm_share > 0 and by.get("H&M", 0) < hm_share:
            made_up = (f", M&S top-up added {sum(_int(n) for n in (top.get('added') or {}).values()):,}"
                       if isinstance(rec.get("ms_top_up"), dict) else ", nothing made up for it")
            why.append(f"H&M delivered {by.get('H&M', 0):,} of its {hm_share:,}{made_up}")
        if state == "failed":
            why.append(f"the run failed: {str(rec.get('error'))[:160]}")
        if isinstance(rec.get("build_stopped"), dict):
            why.append("building stopped at the time limit")
        if isinstance(rec.get("ms_stopped"), dict):
            why.append("the M&S product reads stopped at the time limit")
        if isinstance(rec.get("over_quota"), dict):
            why.append(f"Ozon's daily limit left out {_int(rec['over_quota'].get('offers'))} built offer(s)")
        if rec.get("hm_error"):
            why.append(f"H&M skipped: {str(rec['hm_error'])[:120]}")
        skipped = rec.get("skipped_at_build") if isinstance(rec.get("skipped_at_build"), dict) else {}
        if skipped:
            top3 = sorted(skipped.items(), key=lambda kv: -_int(kv[1]))[:3]
            why.append("dropped at build: " + ", ".join(f"{k} {v}" for k, v in top3))
        problems.append(f"PROBLEM: the run created {created:,} of the day's {total:,} offers, under "
                        f"{min_share:.0%}" + (f" ({'; '.join(why)})" if why else ""))
    problems += _hm_blocked_problems(rec, slow)
    return [line], problems


def _day(text):
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: the new-products run created the day's number and "
                                             "H&M did not block the slow read (owner 2026-12-16).")
    ap.add_argument("--date", type=_day, help="run date YYYY-MM-DD (default: today, local)")
    ap.add_argument("--history", default=os.path.join(HERE, HISTORY_FILE), metavar="PATH")
    args = ap.parse_args(argv)
    day = args.date or datetime.now().strftime("%Y-%m-%d")
    try:
        rec = last_line(args.history, day)
    except FileNotFoundError:
        rec = None
    except OSError as e:
        print(f"PROBLEM: could not read {os.path.basename(args.history)}: {type(e).__name__}: {e}")
        print("New products day: 1 problem(s)")
        return 1
    lines, problems = check(rec, day)
    for text in lines + problems:
        print(text)
    print(f"New products day: {len(problems)} problem(s)" if problems else "New products day OK")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
