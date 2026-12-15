"""
Price Management data for the Ozon Sales app's "Price Management" tab (owner 2026-12-15).

One table: how many live offers sit on each step of the markdown ladder (daily_price_update.py)
and how many are in an Ozon campaign at a price above / at / below their limit, per brand
(M&S, H&M, Other):

    Price step                                    M&S    H&M    Other
    4x (newly added)                              ...    ...    -      ladder stage 0
    3x (14-21 days unsold)                        ...    ...    -      ladder stage 1
    2.7x (21-28 days unsold)                      ...    ...    -      ladder stage 2
    2.43x (28+ days unsold)                       ...    ...    -      ladder stage 3
    On sale at campaign price (limit to 2.7x)     ...    ...    ...    min_price < lowest action_price <= 2.7 x cost
    (an offer whose lowest campaign price is above 2.7 x cost is in no row: owner 2026-12-15 removed that row;
     the summary's in_campaign still counts it, campaign_above_2_7x keeps the number)
    On sale at limit price                        ...    ...    ...    lowest action_price = min_price
    On sale below limit price                     ...    ...    ...    lowest action_price < min_price

Days are calendar days in stock without an order at that step: 14 at 4x, 7 at 3x, 7 at 2.7x
(daily_price_update.STEP_DAYS_BY_STAGE, owner 2026-12-15), so "14-21" etc. assume no sale and no
sold-out days. "Other" (no M&S / H&M offer_id prefix) is never on the ladder: "-".

Counts are offers (one per size), live = in Ozon's /v5/product/info/prices list (not archived).
An offer in several campaigns counts once, by its LOWEST action_price (what the buyer pays).
"Limit" = the offer's min_price on Ozon (cost / 0.48, sent every morning by the price job);
"at" = within LIMIT_TOLERANCE_USD of it. Cost = min_price x 0.48, so 2.7x cost = min_price x 1.296.
An offer with no min_price on Ozon can't be placed: counted in "campaign_no_limit" (summary only).

Read-only toward Ozon: /v5/product/info/prices (paged), GET /v1/actions, /v1/actions/products.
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
    ("stage_0", "4x (newly added)", 0),
    ("stage_1", "3x (14-21 days unsold)", 1),
    ("stage_2", "2.7x (21-28 days unsold)", 2),
    ("stage_3", "2.43x (28+ days unsold)", 3),
    ("campaign_limit_to_2_7x", "On sale at campaign price (between limit and 2.7x)", None),
    ("campaign_at_limit", "On sale at limit price", None),
    ("campaign_below_limit", "On sale below limit price", None),
)
LADDER_BRANDS = ("M&S", "H&M")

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
    """offer_id -> {product_id, min_price} from /v5/product/info/prices items. Pure."""
    out = {}
    for it in items:
        oid = it.get("offer_id")
        if not oid:
            continue
        out[oid] = {"product_id": it.get("product_id"), "min_price": (it.get("price") or {}).get("min_price")}
    return out


def read_ozon():
    """(live, enrolled, campaigns) from Ozon, read-only."""
    from check_auto_added_campaign_products import list_enrolled_products
    from enroll_campaigns import list_active_campaigns
    from set_margin_floor_prices import fetch_all_prices
    live = live_from_prices(fetch_all_prices())
    products, campaigns = [], []
    for c in list_active_campaigns():
        rows = list_enrolled_products(c["id"])
        products.extend(rows)
        campaigns.append({"id": c["id"], "title": c.get("title"), "enrolled": len(rows)})
    return live, lowest_action_prices(products), campaigns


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
            live, enrolled, campaigns = read_ozon()
        except Exception as e:  # one line, no traceback: it runs inside the 05:00 price log (log-price)
            print(f"Price management not refreshed: Ozon read failed ({type(e).__name__}: {e})"[:400])
            return 1
        if not live:
            print("Ozon returned no live offers; price_management.json left unchanged.")
            return 1
        doc = build(live, ladder, enrolled)
        doc["campaigns"] = campaigns
        save(doc)
    print(table_text(doc))
    print(f"Live {sum(doc['live'].values()):,} offers, on the ladder {doc['on_ladder']:,}, "
          f"in a campaign {doc['in_campaign']:,}; built {doc['built_at']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
