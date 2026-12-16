"""
Nightly price check (owner 2026-12-15: "i want to see results all good for every product, no mistake or
forgotten product"). Runs in run_price_update.bat right after daily_price_update.py --apply.

Reads price_plan.json (written by that run: per offer the price / old_price / min_price sent and whether it
should be in the Elastic Boosting campaign; plus every live offer the job did not price, with the reason) and
compares it with Ozon, read-only:
  * /v5/product/info/prices: price, old_price, min_price of every live offer;
  * /v2/actions/products of the plan's campaign: which products are in it, and their boost.
Checks, per offer the job priced:
  price      Ozon price == price sent (within $0.01)
  old_price  == old_price sent (when it is not above the price, Ozon may also show 0: accepted)
  min_price  == min_price sent
  campaign   planned in the campaign -> in it (a product Ozon rejected is listed with Ozon's reason; a missing
             one the price job's follow-up handled, task #414, carries that result: followup_text)
and that no live offer is missing from the plan ("forgotten": neither priced nor listed with a reason).
Ozon applies prices within minutes, so mismatches are re-read up to RECHECKS times, WAIT_S apart.

Output: a summary, up to 10 offers per problem type, `Price check OK: ...` or `Price check: N problem(s) ...`
as the last line (exit 0 / 1). Details: price_verify_<date>.json (every offer per problem type, the not-priced
offers per reason); one line per run in price_verify_history.jsonl (health check price-verify).
Never prints a traceback (it runs inside the price job's log): an error is one line and exit 2.
  python price_verify.py [--no-wait]
"""
import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import date, datetime

if sys.platform == "win32" and sys.stdout is not None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PLAN_FILE = "price_plan.json"
HISTORY_FILE = "price_verify_history.jsonl"
TOL = 0.011
RECHECKS = 3
WAIT_S = 120
PROBLEMS = ("price", "old_price", "min_price", "campaign_missing", "campaign_rejected", "forgotten")


