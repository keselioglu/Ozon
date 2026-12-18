"""
10am daily business report (business instruction, 2026-09-02): a compact
Products + Sales snapshot, today vs. yesterday, posted to GitHub issue #13.

Row definitions (all confirmed with the business, 2026-09-02):
  Products added                    -- count of new_offer_ids submitted
                                        today via upload_to_ozon.py
                                        (new_items_submitted.json).
  Up to date stocks                 -- of all live products, how many have
                                        a resolvable M&S source URL (so
                                        their stock CAN be kept current by
                                        refresh_live_stock.py) vs. "unknown"
                                        (no source URL at all, stock can
                                        never be verified/refreshed).
  Product adding limit left         -- live daily_create quota remaining
                                        (upload_to_ozon.check_quota()).
  Products in campaigns             -- total enrolled (any campaign) vs.
                                        total live products.
  Live products with cost > 46%     -- from catalog_margin_report.py's
                                        flagged_count (catalog-wide, in
                                        stock, campaign or not).
  Average cost % of products in
    campaigns                       -- mean M&S-cost ratio across every
                                        currently-enrolled product with a
                                        resolvable M&S price.
  Total products sold / revenue     -- WHOLE ACCOUNT (business decision,
                                        2026-09-02: not scoped to M&S only),
                                        rolling 24h windows: "today" = last
                                        24h as of now, "yesterday" = the
                                        24h before that (business decision,
                                        2026-09-02, since a 10am run only
                                        has ~10h of true "today" data).
                                        Cancelled postings excluded
                                        (business decision, 2026-09-02).

                                        IMPORTANT (found live, 2026-09-02):
                                        /v1/analytics/data's "revenue"
                                        metric does NOT reliably convert to
                                        USD -- two different products gave
                                        two different implied conversion
                                        rates (68.96x and 73.20x against
                                        their known USD price), ruling out
                                        a single fixed-rate currency
                                        conversion. Sales data is instead
                                        built from /v4/posting/fbs/list +
                                        /v3/posting/fbo/list with
                                        with.financial_data=True, reading
                                        the TOP-LEVEL products[].price /
                                        currency_code (confirmed USD, and
                                        confirmed to match known product
                                        prices) -- NOT the nested
                                        financial_data.products[].currency_code,
                                        which showed "RUB" on the exact
                                        same numeric value as the top-level
                                        USD price for a real order (i.e.
                                        that nested currency_code appears
                                        to be mislabeled/boilerplate, not a
                                        real RUB amount).
  Average product cost % of
    products sold /
    sold with cost > 46%            -- M&S-PREFIXED sold items ONLY
                                        (business decision, 2026-09-02:
                                        "exclude from cost metrics, note
                                        the gap") -- non-M&S sales (other
                                        brands on this account) have no
                                        cost data and are excluded from
                                        these two rows specifically, with
                                        the excluded count noted.

"Yesterday" column values are NOT recomputed retroactively -- they're read
from this script's OWN stored history (daily_report_history.jsonl), so
"yesterday" always means "what this report said yesterday" (business
decision, 2026-09-02: "store each day's snapshot").

M&S offer_id prefixes recognized: MS-, MAR-, MARK-, SML-, MARKS- (same set
refresh_live_stock.py covers).

Scheduled via Windows Task Scheduler at 10:00am (separate from the
4am/5am/6am daily_run.py schedule) -- NOT wired into daily_run.py itself,
since this reads/summarizes state rather than acting on it.

Telegram summary (task #51): after the GitHub post, main() also sends a short
plain-text message (build_telegram_text(), ~10 lines) via
telegram_notify.send_telegram(): whether the 4am daily_run.py finished (read
from daily_run_status.json, see load_run_status()), which steps failed or
timed out, new offers vs. the daily plan, the content summary, and a few
snapshot numbers. If the metric gathering crashes, a minimal "Daily report
failed: <ExceptionType>" message (plus the run status lines) is still sent
and the exception is re-raised. Without TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID
in .env, send_telegram() just logs "Telegram not sent: not configured".
Overview metrics (task #92): gather_report() also writes overview_metrics.json
(gitignored, written atomically by write_overview_metrics(), right after the
metrics are computed and before the GitHub post, so a gh failure doesn't lose
it) for the Ozon Sales app's Overview tab. A failure here never stops the
report. Shape:
  {"version": 1, "built_at": <ISO local time>,
   "campaigns": {live_skus (distinct enrolled product ids), ratio_count,
                 avg_ratio_pct, min_ratio_pct, max_ratio_pct,
                 lowest_margin {M&S, H&M: <margin entry> | null} | null},
   "sales": {window_from, window_to, revenue_usd, orders, units, skus,
             avg_ms_cost_pct, warehouse_pct {small, regular, unknown},
             brand_pct {M&S, H&M, Other}, top_category {label, units} | null,
             non_usd_skipped, window_hours (48),
             max_cost_pct {pct, offer_id, brand} | null,
             campaign_units_pct | null} | null,
   "lowest_margin": {live_prices_built, ratio_count {M&S: n, H&M: n},
                     brands {M&S, H&M: <margin entry> | null}} | null}
  <margin entry> = {offer_id, ratio_pct (cost / price %, 0.1), cost_usd,
                    price_usd (both 0.01)}
Campaign ratios = M&S cost (TRY->USD) / action_price via compute_ratio_pct;
products with no M&S cost count in live_skus only.
Lowest margin (task #237) = per brand, the offer with the HIGHEST cost / sale
price ratio (ties: the smallest offer_id); "Other" has no cost source and is
left out. Costs: M&S from price_history.jsonl (load_ms_prices), H&M from
hm_price_history.jsonl (load_hm_costs), converted with the same USD/TRY rate.
campaigns.lowest_margin uses each enrolled entry's action_price (avg/min/max
stay M&S-only, unchanged); the top-level lowest_margin covers the whole live
catalog with Ozon's price.price from catalog_live_prices.json (a local file
that catalog_status.py writes earlier in the same Overview refresh, so no new
Ozon call). A missing/corrupt price file gives lowest_margin null.
The sales window is 48 h (task #427): now - 48h until now, sent to the posting
APIs in UTC (sales_window_48h(); sales_window_34h / get_sales_34h are aliases
kept for old callers). summarize_sales() applies the same
rules as get_sales_window() (cancelled postings and non-USD items excluded,
avg_ms_cost_pct M&S-only and quantity-weighted). orders = non-cancelled
postings with at least one counted USD item; skus = distinct offer_ids sold.
Splits are by units: warehouse from the FBS posting's
delivery_method.warehouse_id when it is the small/regular warehouse, else
warehouse_assignments.json, else unknown; brand via
daily_plan.brand_for_offer_id(); category via products.csv article code ->
daily_plan label ("Unknown" if unresolved, only picked as top when nothing
else sold). Unknown values are null; splits are 0% when nothing sold.
max_cost_pct (task #427) = the HIGHEST cost / sale price % among the sold
units with a cost (M&S cost from price_history, H&M from hm_price_history,
same USD/TRY rate), with its offer_id and brand; null when none has a cost.
campaign_units_pct = % of counted units whose offer_id is enrolled in an
active campaign at refresh time (get_campaign_metrics()'s
.enrolled_offer_ids, never written to the JSON); null when unknown. The
24h snapshot, markdown, Telegram text and daily_report_history.jsonl are
unchanged.
`python daily_report.py --overview-metrics-only` (task #231, run by
overview_refresh.py) writes only overview_metrics.json via
refresh_overview_metrics(): no GitHub post, no Telegram, no history line.
"""
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import shutil
import subprocess
from collections import Counter
from pathlib import Path

