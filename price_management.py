"""
Price Management data for the Ozon Sales app's "Price Management" tab (owner 2026-12-15; redesigned for the
price rule of 2026-12-17, task #423).

First table, "Prices today": how today's 05:00 price job priced each live offer, per brand (M&S, H&M, Oysho,
Other; Oysho since task #462, priced exactly like H&M). Group rows (level 0) hold the sum of their parts (level 1);
the Oysho column is filled like the H&M one (left out of this sketch):

    Price                                                     M&S    H&M    Other
    Ladder price (not on Elastic Boosting)                    ...    ...    -
        Step 1: 4x cost (0-7 unsold days)                     ...    ...    -     plan kind not_eligible, stage 0
        Step 2: 3x cost (after 7 unsold days)                 ...    ...    -     stage 1
        Step 3: 2.7x cost (after 12 unsold days)              ...    ...    -     stage 2
        Step 4: 2.5x cost (after 17 unsold days, stays)       ...    ...    -     stage 3
    Elastic Boosting price                                    ...    ...    -
        A: 2.4x cost (first 7 unsold days)                    ...    ...    -     plan kind step, stage 0
        A: 2.3x cost (after 7 unsold days)                    ...    ...    -     step, stage 1
        A: 2.2x cost (after 14 unsold days)                   ...    ...    -     step, stage 2+
        B: Ozon's 55% price (between 2.2x and the step)       ...    ...    -     deep
        C: 2.2x cost (Ozon's 55% price is lower)              ...    ...    -     floor (entered or not)
        its ladder price (lower than the Elastic price)       ...    ...    -     own
    Not priced by today's price job                           ...    ...    -     not in price_plan.json's offers
    Other campaigns: limit price (cost / 0.48)                ...    ...    ...
        at the limit price (the rule)                         ...    ...    ...   lowest action_price = min_price
        above the limit price                                 ...    ...    ...   lowest action_price > min_price
        below the limit price                                 ...    ...    ...   lowest action_price < min_price

The group of an offer comes from price_plan.json (what the price job pushed: "kind" and "stage"); any other
kind (not_eligible, or an older plan's shallow / none) is a ladder price at the plan row's stage (else the
ladder entry's, else 0). Without a plan the ladder entry decides: on_elastic true -> the Elastic step rows by
stage, else the ladder rows; no ladder entry -> not priced. Days are calendar days in stock without an order
(daily_price_update.STEP_DAYS_BY_STAGE 7 / 5 / 5, on Elastic Boosting ELASTIC_STEP_DAYS_BY_STAGE 7 / 7 / 5;
multiples daily_price_update.LADDER x FIRST_MULTIPLIER and elastic_campaign.ELASTIC_STEPS / ELASTIC_FLOOR).
"Other" (no M&S / H&M / Oysho offer_id prefix) is never priced by the job: "-" in those three groups.

The limit rows count every brand, but only campaigns OTHER than Elastic Boosting (the rule: other campaigns
sit at the limit). An offer in several of them counts once, by its LOWEST action_price. "Limit" = the offer's
min_price on Ozon (cost / 0.48, sent every morning by the price job); "at" = within LIMIT_TOLERANCE_USD of it.
An offer with no min_price on Ozon can't be placed: counted in "campaign_no_limit" (summary only).
Counts are offers (one per size), live = in Ozon's /v5/product/info/prices list (not archived).

Campaign summary (owner 2026-12-16: "put a summary to pricemanagement tab for elastic search and other
campaigns"), a second table in the tab, same columns, saved as "campaign_rows" (CAMPAIGN_ROWS order, then
two rows per other campaign):
    Elastic Boosting: in the campaign      by how today's price job priced the offer (price_plan.json "kind"
        and "stage", owner's rule 2026-12-17): at the step price 2.4x / 2.3x / 2.2x cost, at Ozon's 55% price
        (between 2.2x and the step), at 2.2x above Ozon's 55% price, at its own ladder price, or "kept an
        earlier price" (not in today's plan: Ozon refused the push, a new offer, a plan from before the rule,
        ...); then the boost Ozon gives them now: 55% / 25-54% / under 25%
    Elastic Boosting: not in the campaign  one reason per offer, first that applies:
        not priced by the price job (in price_plan.json's not_priced, or not in the plan at all)
        kept at 2.2x above Ozon's range (kind "floor": Ozon's prices are under 2.2x cost; kind "none" of a
            plan from before 2026-12-17 counts here too)
        a candidate whose price is above Ozon's range (price > shallow = max_action_price; the next price
            run reprices it from Ozon's new numbers) / a candidate in the range Ozon has not entered
        not offered by Ozon: out of stock (/v4/product/info/stocks, read for these offers only) / in stock
    every other active campaign: "<title>: in the campaign" and "offered, not in" (its candidates).
The plan is the last price_plan.json (its date is saved as elastic.plan_date; the tab names it when it isn't
today). Elastic Boosting is read with elastic_campaign.read_campaign (v2 lists, boost and range per product).

Read-only toward Ozon: /v5/product/info/prices (paged), GET /v1/actions, /v1/actions/products,
/v1/actions/candidates, /v2/actions/products, /v2/actions/candidates, /v4/product/info/stocks.
Writes price_management.json (atomic; gitignored state) and prints a summary.
Run by the app's Refresh button and by run_price_update.bat after the 05:00 price push.

    python price_management.py            # read Ozon, write price_management.json
    python price_management.py --print    # print the saved table only (no Ozon call)
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime

if sys.platform == "win32" and sys.stdout is not None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(HERE, "price_management.json")
LADDER_FILE = os.path.join(HERE, "price_ladder_state.json")
BRANDS = ("M&S", "H&M", "Oysho", "Other")     # Oysho: task #462
LIMIT_TOLERANCE_USD = 0.01
FLOOR_RATIO = 0.48      # min_price = cost / 0.48 (daily_price_update.FLOOR_RATIO)
MAX_AGE_HOURS = 26      # the app refreshes on open past this; the health check fails past it

# key, label, level (0 = group with the sum of its parts, 1 = part); the rule of 2026-12-17 (task #423).
# The day numbers and multiples follow daily_price_update / elastic_campaign (tests/test_price_management.py).
ROWS = (
    ("ladder", "Ladder price (not on Elastic Boosting)", 0),
    ("stage_0", "Step 1: 4x cost (0-7 unsold days)", 1),
    ("stage_1", "Step 2: 3x cost (after 7 unsold days)", 1),
    ("stage_2", "Step 3: 2.7x cost (after 12 unsold days)", 1),
    ("stage_3", "Step 4: 2.5x cost (after 17 unsold days, stays)", 1),
    ("elastic", "Elastic Boosting price", 0),
    ("el_step_24", "A: 2.4x cost (first 7 unsold days)", 1),
    ("el_step_23", "A: 2.3x cost (after 7 unsold days)", 1),
    ("el_step_22", "A: 2.2x cost (after 14 unsold days)", 1),
    ("el_deep", "B: Ozon's 55% price (between 2.2x and the step)", 1),
    ("el_floor", "C: 2.2x cost (Ozon's 55% price is lower)", 1),
    ("el_own", "its ladder price (lower than the Elastic price)", 1),
    ("not_priced", "Not priced by today's price job", 0),
    ("limit", "Other campaigns: limit price (cost / 0.48)", 0),
    ("campaign_at_limit", "at the limit price (the rule)", 1),
    ("campaign_above_limit", "above the limit price", 1),
    ("campaign_below_limit", "below the limit price", 1),
)
# group -> its parts (a group without parts holds its own count)
ROW_GROUPS = {
    "ladder": ("stage_0", "stage_1", "stage_2", "stage_3"),
    "elastic": ("el_step_24", "el_step_23", "el_step_22", "el_deep", "el_floor", "el_own"),
    "limit": ("campaign_at_limit", "campaign_above_limit", "campaign_below_limit"),
}
PRICED_GROUPS = ("ladder", "elastic", "not_priced")     # LADDER_BRANDS only: every live offer in exactly one
LADDER_STAGE_ROWS = ("stage_0", "stage_1", "stage_2", "stage_3")
ELASTIC_STEP_ROWS = ("el_step_24", "el_step_23", "el_step_22")   # ladder stage 0, 1, 2+
ELASTIC_KIND_ROW = {"deep": "el_deep", "floor": "el_floor", "own": "el_own"}
LADDER_BRANDS = ("M&S", "H&M", "Oysho")
PLAN_FILE = os.path.join(HERE, "price_plan.json")    # daily_price_update.PLAN_FILE: what the price job pushed

# Elastic Boosting summary rows (owner 2026-12-16): key, label, level (0 = group with its total, 1 = part of it)
CAMPAIGN_ROWS = (
    ("el_in", "Elastic Boosting: in the campaign", 0),
    ("el_in_step_24", "at 2.4x cost (first 7 unsold days)", 1),
    ("el_in_step_23", "at 2.3x cost (after 7 unsold days)", 1),
    ("el_in_step_22", "at 2.2x cost (after 14 unsold days)", 1),
    ("el_in_deep", "at Ozon's 55% price (between 2.2x and the step)", 1),
    ("el_in_floor", "at 2.2x, above Ozon's 55% price (smaller boost)", 1),
    ("el_in_own", "at its ladder price (lower than the Elastic price)", 1),
    ("el_in_kept", "kept an earlier price (not priced by today's rule)", 1),
    ("el_boost", "Elastic Boosting: boost Ozon gives now", 0),
    ("el_boost_55", "55% (the most)", 1),
    ("el_boost_25_54", "25-54%", 1),
    ("el_boost_under_25", "under 25%", 1),
    ("el_out", "Elastic Boosting: not in the campaign", 0),
    ("el_out_not_priced", "not priced by the price job (H&M / Oysho cost missing or old, never created, ...)", 1),
    ("el_out_floor", "kept at 2.2x, above Ozon's range (Ozon's prices under 2.2x cost)", 1),
    ("el_out_above", "price above Ozon's range (Ozon moved it; next price run fixes)", 1),
    ("el_out_in_range", "price in Ozon's range, not entered yet", 1),
    ("el_out_no_stock", "out of stock (Ozon offers it only in stock)", 1),
    ("el_out_not_offered", "in stock, Ozon has not offered it yet", 1),
)
IN_KIND_ROW = {"deep": "el_in_deep", "floor": "el_in_floor", "own": "el_in_own"}
STEP_ROWS = ("el_in_step_24", "el_in_step_23", "el_in_step_22")    # kind "step" by ladder stage 0, 1, 2+
OUT_FLOOR_KINDS = ("floor", "none")      # "none": the 2026-12-15 rule's "no campaign price" (older plans)

# same rule as daily_plan.brand_for_offer_id / daily_price_update.brand_of (kept local: no heavy imports)
MS_FAMILY_PREFIXES = ("MS-", "MAR-", "MARK-", "SML-", "MARKS-")
HM_RE = re.compile(r"^(?:\d+-)?HM\d*-")
OYSHO_RE = re.compile(r"^OYSH?-")     # daily_price_update.OYSHO_RE (task #462)


def brand_of(offer_id):
    oid = offer_id or ""
    if oid.startswith(MS_FAMILY_PREFIXES):
        return "M&S"
    if HM_RE.match(oid):
        return "H&M"
    if OYSHO_RE.match(oid):
        return "Oysho"
    return "Other"


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def limit_class(action_price, min_price, tol=LIMIT_TOLERANCE_USD):
    """'campaign_at_limit' / 'campaign_above_limit' / 'campaign_below_limit' (within tol USD of min_price = at),
    'campaign_no_limit' (no min_price on Ozon), or None without a usable action price. Pure."""
    a = _num(action_price)
    if a is None:
        return None
    m = _num(min_price)
    if m is None:
        return "campaign_no_limit"
    if a < m - tol:
        return "campaign_below_limit"
    if a <= m + tol:
        return "campaign_at_limit"
    return "campaign_above_limit"


def _stage(*sources):
    """The first int stage among the given dicts' "stage", clamped to 0..3; 0 when none has one. Pure."""
    for s in sources:
        if not isinstance(s, dict) or s.get("stage") is None:
            continue
        try:
            return min(max(int(s.get("stage")), 0), len(LADDER_STAGE_ROWS) - 1)
        except (TypeError, ValueError):
            continue
    return 0


