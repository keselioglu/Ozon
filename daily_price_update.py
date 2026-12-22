"""
Daily Ozon price update for M&S-, H&M- and Oysho-sourced products (Ozon Sales) — markdown ladder.

PRICE POLICY (business instruction, 2026-11-23; steps and Elastic prices owner 2026-12-17; worked example
cost 100):

    first price   = 4 x cost      -> 400   set ONCE, when a product first enters
                                           the ladder (all live products on the
                                           first run, afterwards only new uploads).
                                           Never re-derived from cost later.
    Without Elastic Boosting (the ladder price):
    not sold  7 d -> first x 0.75   -> 300   (3x)
    not sold  5 d -> first x 0.675  -> 270   (2.7x)
    not sold  5 d -> first x 0.625  -> 250   (2.5x, final step; stays here)
    With Elastic Boosting (Ozon lists the product with a 55% price; elastic_campaign.final_price):
    step 0 (first 7 unsold days)    -> 240   (2.4 x today's cost)
    step 1 (after 7 unsold days)    -> 230   (2.3x)
    step 2+ (after 7 more)          -> 220   (2.2x, stays)
    capped by Ozon's 55% price when that is lower, but never under 2.2x cost.

    Days per step: 7 / 5 / 5 without Elastic Boosting (STEP_DAYS_BY_STAGE), 7 / 7 / 5 on it
    (ELASTIC_STEP_DAYS_BY_STAGE: the third step only matters if the product leaves the campaign). One step
    counter per product: a product that joins or leaves the campaign keeps its step and days. Before
    2026-12-17: 14 / 7 / 7 days, 2.43x final, Elastic = Ozon's deep price if > 2.3x cost, else its shallow
    price if > the limit.

    old_price (crossed-out) = first price, so a markdown shows 400 -> 300.
    min_price (campaign limit) = current cost / 0.48, refreshed daily (owner 2026-12-17: "for other
    campaigns limit price is always same").

"Not sold for N days" = N CALENDAR days IN STOCK on Ozon without a single
non-cancelled FBS/FBO order of that offer_id since the product reached its
current step (N = STEP_DAYS_BY_STAGE[current step]). Out-of-stock days don't count (a product that can't be bought
isn't "not selling"). Any sale restarts the step's clock at the same price.
Calendar days, not runs (owner 2026-12-14: "don't be late reducing prices"): a
day the job didn't price the brand (skipped, PC off) still counts when the offer
was in stock at the run before it (see in_stock_days_to_add).

The price NEVER goes below the campaign limit (business rule, 2026-11-23): if
cost rises so far that cost / 0.48 > the ladder price, the price is held at
cost / 0.48 (counted as "held_at_campaign_limit"); old_price is raised to match
if needed, since Ozon rejects old_price < price.

Ozon also refuses a price whose crossed-out price is above it by too little (2026-12-16: 148 offers
whose campaign price was just under the first price, "скидка должна быть больше 5%" / "больше 4.90"):
price up to 3.90 USD -> more than 0.20 above, up to 97.00 -> more than 5% above, over 97.00 -> more
than 4.90 above. Then old_price = price (no crossed-out price), which Ozon accepts: crossed_out(),
counted as "no_crossed_out".

CAMPAIGN FOLLOW-UP (task #414): Ozon may work a product's Elastic Boosting range out again after our price
push (2026-12-16: 59 planned products left out, mostly created that night). CAMPAIGN_RECHECK_WAIT_S after
the last campaign entry the campaign is read again and each planned product not in it gets the rule once
more on the range Ozon shows now (re-entered / repriced / ladder price, see campaign_followup), before
price_plan.json is written. Task #418: each handled row's campaign_followup note also carries the product's
Ozon created_at (read-only /v3/product/info/list), so price_verify.py can tell a product created that night,
whose range Ozon moves again after every price change, from a real problem.
Task #447: a product re-entered at the same price that Ozon answers "no changes" for while it is not in the
campaign is "not_taken" (row key campaign_not_taken): a note in price_verify.py the first day, a problem the next.

BRANDS (from the offer_id): M&S = MS_FAMILY_PREFIXES, cost (TRY) from
price_history.jsonl (refresh_prices.py). H&M = HM-, HM1-, 1-HM- ... (HM_RE),
cost (TRY) from hm_price_history.jsonl (written by the 02:00 refresh_hm_stock.py
run). Oysho (task #462, owner "all same") = OYSH- / OYS- (OYSHO_RE), cost (TRY)
from oysho_price_history.jsonl (cost_try, written by oysho_daily.py at 00:30 with
--apply). All are converted with the live USD/TRY rate. Each brand is handled on
its own: freshness is checked per brand, and a stale brand is skipped (logged,
recorded in history.skipped_brands) while the other brands still run.

OYSHO (task #462): priced exactly like H&M (the same ladder, Elastic Boosting rule,
campaign entry and follow-up), with two differences: freshness is the M&S rule (a
cost row dated today, >= MIN_FRESH_SHARE of the live Oysho offers with a cost), and
new Oysho ladder entries always start a fresh clock (no backdated start, no
created_at read: almost every Oysho offer is new). Old hand-added Oysho offers
(OYSH-2013..., OYS-...) have no cost row: "no Oysho cost" in not_priced, never
pushed. Pushed by default; --exclude-oysho plans and prints Oysho but doesn't push it.
An Oysho skip never changes the exit code. History (additive): by_brand["Oysho"]
(same shape as the other brands) and top-level oysho_pushed; skipped_not_created
gets an "Oysho" key only when an Oysho offer was live.

ONE-TIME START (2026-11-23): on the very first run (empty ladder file) every
live M&S product gets 4x AND a clock backdated 14 days, because they have been
live for a long time. So on the second run, products with no order in the last
14 days that are in stock drop straight to -25%. Products uploaded later start
a normal, fresh 14-day clock.

H&M START (owner 2026-12-02, task #234: every price rule the same as M&S,
including the start). On H&M's ladder start (no H&M offer in the ladder file
yet) each H&M offer entering the ladder gets the start M&S got, by how long it
has been on Ozon (created_at from /v3/product/info/list, read-only, only that
day and only for those offers; see hm_start_entry):
  * live 14+ days -> exactly the M&S seeding entry (backdated 14 days, 13
    in-stock days), so in stock and unsold it drops to -25% on the next run;
  * live 1-13 days -> clock counted from its upload day (stage_since = creation
    date, in_stock_days = days since creation), as if on the ladder since upload;
  * created today, or creation date unknown -> fresh clock.
A failed creation-date read skips H&M that day (skipped_brands), so the start is
retried the next day. Once H&M entries exist, new H&M offers start a fresh clock,
exactly like new M&S uploads.

H&M APPLY: H&M is always planned and printed (dry run and apply). Since the
owner's approval on 2026-12-02 (task #234), --apply pushes it by default (sent
and saved to the ladder), so run_price_update.bat needs no flag. --exclude-hm is
the off switch: plan and print H&M, but don't push it. --include-hm is still
accepted (redundant) so older command lines keep working.

State lives in price_ladder_state.json (offer_id -> first_price, stage, ...),
written only on --apply and only for products Ozon accepted.

SAFETY — runs unattended at 05:00, so it refuses to push when inputs look wrong:
  * USD/TRY moved > RATE_MAX_MOVE vs the last successful run -> abort (exit 2).
  * Per brand: fewer than MIN_FRESH_SHARE of that brand's live products with a
    cost have a fresh cost (or no cost at all) -> that brand is skipped.
    M&S skipped -> exit 3 (H&M / Oysho may still have been pushed); H&M or Oysho
    alone -> exit 0. Oysho: a cost captured today (like M&S).
    M&S: a cost captured today. H&M (task #401: the H&M stock job reads every
    product at least once every 72 h, around the clock, no longer all at 02:00):
    a cost no older than hm_cost_max_age_hours() = the H&M stock cycle + 12 h
    (84 h), from its newest hm_price_history.jsonl row (margin_pricing.hm_cost_times:
    "at", else 00:00 of "date"; a row dated today always counts). Per offer, an
    older H&M cost is left out of the plan (not pushed, ladder unchanged) and
    counted as skipped_old_cost (top-level and by_brand, additive); by_brand["H&M"]
    adds cost_max_age_hours. fresh_share["H&M"] = the share of live H&M offers with
    any H&M cost whose cost is that fresh.
  * Sales or stock can't be read -> the API call raises -> nothing pushed.
  * Dry run by default. Only `--apply` writes to Ozon.

Appends one JSON line per applied run to price_update_history.jsonl (read by
the Ozon Sales app's Daily tasks tab via task_status.py, and by an external
dashboard: only add keys, never rename or remove them). Top-level counters are
totals over the pushed brands (fresh_share is the M&S share); by_brand,
skipped_brands, hm_pushed and oysho_pushed give the per-brand detail.
"""
import argparse
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import elastic_campaign as ec  # owner 2026-12-15: Elastic Boosting campaign price rule
import margin_pricing  # load_hm_costs / todays_hm_cost_offer_ids / hm_cost_times / load_oysho_costs /
                       # todays_oysho_cost_offer_ids via the module (tests patch them)
