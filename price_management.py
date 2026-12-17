"""
Price Management data for the Ozon Sales app's "Price Management" tab (owner 2026-12-15).

One table: how many live offers sit on each step of the markdown ladder (daily_price_update.py)
and how many are in an Ozon campaign at a price above / at / below their limit, per brand
(M&S, H&M, Other):

    Price step                                    M&S    H&M    Other
    Step 1: 4x, on Elastic 2.4x (0-7 days unsold) ...    ...    -      ladder stage 0
    Step 2: 3x, on Elastic 2.3x                   ...    ...    -      ladder stage 1
    Step 3: 2.7x, on Elastic 2.2x                 ...    ...    -      ladder stage 2
    Step 4: 2.5x, on Elastic 2.2x                 ...    ...    -      ladder stage 3
    On sale at campaign price (limit to 2.7x)     ...    ...    ...    min_price < lowest action_price <= 2.7 x cost
    (an offer whose lowest campaign price is above 2.7 x cost is in no row: owner 2026-12-15 removed that row;
     the summary's in_campaign still counts it, campaign_above_2_7x keeps the number)
    On sale at limit price                        ...    ...    ...    lowest action_price = min_price
    On sale below limit price                     ...    ...    ...    lowest action_price < min_price

Days are calendar days in stock without an order at that step (owner 2026-12-17): 7 at step 1, 5 at step 2,
5 at step 3 (daily_price_update.STEP_DAYS_BY_STAGE); on Elastic Boosting 7, 7, 5
(ELASTIC_STEP_DAYS_BY_STAGE), so the day ranges assume no sale and no sold-out days. A step's row counts
every offer at that step, with or without Elastic Boosting. "Other" (no M&S / H&M offer_id prefix) is never
on the ladder: "-".

Counts are offers (one per size), live = in Ozon's /v5/product/info/prices list (not archived).
An offer in several campaigns counts once, by its LOWEST action_price (what the buyer pays).
"Limit" = the offer's min_price on Ozon (cost / 0.48, sent every morning by the price job);
"at" = within LIMIT_TOLERANCE_USD of it. Cost = min_price x 0.48, so 2.7x cost = min_price x 1.296.
An offer with no min_price on Ozon can't be placed: counted in "campaign_no_limit" (summary only).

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
BRANDS = ("M&S", "H&M", "Other")
LIMIT_TOLERANCE_USD = 0.01
FLOOR_RATIO = 0.48      # min_price = cost / 0.48 (daily_price_update.FLOOR_RATIO)
CAMPAIGN_TOP_MULTIPLE = 2.7   # owner 2026-12-15: "between limit and 2.7x" (x cost)
MAX_AGE_HOURS = 26      # the app refreshes on open past this; the health check fails past it

# key, label, ladder stage (None = campaign row)
ROWS = (
    ("stage_0", "Step 1: 4x, on Elastic 2.4x (0-7 days unsold)", 0),
    ("stage_1", "Step 2: 3x, on Elastic 2.3x (7-12 days; Elastic 7-14)", 1),
    ("stage_2", "Step 3: 2.7x, on Elastic 2.2x (12-17 days; Elastic 14+)", 2),
    ("stage_3", "Step 4: 2.5x, on Elastic 2.2x (17+ days unsold)", 3),
    ("campaign_limit_to_2_7x", "On sale at campaign price (between limit and 2.7x)", None),
    ("campaign_at_limit", "On sale at limit price", None),
    ("campaign_below_limit", "On sale below limit price", None),
)
LADDER_BRANDS = ("M&S", "H&M")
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
    ("el_out_not_priced", "not priced by the price job (H&M cost missing or old, never created, ...)", 1),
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


def brand_of(offer_id):
    oid = offer_id or ""
    if oid.startswith(MS_FAMILY_PREFIXES):
        return "M&S"
    if HM_RE.match(oid):
        return "H&M"
    return "Other"


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def campaign_class(action_price, min_price, tol=LIMIT_TOLERANCE_USD):
    """'campaign_limit_to_2_7x' / 'campaign_above_2_7x' / 'campaign_at_limit' / 'campaign_below_limit',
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
    top = m * FLOOR_RATIO * CAMPAIGN_TOP_MULTIPLE      # 2.7 x cost
    return "campaign_limit_to_2_7x" if a <= top + tol else "campaign_above_2_7x"