def price_row(plan_offers, pl, entry):
    """The "Prices today" row of one M&S / H&M / Oysho offer. Pure.
    plan_offers: price_plan.json's offers (None = no plan); pl: the offer's plan row (None = not in the plan);
    entry: its price_ladder_state.json entry (or None)."""
    entry = entry if isinstance(entry, dict) else None
    if plan_offers is None:                                   # no plan: the ladder entry decides
        if entry is None:
            return "not_priced"
        stage = _stage(entry)
        if entry.get("on_elastic"):
            return ELASTIC_STEP_ROWS[min(stage, len(ELASTIC_STEP_ROWS) - 1)]
        return LADDER_STAGE_ROWS[stage]
    if not isinstance(pl, dict):
        return "not_priced"
    kind = pl.get("kind")
    if kind == "step":
        return ELASTIC_STEP_ROWS[min(_stage(pl, entry), len(ELASTIC_STEP_ROWS) - 1)]
    if kind in ELASTIC_KIND_ROW:
        return ELASTIC_KIND_ROW[kind]
    return LADDER_STAGE_ROWS[_stage(pl, entry)]              # not_eligible, or an older plan's shallow / none


def build(live, ladder, enrolled, now=None, plan=None, elastic_enrolled=None):
    """The saved document. Pure.
    live: offer_id -> {"product_id", "min_price"} for every live offer.
    ladder: price_ladder_state.json (offer_id -> entry with "stage", "on_elastic").
    enrolled: product_id -> lowest action_price over the active campaigns other than Elastic Boosting.
    plan: price_plan.json (offers with "kind" / "stage") or None.
    elastic_enrolled: product_ids in Elastic Boosting (only for the summary's in_campaign)."""
    counts = {k: {b: 0 for b in BRANDS} for k, _, _ in ROWS}
    ladder = ladder if isinstance(ladder, dict) else {}
    plan_offers = None
    if isinstance(plan, dict):
        plan_offers = plan.get("offers") if isinstance(plan.get("offers"), dict) else {}
    elastic_enrolled = set(elastic_enrolled or ())
    on_ladder = in_campaign = in_other = no_limit = 0
    for oid, info in live.items():
        b = brand_of(oid)
        if b in LADDER_BRANDS:
            key = price_row(plan_offers, (plan_offers or {}).get(oid), ladder.get(oid))
            counts[key][b] += 1
            if key != "not_priced":
                on_ladder += 1
        pid = info.get("product_id")
        if pid in enrolled:
            in_other += 1
            cls = limit_class(enrolled[pid], info.get("min_price"))
            if cls == "campaign_no_limit":
                no_limit += 1
            elif cls:
                counts[cls][b] += 1
        if pid in enrolled or pid in elastic_enrolled:
            in_campaign += 1
    for group, parts in ROW_GROUPS.items():
        counts[group] = {b: sum(counts[p][b] for p in parts) for b in BRANDS}
    rows = []
    for key, label, level in ROWS:
        cells = dict(counts[key])
        if key in PRICED_GROUPS or key in ROW_GROUPS["ladder"] or key in ROW_GROUPS["elastic"]:
            cells["Other"] = None       # never priced by the price job
        rows.append({"key": key, "label": label, "level": level, **cells})
    live_by_brand = {b: 0 for b in BRANDS}
    for oid in live:
        live_by_brand[brand_of(oid)] += 1
    return {"built_at": (now or datetime.now()).astimezone().isoformat(timespec="seconds"),
            "rows": rows, "live": live_by_brand, "on_ladder": on_ladder, "in_campaign": in_campaign,
            "in_other_campaign": in_other, "campaign_no_limit": no_limit,
            "plan_date": plan.get("date") if isinstance(plan, dict) else None}