import product_register  # the H&M stock cycle (task #401): an H&M cost may be cycle + 12 h old
import price_push_lock  # task #432: no content price read just before this push
from margin_pricing import HM_RE, fetch_usd_try_rate, get_real_stock, load_ms_prices, PRICE_HISTORY_FILE
from ozon_client import call
from set_margin_floor_prices import fetch_all_prices
from warehouse_routing import MS_FAMILY_PREFIXES

FIRST_MULTIPLIER = 4.0                 # first price = 4 x cost
LADDER = [1.0, 0.75, 0.675, 0.625]     # share of first price per step: 400, 300, 270, 250 (owner 2026-12-17;
                                       # the last step was 0.6075 = 2.43x before)
STEP_DAYS = 14                         # in-stock days without a sale before the FIRST step (4x -> 3x);
                                       # also the backdated start (M&S seeding, H&M start)
STEP_DAYS_BY_STAGE = (7, 5, 5)         # owner 2026-12-17: days at 4x, 3x, 2.7x before the next step
                                       # (14 / 7 / 7 from 2026-12-15, 14 / 14 / 14 before)
ELASTIC_STEP_DAYS_BY_STAGE = (7, 7, 5)  # on Elastic Boosting: 7 days at 2.4x, 7 at 2.3x, then 2.2x (the third
                                       # step moves the ladder price 2.7x -> 2.5x, for when it leaves)
FLOOR_RATIO = 0.48                     # min_price = cost / 0.48
SALES_LOOKBACK_DAYS = 16               # runs daily, so this only needs to cover a missed day or two
BATCH_SIZE = 100
RATE_MAX_MOVE = 0.15
MIN_FRESH_SHARE = 0.80
STATE_FILE = "price_update_state.json"
LADDER_FILE = "price_ladder_state.json"
HISTORY_FILE = "price_update_history.jsonl"
PLAN_FILE = "price_plan.json"           # owner 2026-12-15: what was pushed per offer, checked by price_verify.py
CANCELLED_STATUSES = {"cancelled"}
EPS = 0.01

BRANDS = ("M&S", "H&M", "Oysho")      # task #462: Oysho priced like H&M
COST_LABEL = {"M&S": "M&S price", "H&M": "H&M cost", "Oysho": "Oysho cost"}
OYSHO_RE = re.compile(r"^OYSH?-")      # OYSH-<10-digit article>-<size>, old hand-added OYSH- / OYS- offers
LADDER_COUNTERS = ("new_at_4x", "drop_to_3x", "drop_to_2_7x", "drop_to_2_43x", "drop_to_2_5x", "sold_clock_reset",
                   "waiting", "held_at_campaign_limit", "skipped_non_usd", "skipped_no_cost",
                   "skipped_old_cost",    # task #401: an H&M cost older than hm_cost_max_age_hours()
                   "no_crossed_out")      # 2026-12-16: crossed-out price left off, gap under Ozon's minimum
# drop_to_2_43x: the old last step, 0 from 2026-12-17 (history key kept); the last step is now drop_to_2_5x
HM_COST_EXTRA_HOURS = 12               # task #401: an H&M cost may be the H&M stock cycle (72 h) + 12 h old
# Task #414: one look at the campaign after the push (campaign_followup)
CAMPAIGN_RECHECK_WAIT_S = 180          # wait after the last campaign entry before the re-read
FOLLOWUP_MIN = 50                      # more than max(FOLLOWUP_MIN, FOLLOWUP_MAX_SHARE x planned-in) out ->
FOLLOWUP_MAX_SHARE = 0.05              # a bad read or a slow Ozon, not real moves: nothing re-pushed
FOLLOWUP_RESULTS = ("re_entered", "repriced", "no_campaign_price", "not_offered", "refused",
                    "not_taken")       # task #447: same price re-entered, Ozon answered "no changes", still not in
NOT_TAKEN_TEXT = "Ozon answered 'no changes' to the re-entry while the product was not in the campaign"
FOLLOWUP_EXAMPLES = 10
_sleep = time.sleep                    # seam: tests patch it (no real waits)
START_KINDS = ("backdated_14", "from_upload", "fresh")   # H&M ladder start, see hm_start_entry
INFO_BATCH = 100                       # offer_ids per /v3/product/info/list call (H&M start read)


def hm_cost_max_age_hours(cfg=None):
    """How old an H&M cost may be for the price job (task #401): the H&M stock cycle
    (product_register.cycle_hours, 72 h: the rolling stock job reads every product at least that often)
    + HM_COST_EXTRA_HOURS (12) = 84 h."""
    return float(product_register.cycle_hours("H&M", cfg)) + HM_COST_EXTRA_HOURS


def fresh_hm_costs(costs, todays, times, now, max_age_hours):
    """The H&M offer_ids whose cost is fresh enough: listed by todays_hm_cost_offer_ids() (a row dated
    today), or their newest row (hm_cost_times: "at", else 00:00 of "date") no older than max_age_hours
    before now. Pure."""
    cutoff = now - timedelta(hours=float(max_age_hours))
    return set(todays or ()) | {o for o, t in (times or {}).items() if o in costs and t >= cutoff}


def floor_price(cost_usd):
    return math.ceil(cost_usd / FLOOR_RATIO * 100) / 100


def ladder_price(first_price, stage):
    return round(first_price * LADDER[stage], 2)


# Ozon's minimum gap between old_price (crossed out) and price, by price (USD; Ozon's refusals 2026-12-16:
# "Предельная цена в промежутке от 3.9 до 97 — скидка должна быть больше 5%",
# "Предельная цена выше 97.00 — скидка должна быть больше 4.90"; up to 3.90 it is 20 RUB, about 0.20 USD)
OLD_PRICE_TIERS = (3.90, 97.00)
OLD_PRICE_MIN_GAP_LOW = 0.20
OLD_PRICE_MIN_SHARE = 0.05
OLD_PRICE_MIN_GAP_HIGH = 4.90


def crossed_out(first_price, price):
    """old_price to send: the first price when it is above the price by more than Ozon's minimum gap, else the
    price itself (no crossed-out price; Ozon refuses the whole price update otherwise). The 5% is taken of the
    crossed-out price (the stricter reading), and a cent is kept as margin. Pure."""
    price = round(float(price), 2)
    old = round(max(float(first_price), price), 2)
    gap = round(old - price, 2)
    if gap <= 0:
        return price
    low, high = OLD_PRICE_TIERS
    if price > high:
        need = OLD_PRICE_MIN_GAP_HIGH
    elif price > low:
        need = OLD_PRICE_MIN_SHARE * old
    else:
        need = max(OLD_PRICE_MIN_GAP_LOW, OLD_PRICE_MIN_SHARE * old)
    return old if gap >= need + EPS else price


def in_stock_days_to_add(entry, today, in_stock):
    """Calendar days in stock to add to entry["in_stock_days"] on today's run (owner 2026-12-14:
    "of course calendar days, don't be late reducing prices, it is important"). Before that the
    ladder counted RUNS: a day the job didn't price a brand (H&M skipped 4 of 10 days, PC off,
    restart) was lost, so M&S's 2.7x step came on 12-14 instead of 12-10.

    entry["checked_on"] / entry["was_in_stock"] record the last run that looked at the offer.
      * Days between that run and today (no run looked at them) count as in stock when the
        offer was in stock at that run: it is taken to have stayed in stock until a run sees
        it sold out. Sold out at that run -> those days don't count.
      * Today counts when the offer is in stock today.
    An entry no run has looked at yet (a new upload, or the H&M start) counts from its
    counted_on day, in stock: new uploads go live with stock. Entries from before 2026-12-14
    got checked_on / was_in_stock once by hand from that day's run (price_ladder_catchup log).
    Pure — unit-tested."""
    last = entry.get("checked_on") or entry.get("counted_on")
    if not last:
        return 1 if in_stock else 0
    was_in_stock = entry.get("was_in_stock", True) if entry.get("checked_on") else True
    gap = (date.fromisoformat(today) - date.fromisoformat(last)).days
    if gap <= 0:
        return 0  # already looked at today (a second run the same day)
    between = gap - 1 if was_in_stock else 0
    return between + (1 if in_stock else 0)