import telegram_notify
from check_auto_added_campaign_products import list_enrolled_products
from enroll_campaigns import list_active_campaigns
from margin_pricing import (HM_PRICE_HISTORY_FILE, compute_ratio_pct, fetch_usd_try_rate,
                            load_hm_costs, load_ms_prices, qualifies)
from ozon_client import call
from refresh_live_stock import fetch_live_offer_ids_matching, load_legacy_url_map, load_pipeline_url_map
from upload_to_ozon import check_quota
from warehouse_routing import REGULAR_WAREHOUSE_ID, SMALL_WAREHOUSE_ID, load_warehouse_assignments

HISTORY_FILE = "daily_report_history.jsonl"
NEW_ITEMS_LOG = "new_items_submitted.json"
CATALOG_MARGIN_FILE = "catalog_margin_risk_today.json"
# Written by daily_run.py (write_run_status()), dated with daily_run's LOCAL date.
OVERVIEW_METRICS_FILE = "overview_metrics.json"
OVERVIEW_METRICS_VERSION = 1
# Written by catalog_status.py ({"built", "count", "prices": {offer_id: USD}}); read locally only.
LIVE_PRICES_FILE = "catalog_live_prices.json"
# Brands with a cost source; "Other" has none, so it gets no lowest-margin entry.
MARGIN_BRANDS = ("M&S", "H&M")
RUN_STATUS_FILE = Path(__file__).resolve().parent / "daily_run_status.json"
TELEGRAM_MAX_PROBLEMS = 5

REPORT_REPO = "keselioglu/Ozon"
REPORT_ISSUE = 13
GH_EXE = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"

MS_PREFIXES = ("MS-", "MAR-", "MARK-", "SML-", "MARKS-")

# Postings in these statuses were never actually fulfilled -- excluded from
# "sold" (business decision, 2026-09-02: "exclude cancelled").
CANCELLED_STATUSES = {"cancelled"}


def is_ms_offer_id(offer_id):
    return bool(offer_id) and offer_id.startswith(MS_PREFIXES)