def lowest_action_prices(campaign_products):
    """product_id -> lowest action_price over the given campaigns' enrolled products. Pure."""
    out = {}
    for p in campaign_products:
        pid, a = p.get("id"), _num(p.get("action_price"))
        if pid is None or a is None:
            continue
        if pid not in out or a < out[pid]:
            out[pid] = a
    return out


def live_from_prices(items):
    """offer_id -> {product_id, min_price, price} from /v5/product/info/prices items. Pure."""
    out = {}
    for it in items:
        oid = it.get("offer_id")
        if not oid:
            continue
        p = it.get("price") or {}
        out[oid] = {"product_id": it.get("product_id"), "min_price": p.get("min_price"), "price": p.get("price")}
    return out


def boost_row(boost):
    """el_boost_55 / el_boost_25_54 / el_boost_under_25 for Ozon's current_boost (%). Pure."""
    try:
        b = float(boost)
    except (TypeError, ValueError):
        b = 0.0
    return "el_boost_55" if b >= 54.95 else "el_boost_25_54" if b >= 25 else "el_boost_under_25"


def in_row(pl):
    """The "in the campaign" row of one price_plan.json row (or None). Pure."""
    pl = pl if isinstance(pl, dict) else {}
    if pl.get("kind") == "step":
        try:
            stage = int(pl.get("stage") or 0)
        except (TypeError, ValueError):
            stage = 0
        return STEP_ROWS[min(max(stage, 0), len(STEP_ROWS) - 1)]
    return IN_KIND_ROW.get(pl.get("kind"), "el_in_kept")