def step_days(stage, on_elastic=False):
    """In-stock days without a sale needed at `stage` before the next step: 7 / 5 / 5, or 7 / 7 / 5 while the
    product is on Elastic Boosting (owner 2026-12-17). Pure."""
    days = ELASTIC_STEP_DAYS_BY_STAGE if on_elastic else STEP_DAYS_BY_STAGE
    return days[min(max(int(stage), 0), len(days) - 1)]


def step(entry, today, in_stock, last_sale, on_elastic=False):
    """Advance one product's ladder entry to today (calendar days, see in_stock_days_to_add).
    on_elastic: Ozon lists the product in Elastic Boosting today (its step days are 7 / 7 / 5, else 7 / 5 / 5);
    saved as entry["on_elastic"] for health_price_ladder_check.py.
    Returns (new_entry, event) where event is None, "sold", or "drop". Pure — unit-tested."""
    e = dict(entry)
    e["on_elastic"] = bool(on_elastic)
    if last_sale and last_sale >= e["stage_since"] and last_sale != e.get("last_sale_seen"):
        e.update(stage_since=today, in_stock_days=0, counted_on=today, last_sale_seen=last_sale,
                 checked_on=today, was_in_stock=bool(in_stock))
        return e, "sold"
    added = in_stock_days_to_add(e, today, in_stock)
    if added:
        e["in_stock_days"] = e.get("in_stock_days", 0) + added
    if in_stock:
        e["counted_on"] = today
    e["checked_on"], e["was_in_stock"] = today, bool(in_stock)
    if e["stage"] < len(LADDER) - 1 and e["in_stock_days"] >= step_days(e["stage"], on_elastic):
        e.update(stage=e["stage"] + 1, stage_since=today, in_stock_days=0)
        return e, "drop"
    return e, None


def read_elastic_campaign():
    """(campaign, product_id -> record) of the Elastic Boosting campaign, or (None, {}) when there is none.
    Raises on a failed or incomplete read: then nothing is pushed (like a failed stock / sales read)."""
    return ec.load(call)


def read_campaign_after_push(campaign_id):
    """product_id -> record of the Elastic Boosting campaign, read again after the push (task #414; seam, tests
    patch it). Read-only; raises on a failed or incomplete read (campaign_followup makes that one line)."""
    return ec.read_campaign(call, campaign_id)


def _one_line(e, n=200):
    return " ".join(f"{type(e).__name__}: {e}".split())[:n]


def _money(v):
    return f"{v:.2f}" if isinstance(v, (int, float)) else "-"


def _range_text(rec):
    """Ozon's Elastic Boosting range of one product as read after the push, for the log. Pure."""
    if not rec:
        return "not offered"
    return f"deep {_money(rec.get('deep'))}, shallow {_money(rec.get('shallow'))}"


def followup_totals(followup):
    """{checked, not_in, <FOLLOWUP_RESULTS>, skipped_reason} over the brands, or None when the follow-up did not
    run (history key elastic_followup). Pure."""
    if not followup:
        return None
    keys = ("checked", "not_in") + FOLLOWUP_RESULTS
    tot = {k: sum(int(f.get(k) or 0) for f in followup.values()) for k in keys}
    tot["skipped_reason"] = next((f["skipped_reason"] for f in followup.values() if f.get("skipped_reason")), None)
    return tot


