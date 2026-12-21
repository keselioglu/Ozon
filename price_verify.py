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

Products created that night (task #418): Ozon works a new product's campaign range out again from every
price we push, so after the follow-up's price it can sit above the moved range again (2026-12-17: 43 such
products, all in the campaign the next day). A planned-in product not in the campaign is "waiting for Ozon"
(info["pending_new"], history / detail key campaign_pending_new, not a problem) only when (a) the price job's
follow-up re-entered or repriced it (campaign_followup.result), (b) Ozon created it no more than
NEW_PRODUCT_HOURS (36 h) before the check (campaign_followup.created_at) and (c) it was not missing nor
waiting in yesterday's check (price_verify_<yesterday>.json). Every other missing product is campaign_missing.

Products Ozon did not take (task #447): the price job's follow-up re-entered a product at the same price and Ozon
answered "no changes" while the re-read had it out of the campaign; the plan row carries campaign_not_taken
{reason, at, quarantined}. Missing from the campaign at this check, it is a note (info["not_taken"], detail key
campaign_not_taken, history count campaign_not_taken) unless it was missing, waiting or not taken in yesterday's
check: then it is campaign_missing. 2026-12-21: 4 products created 12-18, priced at their 2.2x floor just under
Ozon's shallow price, which Ozon kept working out again from our price (shallow 196.47 at the re-read, 180.09 by
11:00, under the min_price) - nothing the job could change within the owner's rule; the next run prices them on
the settled range.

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
from datetime import date, datetime, timedelta

if sys.platform == "win32" and sys.stdout is not None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PLAN_FILE = "price_plan.json"
HISTORY_FILE = "price_verify_history.jsonl"
TOL = 0.011
RECHECKS = 3
WAIT_S = 120
PROBLEMS = ("price", "old_price", "min_price", "campaign_missing", "campaign_rejected", "forgotten")
NEW_PRODUCT_HOURS = 36          # task #418: "created that night" = Ozon created it at most 36 h before the check
PENDING_RESULTS = ("repriced", "re_entered")
PENDING_TEXT = ("Ozon still works its range out from each new price; the next price run prices it on the "
                "settled range")