def elastic_counts(live, camp, plan, stock):
    """Elastic Boosting summary: row key -> {brand: offers} for every key of CAMPAIGN_ROWS. Pure.
    live: offer_id -> {product_id, price}; camp: product_id -> elastic_campaign.read_campaign record
    (enrolled, shallow = Ozon's max campaign price, boost); plan: price_plan.json (offers with "kind",
    not_priced) or None; stock: offer_id -> units, for offers not in the campaign (missing = 0)."""
    counts = {k: {b: 0 for b in BRANDS} for k, _, _ in CAMPAIGN_ROWS}
    plan = plan if isinstance(plan, dict) else {}
    offers = plan.get("offers") if isinstance(plan.get("offers"), dict) else {}
    not_priced = set()
    for ids in (plan.get("not_priced") or {}).values():
        not_priced.update(ids if isinstance(ids, list) else [])
    for oid, info in live.items():
        b = brand_of(oid)
        rec = camp.get(info.get("product_id")) or {}
        pl = offers.get(oid) if isinstance(offers.get(oid), dict) else None
        if rec.get("enrolled"):
            counts["el_in"][b] += 1
            counts[in_row(pl)][b] += 1
            counts["el_boost"][b] += 1
            counts[boost_row(rec.get("boost"))][b] += 1
            continue
        counts["el_out"][b] += 1
        if oid in not_priced or (offers and pl is None):
            key = "el_out_not_priced"
        elif (pl or {}).get("kind") in OUT_FLOOR_KINDS:
            key = "el_out_floor"
        elif rec:                                   # a candidate: Ozon offers it, it is not in
            price, top = _num(info.get("price")), _num(rec.get("shallow"))
            key = "el_out_above" if price and top and price > top + 0.005 else "el_out_in_range"
        elif not (stock or {}).get(oid):
            key = "el_out_no_stock"
        else:
            key = "el_out_not_offered"
        counts[key][b] += 1
    return counts