def campaign_followup(camp, plan, push_brands, plan_offers, reader, sleep, log=print,
                      wait_s=CAMPAIGN_RECHECK_WAIT_S, created_reader=None):
    """Task #414: one look at the Elastic Boosting campaign after the push.

    2026-12-16: 59 of 20,479 offers planned in the campaign were not in it at the 07:25 price check, though
    Ozon had answered "no changes" (= already in at that price) for every one. 58 were products created on
    12-15 / 12-16, for which Ozon works the deep / shallow prices out again after a price change: the price we
    pushed was then above the new range (50) or still in it but no longer entered (9). The job read the range
    only once, before the push.

    So, wait_s after the last campaign entry, the campaign is read again (reader(campaign_id), read-only) and
    each planned-in offer (price_plan row with campaign True, not rejected by Ozon) whose product is not
    enrolled gets the owner's rule again (elastic_campaign.final_price) on the range Ozon shows now:
      * campaign price = the price sent           -> entered again (re_entered);
      * another campaign price (range moved)      -> that price pushed (never below min_price, which is
                                                     unchanged) and entered (repriced);
      * the price is above Ozon's range now       -> the rule's price on that range pushed (2.2x cost when
                                                     Ozon's 55% price fell under it), not entered, row
                                                     campaign None (no_campaign_price); not in either list
                                                     any more -> the ladder price, the same (not_offered);
      * Ozon refuses the follow-up price push     -> the row keeps what was first sent (refused).
      * the same price re-entered and Ozon answers "no changes" -> not_taken (task #447): Ozon did not take the
        product (no changes to make, yet the re-read had it out), the row keeps its price and gets
        campaign_not_taken = {reason, at, quarantined}; price_verify.py lists it as a note the first day and as
        a problem when it was out the day before too. A repriced product's "no changes" stays repriced (its price
        push changed the price, so the entry has nothing left to change).
    Once per run, never a second round. More than max(FOLLOWUP_MIN, FOLLOWUP_MAX_SHARE x planned-in) out
    -> nothing re-pushed (a bad read or a slow Ozon), price_verify.py reports them. A re-read error -> one
    line, nothing re-pushed. Each handled row gets campaign_followup = {result, price_before, deep, shallow}
    (+ error); price / old_price / kind / campaign follow what was finally sent.

    created_reader (task #418; main passes fetch_created_dates): offer_ids -> {offer_id: Ozon created_at},
    read once for the handled offers; each note then adds created_at (the raw Ozon string, or None). A failed
    read is one log line and every note gets created_at None. Without a reader the notes are as before.

    Returns {brand: {checked, not_in, re_entered, repriced, no_campaign_price, not_offered, refused, not_taken,
    skipped_reason}} for the brands whose products were entered, or None (no campaign, nothing entered).
    Changes plan_offers rows in place. The ladder state is not touched."""
    brands = [b for b in push_brands if ((plan.get(b) or {}).get("cres") or {}).get("sent")]
    if not camp or not brands:
        return None
    fu = {b: {"checked": 0, "not_in": 0, **{k: 0 for k in FOLLOWUP_RESULTS}, "skipped_reason": None}
          for b in brands}
    planned = {b: [oid for oid, row in plan_offers.items()
                   if brand_of(oid) == b and row.get("campaign") and row.get("product_id")
                   and not row.get("campaign_rejected")] for b in brands}
    n_planned = sum(len(v) for v in planned.values())
    if not n_planned:
        return fu
    log(f"\nCampaign follow-up: re-reading the Elastic Boosting campaign in {wait_s} s "
        f"(are the {n_planned:,} product(s) planned in it still in it?)...")
    sleep(wait_s)
    try:
        recs = reader(camp["id"]) or {}
    except Exception as e:  # noqa: BLE001 - one line in the job's log, never a traceback
        reason = f"could not re-read the campaign ({_one_line(e)})"
        log(f"Campaign follow-up: {reason} - price_verify.py will report what is missing")
        for b in brands:
            fu[b]["skipped_reason"] = reason
        return fu
    out = {}
    for b in brands:
        out[b] = [oid for oid in planned[b]
                  if not (recs.get(plan_offers[oid]["product_id"]) or {}).get("enrolled")]
        fu[b]["checked"], fu[b]["not_in"] = len(planned[b]), len(out[b])
    n_out = sum(len(v) for v in out.values())
    if not n_out:
        log(f"Campaign follow-up (campaign re-read after the push): all {n_planned:,} planned product(s) "
            f"are in the campaign.")
        return fu
    if n_out > max(FOLLOWUP_MIN, FOLLOWUP_MAX_SHARE * n_planned):
        reason = (f"{n_out:,} of {n_planned:,} planned product(s) not in the campaign - "
                  f"more than {FOLLOWUP_MAX_SHARE:.0%}")
        log(f"Campaign follow-up skipped: {reason}, Ozon may still be applying; price_verify.py reports them")
        for b in brands:
            fu[b]["skipped_reason"] = reason
        return fu

    todo = []   # [brand, offer_id, row, record now, kind, price, campaign price, result, rule inputs]
    for b in brands:
        inputs = plan[b].get("camp_inputs") or {}
        for oid in out[b]:
            row, inp = plan_offers[oid], inputs.get(oid)
            if not inp:      # cannot happen (every planned-in offer has its inputs); left to price_verify
                continue
            rec = recs.get(row["product_id"])
            kind, price, camp_price = ec.final_price(inp["ladder"], rec, inp["cost_usd"], inp["limit"],
                                                     inp.get("stage", 0))
            if camp_price is not None:
                result = "re_entered" if abs(price - row["price"]) < 0.005 else "repriced"
            else:
                result = "not_offered" if kind == "not_eligible" else "no_campaign_price"
            todo.append([b, oid, row, rec, kind, price, camp_price, result, inp])

    created = None   # task #418: Ozon created_at of the handled offers (price_verify.py's new-product rule)
    if created_reader is not None and todo:
        try:
            created = created_reader([t[1] for t in todo])
            created = created if isinstance(created, dict) else {}
        except Exception as e:  # noqa: BLE001 - one line, never a traceback
            log(f"Campaign follow-up: could not read creation dates ({_one_line(e)}) - price_verify.py treats "
                f"these products as not new")
            created = {}

    updates = [{"offer_id": oid, "price": f"{price:.2f}", "old_price": f"{crossed_out(inp['first_price'], price):.2f}",
                "min_price": f"{row['min_price']:.2f}", "currency_code": "USD"}
               for _, oid, row, _, _, price, _, result, inp in todo
               if result != "re_entered" and abs(price - row["price"]) >= 0.005]
    errors, refused = {}, set()
    if updates:
        log(f"  pushing {len(updates):,} follow-up price(s)...")
        try:
            refused = _push(updates, errors=errors)[2]
        except Exception as e:  # noqa: BLE001
            msg = _one_line(e)
            log(f"  ! follow-up price push failed: {msg}")
            refused = {u["offer_id"] for u in updates}
            errors = {o: msg for o in refused}
    items = [(row["product_id"], price) for _, oid, row, _, _, price, _, result, _ in todo
             if result in ("re_entered", "repriced") and oid not in refused]
    cres = None
    if items:
        try:
            cres = ec.push(call, camp["id"], items, log=log)
        except Exception as e:  # noqa: BLE001
            msg = _one_line(e)
            log(f"  ! follow-up campaign entry failed: {msg}")
            cres = {"sent": len(items), "active": 0, "deactivated": 0, "no_change": 0,
                    "rejected": {pid: f"error: {msg}" for pid, _ in items}, "deactivated_ids": [],
                    "no_change_ids": []}
    rejected = (cres or {}).get("rejected") or {}
    removed = set((cres or {}).get("deactivated_ids") or [])
    no_change = set((cres or {}).get("no_change_ids") or [])
    now_at = datetime.now().astimezone().isoformat(timespec="seconds")
    not_taken = []

    examples = []
    for b, oid, row, rec, kind, price, camp_price, result, inp in todo:
        before = row["price"]
        if oid in refused:
            result = "refused"
        elif result == "re_entered" and row["product_id"] in no_change and row["product_id"] not in rejected:
            result = "not_taken"      # task #447: Ozon said "no changes" but the re-read had the product out
            quarantined = bool((rec or {}).get("quarantined"))
            row["campaign_not_taken"] = {
                "reason": NOT_TAKEN_TEXT + ("; Ozon has it under price review (is_quarantined)" if quarantined
                                            else ""),
                "at": now_at, "quarantined": quarantined}
            not_taken.append(f"  {oid}: product {row['product_id']} at {row['price']:.2f} "
                             f"(Ozon range after the push: {_range_text(rec)})"
                             + (", under Ozon's price review" if quarantined else ""))
        note = {"result": result, "price_before": before,
                "deep": (rec or {}).get("deep"), "shallow": (rec or {}).get("shallow")}
        if created is not None:
            note["created_at"] = created.get(oid) or None
        if result == "refused":
            note["error"] = errors.get(oid) or "refused"
        elif result not in ("re_entered", "not_taken"):
            row.update(price=round(price, 2), old_price=round(crossed_out(inp["first_price"], price), 2), kind=kind,
                       campaign=True if camp_price is not None else None)
        if result in ("re_entered", "repriced"):
            pid = row["product_id"]
            if pid in rejected:
                row["campaign_rejected"] = rejected[pid]
            if pid in removed:
                row["campaign_removed"] = True
        row["campaign_followup"] = note
        fu[b][result] += 1
        if len(examples) < FOLLOWUP_EXAMPLES:
            examples.append(f"  {oid}: {before:.2f} -> {row['price']:.2f} [{row['kind']}] "
                            f"(Ozon range after the push: {_range_text(rec)})"
                            + (f" - price push refused: {note['error']}" if result == "refused" else ""))
    tot = followup_totals(fu)
    log(f"Campaign follow-up (campaign re-read after the push): {n_out:,} planned product(s) not in the campaign"
        f" - re-entered {tot['re_entered']:,}, repriced to Ozon's new range {tot['repriced']:,}, price above "
        f"Ozon's range now (not entered) {tot['no_campaign_price']:,}, no longer offered {tot['not_offered']:,}, "
        f"refused {tot['refused']:,}"
        + (f", not taken by Ozon {tot['not_taken']:,}" if tot["not_taken"] else "") + ".")
    for line in examples:
        log(line)
    if not_taken:
        log(f"Ozon did not take {len(not_taken):,} product(s) into the campaign (answered no changes while not in "
            f"it) - price_verify.py notes them today, a problem if still out tomorrow:")
        for line in not_taken[:FOLLOWUP_EXAMPLES]:
            log(line)
    if cres is not None:
        log(f"  campaign: sent {cres['sent']:,}, newly entered {cres['active']:,}, already at that price "
            f"{cres['no_change']:,}, removed by Ozon {cres['deactivated']:,}, rejected {len(rejected):,}")
        for pid, reason in list(rejected.items())[:5]:
            log(f"  REJECTED product {pid}: {reason}")
    return fu


def created_day(value):
    """Local calendar day of an Ozon created_at stamp ("2023-10-16T08:12:34.123Z", or a bare
    "YYYY-MM-DD"); None when missing or unparsable. Pure."""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return (t.astimezone() if t.tzinfo else t).date()


def hm_start_entry(first_price, today, created):
    """Ladder entry of an H&M offer entering on H&M's ladder start (owner 2026-12-02: the
    start M&S got, by how long the offer has been on Ozon). created = its Ozon created_at,
    or None when unknown. Returns (entry, kind), kind one of START_KINDS. Pure."""
    t = date.fromisoformat(today)
    c = created_day(created)
    age = (t - c).days if c else 0
    if age >= STEP_DAYS:
        # live 14+ days: exactly the M&S seeding entry (see plan_brand)
        return ({"first_price": first_price, "first_date": today, "stage": 0,
                 "stage_since": (t - timedelta(days=STEP_DAYS)).isoformat(),
                 "in_stock_days": STEP_DAYS - 1, "counted_on": today, "backdated": True,
                 "brand": "H&M"}, "backdated_14")
    if age >= 1:
        # live 1-13 days: clock counted from its upload day, as if on the ladder since then
        return ({"first_price": first_price, "first_date": today, "stage": 0,
                 "stage_since": c.isoformat(), "in_stock_days": age, "counted_on": today,
                 "backdated": True, "brand": "H&M"}, "from_upload")
    # created today, or creation date unknown: fresh clock
    return ({"first_price": first_price, "first_date": today, "stage": 0, "stage_since": today,
             "in_stock_days": 0, "counted_on": today, "brand": "H&M"}, "fresh")