def _f(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


FOLLOWUP_WORDS = {"re_entered": "entered again at", "repriced": "repriced", "no_campaign_price": "rule gives no "
                  "campaign price, ladder price", "not_offered": "no longer offered, ladder price",
                  "refused": "follow-up price refused"}


def followup_text(note, price):
    """The price job's campaign follow-up (task #414: the campaign re-read after the push) of one offer, for the
    campaign_missing detail, e.g. "after the push: repriced 104.89 -> 92.62, Ozon range deep 73.68 / shallow
    92.62". price = the price the job finally sent. "" when there is no note. Pure, never raises."""
    if not isinstance(note, dict):
        return ""
    try:
        res = note.get("result")
        before, deep, shallow = note.get("price_before"), note.get("deep"), note.get("shallow")
        m = lambda v: f"{float(v):.2f}" if isinstance(v, (int, float)) else "-"  # noqa: E731
        if res == "re_entered":
            what = f"entered again at {m(price)}"
        elif res == "refused":
            what = f"follow-up price refused ({note.get('error') or 'no reason'}), kept {m(before)}"
        else:
            what = f"{FOLLOWUP_WORDS.get(res, res)} {m(before)} -> {m(price)}"
        rng = (f"Ozon range deep {m(deep)} / shallow {m(shallow)}" if deep is not None or shallow is not None
               else "not in the campaign's lists")
        return f"after the push: {what}, {rng}"
    except Exception:  # noqa: BLE001
        return ""


def compare(plan, ozon, enrolled, only=None):
    """plan: price_plan.json; ozon: offer_id -> {price, old_price, min_price, product_id} (live offers);
    enrolled: product_id -> boost for the campaign's products. only: offer_ids to check (re-check), else all.
    Returns (problems: {type: {offer_id: detail}}, info). Pure."""
    offers = plan.get("offers") or {}
    not_priced = plan.get("not_priced") or {}
    probs = {k: {} for k in PROBLEMS}
    info = {"checked": 0, "gone": [], "in_campaign": 0, "boost_55": 0, "boosts": []}
    for oid, row in offers.items():
        if only is not None and oid not in only:
            continue
        o = ozon.get(oid)
        if o is None:
            info["gone"].append(oid)        # archived / removed since the run: nothing to check
            continue
        info["checked"] += 1
        price = _f(o.get("price"))
        if abs(price - row["price"]) > TOL:
            probs["price"][oid] = f"Ozon {price:.2f}, sent {row['price']:.2f}"
        old = _f(o.get("old_price"))
        no_discount = row["old_price"] <= row["price"] + TOL
        if abs(old - row["old_price"]) > TOL and not (no_discount and old == 0):
            probs["old_price"][oid] = f"Ozon {old:.2f}, sent {row['old_price']:.2f}"
        mn = _f(o.get("min_price"))
        if abs(mn - row["min_price"]) > TOL:
            probs["min_price"][oid] = f"Ozon {mn:.2f}, sent {row['min_price']:.2f}"
        pid = row.get("product_id")
        if row.get("campaign"):
            if pid in enrolled:
                info["in_campaign"] += 1
                b = enrolled[pid]
                if isinstance(b, (int, float)):
                    info["boosts"].append(b)
                    info["boost_55"] += b >= 55
            elif row.get("campaign_rejected"):
                probs["campaign_rejected"][oid] = row["campaign_rejected"]
            else:
                fu = followup_text(row.get("campaign_followup"), row["price"])
                probs["campaign_missing"][oid] = (f"product {pid} not in the campaign (price {price:.2f})"
                                                  + (f"; {fu}" if fu else ""))
    if only is None:
        for oid in ozon:
            if oid not in offers and oid not in not_priced:
                probs["forgotten"][oid] = "live on Ozon, neither priced nor listed with a reason"
    return probs, info


def read_ozon(campaign_id):
    """(offer_id -> prices, product_id -> boost) from Ozon, read-only."""
    from ozon_client import call
    from set_margin_floor_prices import fetch_all_prices
    ozon = {}
    for it in fetch_all_prices():
        p = it.get("price") or {}
        ozon[it.get("offer_id")] = {"price": p.get("price"), "old_price": p.get("old_price"),
                                    "min_price": p.get("min_price"), "product_id": it.get("product_id")}
    enrolled = {}
    if campaign_id:
        last_id = ""
        while True:
            body = {"action_id": campaign_id, "limit": 100}
            if last_id:
                body["last_id"] = last_id
            r = call("/v2/actions/products", body)
            time.sleep(0.25)                      # Ozon: 429 "request rate limit per second" on fast paging
            for p in r.get("products") or []:
                enrolled[p.get("id")] = p.get("current_boost")
            last_id = r.get("last_id") or ""
            if not r.get("products") or not last_id:
                break
    return ozon, enrolled


def run(plan, reader, wait_s=WAIT_S, rechecks=RECHECKS, sleep=time.sleep, log=print):
    """Full check with re-reads of the offers that differ. Returns (problems, info). reader(campaign_id)."""
    cid = (plan.get("campaign") or {}).get("id")
    ozon, enrolled = reader(cid)
    probs, info = compare(plan, ozon, enrolled)
    for n in range(rechecks):
        bad = {o for k in PROBLEMS if k not in ("forgotten", "campaign_rejected") for o in probs[k]}
        if not bad:
            break
        log(f"{len(bad):,} offer(s) differ from what was sent - Ozon may still be applying; "
            f"re-reading in {wait_s} s ({n + 1}/{rechecks})")
        sleep(wait_s)
        ozon2, enrolled2 = reader(cid)
        p2, _ = compare(plan, ozon2, enrolled2, only=bad)
        was_missing = set(probs["campaign_missing"])
        for k in PROBLEMS:
            if k in ("forgotten", "campaign_rejected"):
                continue
            probs[k] = {o: d for o, d in probs[k].items() if o in p2[k]}
        info["in_campaign"] += len(was_missing - set(probs["campaign_missing"]))   # entered since the first read
    return probs, info


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--no-wait", action="store_true", help="no re-reads (manual checks)")
    ap.add_argument("--plan", default=PLAN_FILE)
    args = ap.parse_args(argv)
    today = date.today().isoformat()
    try:
        with open(args.plan, encoding="utf-8") as f:
            plan = json.load(f)
    except (OSError, ValueError) as e:
        print(f"Price check: cannot read {args.plan} ({e}) - did the price job push today?")
        return 2
    if plan.get("date") != today:
        print(f"Price check: {args.plan} is from {plan.get('date')}, not today - the price job pushed nothing today.")
        return 2
    try:
        probs, info = run(plan, read_ozon, rechecks=0 if args.no_wait else RECHECKS)
    except Exception as e:
        print(f"Price check: Ozon read failed ({type(e).__name__}: {e})"[:400])
        return 2
    offers, not_priced = plan.get("offers") or {}, plan.get("not_priced") or {}
    planned_in = sum(1 for r in offers.values() if r.get("campaign"))
    kinds = Counter(r.get("kind") for r in offers.values())
    reasons = Counter(not_priced.values())
    boosts = info["boosts"]
    print(f"\n=== Price check {datetime.now():%Y-%m-%d %H:%M} (plan {plan.get('built_at')}) ===")
    print(f"Priced by the job: {len(offers):,} offer(s); checked on Ozon {info['checked']:,}, "
          f"gone since the run {len(info['gone']):,}")
    if plan.get("campaign"):
        print(f"Elastic Boosting {plan['campaign']['id']}: planned in {planned_in:,} "
              f"(deep {kinds['deep']:,}, shallow {kinds['shallow']:,}, own price {kinds['own']:,}); "
              f"in the campaign {info['in_campaign']:,}"
              + (f", average boost {sum(boosts) / len(boosts):.1f}%, at 55%: {info['boost_55']:,}" if boosts else ""))
        print(f"  not entered: rule gives no price {kinds['none']:,}, not in the campaign's lists "
              f"{kinds['not_eligible']:,}")
    print(f"Not priced by the job: {len(not_priced):,} offer(s)"
          + ("".join(f"\n  {n:,} {why}" for why, n in reasons.most_common()) if reasons else ""))
    total = 0
    labels = {"price": "price differs", "old_price": "crossed-out price differs", "min_price": "limit differs",
              "campaign_missing": "planned in the campaign but not in it",
              "campaign_rejected": "Ozon rejected the campaign price",
              "forgotten": "live offer missing from the plan (forgotten)"}
    for k in PROBLEMS:
        if probs[k]:
            total += len(probs[k])
            print(f"PROBLEM: {len(probs[k]):,} {labels[k]}:")
            for oid, d in list(probs[k].items())[:10]:
                print(f"  {oid}: {d}")
    detail = {"date": today, "at": datetime.now().isoformat(timespec="seconds"), "plan_built_at": plan.get("built_at"),
              "problems": probs, "gone": info["gone"],
              "not_priced": {why: sorted(o for o, w in not_priced.items() if w == why) for why in reasons}}
    with open(f"price_verify_{today}.json", "w", encoding="utf-8") as f:
        json.dump(detail, f, ensure_ascii=False, indent=1)
    rec = {"date": today, "at": detail["at"], "priced": len(offers), "checked": info["checked"],
           "gone": len(info["gone"]), "campaign_planned": planned_in, "campaign_in": info["in_campaign"],
           "kinds": dict(kinds), "not_priced": len(not_priced), "not_priced_reasons": dict(reasons),
           **{f"problem_{k}": len(probs[k]) for k in PROBLEMS}, "problems": total}
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if total:
        print(f"Price check: {total:,} problem(s) - details in price_verify_{today}.json")
        return 1
    print(f"Price check OK: all {info['checked']:,} priced offer(s) on Ozon as sent, "
          f"{info['in_campaign']:,} of {planned_in:,} in the campaign, no forgotten offer "
          f"({len(not_priced):,} not priced, reasons listed).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