def campaign_rows(counts, others, live):
    """The tab's campaign table: CAMPAIGN_ROWS with counts (an empty list without an Elastic Boosting campaign),
    then per other campaign "<title>: in the campaign" / "offered, not in". Pure.
    others: [{"id", "title", "enrolled": {product_id, ...}, "candidates": {product_id, ...}}]."""
    rows = []
    if counts:
        for key, label, level in CAMPAIGN_ROWS:
            rows.append({"key": key, "label": label, "level": level, **{b: counts[key][b] for b in BRANDS}})
    by_pid = {}
    for oid, info in live.items():
        by_pid.setdefault(info.get("product_id"), []).append(brand_of(oid))
    for c in others:
        n_in = {b: 0 for b in BRANDS}
        n_off = {b: 0 for b in BRANDS}
        for pid, brands in by_pid.items():
            target = n_in if pid in c["enrolled"] else n_off if pid in c["candidates"] else None
            if target is not None:
                for b in brands:
                    target[b] += 1
        title = str(c.get("title") or c.get("id"))
        rows.append({"key": f"c{c['id']}_in", "label": f"{title}: in the campaign", "level": 0, **n_in})
        rows.append({"key": f"c{c['id']}_offered", "label": "offered, not in", "level": 1, **n_off})
    return rows