def fetch_created_dates(offer_ids):
    """offer_id -> Ozon created_at, read-only via /v3/product/info/list (the response is FLAT:
    `items` at the top level, not under "result"), <= INFO_BATCH offer_ids per call. Offers
    Ozon doesn't return, or without a created_at, are left out (unknown -> fresh clock).
    A failed call raises."""
    ids = list(dict.fromkeys(offer_ids))
    wanted, out = set(ids), {}
    for i in range(0, len(ids), INFO_BATCH):
        r = call("/v3/product/info/list", {"offer_id": ids[i:i + INFO_BATCH]})
        for item in (r or {}).get("items") or []:
            oid, created = item.get("offer_id"), item.get("created_at")
            if oid in wanted and created:
                out[oid] = created
    return out


def brand_of(offer_id):
    """'M&S', 'H&M', 'Oysho' or None (not priced here) from the offer_id prefix."""
    if offer_id.startswith(MS_FAMILY_PREFIXES):
        return "M&S"
    if HM_RE.match(offer_id):
        return "H&M"
    if OYSHO_RE.match(offer_id):
        return "Oysho"
    return None


def fetch_not_created_offer_ids():
    """Live offer_ids Ozon never created (sku 0, see ozon_offers.py). Their prices are not pushed."""
    import ozon_offers
    return ozon_offers.split_created(ozon_offers.list_live_items())[1]


def todays_price_offer_ids(path=PRICE_HISTORY_FILE):
    today = date.today().isoformat()
    ids = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if f'"date": "{today}"' in line:
                    try:
                        ids.add(json.loads(line)["offer_id"])
                    except (ValueError, KeyError):
                        pass
    except FileNotFoundError:
        pass
    return ids


def _postings(endpoint, since, to):
    """Cursor-paged posting list. The older /v3/posting/fbs/list (404) and
    /v2/posting/fbo/list ("obsolete method") are retired as of 2026-11-23."""
    out, cursor = [], ""
    while True:
        payload = {"dir": "ASC", "filter": {"since": since, "to": to}, "limit": 100,
                   "with": {"financial_data": False}}
        if cursor:
            payload["cursor"] = cursor
        r = call(endpoint, payload)
        res = r["result"] if isinstance(r.get("result"), dict) else r  # new endpoints: top-level postings/cursor
        out.extend(res.get("postings", []))
        cursor = res.get("cursor") or ""
        if not res.get("has_next") or not cursor:
            return out