def build(live, ladder, enrolled, now=None):
    """The saved document. Pure.
    live: offer_id -> {"product_id", "min_price"} for every live offer.
    ladder: price_ladder_state.json (offer_id -> entry with "stage").
    enrolled: product_id -> lowest action_price over the active campaigns."""
    counts = {k: {b: 0 for b in BRANDS} for k, _, _ in ROWS}
    on_ladder = 0
    in_campaign = 0
    no_limit = 0
    above_top = 0
    for oid, info in live.items():
        b = brand_of(oid)
        e = ladder.get(oid)
        if isinstance(e, dict) and b in LADDER_BRANDS:
            try:
                stage = int(e.get("stage", 0))
            except (TypeError, ValueError):
                stage = None
            if stage in (0, 1, 2, 3):
                counts[f"stage_{stage}"][b] += 1
                on_ladder += 1
        pid = info.get("product_id")
        if pid in enrolled:
            cls = campaign_class(enrolled[pid], info.get("min_price"))
            if cls == "campaign_no_limit":
                no_limit += 1
                in_campaign += 1
            elif cls == "campaign_above_2_7x":
                above_top += 1
                in_campaign += 1
            elif cls:
                counts[cls][b] += 1
                in_campaign += 1
    rows = []
    for key, label, stage in ROWS:
        cells = dict(counts[key])
        if stage is not None:
            cells["Other"] = None       # never on the ladder
        rows.append({"key": key, "label": label, **cells})
    live_by_brand = {b: 0 for b in BRANDS}
    for oid in live:
        live_by_brand[brand_of(oid)] += 1
    return {"built_at": (now or datetime.now()).astimezone().isoformat(timespec="seconds"),
            "rows": rows, "live": live_by_brand, "on_ladder": on_ladder, "in_campaign": in_campaign,
            "campaign_no_limit": no_limit, "campaign_above_2_7x": above_top}


def lowest_action_prices(campaign_products):
    """product_id -> lowest action_price over every campaign's enrolled products. Pure."""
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


def read_plan(path=PLAN_FILE):
    """price_plan.json, or None when missing / unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def read_ozon():
    """(live, enrolled, campaigns, summary) from Ozon, read-only. summary = {"elastic": {id, title, quarantined}
    or None, "camp": Elastic Boosting records, "others": other campaigns' product ids, "stock": units of the
    live offers not in Elastic Boosting}."""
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
        products.extend(rows)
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
    w = max(len(label) for _, label, _ in ROWS) + 2
    lines = [f"{'Price step':<{w}}" + "".join(f"{b:>9}" for b in BRANDS)]
    for r in doc["rows"]:
        lines.append(f"{r['label']:<{w}}" + "".join(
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
        doc = build(live, ladder, enrolled)
        doc["campaigns"] = campaigns
        el = summary.get("elastic")
        plan = read_plan() if el else None
        counts = elastic_counts(live, summary.get("camp") or {}, plan, summary.get("stock")) if el else None
        doc["campaign_rows"] = campaign_rows(counts, summary.get("others") or [], live)
        if el:
            doc["elastic"] = {**el, "plan_date": (plan or {}).get("date")}
        save(doc)
    print(table_text(doc))
    if doc.get("campaign_rows"):
        print()
        print(campaign_table_text(doc))
    print(f"Live {sum(doc['live'].values()):,} offers, on the ladder {doc['on_ladder']:,}, "
          f"in a campaign {doc['in_campaign']:,}; built {doc['built_at']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