# ---------- the tab's two short tables (task #430), built from the saved campaign_rows ----------
EL_OUT_PARTS = ("el_out_not_priced", "el_out_floor", "el_out_above", "el_out_in_range", "el_out_no_stock",
                "el_out_not_offered")
EL_IN_FOLD = (   # (key, label, the el_in_* rows summed)
    ("in_step", "at 2.4x / 2.3x / 2.2x step", ("el_in_step_24", "el_in_step_23", "el_in_step_22")),
    ("in_deep", "at Ozon's 55% price", ("el_in_deep",)),
    ("in_other", "other price (2.2x floor, ladder, earlier)", ("el_in_floor", "el_in_own", "el_in_kept")),
)
EL_BOOST_PARTS = ("el_boost_55", "el_boost_25_54", "el_boost_under_25")
NO_CAMPAIGN_DATA = "No campaign summary yet: click Refresh."


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _campaign_rows(doc):
    rows = doc.get("campaign_rows") if isinstance(doc, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _other_campaigns(rows):
    """[(title, in_row, offered_row)] for every campaign other than Elastic Boosting (keys c<id>_in /
    c<id>_offered). Pure."""
    out, by = [], {r.get("key"): r for r in rows}
    for r in rows:
        key = str(r.get("key") or "")
        if key.startswith("c") and key.endswith("_in"):
            label = str(r.get("label") or key)
            title = label[:-len(": in the campaign")] if label.endswith(": in the campaign") else label
            out.append((title, r, by.get(key[:-3] + "_offered")))
    return out


def not_in_campaign_rows(doc):
    """The tab's first table, 'Products not in campaigns': the Elastic Boosting 'not in' total (bold) and its
    reasons, then one '<title>: offered, not in' row per other active campaign. Rows {key, label, level, M&S,
    H&M, Oysho, Other}; [] on an old / empty / broken doc (the tab then says 'click Refresh'). Pure, never raises."""
    try:
        rows = _campaign_rows(doc)
        by = {r.get("key"): r for r in rows}
        out = []
        if "el_out" in by:
            label = {k: lab for k, lab, _ in CAMPAIGN_ROWS}
            out.append({"key": "el_out", "label": "Not in Elastic Boosting (total)", "level": 0,
                        **{b: _int(by["el_out"].get(b)) for b in BRANDS}})
            for k in EL_OUT_PARTS:
                r = by.get(k) or {}
                out.append({"key": k, "label": str(r.get("label") or label[k]), "level": 1,
                            **{b: _int(r.get(b)) for b in BRANDS}})
        for title, _, off in _other_campaigns(rows):
            off = off or {}
            out.append({"key": str(off.get("key") or title), "label": f"{title}: offered, not in", "level": 0,
                        **{b: _int(off.get(b)) for b in BRANDS}})
        return out
    except Exception:
        return []


def elastic_summary_rows(doc):
    """The tab's short 'Elastic Boosting' table (at most 6 rows): in the campaign (bold), by price folded into
    3 rows (step / Ozon's 55% / other), the boost Ozon gives now on one row ("55% / 25-54% / under 25%" as
    'a / b / c' text per brand), then not in the campaign (bold; the reasons are in the table above).
    [] without an Elastic Boosting summary or on a broken doc. Pure, never raises."""
    try:
        by = {r.get("key"): r for r in _campaign_rows(doc)}
        if "el_in" not in by or "el_out" not in by:
            return []

        def n(key, b):
            return _int((by.get(key) or {}).get(b))

        out = [{"key": "el_in", "label": "In the campaign", "level": 0, **{b: n("el_in", b) for b in BRANDS}}]
        for key, label, parts in EL_IN_FOLD:
            out.append({"key": key, "label": label, "level": 1, **{b: sum(n(k, b) for k in parts) for b in BRANDS}})
        out.append({"key": "boost", "label": "boost now: 55% / 25-54% / under 25%", "level": 1,
                    "parts": {b: [n(k, b) for k in EL_BOOST_PARTS] for b in BRANDS},
                    **{b: " / ".join(f"{n(k, b):,}" for k in EL_BOOST_PARTS) for b in BRANDS}})
        out.append({"key": "el_out", "label": "Not in the campaign (reasons above)", "level": 0,
                    **{b: n("el_out", b) for b in BRANDS}})
        return out
    except Exception:
        return []


def other_campaign_in_rows(doc):
    """One '<title>: in the campaign' row per other active campaign (bold). Pure, never raises."""
    try:
        return [{"key": str(r.get("key")), "label": f"{title}: in the campaign", "level": 0,
                 **{b: _int(r.get(b)) for b in BRANDS}} for title, r, _ in _other_campaigns(_campaign_rows(doc))]
    except Exception:
        return []


def read_plan(path=PLAN_FILE):
    """price_plan.json, or None when missing / unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def read_ozon():
    """(live, enrolled, campaigns, summary) from Ozon, read-only. enrolled = product_id -> lowest action_price
    over the active campaigns OTHER than Elastic Boosting (the limit rows). summary = {"elastic": {id, title,
    quarantined} or None, "camp": Elastic Boosting records, "others": other campaigns' product ids, "stock":
    units of the live offers not in Elastic Boosting}."""
    import elastic_campaign as ec
    from check_auto_added_campaign_products import list_enrolled_products
    from enroll_campaigns import list_active_campaigns, list_candidates
    from margin_pricing import get_real_stock
    from ozon_client import call
    from set_margin_floor_prices import fetch_all_prices
    live = live_from_prices(fetch_all_prices())
    active = list_active_campaigns()
    el = ec.pick_campaign(active)
    products, campaigns, others, camp = [], [], [], {}
    for c in active:
        if el and c["id"] == el["id"]:
            camp = ec.read_campaign(call, c["id"])       # v2: boost and Ozon's range per product
            rows = [{"id": pid, "action_price": r.get("action_price")} for pid, r in camp.items() if r["enrolled"]]
        else:
            rows = list_enrolled_products(c["id"])
            others.append({"id": c["id"], "title": c.get("title"), "enrolled": {p.get("id") for p in rows},
                           "candidates": {p.get("id") for p in list_candidates(c["id"])}})
            products.extend(rows)                        # the limit rows: campaigns other than Elastic Boosting
        campaigns.append({"id": c["id"], "title": c.get("title"), "enrolled": len(rows)})
    stock = {}
    if el:
        out = [oid for oid, info in live.items() if not (camp.get(info.get("product_id")) or {}).get("enrolled")]
        stock = get_real_stock(out)
    elastic = ({"id": el["id"], "title": el.get("title"),
                "quarantined": sum(1 for r in camp.values() if r["enrolled"] and r.get("quarantined"))}
               if el else None)
    return live, lowest_action_prices(products), campaigns, {"elastic": elastic, "camp": camp,
                                                             "others": others, "stock": stock}


def save(doc, path=OUT_FILE):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load(path=OUT_FILE):
    """The saved document, or None when missing / unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) and isinstance(doc.get("rows"), list) else None
    except (OSError, ValueError):
        return None