def last_sale_dates(days=SALES_LOOKBACK_DAYS):
    """offer_id -> latest ISO date it was ordered (non-cancelled, FBS + FBO)."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    last = {}
    for p in _postings("/v4/posting/fbs/list", since, to) + _postings("/v3/posting/fbo/list", since, to):
        if p.get("status") in CANCELLED_STATUSES:
            continue
        d = (p.get("in_process_at") or p.get("created_at") or "")[:10]
        if not d:
            continue
        for item in p.get("products", []):
            oid = item.get("offer_id")
            if oid and d > last.get(oid, ""):
                last[oid] = d
    return last


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def take_price_push_lock(wait_s=None, **kw):
    """Takes price_push.lock for the push (task #432), waiting at most PRICE_JOB_LOCK_WAIT_S (10 min) for a
    content group in flight; still held -> one line and the push goes ahead anyway. -> True when taken."""
    wait_s = price_push_lock.PRICE_JOB_LOCK_WAIT_S if wait_s is None else wait_s
    got, info = price_push_lock.hold_for_prices("daily_price_update", wait_s, **kw)
    if not got:
        print(f"Price push lock held by {price_push_lock.describe(info)} for {int(wait_s // 60)} min "
              f"- pushing anyway")
    return got


def _push(updates, errors=None):
    """Send updates in batches of BATCH_SIZE. Returns (ok, failed, failed_ids). errors (optional dict) gets
    offer_id -> Ozon's message for each refused offer."""
    ok = failed = 0
    failed_ids = set()
    for i in range(0, len(updates), BATCH_SIZE):
        batch = updates[i:i + BATCH_SIZE]
        for attempt in range(3):
            try:
                result = call("/v1/product/import/prices", {"prices": batch})
                break
            except RuntimeError as e:
                if attempt == 2:
                    raise
                print(f"  ! batch {i // BATCH_SIZE + 1} failed (attempt {attempt + 1}/3): {e} — retrying in 10s")
                time.sleep(10)
        seen = set()
        for r in result.get("result", []):
            seen.add(r.get("offer_id"))
            if r.get("updated"):
                ok += 1
            else:
                failed += 1
                failed_ids.add(r.get("offer_id"))
                errs = "; ".join(e.get("message", str(e)) for e in r.get("errors", []))
                print(f"  FAIL {r.get('offer_id')}: {errs}")
                if errors is not None:
                    errors[r.get("offer_id")] = errs[:200] or "refused (no reason given)"
        unanswered = {u["offer_id"] for u in batch} - seen
        failed_ids |= unanswered
        if errors is not None:
            for oid in unanswered:
                errors.setdefault(oid, "not in Ozon's answer")
    return ok, failed, failed_ids


def plan_brand(brand, live, costs, rate, ladder, seeding, stock, sales, today, show=0, created=None,
               old_cost=None, elastic=None):
    """Ladder plan for one brand's live offers. Returns a dict with the counters,
    the Ozon payloads, the pending ladder entries, change flags and example rows.
    created: offer_id -> Ozon created_at on H&M's ladder start (H&M only, see
    hm_start_entry), else None; "start" then counts the START_KINDS (else None).
    old_cost (task #401, H&M): offer_ids whose cost is older than the brand's max age:
    left out of the plan (not pushed, ladder unchanged), counted as skipped_old_cost.
    elastic (owner 2026-12-15, rule 2026-12-17): product_id -> Elastic Boosting record
    (elastic_campaign.read_campaign), or None when there is no campaign: a product Ozon lists with a deep price
    gets the Elastic price (2.4x / 2.3x / 2.2x by its step, capped by deep, never under 2.2x, never above its
    ladder price; elastic_campaign.final_price) and its step days are 7 / 7 / 5; "c" counts the kinds,
    "campaign" lists (product_id, offer_id, price, kind) to enter at that price (price at or under Ozon's
    shallow price). "camp_inputs" (task #414) = offer_id -> {ladder, cost_usd, limit, first_price, stage} for
    each offer with a deep price, so campaign_followup can re-apply the rule to the range Ozon shows after the
    push (not in the planned rows).
    "skipped" = offer_id -> why it is not priced (for price_plan.json / price_verify.py)."""
    drop_keys = {1: "drop_to_3x", 2: "drop_to_2_7x", 3: "drop_to_2_5x"}
    s = {k: 0 for k in LADDER_COUNTERS}
    start = {k: 0 for k in START_KINDS} if created is not None and brand == "H&M" else None
    updates, pending, examples, rows = [], {}, [], []
    c = {k: 0 for k in ec.KINDS + ec.OLD_KINDS} if elastic is not None else None
    if c is not None:
        c["lowered"] = 0
    campaign, camp_examples, skipped, planned = [], [], {}, {}
    camp_inputs = {}  # task #414: offer_id -> the rule's inputs, so campaign_followup can re-apply it
    changed = {}  # offer_id -> (price_changed, limit_changed) vs. Ozon's current values; metrics only
    for item in live:
        oid = item["offer_id"]
        if oid not in costs:
            s["skipped_no_cost"] += 1
            skipped[oid] = f"no {COST_LABEL[brand]}"
            continue
        if old_cost and oid in old_cost:
            s["skipped_old_cost"] += 1
            skipped[oid] = f"{COST_LABEL[brand]} too old"
            continue
        p = item.get("price", {})
        if p.get("currency_code") != "USD":
            s["skipped_non_usd"] += 1
            skipped[oid] = "price not in USD"
            continue
        cost_usd = costs[oid][0] / rate
        new_min = floor_price(cost_usd)
        rec = elastic.get(item.get("product_id")) if elastic is not None else None
        on_elastic = bool(rec and rec.get("deep"))

        if oid not in ladder:
            first = round(cost_usd * FIRST_MULTIPLIER, 2)
            if seeding and brand == "M&S":
                # ONE-TIME (business instruction 2026-11-23): these products have been
                # live for a long time, so the very first run backdates the clock 14 days
                # with 13 in-stock days already counted. Next day: no order in the last
                # 14 days + in stock -> straight to -25%; an order -> clock restarts.
                # M&S only: H&M gets its own start below (hm_start_entry).
                entry = {"first_price": first, "first_date": today, "stage": 0,
                         "stage_since": (date.today() - timedelta(days=STEP_DAYS)).isoformat(),
                         "in_stock_days": STEP_DAYS - 1, "counted_on": today, "backdated": True,
                         "brand": brand}
            elif start is not None:
                # H&M's ladder start (owner 2026-12-02): the start M&S got, by age on Ozon.
                entry, kind = hm_start_entry(first, today, created.get(oid))
                start[kind] += 1
            else:
                entry = {"first_price": first, "first_date": today, "stage": 0, "stage_since": today,
                         "in_stock_days": 0, "counted_on": today, "brand": brand}
            event = "new"
        else:
            entry, event = step(ladder[oid], today, stock.get(oid, 0) > 0, sales.get(oid), on_elastic)

        new_price = ladder_price(entry["first_price"], entry["stage"])
        if new_min > new_price:
            # Price never goes below the campaign limit: hold it AT the limit.
            new_price = new_min
            s["held_at_campaign_limit"] += 1
        kind = None
        if c is not None:
            ladder_new = new_price
            kind, new_price, camp_price = ec.final_price(ladder_new, rec, cost_usd, new_min, entry["stage"])
            c[kind] += 1
            if new_price < ladder_new - EPS:
                c["lowered"] += 1
            if camp_price is not None:
                campaign.append((item.get("product_id"), oid, new_price, kind))
            if on_elastic:
                camp_inputs[oid] = {"ladder": ladder_new, "cost_usd": cost_usd, "limit": new_min,
                                    "first_price": entry["first_price"], "stage": entry["stage"]}
            if kind in ("step", "deep", "floor") and len(camp_examples) < 8:
                camp_examples.append((oid, kind, round(cost_usd, 2), ladder_new, new_price, new_min,
                                      rec.get("deep"), entry["stage"]))
        new_old = crossed_out(entry["first_price"], new_price)  # never < price, never a too-small discount
        if new_old <= new_price and entry["first_price"] > new_price + EPS:
            s["no_crossed_out"] += 1
        if event == "new":
            s["new_at_4x"] += 1
        elif event == "drop":
            s[drop_keys[entry["stage"]]] += 1
        elif event == "sold":
            s["sold_clock_reset"] += 1
        else:
            s["waiting"] += 1

        pending[oid] = entry
        cur = (float(p.get("price") or 0), float(p.get("old_price") or 0), float(p.get("min_price") or 0))
        # Pushed EVERY day even when unchanged (business rule 2026-11-23): re-sending
        # the campaign limit makes Ozon re-check campaign membership — confirmed live
        # 2026-11-23, a product whose campaign price was below its limit was dropped
        # from 3 campaigns the moment its price + limit were pushed.
        updates.append({"offer_id": oid, "price": f"{new_price:.2f}", "old_price": f"{new_old:.2f}",
                        "min_price": f"{new_min:.2f}", "currency_code": "USD"})
        changed[oid] = (round(new_price, 2) != round(cur[0], 2), round(new_min, 2) != round(cur[2], 2))
        planned[oid] = {"price": round(new_price, 2), "old_price": round(new_old, 2), "min_price": round(new_min, 2),
                        "kind": kind, "product_id": item.get("product_id"), "stage": entry["stage"],
                        "campaign": True if c is not None and camp_price is not None else None}
        row = (oid, event, round(cost_usd, 2), cur[0], new_price, new_min, costs[oid][0])
        if event in ("new", "drop") and len(examples) < 8:
            examples.append(row)
        if len(rows) < max(show, 0):
            rows.append(row)
    return {"s": s, "updates": updates, "pending": pending, "changed": changed,
            "examples": examples, "rows": rows, "start": start, "c": c, "campaign": campaign,
            "camp_examples": camp_examples, "skipped": skipped, "planned": planned, "camp_inputs": camp_inputs}


def print_plan(brand, bp, show_rows=False):
    s = bp["s"]
    print("Ladder:")
    print(f"  new at 4x cost        {s['new_at_4x']:,}")
    st = bp.get("start")
    if st is not None:
        print(f"  {brand} start: {st['backdated_14']:,} backdated 14 days (live 14+ days), "
              f"{st['from_upload']:,} counted from their upload day, {st['fresh']:,} fresh")
    print(f"  dropped -25% (3x)     {s['drop_to_3x']:,}")
    print(f"  dropped -10% (2.7x)   {s['drop_to_2_7x']:,}")
    print(f"  dropped to 2.5x       {s['drop_to_2_5x']:,}")
    print(f"  sold, clock restarted {s['sold_clock_reset']:,}")
    print(f"  waiting               {s['waiting']:,}")
    print(f"  held at campaign limit (ladder price was below cost/0.48) {s['held_at_campaign_limit']:,}")
    print(f"  no crossed-out price (discount under Ozon's minimum: 5%, $4.90 over $97) {s.get('no_crossed_out', 0):,}")
    if bp.get("cost_max_age_hours") is not None:   # task #401: H&M's per-offer cost age rule
        print(f"  skipped: {s['skipped_no_cost']:,} no {COST_LABEL[brand]}, {s['skipped_old_cost']:,} "
              f"{COST_LABEL[brand]} older than {bp['cost_max_age_hours']:g} h, {s['skipped_non_usd']:,} non-USD")
    else:
        print(f"  skipped: {s['skipped_no_cost']:,} no {COST_LABEL[brand]}, {s['skipped_non_usd']:,} non-USD")
    c = bp.get("c")
    if c is not None:
        print("Elastic Boosting campaign (owner 2026-12-17: 2.4x / 2.3x / 2.2x cost by step, capped by Ozon's "
              "55% price, never under 2.2x, never above the ladder price):")
        print(f"  step price 2.4x / 2.3x / 2.2x (55% boost)  {c['step']:,}")
        print(f"  Ozon's 55% price (between 2.2x and the step) {c['deep']:,}")
        print(f"  2.2x, above Ozon's 55% price               {c['floor']:,}")
        print(f"  own ladder price (below the Elastic price) {c['own']:,}")
        print(f"  not in the campaign's lists                {c['not_eligible']:,}")
        print(f"  price lowered below the ladder             {c['lowered']:,}")
        print(f"  to enter in the campaign (at or under Ozon's shallow price) {len(bp.get('campaign') or []):,}")
        for e in bp.get("camp_examples") or []:
            print(f"  {e[0]} [{e[1]}]: cost ${e[2]} · step {e[7]} · Ozon 55% price {_money(e[6])} · "
                  f"ladder {e[3]} -> {e[4]} · limit {e[5]}")
    print(f"\n{len(bp['updates']):,} {brand} product(s) will be pushed (all of them, every day, "
          f"so Ozon re-checks campaigns). Examples:")
    for e in bp["examples"]:
        print(f"  {e[0]} [{e[1]}]: cost ${e[2]} · price {e[3]} -> {e[4]} · limit -> {e[5]}")
    if show_rows and bp["rows"]:
        print(f"First {len(bp['rows'])} {brand} row(s): offer_id, {COST_LABEL[brand]}, "
              f"current -> planned price, min_price:")
        for e in bp["rows"]:
            print(f"  {e[0]} [{e[1]}]: {COST_LABEL[brand]} {e[6]:.2f} TRY = ${e[2]} · "
                  f"price {e[3]} -> {e[4]} · min_price {e[5]:.2f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="actually push prices to Ozon (default: dry run)")
    ap.add_argument("--skip-freshness-check", action="store_true",
                    help="allow running on older M&S / H&M costs (for manual dry runs only)")
    hm_flags = ap.add_mutually_exclusive_group()
    hm_flags.add_argument("--exclude-hm", action="store_true",
                          help="with --apply, plan and print H&M but don't push it "
                               "(off switch; H&M is pushed by default)")
    hm_flags.add_argument("--include-hm", action="store_true",
                          help="default since 2026-12-02 (owner approval, task #234); "
                               "kept so older command lines still work")
    ap.add_argument("--exclude-oysho", action="store_true",
                    help="with --apply, plan and print Oysho but don't push it "
                         "(off switch; Oysho is pushed by default, task #462)")
    ap.add_argument("--show", type=int, default=8, metavar="N",
                    help="list the first N planned H&M / Oysho rows (cost, planned price, min_price); default 8")
    args = ap.parse_args()
    today = date.today().isoformat()
    print(f"=== Daily price update — {'APPLY' if args.apply else 'DRY RUN'} — {datetime.now():%Y-%m-%d %H:%M} ===\n")

    rate = fetch_usd_try_rate()
    last_rate = load_json(STATE_FILE).get("last_rate")
    print(f"USD/TRY: {rate}" + (f" (last run: {last_rate})" if last_rate else ""))
    if last_rate and abs(rate - last_rate) / last_rate > RATE_MAX_MOVE:
        print(f"ABORT: USD/TRY moved more than {RATE_MAX_MOVE:.0%} since the last run — refusing to reprice on a suspicious rate.")
        return 2

    # Loaders are called with no arguments (tests patch them as zero-arg lambdas).
    costs = {"M&S": load_ms_prices(), "H&M": margin_pricing.load_hm_costs(),
             "Oysho": margin_pricing.load_oysho_costs()}
    fresh = {"M&S": todays_price_offer_ids(), "H&M": margin_pricing.todays_hm_cost_offer_ids(),
             "Oysho": margin_pricing.todays_oysho_cost_offer_ids()}   # task #462: Oysho = the M&S rule
    # Task #401: H&M stock (and cost) is read around the clock, each product at least once every 72 h, so an
    # H&M cost counts when it is no older than the cycle + 12 h (84 h), per offer; older ones are left out.
    hm_max_age = hm_cost_max_age_hours()
    fresh["H&M"] = fresh_hm_costs(costs["H&M"], fresh["H&M"], margin_pricing.hm_cost_times(), datetime.now(),
                                  hm_max_age)
    hm_old = set() if args.skip_freshness_check else {o for o in costs["H&M"] if o not in fresh["H&M"]}
    print(f"{len(costs['M&S']):,} offer_id(s) with a known M&S price; {len(fresh['M&S']):,} captured today.")
    print(f"{len(costs['H&M']):,} offer_id(s) with a known H&M cost; "
          f"{sum(1 for o in costs['H&M'] if o in fresh['H&M']):,} no older than {hm_max_age:g} h.")
    print(f"{len(costs['Oysho']):,} offer_id(s) with a known Oysho cost; "
          f"{sum(1 for o in costs['Oysho'] if o in fresh['Oysho']):,} captured today.")

    print("Fetching current Ozon prices...")
    # Owner rule 2026-11-30: price only offers that are live AND created on Ozon (sku != 0).
    not_created = fetch_not_created_offer_ids()
    live = {b: [] for b in BRANDS}
    # "Oysho" only once an Oysho offer is live (task #462: the history line stays as before without Oysho)
    skipped_not_created = {b: 0 for b in BRANDS if b != "Oysho"}
    not_priced = {}   # offer_id -> why this job doesn't price it (price_plan.json; owner: no forgotten product)
    for i in fetch_all_prices():
        b = brand_of(i.get("offer_id", ""))
        if not b:
            not_priced[i.get("offer_id")] = "not an M&S, H&M or Oysho offer"
            continue
        skipped_not_created.setdefault(b, 0)
        if i.get("offer_id") in not_created:
            skipped_not_created[b] += 1
            not_priced[i.get("offer_id")] = "never created on Ozon (sku 0)"
            continue
        live[b].append(i)
    print(f"{len(live['M&S']):,} live M&S-family product(s).")
    print(f"{len(live['H&M']):,} live H&M product(s).")
    if live["Oysho"]:
        print(f"{len(live['Oysho']):,} live Oysho product(s).")
    if any(skipped_not_created.values()):
        print("Skipped, never created on Ozon (sku 0): "
              + ", ".join(f"{b} {n:,}" for b, n in skipped_not_created.items() if n))

    # Freshness per brand: a stale brand is skipped, the other one still runs.
    fresh_share, skipped_brands, with_cost = {}, {}, {}
    for b in BRANDS:
        with_cost[b] = [i for i in live[b] if i["offer_id"] in costs[b]]
        n = len(with_cost[b])
        fresh_share[b] = (sum(i["offer_id"] in fresh[b] for i in with_cost[b]) / n) if n else 0
        if not live[b]:
            continue  # nothing live: neither checked nor skipped
        if b == "H&M":
            print(f"Products with an {COST_LABEL[b]} no older than {hm_max_age:g} h: {fresh_share[b]:.0%} "
                  f"(need >= {MIN_FRESH_SHARE:.0%})")
        else:
            print(f"Products with today's {COST_LABEL[b]}: {fresh_share[b]:.0%} (need >= {MIN_FRESH_SHARE:.0%})")
        if not n:
            reason = f"no {b} costs known for any of the {len(live[b]):,} live {b} offer(s)"
            if b == "H&M" and not costs[b]:
                reason += (f" ({margin_pricing.HM_PRICE_HISTORY_FILE} missing or empty: the 02:00 "
                           "refresh_hm_stock.py run has not captured H&M costs yet)")
            if b == "Oysho" and not costs[b]:
                reason += (f" ({margin_pricing.OYSHO_PRICE_HISTORY_FILE} missing or empty: oysho_daily.py "
                           "(00:30) has not captured Oysho costs yet)")
        elif fresh_share[b] < MIN_FRESH_SHARE and not args.skip_freshness_check:
            if b == "H&M":
                reason = (f"only {fresh_share[b]:.0%} of H&M costs no older than {hm_max_age:g} h "
                          f"(need >= {MIN_FRESH_SHARE:.0%})")
            else:
                reason = f"only {fresh_share[b]:.0%} of {b} costs captured today (need >= {MIN_FRESH_SHARE:.0%})"
        else:
            continue
        skipped_brands[b] = reason
        print(f"SKIP {b}: {reason} — {b} prices not changed")
    active = [b for b in BRANDS if b not in skipped_brands]

    ladder = load_json(LADDER_FILE)
    seeding = not ladder  # very first run: long-live M&S products get a backdated clock (see plan_brand)
    print(f"{len(ladder):,} product(s) already on the price ladder."
          + (" First run: M&S clocks backdated 14 days, so unsold M&S products drop 25% tomorrow."
             if seeding and "M&S" in active else ""))
    # H&M ladder start (owner 2026-12-02): no H&M offer on the ladder yet -> the H&M offers
    # entering today get the start M&S got, by how long they have been on Ozon (plan_brand).
    created = None
    if "H&M" in active and live["H&M"] and not any(brand_of(o) == "H&M" for o in ladder):
        entering = [i["offer_id"] for i in with_cost["H&M"] if i["offer_id"] not in ladder
                    and i.get("price", {}).get("currency_code") == "USD"]
        print(f"H&M ladder start (no H&M offer on the ladder yet): reading the Ozon creation date "
              f"of {len(entering):,} H&M offer(s)...")
        try:
            created = fetch_created_dates(entering) if entering else {}
        except Exception as e:  # a failed read must not stop M&S; the start is retried tomorrow
            skipped_brands["H&M"] = f"could not read the H&M creation dates for the H&M ladder start ({e})"
            print(f"SKIP H&M: {skipped_brands['H&M']} — H&M prices not changed")
            active = [b for b in BRANDS if b not in skipped_brands]
        else:
            print(f"{len(created):,} of them with a creation date.")
    print("Reading Ozon stock and the last {} days of orders...".format(SALES_LOOKBACK_DAYS))
    stock = get_real_stock([i["offer_id"] for b in active for i in with_cost[b] if i["offer_id"] in ladder])
    sales = last_sale_dates()
    print(f"{len(sales):,} offer_id(s) ordered in that window.")
    camp, elastic = None, None
    if active:
        print("Reading the Elastic Boosting campaign (enrolled products and candidates)...")
        camp, elastic = read_elastic_campaign()
        if camp:
            n_in = sum(1 for r in elastic.values() if r.get("enrolled"))
            print(f"Campaign {camp['id']} {camp.get('title', '')}: {n_in:,} enrolled, "
                  f"{len(elastic) - n_in:,} candidate(s).")
        else:
            elastic = None
            print("No Elastic Boosting campaign active: ladder prices only.")

    plan = {b: plan_brand(b, live[b], costs[b], rate, ladder, seeding, stock, sales, today,
                          show=args.show if b in ("H&M", "Oysho") else 0,
                          created=created if b == "H&M" else None,
                          old_cost=hm_old if b == "H&M" else None, elastic=elastic) for b in active}
    if "H&M" in plan:
        plan["H&M"]["cost_max_age_hours"] = hm_max_age
    for b in BRANDS:
        if b in skipped_brands:
            print(f"\n== {b} ==\nSKIPPED: {skipped_brands[b]} — {b} prices not changed")
        elif live[b]:
            print(f"\n== {b} ==")
            print_plan(b, plan[b], show_rows=(b in ("H&M", "Oysho")))

    # H&M is pushed by default since the owner's approval (2026-12-02, task #234).
    # Oysho too (task #462, owner "all same"); --exclude-hm / --exclude-oysho are the off switches.
    excluded = {"H&M": args.exclude_hm, "Oysho": args.exclude_oysho}
    push_brands = [b for b in active if live[b] and not excluded.get(b)]
    if "H&M" in active and live["H&M"] and args.exclude_hm:
        print("\nH&M planned but not pushed (--exclude-hm)")
    if "Oysho" in active and live["Oysho"] and args.exclude_oysho:
        print("\nOysho planned but not pushed (--exclude-oysho)")

    exit_code = 3 if "M&S" in skipped_brands else 0
    if not args.apply:
        print("\nDRY RUN — nothing was sent to Ozon. Re-run with --apply to push.")
        return exit_code
    if not push_brands:
        print("\nNothing pushed: every brand was skipped.")
        return exit_code

    # Task #432: hold price_push.lock from the first push until price_plan.json is written, so the content
    # job never reads a price just before this push (its import would put the old price back).
    take_price_push_lock()
    try:
        by_brand = {}
        plan_offers = {}
        for b in BRANDS:
            if b not in push_brands:
                why = (f"{b} skipped today: {skipped_brands[b]}" if b in skipped_brands
                       else f"{b} not pushed (--exclude-oysho)" if b == "Oysho"
                       else f"{b} not pushed (--exclude-hm)")
                for i in live[b]:
                    not_priced[i["offer_id"]] = why
        for b in push_brands:
            updates = plan[b]["updates"]
            if updates:
                print(f"\nPushing {len(updates):,} {b} update(s) in batches of {BATCH_SIZE}...")
            ok, failed, failed_ids = _push(updates)
            cres = None
            if camp and plan[b]["campaign"]:
                items = [(pid, price) for pid, oid, price, _ in plan[b]["campaign"] if pid and oid not in failed_ids]
                print(f"Entering {len(items):,} {b} product(s) in the Elastic Boosting campaign at their price...")
                cres = ec.push(call, camp["id"], items)
                print(f"  campaign: sent {cres['sent']:,}, newly entered {cres['active']:,}, already at that price "
                      f"{cres['no_change']:,}, removed by Ozon {cres['deactivated']:,}, rejected {len(cres['rejected']):,}")
                for pid, reason in list(cres["rejected"].items())[:5]:
                    print(f"  REJECTED product {pid}: {reason}")
            plan[b]["cres"] = cres
            # Only remember ladder changes Ozon actually accepted; failures retry tomorrow.
            for oid, entry in plan[b]["pending"].items():
                if oid not in failed_ids:
                    ladder[oid] = entry
            # Metrics only: accepted offers whose price / campaign limit really changed
            # (every offer is re-pushed daily, so pushed_ok alone isn't "updated").
            changed = plan[b]["changed"]
            by_brand[b] = {"fresh_share": round(fresh_share[b], 3), "needed_update": len(updates),
                           "pushed_ok": ok, "push_failed": failed,
                           "price_changed_ok": sum(1 for o, (pc, _) in changed.items() if pc and o not in failed_ids),
                           "limit_changed_ok": sum(1 for o, (_, lc) in changed.items() if lc and o not in failed_ids),
                           **plan[b]["s"]}
            if plan[b].get("start") is not None:
                by_brand[b]["ladder_start"] = dict(plan[b]["start"])   # additive: H&M start day only (planned counts)
            if b == "H&M":
                by_brand[b]["cost_max_age_hours"] = hm_max_age          # additive (task #401)
            if plan[b].get("c") is not None:                            # additive (owner 2026-12-15)
                by_brand[b]["elastic"] = {**plan[b]["c"], **({k: (len(v) if isinstance(v, (dict, list)) else v)
                                                             for k, v in (cres or {}).items()})}
            # price_plan.json: what was sent per offer, for price_verify.py
            rejected = (cres or {}).get("rejected") or {}
            removed = set((cres or {}).get("deactivated_ids") or [])
            for oid, row in plan[b]["planned"].items():
                if oid in failed_ids:
                    not_priced[oid] = "Ozon refused the price push"
                    continue
                row = dict(row)
                if row["product_id"] in rejected:
                    row["campaign_rejected"] = rejected[row["product_id"]]
                if row["product_id"] in removed:
                    row["campaign_removed"] = True
                plan_offers[oid] = row
            for oid, why in plan[b]["skipped"].items():
                not_priced[oid] = why
        # Task #414: the campaign is read once more after the push; planned products Ozon left out get the rule
        # again on the range Ozon shows now (once). price_plan.json below then holds what was finally sent.
        followup = None
        if camp:
            try:
                followup = campaign_followup(camp, plan, push_brands, plan_offers, reader=read_campaign_after_push,
                                             sleep=_sleep, created_reader=fetch_created_dates)
            except Exception as e:  # noqa: BLE001 - never stops the job: the plan is still written
                print(f"Campaign follow-up failed ({_one_line(e)}) - price_verify.py will report what is missing")
        for b, rec_b in by_brand.items():
            if "elastic" in rec_b:                                       # additive (task #414)
                rec_b["elastic"]["followup"] = (followup or {}).get(b)
        with open(LADDER_FILE, "w", encoding="utf-8") as f:
            json.dump(ladder, f)
        with open(PLAN_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"date": today, "built_at": datetime.now().isoformat(timespec="seconds"),
                       "campaign": {"id": camp["id"], "title": camp.get("title")} if camp else None,
                       "offers": plan_offers, "not_priced": not_priced}, f, ensure_ascii=False)
        os.replace(PLAN_FILE + ".tmp", PLAN_FILE)
    finally:
        price_push_lock.release()
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_rate": rate, "last_run": datetime.now().isoformat(timespec="seconds")}, f)

    def total(key):
        return sum(v[key] for v in by_brand.values())

    ok, failed = total("pushed_ok"), total("push_failed")
    price_changed_ok, limit_changed_ok = total("price_changed_ok"), total("limit_changed_ok")
    skipped_no_ms_price = by_brand["M&S"]["skipped_no_cost"] if "M&S" in by_brand else 0
    print(f"\nDone. {ok:,} products updated, {failed:,} failed, "
          f"{skipped_no_ms_price:,} skipped (no M&S price).")
    print(f"{price_changed_ok:,} price(s) changed, {limit_changed_ok:,} campaign limit(s) changed.")
    # Never rename or remove keys: an external dashboard reads this file. Top-level
    # counters are totals over the pushed brands; fresh_share stays the M&S share.
    rec = {"date": today, "finished_at": datetime.now().isoformat(timespec="seconds"),
           "usd_try": rate, "fresh_share": round(fresh_share["M&S"], 3), "on_ladder": len(ladder),
           "needed_update": total("needed_update"), "pushed_ok": ok, "push_failed": failed,
           **{k: total(k) for k in LADDER_COUNTERS if k not in ("skipped_no_cost", "skipped_non_usd")},
           "skipped_no_ms_price": skipped_no_ms_price, "skipped_non_usd": total("skipped_non_usd"),
           "price_changed_ok": price_changed_ok, "limit_changed_ok": limit_changed_ok,
           "by_brand": by_brand, "skipped_brands": skipped_brands, "hm_pushed": "H&M" in by_brand,
           "oysho_pushed": "Oysho" in by_brand,                     # additive (task #462)
           "skipped_not_created": skipped_not_created,
           "elastic_campaign": camp["id"] if camp else None,
           "elastic_followup": followup_totals(followup)}          # additive (task #414)
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