def _f(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


FOLLOWUP_WORDS = {"re_entered": "entered again at", "repriced": "repriced", "no_campaign_price": "rule gives no "
                  "campaign price, ladder price", "not_offered": "no longer offered, ladder price",
                  "refused": "follow-up price refused", "not_taken": "entered again at"}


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
        elif res == "not_taken":
            what = f"entered again at {m(price)}, not taken"
        elif res == "refused":
            what = f"follow-up price refused ({note.get('error') or 'no reason'}), kept {m(before)}"
        else:
            what = f"{FOLLOWUP_WORDS.get(res, res)} {m(before)} -> {m(price)}"
        rng = (f"Ozon range deep {m(deep)} / shallow {m(shallow)}" if deep is not None or shallow is not None
               else "not in the campaign's lists")
        return f"after the push: {what}, {rng}"
    except Exception:  # noqa: BLE001
        return ""


def parse_created(value):
    """Ozon created_at ("2026-12-17T03:12:34.123Z") -> aware datetime; None when missing, unparsable or
    without a time zone. Pure."""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def new_product_created(row, now, earlier_missing=frozenset(), oid=None):
    """Task #418: the creation time of a planned-in product that may wait for Ozon's range (see the module
    docstring), else None. now: aware datetime. Pure, never raises."""
    try:
        note = row.get("campaign_followup")
        if not isinstance(note, dict) or note.get("result") not in PENDING_RESULTS:
            return None
        if oid is not None and oid in earlier_missing:
            return None
        created = parse_created(note.get("created_at"))
        if created is None or now is None:
            return None
        age = now - created
        if timedelta(0) <= age <= timedelta(hours=NEW_PRODUCT_HOURS):
            return created
    except Exception:  # noqa: BLE001
        return None
    return None


def compare(plan, ozon, enrolled, only=None, now=None, earlier_missing=frozenset()):
    """plan: price_plan.json; ozon: offer_id -> {price, old_price, min_price, product_id} (live offers);
    enrolled: product_id -> boost for the campaign's products. only: offer_ids to check (re-check), else all.
    now: aware datetime of the check (None: no product counts as new); earlier_missing: offer_ids missing or
    waiting in yesterday's check (task #418). Returns (problems: {type: {offer_id: detail}}, info);
    info["pending_new"] = {offer_id: detail} of the new products waiting for Ozon's range; info["not_taken"] =
    {offer_id: detail} of the products Ozon did not take (task #447, first day only). Pure."""
    offers = plan.get("offers") or {}
    not_priced = plan.get("not_priced") or {}
    probs = {k: {} for k in PROBLEMS}
    info = {"checked": 0, "gone": [], "in_campaign": 0, "boost_55": 0, "boosts": [], "pending_new": {},
            "not_taken": {}}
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
                detail = f"product {pid} not in the campaign (price {price:.2f})" + (f"; {fu}" if fu else "")
                created = new_product_created(row, now, earlier_missing, oid)
                nt = row.get("campaign_not_taken")
                if isinstance(nt, dict) and oid not in earlier_missing:
                    info["not_taken"][oid] = f"{detail}; {nt.get('reason') or 'Ozon did not take it'}"
                elif created is not None:
                    info["pending_new"][oid] = (f"{detail}; created {created.astimezone():%Y-%m-%d %H:%M} - "
                                                f"{PENDING_TEXT}")
                else:
                    probs["campaign_missing"][oid] = detail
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


def run(plan, reader, wait_s=WAIT_S, rechecks=RECHECKS, sleep=time.sleep, log=print, now=None,
        earlier_missing=frozenset()):
    """Full check with re-reads of the offers that differ (the new products waiting for Ozon's range too).
    Returns (problems, info). reader(campaign_id). now / earlier_missing: see compare."""
    cid = (plan.get("campaign") or {}).get("id")
    ozon, enrolled = reader(cid)
    probs, info = compare(plan, ozon, enrolled, now=now, earlier_missing=earlier_missing)
    for n in range(rechecks):
        bad = {o for k in PROBLEMS if k not in ("forgotten", "campaign_rejected") for o in probs[k]}
        bad |= set(info["pending_new"]) | set(info["not_taken"])
        if not bad:
            break
        log(f"{len(bad):,} offer(s) differ from what was sent - Ozon may still be applying; "
            f"re-reading in {wait_s} s ({n + 1}/{rechecks})")
        sleep(wait_s)
        ozon2, enrolled2 = reader(cid)
        p2, i2 = compare(plan, ozon2, enrolled2, only=bad, now=now, earlier_missing=earlier_missing)
        was_out = set(probs["campaign_missing"]) | set(info["pending_new"]) | set(info["not_taken"])
        for k in PROBLEMS:
            if k in ("forgotten", "campaign_rejected"):
                continue
            probs[k] = {o: d for o, d in probs[k].items() if o in p2[k]}
        info["pending_new"] = {o: d for o, d in info["pending_new"].items() if o in i2["pending_new"]}
        info["not_taken"] = {o: d for o, d in info["not_taken"].items() if o in i2["not_taken"]}
        still_out = set(probs["campaign_missing"]) | set(info["pending_new"]) | set(info["not_taken"])
        info["in_campaign"] += len(was_out - still_out)   # entered since the first read
    return probs, info


def earlier_missing_ids(day):
    """Task #418: offer_ids missing from the campaign (campaign_missing), waiting for Ozon's range
    (campaign_pending_new) or not taken by Ozon (campaign_not_taken, task #447) in price_verify_<day>.json; empty
    when the file is missing or unreadable."""
    try:
        with open(f"price_verify_{day}.json", encoding="utf-8") as f:
            d = json.load(f)
        out = set((d.get("problems") or {}).get("campaign_missing") or {})
        out |= set(d.get("campaign_pending_new") or {})
        out |= set(d.get("campaign_not_taken") or {})
        return frozenset(o for o in out if isinstance(o, str))
    except Exception:  # noqa: BLE001
        return frozenset()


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
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    earlier = earlier_missing_ids(yesterday)
    try:
        probs, info = run(plan, read_ozon, rechecks=0 if args.no_wait else RECHECKS,
                          now=datetime.now().astimezone(), earlier_missing=earlier)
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
              f"(step price {kinds['step']:,}, Ozon's 55% price {kinds['deep']:,}, 2.2x {kinds['floor']:,}, "
              f"own price {kinds['own']:,}); "
              f"in the campaign {info['in_campaign']:,}"
              + (f", average boost {sum(boosts) / len(boosts):.1f}%, at 55%: {info['boost_55']:,}" if boosts else ""))
        above = sum(1 for r in offers.values()
                    if r.get("kind") in ("step", "deep", "floor", "own") and not r.get("campaign"))
        print(f"  not entered: price above Ozon's range {above:,}, not in the campaign's lists "
              f"{kinds['not_eligible']:,}")
    print(f"Not priced by the job: {len(not_priced):,} offer(s)"
          + ("".join(f"\n  {n:,} {why}" for why, n in reasons.most_common()) if reasons else ""))
    total = 0
    labels = {"price": "price differs", "old_price": "crossed-out price differs", "min_price": "limit differs",
              "campaign_missing": "planned in the campaign but not in it",
              "campaign_rejected": "Ozon rejected the campaign price",
              "forgotten": "live offer missing from the plan (forgotten)"}
    pending = info.get("pending_new") or {}
    if pending:
        print(f"Waiting for Ozon (not a problem today): {len(pending):,} new product(s) created in the last "
              f"{NEW_PRODUCT_HOURS} h, entered or repriced by the follow-up, whose range Ozon moved again - the next "
              f"run handles them; missing again tomorrow = a problem:")
        for oid, d in list(pending.items())[:10]:
            print(f"  {oid}: {d}")
    not_taken = info.get("not_taken") or {}
    if not_taken:
        print(f"Ozon did not take into the campaign (not a problem today): {len(not_taken):,} product(s) the "
              f"follow-up re-entered at their price, answered 'no changes' while out of the campaign - the next "
              f"run prices them on Ozon's range; still out tomorrow = a problem:")
        for oid, d in list(not_taken.items())[:10]:
            print(f"  {oid}: {d}")
    for k in PROBLEMS:
        if probs[k]:
            total += len(probs[k])
            print(f"PROBLEM: {len(probs[k]):,} {labels[k]}:")
            for oid, d in list(probs[k].items())[:10]:
                print(f"  {oid}: {d}")
    detail = {"date": today, "at": datetime.now().isoformat(timespec="seconds"), "plan_built_at": plan.get("built_at"),
              "problems": probs, "gone": info["gone"], "campaign_pending_new": pending,
              "campaign_not_taken": not_taken,
              "not_priced": {why: sorted(o for o, w in not_priced.items() if w == why) for why in reasons}}
    with open(f"price_verify_{today}.json", "w", encoding="utf-8") as f:
        json.dump(detail, f, ensure_ascii=False, indent=1)
    rec = {"date": today, "at": detail["at"], "priced": len(offers), "checked": info["checked"],
           "gone": len(info["gone"]), "campaign_planned": planned_in, "campaign_in": info["in_campaign"],
           "kinds": dict(kinds), "not_priced": len(not_priced), "not_priced_reasons": dict(reasons),
           **{f"problem_{k}": len(probs[k]) for k in PROBLEMS}, "problems": total,
           "campaign_pending_new": len(pending), "campaign_not_taken": len(not_taken)}
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if total:
        print(f"Price check: {total:,} problem(s) - details in price_verify_{today}.json")
        return 1
    print(f"Price check OK: all {info['checked']:,} priced offer(s) on Ozon as sent, "
          f"{info['in_campaign']:,} of {planned_in:,} in the campaign"
          + (f", {len(pending):,} new product(s) waiting for Ozon's range (next run)" if pending else "")
          + (f", {len(not_taken):,} product(s) Ozon did not take into the campaign (note)" if not_taken else "")
          + f", no forgotten offer ({len(not_priced):,} not priced, reasons listed).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