def table_text(doc):
    """The "Prices today" table as text: parts indented, '-' for None."""
    rows = doc.get("rows") or []
    labels = [("    " if r.get("level") else "") + str(r.get("label") or r.get("key") or "") for r in rows]
    w = max([len(x) for x in labels] + [len("Price")]) + 2
    lines = [f"{'Price':<{w}}" + "".join(f"{b:>9}" for b in BRANDS)]
    for label, r in zip(labels, rows):
        lines.append(f"{label:<{w}}" + "".join(
            f"{'-' if r.get(b) is None else format(r[b], ','):>9}" for b in BRANDS))
    return "\n".join(lines)


def campaign_table_text(doc):
    """The campaign summary as text ('' when the document has none)."""
    rows = doc.get("campaign_rows") or []
    if not rows:
        return ""
    labels = [("    " if r.get("level") else "") + str(r.get("label")) for r in rows]
    w = max(len(x) for x in labels) + 2
    lines = [f"{'Campaign':<{w}}" + "".join(f"{b:>9}" for b in BRANDS)]
    for label, r in zip(labels, rows):
        lines.append(f"{label:<{w}}" + "".join(f"{int(r.get(b) or 0):>9,}" for b in BRANDS))
    el = doc.get("elastic") or {}
    if el:
        lines.append(f"Elastic Boosting {el.get('id')}: price plan of {el.get('plan_date') or 'none'}; "
                     f"{int(el.get('quarantined') or 0):,} in it under Ozon's price review (quarantine)")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--print", action="store_true", help="print the saved table only (no Ozon call)")
    args = ap.parse_args(argv)
    if args.print:
        doc = load()
        if not doc:
            print("No price_management.json yet.")
            return 1
    else:
        try:
            with open(LADDER_FILE, encoding="utf-8") as f:
                ladder = json.load(f)
        except (OSError, ValueError) as e:
            print(f"Cannot read {LADDER_FILE}: {e}")
            return 1
        try:
            live, enrolled, campaigns, summary = read_ozon()
        except Exception as e:  # one line, no traceback: it runs inside the 05:00 price log (log-price)
            print(f"Price management not refreshed: Ozon read failed ({type(e).__name__}: {e})"[:400])
            return 1
        if not live:
            print("Ozon returned no live offers; price_management.json left unchanged.")
            return 1
        plan = read_plan()
        camp = summary.get("camp") or {}
        doc = build(live, ladder, enrolled, plan=plan,
                    elastic_enrolled={pid for pid, r in camp.items() if (r or {}).get("enrolled")})
        doc["campaigns"] = campaigns
        el = summary.get("elastic")
        counts = elastic_counts(live, camp, plan, summary.get("stock")) if el else None
        doc["campaign_rows"] = campaign_rows(counts, summary.get("others") or [], live)
        if el:
            doc["elastic"] = {**el, "plan_date": (plan or {}).get("date")}
        save(doc)
    print(table_text(doc))
    if doc.get("campaign_rows"):
        print()
        print(campaign_table_text(doc))
    print(f"Live {sum((doc.get('live') or {}).values()):,} offers, priced on the ladder or Elastic "
          f"{doc.get('on_ladder', 0):,}, in a campaign {doc.get('in_campaign', 0):,} (another campaign than "
          f"Elastic Boosting {doc.get('in_other_campaign', 0):,}); price plan of {doc.get('plan_date') or 'none'}; "
          f"built {doc.get('built_at')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