def get_products_added_today():
    try:
        with open(NEW_ITEMS_LOG, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return 0
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if data.get("date") != today:
        return 0
    return len(data.get("new_offer_ids", []))


def get_stock_freshness():
    """(up_to_date_count, unknown_count, total_live) -- up_to_date means a
    resolvable M&S source URL exists (refreshable), unknown means it
    doesn't (can never be verified)."""
    cursor = ""
    total_live = 0
    all_offer_ids = []
    while True:
        params = {"filter": {}, "limit": 1000}
        if cursor:
            params["last_id"] = cursor
        result = call("/v3/product/list", params)
        page = result.get("result", {})
        items = page.get("items", [])
        total_live += len(items)
        all_offer_ids.extend(item.get("offer_id") for item in items)
        cursor = page.get("last_id")
        if not cursor or not items:
            break

    legacy_map = load_legacy_url_map()
    live_ms_ids = [oid for oid in all_offer_ids if is_ms_offer_id(oid)]
    pipeline_map = load_pipeline_url_map(live_ms_ids)
    url_for_offer_id = {**pipeline_map, **legacy_map}

    known_offer_ids, _ = fetch_live_offer_ids_matching(url_for_offer_id.keys())
    up_to_date = len(known_offer_ids)
    unknown = total_live - up_to_date
    return up_to_date, unknown, total_live


def _real_number(v):
    """True for an int/float that isn't a bool, NaN or inf."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class MarginEntry(dict):
    """margin_entry()'s plain JSON dict, plus the unrounded ratio as .ratio so
    pick_lowest_margin() compares exact values (.ratio is not written out)."""
    ratio = None


def margin_entry(offer_id, cost_try, price_usd, usd_try_rate):
    """{offer_id, ratio_pct, cost_usd, price_usd} for one offer: cost (TRY ->
    USD) / sale price (USD) via compute_ratio_pct. None when offer_id isn't a
    non-empty str, or cost, price or rate isn't a real number > 0 (bool, NaN
    and inf are invalid). Pure, never raises."""
    try:
        if not isinstance(offer_id, str) or not offer_id.strip():
            return None
        if not all(_real_number(v) and v > 0 for v in (cost_try, price_usd, usd_try_rate)):
            return None
        ratio = compute_ratio_pct(cost_try, price_usd, usd_try_rate)
        if not _real_number(ratio):
            return None
        entry = MarginEntry(offer_id=offer_id, ratio_pct=round(ratio, 1),
                            cost_usd=round(cost_try / usd_try_rate, 2),
                            price_usd=round(price_usd, 2))
        entry.ratio = ratio
        return entry
    except Exception:
        return None


def _entry_ratio(entry):
    """The unrounded ratio of a margin entry (ratio_pct for a plain dict), else None."""
    ratio = getattr(entry, "ratio", None)
    if not _real_number(ratio):
        ratio = entry.get("ratio_pct")
    return ratio if _real_number(ratio) else None


def pick_lowest_margin(entries):
    """The entry with the highest unrounded cost/price ratio (the lowest
    margin); ties go to the smallest offer_id. None when there are no usable
    entries. Pure, never raises."""
    try:
        best, best_key = None, None
        for e in entries or ():
            if not isinstance(e, dict) or not isinstance(e.get("offer_id"), str):
                continue
            ratio = _entry_ratio(e)
            if ratio is None:
                continue
            key = (-ratio, e["offer_id"])
            if best_key is None or key < best_key:
                best, best_key = e, key
        return best
    except Exception:
        return None


def _cost_try(value):
    """The TRY cost from a load_ms_prices()/load_hm_costs() value (price_try, url), else None."""
    if isinstance(value, (tuple, list)) and value:
        return value[0]
    return None


def _cost_source(brand, ms_prices, hm_costs):
    """The cost dict for a brand: ms_prices for M&S, hm_costs for H&M, else None."""
    source = ms_prices if brand == "M&S" else hm_costs if brand == "H&M" else None
    return source if isinstance(source, dict) else None


def brand_margin_entry(offer_id, price_usd, usd_try_rate, ms_prices, hm_costs):
    """(brand, margin entry) for one offer priced at price_usd, using the brand's
    cost; (brand, None) when the brand has no cost source or a value is bad."""
    import daily_plan
    if not isinstance(offer_id, str) or not offer_id:
        return None, None
    brand = daily_plan.brand_for_offer_id(offer_id)
    source = _cost_source(brand, ms_prices, hm_costs)
    if source is None:
        return brand, None
    return brand, margin_entry(offer_id, _cost_try(source.get(offer_id)), price_usd, usd_try_rate)


def catalog_lowest_margin(live_prices_doc, ms_prices, hm_costs, usd_try_rate):
    """Lowest-margin offer per brand over the whole live catalog: cost / Ozon's
    price.price from a catalog_live_prices.json doc. None when the doc isn't a
    dict with a dict "prices"; otherwise {live_prices_built, ratio_count
    {M&S, H&M}, brands {M&S, H&M: entry | None}}. Offers of "Other", without a
    cost, or with a bad price/cost are skipped. Pure, never raises."""
    try:
        if not isinstance(live_prices_doc, dict) or not isinstance(live_prices_doc.get("prices"), dict):
            return None
        entries = {b: [] for b in MARGIN_BRANDS}
        for oid, price in live_prices_doc["prices"].items():
            brand, entry = brand_margin_entry(oid, price, usd_try_rate, ms_prices, hm_costs)
            if entry is not None and brand in entries:
                entries[brand].append(entry)
        built = live_prices_doc.get("built")
        return {"live_prices_built": built if isinstance(built, str) else None,
                "ratio_count": {b: len(entries[b]) for b in MARGIN_BRANDS},
                "brands": {b: pick_lowest_margin(entries[b]) for b in MARGIN_BRANDS}}
    except Exception:
        return None


def get_campaign_metrics(usd_try_rate, ms_prices, hm_costs=None):
    """{live_skus, ratio_count, avg_ratio_pct, min_ratio_pct, max_ratio_pct,
    lowest_margin}. live_skus = distinct enrolled product ids across every
    active campaign; the ratios cover enrolled entries whose offer has an M&S
    cost. lowest_margin = {M&S, H&M: margin entry | None}, cost / the enrolled
    entry's action_price (M&S cost from ms_prices, H&M cost from hm_costs).
    The result is a CampaignMetrics dict whose .enrolled_offer_ids (task #427)
    is the set of enrolled offer_ids (not part of the dict, never written)."""
    campaigns = list_active_campaigns()
    enrolled_ids = set()
    all_enrolled = []
    for c in campaigns:
        products = list_enrolled_products(c["id"])
        all_enrolled.extend(products)
        for p in products:
            enrolled_ids.add(p["id"])

    ratios = []
    margin_entries = {b: [] for b in MARGIN_BRANDS}
    enrolled_offer_ids = set()
    if enrolled_ids:
        product_ids = list(enrolled_ids)
        offer_by_pid = {}
        for i in range(0, len(product_ids), 1000):
            batch = product_ids[i:i + 1000]
            info = call("/v3/product/info/list", {"product_id": batch})
            for item in info.get("items", []):
                offer_by_pid[item["id"]] = item.get("offer_id")
        enrolled_offer_ids = {o for o in offer_by_pid.values() if isinstance(o, str) and o}

        for p in all_enrolled:
            offer_id = offer_by_pid.get(p["id"])
            if not offer_id:
                continue
            brand, entry = brand_margin_entry(offer_id, p.get("action_price"), usd_try_rate,
                                              ms_prices, hm_costs)
            if entry is not None and brand in margin_entries:
                margin_entries[brand].append(entry)
            ms_entry = ms_prices.get(offer_id)
            if not ms_entry:
                continue
            ms_price_try, _url = ms_entry
            ratio = compute_ratio_pct(ms_price_try, p.get("action_price", 0), usd_try_rate)
            if ratio is not None:
                ratios.append(ratio)

    result = CampaignMetrics({
        "live_skus": len(enrolled_ids),
        "ratio_count": len(ratios),
        "avg_ratio_pct": round(sum(ratios) / len(ratios), 1) if ratios else None,
        "min_ratio_pct": round(min(ratios), 1) if ratios else None,
        "max_ratio_pct": round(max(ratios), 1) if ratios else None,
        "lowest_margin": {b: pick_lowest_margin(margin_entries[b]) for b in MARGIN_BRANDS},
    })
    result.enrolled_offer_ids = enrolled_offer_ids
    return result


class CampaignMetrics(dict):
    """get_campaign_metrics()'s plain JSON dict, plus the enrolled offer_ids as
    .enrolled_offer_ids (a set, not written to overview_metrics.json)."""
    enrolled_offer_ids = None


class CampaignStats(tuple):
    """The old (enrolled_count, avg_ratio_pct_or_None) tuple, plus the full
    get_campaign_metrics() dict as .metrics."""
    def __new__(cls, metrics):
        obj = super().__new__(cls, (metrics["live_skus"], metrics["avg_ratio_pct"]))
        obj.metrics = metrics
        return obj


def get_campaign_stats(usd_try_rate, ms_prices, hm_costs=None):
    """(enrolled_count, avg_ratio_pct_or_None); the full dict is on .metrics."""
    return CampaignStats(get_campaign_metrics(usd_try_rate, ms_prices, hm_costs))


def campaign_metrics_from_stats(stats):
    """The metrics dict behind a get_campaign_stats() result. A plain tuple
    (no .metrics) gives the count/avg with the other ratios unknown (null)."""
    metrics = getattr(stats, "metrics", None)
    if isinstance(metrics, dict):
        return metrics
    count, avg = stats
    return {"live_skus": count, "ratio_count": None, "avg_ratio_pct": avg,
            "min_ratio_pct": None, "max_ratio_pct": None, "lowest_margin": None}


def get_total_live_count():
    cursor = ""
    total = 0
    while True:
        params = {"filter": {}, "limit": 1000}
        if cursor:
            params["last_id"] = cursor
        result = call("/v3/product/list", params)
        page = result.get("result", {})
        items = page.get("items", [])
        total += len(items)
        cursor = page.get("last_id")
        if not cursor or not items:
            break
    return total


def get_warehouse_counts():
    """(small_count, regular_count) from warehouse_routing.py's own
    last-run state (Ozon's stock-read endpoints don't reliably report
    current warehouse assignment back -- see warehouse_routing.py
    docstring, confirmed live 2026-09-02)."""
    assignments = load_warehouse_assignments()
    small = sum(1 for wid in assignments.values() if wid == SMALL_WAREHOUSE_ID)
    regular = sum(1 for wid in assignments.values() if wid == REGULAR_WAREHOUSE_ID)
    return small, regular


def get_catalog_margin_flagged_count():
    try:
        with open(CATALOG_MARGIN_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("flagged_count", 0)
    except FileNotFoundError:
        return None


def _normalize_posting(p):
    """The new posting lists give products[].price as {"amount": "158.04", "currency": "USD"}
    instead of price "158.04" + currency_code "USD". Rewrite to the old shape, which the
    sales code below reads (left as-is if it's already the old shape)."""
    for item in p.get("products") or []:
        price = item.get("price")
        if isinstance(price, dict):
            item["price"] = price.get("amount")
            if not item.get("currency_code"):
                item["currency_code"] = price.get("currency")
    return p


def _cursor_postings(endpoint, date_from, date_to):
    """Cursor-paged posting list (/v4/posting/fbs/list, /v3/posting/fbo/list). The old
    offset-paged /v3/posting/fbs/list (404) and /v2/posting/fbo/list ("obsolete method")
    are retired (seen 2026-11-23/25). New endpoints answer with top-level
    postings / cursor / has_next; a "result" wrapper is accepted too."""
    out, cursor = [], ""
    while True:
        payload = {"dir": "ASC",
                   "filter": {"since": date_from.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "to": date_to.strftime("%Y-%m-%dT%H:%M:%SZ")},
                   "limit": 100, "with": {"financial_data": False}}
        if cursor:
            payload["cursor"] = cursor
        r = call(endpoint, payload)
        res = r["result"] if isinstance(r.get("result"), dict) else r
        out.extend(_normalize_posting(p) for p in res.get("postings", []))
        cursor = res.get("cursor") or ""
        if not res.get("has_next") or not cursor:
            return out


def fetch_fbs_postings(date_from, date_to):
    return _cursor_postings("/v4/posting/fbs/list", date_from, date_to)


def fetch_fbo_postings(date_from, date_to):
    return _cursor_postings("/v3/posting/fbo/list", date_from, date_to)


def get_sales_window(date_from, date_to):
    """Real per-order sales, whole account, in [date_from, date_to).
    Uses the TOP-LEVEL products[].price / currency_code from posting list
    endpoints (confirmed USD, matches known product prices) -- NOT the
    nested financial_data block, whose currency_code field does not
    reliably match the actual currency of its own numeric value (see
    module docstring)."""
    postings = fetch_fbs_postings(date_from, date_to) + fetch_fbo_postings(date_from, date_to)

    ms_prices = load_ms_prices()
    usd_try_rate = None

    total_units = 0
    total_revenue = 0.0
    ms_ratios_weighted = []
    ms_sold_count = 0
    ms_over_46_count = 0
    non_ms_excluded = 0
    non_usd_skipped = 0

    for posting in postings:
        if posting.get("status") in CANCELLED_STATUSES:
            continue
        for item in posting.get("products", []):
            quantity = item.get("quantity", 0)
            if quantity <= 0:
                continue
            if item.get("currency_code") != "USD":
                non_usd_skipped += quantity
                continue

            price = float(item.get("price", 0) or 0)
            total_units += quantity
            total_revenue += price * quantity

            offer_id = item.get("offer_id")
            if not is_ms_offer_id(offer_id):
                non_ms_excluded += quantity
                continue

            ms_entry = ms_prices.get(offer_id)
            if not ms_entry:
                continue
            if usd_try_rate is None:
                usd_try_rate = fetch_usd_try_rate()
            ms_price_try, _url = ms_entry
            ratio = compute_ratio_pct(ms_price_try, price, usd_try_rate)
            if ratio is None:
                continue
            ms_ratios_weighted.extend([ratio] * quantity)
            ms_sold_count += quantity
            if not qualifies(ratio):
                ms_over_46_count += quantity

    avg_ms_cost_pct = round(sum(ms_ratios_weighted) / len(ms_ratios_weighted), 1) if ms_ratios_weighted else None

    return {
        "units_sold": total_units,
        "revenue_usd": round(total_revenue, 2),
        "ms_sold_count": ms_sold_count,
        "avg_ms_cost_pct": avg_ms_cost_pct,
        "ms_sold_over_46_count": ms_over_46_count,
        "non_ms_excluded_count": non_ms_excluded,
        "non_usd_skipped_count": non_usd_skipped,
    }


SALES_WINDOW_HOURS = 48


def sales_window_48h(now=None):
    """(window_from, window_to) as aware LOCAL datetimes: now - 48h until now
    (task #427). Convert with .astimezone(timezone.utc) for the API."""
    now = (now or datetime.now()).astimezone()
    return now - timedelta(hours=SALES_WINDOW_HOURS), now


# Old name, kept for older callers: the Overview window is now 48 h.
sales_window_34h = sales_window_48h


def _pct_split(counts, keys):
    """{key: % of total} rounded to 0.1 with the largest-remainder method, so
    a non-empty split adds up to exactly 100.0. All 0.0 when total is 0."""
    total = sum(counts.get(k, 0) for k in keys)
    if total <= 0:
        return {k: 0.0 for k in keys}
    tenths = {k: counts.get(k, 0) * 1000 / total for k in keys}
    floors = {k: int(v) for k, v in tenths.items()}
    left = 1000 - sum(floors.values())
    # Biggest remainder first; ties (to float noise) go to the bigger count.
    order = sorted(keys, key=lambda k: (-round(tenths[k] - floors[k], 9), -counts.get(k, 0)))
    for k in order[:left]:
        floors[k] += 1
    return {k: floors[k] / 10 for k in keys}


def _warehouse_key(wid):
    try:
        wid = int(wid)
    except (TypeError, ValueError):
        return None
    if wid == SMALL_WAREHOUSE_ID:
        return "small"
    if wid == REGULAR_WAREHOUSE_ID:
        return "regular"
    return None


def _iso(dt):
    return dt.isoformat() if isinstance(dt, datetime) else dt


def _cost_pct(offer_id, brand, price, usd_try_rate, ms_prices, hm_costs):
    """cost / sale price % for one sold item (M&S cost from ms_prices, H&M from
    hm_costs), else None. Never raises."""
    try:
        source = _cost_source(brand, ms_prices, hm_costs)
        if source is None or not offer_id:
            return None
        cost = _cost_try(source.get(offer_id))
        if not all(_real_number(v) and v > 0 for v in (cost, price, usd_try_rate)):
            return None
        ratio = compute_ratio_pct(cost, price, usd_try_rate)
        return ratio if _real_number(ratio) else None
    except Exception:
        return None


def summarize_sales(postings, ms_prices, usd_try_rate, assignments, article_labels,
                    window_from=None, window_to=None, hm_costs=None,
                    enrolled_offer_ids=None):
    """Pure 48h sales summary for overview_metrics.json (see module docstring).
    Same counting rules as get_sales_window(). Never raises on empty input.
    hm_costs adds H&M to max_cost_pct; enrolled_offer_ids (a set, None =
    unknown) gives campaign_units_pct."""
    import daily_plan
    from ozon_mapping import extract_article_code_from_offer_id

    ms_prices = ms_prices or {}
    hm_costs = hm_costs if isinstance(hm_costs, dict) else {}
    try:
        enrolled = set(enrolled_offer_ids) if enrolled_offer_ids is not None else None
    except TypeError:
        enrolled = None
    campaign_units = 0
    max_cost = None   # (ratio, offer_id, brand)
    assignments = assignments or {}
    article_labels = article_labels or {}

    revenue = 0.0
    units = 0
    orders = 0
    skus = set()
    ms_ratio_sum = 0.0
    ms_ratio_units = 0
    non_usd_skipped = 0
    wh_units = Counter()
    brand_units = Counter()
    cat_units = Counter()

    for posting in postings or []:
        if not isinstance(posting, dict) or posting.get("status") in CANCELLED_STATUSES:
            continue
        posting_wh = _warehouse_key(
            (posting.get("delivery_method") or {}).get("warehouse_id"))
        counted = False
        for item in posting.get("products") or []:
            quantity = item.get("quantity", 0) or 0
            if quantity <= 0:
                continue
            if item.get("currency_code") != "USD":
                non_usd_skipped += quantity
                continue
            counted = True
            price = float(item.get("price", 0) or 0)
            offer_id = item.get("offer_id") or ""
            units += quantity
            revenue += price * quantity
            if offer_id:
                skus.add(offer_id)

            wh = posting_wh or _warehouse_key(assignments.get(offer_id)) or "unknown"
            wh_units[wh] += quantity
            brand = daily_plan.brand_for_offer_id(offer_id)
            brand_units[brand] += quantity
            if enrolled is not None and offer_id in enrolled:
                campaign_units += quantity
            cost_pct = _cost_pct(offer_id, brand, price, usd_try_rate, ms_prices, hm_costs)
            if cost_pct is not None and (max_cost is None or (-cost_pct, offer_id)
                                         < (-max_cost[0], max_cost[1])):
                max_cost = (cost_pct, offer_id, brand)
            code = extract_article_code_from_offer_id(offer_id) if offer_id else None
            label = article_labels.get(code) if code else None
            cat_units[label or "Unknown"] += quantity

            if is_ms_offer_id(offer_id) and usd_try_rate:
                ms_entry = ms_prices.get(offer_id)
                if ms_entry:
                    ratio = compute_ratio_pct(ms_entry[0], price, usd_try_rate)
                    if ratio is not None:
                        ms_ratio_sum += ratio * quantity
                        ms_ratio_units += quantity
        if counted:
            orders += 1

    top_category = None
    known = [(lbl, n) for lbl, n in cat_units.items() if lbl != "Unknown"]
    pool = known or list(cat_units.items())
    if pool:
        lbl, n = sorted(pool, key=lambda x: (-x[1], x[0]))[0]
        top_category = {"label": lbl, "units": n}

    return {
        "window_from": _iso(window_from),
        "window_to": _iso(window_to),
        "revenue_usd": round(revenue, 2),
        "orders": orders,
        "units": units,
        "skus": len(skus),
        "avg_ms_cost_pct": round(ms_ratio_sum / ms_ratio_units, 1) if ms_ratio_units else None,
        "warehouse_pct": _pct_split(wh_units, ("small", "regular", "unknown")),
        "brand_pct": _pct_split(brand_units, ("M&S", "H&M", "Other")),
        "top_category": top_category,
        "non_usd_skipped": non_usd_skipped,
        "window_hours": SALES_WINDOW_HOURS,
        "max_cost_pct": ({"pct": round(max_cost[0], 1), "offer_id": max_cost[1],
                          "brand": max_cost[2]} if max_cost else None),
        "campaign_units_pct": (None if enrolled is None
                               else round(campaign_units * 100 / units, 1) if units else 0.0),
    }


def get_sales_48h(ms_prices, usd_try_rate, now=None, hm_costs=None, enrolled_offer_ids=None):
    """Fetches the 48h window's postings (read-only) and summarizes them."""
    import daily_plan
    window_from, window_to = sales_window_48h(now)
    utc_from = window_from.astimezone(timezone.utc)
    utc_to = window_to.astimezone(timezone.utc)
    postings = fetch_fbs_postings(utc_from, utc_to) + fetch_fbo_postings(utc_from, utc_to)
    labels = daily_plan._article_labels(daily_plan.PRODUCTS_CSV) if postings else {}
    return summarize_sales(postings, ms_prices, usd_try_rate, load_warehouse_assignments(),
                           labels, window_from, window_to, hm_costs=hm_costs,
                           enrolled_offer_ids=enrolled_offer_ids)


# Old name, kept for older callers/tests: the Overview window is now 48 h.
get_sales_34h = get_sales_48h


def _state_path(name):
    """A state file in the folder of daily_report_history.jsonl (tests that move
    HISTORY_FILE to a tmp folder never touch the real state files)."""
    return os.path.join(os.path.dirname(os.path.abspath(HISTORY_FILE)), name)


def overview_metrics_path():
    """overview_metrics.json sits next to daily_report_history.jsonl."""
    return _state_path(OVERVIEW_METRICS_FILE)


def load_hm_costs_safe():
    """H&M costs from hm_price_history.jsonl next to the report history; {} (and
    one printed line) when it can't be read, so the report still runs."""
    try:
        costs = load_hm_costs(_state_path(HM_PRICE_HISTORY_FILE))
        return costs if isinstance(costs, dict) else {}
    except Exception as e:
        print(f"  H&M costs not read: {type(e).__name__}: {e}")
        return {}


def build_overview_metrics(campaigns, sales, now=None, lowest_margin=None):
    return {
        "version": OVERVIEW_METRICS_VERSION,
        "built_at": (now or datetime.now()).astimezone().isoformat(timespec="seconds"),
        "campaigns": campaigns,
        "sales": sales,
        "lowest_margin": lowest_margin,
    }


def write_overview_metrics(campaigns, sales, path=OVERVIEW_METRICS_FILE, now=None,
                           lowest_margin=None):
    """Atomically writes overview_metrics.json (tmp file + os.replace)."""
    data = build_overview_metrics(campaigns, sales, now, lowest_margin=lowest_margin)
    path = os.path.abspath(path)
    tmp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return data


def load_yesterday_snapshot():
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            lines = [json.loads(l) for l in f if l.strip()]
    except FileNotFoundError:
        return None
    if len(lines) < 1:
        return None
    return lines[-1]  # most recent prior snapshot = "yesterday" for today's report


def save_snapshot(snapshot):
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(snapshot, ensure_ascii=False) + "\n")


def fmt(v, suffix=""):
    return "?" if v is None else f"{v}{suffix}"


def build_markdown(today, yesterday):
    def row(label, key, suffix="", fmt_pair=None):
        t = today.get(key)
        y = yesterday.get(key) if yesterday else None
        if fmt_pair:
            return f"| {label} | {fmt_pair(t)} | {fmt_pair(y) if yesterday else '—'} |"
        return f"| {label} | {fmt(t, suffix)} | {fmt(y, suffix) if yesterday else '—'} |"

    lines = [
        f"### Daily report: {today['date']}",
        "",
        "| Products | Today | Yesterday |",
        "|---|---|---|",
        row("Products added", "products_added"),
        row("Up to date stocks", "stock_freshness_str", fmt_pair=lambda v: v or "?"),
        row("Product adding limit left", "quota_left"),
        row("Products in campaigns", "campaign_str", fmt_pair=lambda v: v or "?"),
        row("Live products with cost > 46%", "catalog_flagged"),
        row("Average cost % of products in campaigns", "avg_campaign_ratio", suffix="%"),
        row("Products in Small Items warehouse", "small_warehouse_count"),
        row("Products in Ozpark (regular) warehouse", "regular_warehouse_count"),
        "",
        "| Sales (rolling 24h) | Today | Yesterday |",
        "|---|---|---|",
        row("Total products sold", "units_sold"),
        row("Total revenue", "revenue_usd", suffix=" USD"),
        row("Average product cost % of products sold (M&S only)", "avg_ms_cost_pct", suffix="%"),
        row("Products sold with cost > 46% (M&S only)", "ms_sold_over_46_count"),
    ]
    non_ms_note = today.get("non_ms_excluded_count", 0)
    non_usd_note = today.get("non_usd_skipped_count", 0)
    notes = []
    if non_ms_note:
        notes.append(f"{non_ms_note} non-M&S unit(s) sold in the last 24h excluded from the two cost rows above (no cost data tracked for other brands on this account)")
    if non_usd_note:
        notes.append(f"{non_usd_note} unit(s) skipped entirely (non-USD line item, could not be safely converted)")
    if notes:
        lines.append("")
        lines.append("_" + "; ".join(notes) + "._")
    return "\n".join(lines)


def post_github_report(body):
    body = f"@keselioglu\n\n{body}"
    try:
        result = subprocess.run(
            [GH_EXE, "issue", "comment", str(REPORT_ISSUE), "--repo", REPORT_REPO, "--body", body],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        if result.returncode != 0:
            print(f"Could not post GitHub report: {result.stderr.strip()}")
        else:
            print("Posted daily report to GitHub issue #13.")
    except Exception as e:
        print(f"Could not post GitHub report: {e}")


def load_run_status(today_str=None):
    """daily_run_status.json as a dict, or None if missing/corrupt. A status
    from another day is still returned: build_telegram_text() compares its
    date with today_str and reports it as 'no run today'. Never raises."""
    try:
        with open(RUN_STATUS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _hhmm(iso):
    """'05:42' from an ISO timestamp, '?' if unparseable."""
    try:
        return datetime.fromisoformat(str(iso)).strftime("%H:%M")
    except Exception:
        return "?"


def _short(value, limit=150):
    s = " ".join(str(value).split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _status_is_today(run_status, today_str):
    return isinstance(run_status, dict) and run_status.get("date") == today_str


def _run_status_lines(run_status, today_str):
    """The 'Daily run: ...' line, plus a 'Problems: ...' line when steps
    failed or timed out. today_str is daily_run.py's LOCAL date."""
    if not _status_is_today(run_status, today_str):
        last = run_status.get("date") if isinstance(run_status, dict) else None
        return [f"Daily run: ❓ no run today (last status: {last or 'none'})"]

    steps = run_status.get("steps")
    problems = [st for st in (steps if isinstance(steps, list) else [])
                if isinstance(st, dict) and st.get("status") in ("failed", "timeout")]
    state = run_status.get("state")
    if state == "running":
        line = f"Daily run: ⏳ still running or crashed (started {_hhmm(run_status.get('started_at'))})"
    elif state in ("failed", "blocked"):
        attention = run_status.get("attention")
        reason = ((attention[0] if isinstance(attention, list) and attention else None)
                  or run_status.get("summary") or "?")
        line = f"Daily run: ❌ FAILED: {_short(reason)}"
    elif state == "completed":
        if problems:
            n = len(problems)
            line = f"Daily run: ⚠️ completed with {n} problem{'s' if n != 1 else ''}"
        else:
            line = f"Daily run: ✅ completed {_hhmm(run_status.get('finished_at'))}"
    else:
        line = f"Daily run: ❓ unknown state ({_short(state, 40)})"

    lines = [line]
    if problems:
        names = [f"{_short(st.get('name') or '?', 40)} ({st.get('status')})"
                 for st in problems[:TELEGRAM_MAX_PROBLEMS]]
        extra = len(problems) - TELEGRAM_MAX_PROBLEMS
        if extra > 0:
            names.append(f"+{extra} more")
        lines.append("Problems: " + ", ".join(names))
    return lines


def _plan_total(run_status, today_str):
    """Today's plan total from the run status, else from daily_plan.json; None if neither."""
    if _status_is_today(run_status, today_str) and run_status.get("plan_total") is not None:
        return run_status["plan_total"]
    try:
        import daily_plan
        return daily_plan.plan_for_date(daily_plan.load_plan(), None)["total"]
    except Exception:
        return None


def build_telegram_text(snapshot, run_status, today_str):
    """Short plain-text Telegram summary (about 10 lines, < 1000 chars).
    today_str is the LOCAL date (daily_run.py's TODAY). Missing values show
    '?'. Never raises."""
    try:
        snap = snapshot if isinstance(snapshot, dict) else {}
        lines = [f"Ozon daily report {today_str}"]
        lines += _run_status_lines(run_status, today_str)
        lines.append(f"New offers: {fmt(snap.get('products_added'))}/"
                     f"{fmt(_plan_total(run_status, today_str))} plan "
                     f"(quota left {fmt(snap.get('quota_left'))})")
        content = run_status.get("content_summary") if _status_is_today(run_status, today_str) else None
        content = _short(content, 200) if content else "content status unknown"
        lines.append(content[:1].upper() + content[1:])
        lines.append(f"Stock: {snap.get('stock_freshness_str') or '?'}")
        lines.append(f"Campaigns: {snap.get('campaign_str') or '?'}")
        revenue = snap.get("revenue_usd")
        if isinstance(revenue, (int, float)):
            revenue = round(revenue, 2)
        lines.append(f"Sales 24h: {fmt(snap.get('units_sold'))} units, {fmt(revenue)} USD")
        return "\n".join(lines)[:1000]
    except Exception as e:
        return f"Ozon daily report {today_str}\nTelegram summary could not be built ({type(e).__name__})"


def build_telegram_failure_text(exc, run_status, today_str):
    """Minimal message for when the metric gathering crashed. Never raises."""
    head = [f"Ozon daily report {today_str}", f"Daily report failed: {type(exc).__name__}"]
    try:
        return "\n".join(head + _run_status_lines(run_status, today_str))[:1000]
    except Exception:
        return "\n".join(head)


def read_catalog_lowest_margin(ms_prices, hm_costs, usd_try_rate):
    """catalog_lowest_margin() over the local catalog_live_prices.json (no Ozon
    call). None, with one printed line, when the file is missing, corrupt or
    anything fails."""
    path = _state_path(LIVE_PRICES_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        result = catalog_lowest_margin(doc, ms_prices, hm_costs, usd_try_rate)
        if result is None:
            print(f"  lowest margin: {LIVE_PRICES_FILE} has no usable prices, left null")
        return result
    except FileNotFoundError:
        print(f"  lowest margin: {LIVE_PRICES_FILE} missing, left null")
    except Exception as e:
        print(f"  lowest margin failed ({LIVE_PRICES_FILE}): {type(e).__name__}: {e}")
    return None


def write_overview_metrics_with_sales(campaign_metrics, ms_prices, usd_try_rate, hm_costs=None):
    """Fetches the 48h sales, reads the catalog-wide lowest margin from the
    local catalog_live_prices.json and writes overview_metrics.json. Shared by
    gather_report() and refresh_overview_metrics() so the two can't drift.
    A 48h sales failure still writes the campaigns with sales=None, and a
    missing/corrupt price file gives lowest_margin=None; a write failure
    raises (gather_report() logs it and carries on)."""
    sales_48h = None
    try:
        enrolled = getattr(campaign_metrics, "enrolled_offer_ids", None)
        sales_48h = get_sales_48h(ms_prices, usd_try_rate, hm_costs=hm_costs or {},
                                  enrolled_offer_ids=enrolled)
    except Exception as e:
        print(f"  48h sales failed: {type(e).__name__}: {e}")
    lowest_margin = None
    try:
        lowest_margin = read_catalog_lowest_margin(ms_prices, hm_costs or {}, usd_try_rate)
    except Exception as e:
        print(f"  lowest margin failed: {type(e).__name__}: {e}")
    return write_overview_metrics(campaign_metrics, sales_48h, path=overview_metrics_path(),
                                  lowest_margin=lowest_margin)


def refresh_overview_metrics():
    """`--overview-metrics-only` (task #231, used by overview_refresh.py):
    read-only campaign + 48h sales reads, then overview_metrics.json. Nothing
    else: no GitHub post, no Telegram, no daily_report_history.jsonl line.
    Raises if the campaigns can't be read or the file can't be written, so
    the old file stays and the caller sees a failure."""
    print("Fetching live USD/TRY rate, M&S prices and H&M costs...")
    usd_try_rate = fetch_usd_try_rate()
    ms_prices = load_ms_prices()
    hm_costs = load_hm_costs_safe()
    print("Campaign stats...")
    campaign_metrics = campaign_metrics_from_stats(
        get_campaign_stats(usd_try_rate, ms_prices, hm_costs=hm_costs))
    print("Overview metrics (campaigns + 48h sales + lowest margin)...")
    data = write_overview_metrics_with_sales(campaign_metrics, ms_prices, usd_try_rate,
                                             hm_costs=hm_costs)
    print(f"Wrote {overview_metrics_path()}")
    return data


def cli(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="Daily business report (GitHub issue + Telegram). With "
                    "--overview-metrics-only it only rebuilds overview_metrics.json.")
    ap.add_argument("--overview-metrics-only", action="store_true",
                    help="only write overview_metrics.json (campaigns + 48h sales + "
                         "lowest margin); "
                         "no GitHub post, no Telegram, no report history")
    args = ap.parse_args(argv)
    if args.overview_metrics_only:
        refresh_overview_metrics()
        return 0
    main()
    return 0


def main():
    # daily_run.py dates its status with the LOCAL date, so compare against that.
    local_today = datetime.now().strftime("%Y-%m-%d")
    run_status = load_run_status(local_today)
    try:
        report_md, snapshot = gather_report()
    except Exception as e:
        telegram_notify.send_telegram(build_telegram_failure_text(e, run_status, local_today))
        raise

    post_github_report(report_md)
    telegram_notify.send_telegram(build_telegram_text(snapshot, run_status, local_today))
    print("Done.")


def gather_report():
    """Collects every metric, saves today's snapshot and returns
    (report_md, snapshot)."""
    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    print("Fetching live USD/TRY rate, M&S prices and H&M costs...")
    usd_try_rate = fetch_usd_try_rate()
    ms_prices = load_ms_prices()
    hm_costs = load_hm_costs_safe()

    print("Products added today...")
    products_added = get_products_added_today()

    print("Stock freshness...")
    up_to_date, unknown, total_live = get_stock_freshness()

    print("Quota remaining...")
    quota = check_quota()
    quota_left = None
    if quota:
        dc = quota.get("daily_create", {})
        quota_left = dc.get("limit", 0) - dc.get("usage", 0)

    print("Campaign stats...")
    campaign_stats = get_campaign_stats(usd_try_rate, ms_prices, hm_costs=hm_costs)
    enrolled_count, avg_campaign_ratio = campaign_stats
    campaign_metrics = campaign_metrics_from_stats(campaign_stats)

    print("Catalog margin flagged count...")
    catalog_flagged = get_catalog_margin_flagged_count()

    print("Warehouse assignment counts...")
    small_wh_count, regular_wh_count = get_warehouse_counts()

    print("Sales (last 24h, via posting lists)...")
    sales_today = get_sales_window(now - timedelta(hours=24), now)

    print("Overview metrics (campaigns + 48h sales + lowest margin)...")
    try:
        write_overview_metrics_with_sales(campaign_metrics, ms_prices, usd_try_rate,
                                          hm_costs=hm_costs)
    except Exception as e:
        print(f"  overview_metrics.json not written: {type(e).__name__}: {e}")

    snapshot = {
        "date": today_str,
        "products_added": products_added,
        "stock_freshness_str": f"{up_to_date} up to date / {unknown} unknown",
        "quota_left": quota_left,
        "campaign_str": f"{enrolled_count} in campaigns / {total_live} total live",
        "catalog_flagged": catalog_flagged,
        "small_warehouse_count": small_wh_count,
        "regular_warehouse_count": regular_wh_count,
        "avg_campaign_ratio": avg_campaign_ratio,
        "units_sold": sales_today["units_sold"],
        "revenue_usd": sales_today["revenue_usd"],
        "avg_ms_cost_pct": sales_today["avg_ms_cost_pct"],
        "ms_sold_over_46_count": sales_today["ms_sold_over_46_count"],
        "non_ms_excluded_count": sales_today["non_ms_excluded_count"],
        "non_usd_skipped_count": sales_today["non_usd_skipped_count"],
    }

    yesterday = load_yesterday_snapshot()
    save_snapshot(snapshot)

    report_md = build_markdown(snapshot, yesterday)
    print("\n" + report_md + "\n")
    return report_md, snapshot


if __name__ == "__main__":
    sys.exit(cli())
