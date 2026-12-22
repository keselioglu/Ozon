"""
Account snapshot: one local summary of what the Ozon account holds per brand.

Read-only and offline. This script never talks to Ozon or any other network
service; it only reads local state files that other scripts already write:

  catalog_status.json          (catalog_status.py) -- per-brand "live" and
                               "for_sale" offer counts.
  catalog_live_offer_ids.json  (catalog_status.py) -- {"built", "count",
                               "offer_ids": [...]}, the live offer_id list.
  catalog_live_prices.json     (catalog_status.py) -- {"built", "count",
                               "prices": {offer_id: USD}}, each live SKU's
                               current final price (Ozon price.price).
  warehouse_assignments.json   (warehouse_routing.py) -- offer_id ->
                               warehouse_id, self-tracked routing state.
  overview_metrics.json        (daily_report.py) -- {"built_at", "campaigns",
                               "sales", "lowest_margin"}, copied through as
                               they are.
  stock_update_history.jsonl   (refresh_live_stock.py) -- one M&S stock run
                               summary per line (finished_at,
                               products_pushed_ok).
  price_update_history.jsonl   (daily_price_update.py) -- one price run
                               summary per line (finished_at, pushed_ok;
                               newer lines also by_brand: {brand:
                               {pushed_ok, ...}}, skipped_brands, hm_pushed).
  hm_stock_last_run.json       (the H&M stock job) -- {"date", "decisions":
                               {offer_id: {"stock", "why"}}, "apply",
                               "pushed"} (apply/pushed since task #329).

Output, account_snapshot.json (gitignored, written atomically):
  {"version": 2, "built_at": ISO,
   "sources": {catalog_status, live_offer_ids, warehouse_assignments,
               live_prices, overview_metrics, stock_history, price_history,
               hm_last_run: {path, status, mtime, ...}},
   "brands": {"M&S"|"H&M"|"Oysho"|"Other": {offers, for_sale, live_ids_count,
              stock_up_to_date, price_up_to_date}},
   "total": {same keys},
   "up_to_date": {"hours": 24, "runs": {stock_ms, price_ms, stock_hm, price_hm}},
   "notes": {"stock_up_to_date": {brand: text}, "price_up_to_date": {brand: text},
             "offers": text (only when offers come from the live list)},
   "warehouses": {label: {skus, by_brand: {brand: n}, price_count,
                          avg_price, min_price, max_price}} | null,
   "offers_by_warehouse": {"total": {label: count},
                           "by_brand": {brand: {label: count}}} | null,
   "campaigns": <overview_metrics.campaigns> | null,
   "sales": <overview_metrics.sales> | null,
   "lowest_margin": <overview_metrics.lowest_margin> | null,
   "metrics_built_at": <overview_metrics.built_at> | null}

lowest_margin (task #237, computed by daily_report.py, not here) =
{live_prices_built, ratio_count {M&S, H&M}, brands {M&S, H&M: {offer_id,
ratio_pct, cost_usd, price_usd} | null}}: per brand the live offer with the
highest cost / sale price %. campaigns.lowest_margin holds the same per-brand
entries for campaign offers (cost / action_price).

Offers: catalog_status's per-brand "live" (and total), unless the live
offer_id list's "built" is strictly newer than catalog_status's "built" (both
must parse): then offers = live_ids_count per brand and total,
sources.catalog_status.used_for_offers = false (true when catalog_status is
used, null when it is missing/corrupt) and notes.offers says so. for_sale
always comes from catalog_status (no other source). catalog_status.py is no
longer scheduled; the live list is refreshed daily by run_new_products.py and
the app.

"Up to date" = checked in the last UP_TO_DATE_HOURS (24) relative to `now`;
stock uses STOCK_UP_TO_DATE_HOURS (72) instead (owner 2026-12-18):
  M&S stock: newest stock_update_history line whose finished_at is within 72h
             -> min(products_pushed_ok, M&S live).
  H&M stock: hm_stock_last_run.json's date within 72h -> number of live H&M
             offer_ids with a numeric "stock" in its decisions, capped at
             H&M offers. Only when that run pushed: "pushed" false (ABORT
             or dry run) -> 0 with a note ("H&M stock not pushed in the
             latest run"); a file without the key keeps the count.
             Task #401: the H&M rolling job (every 30 min, each product at
             least once every 72 h) merges its decisions into the file, each
             with its own "at": when any decision carries "at", only decisions
             whose "at" is within the 72h count (one full rolling cycle, so
             about all H&M offers); otherwise unchanged.
  M&S price: newest price_update_history line whose finished_at is within 24h
             and that has an M&S count -> min(count, M&S live). The count is
             by_brand["M&S"]["pushed_ok"] when the line has by_brand (a line
             whose by_brand lacks M&S -- M&S skipped -- has no M&S count),
             else the top-level pushed_ok (older, M&S-only lines; newer
             top-level pushed_ok is the total over every pushed brand).
  H&M price: the same rule with by_brand["H&M"]["pushed_ok"] -> min(count,
             H&M live). Older lines (no by_brand), lines without
             by_brand["H&M"] and lines with hm_pushed false have no H&M
             count; none in the window -> 0 with a note
             ("prices not pushed in the last 24h").
  Oysho (task #461, OYSH- / OYS- offers, daily_plan.overview_brand): price
             = the H&M rule over by_brand["Oysho"] (priced since task #462),
             none in 24h -> 0 with the note "prices not pushed in the last 24h" (task #463); stock = the newest oysho_history.jsonl line that
             finished within 72h and pushed stock (oysho_stock_pushed) ->
             min(count, Oysho live), else 0 with the note "no stock run".
  Other price and Other stock: 0, because there is no such run (see
  "notes"). Total = sum of the brands. A missing/corrupt source gives null
  (unknown); a readable source with no run inside the window gives 0. The
  jsonl files are read from their tail only; bad lines are skipped. A
  date-only stamp ("YYYY-MM-DD") counts as the end of that day, the same as
  catalog_status.py.

Warehouse price stats are USD, 2 decimals, over the live SKUs of that label
that have a valid price (number > 0) in catalog_live_prices.json. All four are
null when the price file is missing/corrupt; avg/min/max are null when no SKU
of that label has a valid price.

status is "ok", "missing" or "corrupt" (unreadable JSON, or JSON whose top
level isn't an object). Any field that can't be known from the inputs is null
rather than guessed. Bad inputs never raise.

Usage:  python account_snapshot.py [--print] [--out P] [--catalog-status P]
                                   [--warehouses P] [--live-ids P] [--prices P]
                                   [--overview-metrics P] [--stock-history P]
                                   [--price-history P] [--hm-last-run P]
"""
import argparse
import json
import math
import os
import sys
from collections import Counter
from datetime import datetime, timedelta

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from daily_plan import overview_brand
from warehouse_routing import REGULAR_WAREHOUSE_ID, SMALL_WAREHOUSE_ID

OUT_FILE = "account_snapshot.json"
CATALOG_STATUS_FILE = "catalog_status.json"
WAREHOUSE_FILE = "warehouse_assignments.json"
LIVE_IDS_FILE = "catalog_live_offer_ids.json"
LIVE_PRICES_FILE = "catalog_live_prices.json"
OVERVIEW_METRICS_FILE = "overview_metrics.json"
STOCK_HISTORY_FILE = "stock_update_history.jsonl"
PRICE_HISTORY_FILE = "price_update_history.jsonl"
HM_LAST_RUN_FILE = "hm_stock_last_run.json"
OYSHO_HISTORY_FILE = "oysho_history.jsonl"
VERSION = 2
# Oysho (task #461): OYSH- / OYS- offers, daily_plan.overview_brand (the Overview only).
BRANDS = ("M&S", "H&M", "Oysho", "Other")
UP_TO_DATE_HOURS = 24
# Stock uses a 72h window: the H&M rolling job checks every product once per 72h cycle,
# so 24h only ever showed about a third of H&M (owner 2026-12-18).
STOCK_UP_TO_DATE_HOURS = 72
JSONL_TAIL_BYTES = 2_000_000
NO_PRICE_RUN = "no price run"
NO_STOCK_RUN = "no stock run"
HM_STOCK_NOT_PUSHED = "H&M stock not pushed in the latest run"
HM_PRICE_NOT_PUSHED = "prices not pushed in the last 24h"
OFFERS_FROM_LIVE_NOTE = "offers from live list (catalog_status older)"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

UNASSIGNED = "Unassigned"


def load_json_safe(path):
    """(data, "ok") | (None, "missing") | (None, "corrupt"). Never raises."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f), "ok"
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, UnicodeDecodeError):
        return None, "corrupt"
    except Exception:
        return None, "corrupt"


def load_jsonl_tail(path, max_bytes=JSONL_TAIL_BYTES):
    """(list of dict lines, status) from the last max_bytes of a jsonl file.
    Bad lines are skipped; the partial first line after a seek is dropped.
    "corrupt" when unreadable, or non-empty with no usable line. Never raises."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            start = max(0, f.tell() - max_bytes)
            f.seek(start)
            raw = f.read()
    except FileNotFoundError:
        return None, "missing"
    except Exception:
        return None, "corrupt"
    lines = raw.decode("utf-8", "replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]
    out, seen = [], 0
    for line in lines:
        if not line.strip():
            continue
        seen += 1
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    if seen and not out:
        return None, "corrupt"
    return out, "ok"


def file_timestamp(path):
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError, TypeError):
        return None


def _as_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            return None
    return None


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _valid_price(v):
    """float USD > 0, else None."""
    return float(v) if _is_number(v) and v > 0 else None


def _naive_local(t):
    return t.astimezone().replace(tzinfo=None) if t.tzinfo is not None else t


def parse_when(v):
    """Naive local datetime from an ISO string (a date-only value is the end
    of that day), or None when unusable."""
    if not isinstance(v, str) or not v.strip():
        return None
    v = v.strip()
    try:
        t = datetime.fromisoformat(v)
        if len(v) == 10:
            t += timedelta(hours=23, minutes=59, seconds=59)
        return _naive_local(t)
    except (ValueError, OverflowError, OSError):
        return None


def is_up_to_date(when, now, hours=UP_TO_DATE_HOURS):
    """True when `when` is at most `hours` before now (and not more than
    `hours` ahead of it, which would be a broken clock)."""
    t = parse_when(when)
    if t is None or not isinstance(now, datetime):
        return False
    age = _naive_local(now) - t
    return timedelta(hours=-hours) <= age <= timedelta(hours=hours)


def newest_run_in_window(records, ok_key, now, hours=UP_TO_DATE_HOURS):
    """{finished_at, ok} of the newest line with finished_at inside the window
    and a non-negative integer ok_key, else None. Bad lines are skipped.
    ok_key is a key name or a function(record) -> count | None."""
    get_ok = ok_key if callable(ok_key) else (lambda r: r.get(ok_key))
    best, best_t = None, None
    for r in records or ():
        if not isinstance(r, dict):
            continue
        n = get_ok(r)
        when = r.get("finished_at")
        if not _is_count(n) or n < 0 or not is_up_to_date(when, now, hours):
            continue
        t = parse_when(when)
        if best_t is None or t >= best_t:
            best, best_t = {"finished_at": when, "ok": n}, t
    return best


def price_pushed_ok(record, brand):
    """The brand's pushed_ok in one price_update_history line, or None.

    Newer lines carry by_brand: {"M&S"|"H&M": {"pushed_ok", ...}}, and their
    top-level pushed_ok is the total over every pushed brand. A brand missing
    from by_brand (skipped, or H&M not pushed) -> None: that run didn't update
    its prices. Older lines have no by_brand: their top-level pushed_ok is
    M&S only, and they never pushed H&M."""
    by_brand = record.get("by_brand")
    if isinstance(by_brand, dict):
        if brand == "H&M" and record.get("hm_pushed") is False:
            return None
        if brand == "Oysho" and record.get("oysho_pushed") is False:   # task #462 key
            return None
        entry = by_brand.get(brand)
        return entry.get("pushed_ok") if isinstance(entry, dict) else None
    return record.get("pushed_ok") if brand == "M&S" else None


def oysho_stock_pushed(record):
    """Stock rows one oysho_history.jsonl line pushed to Ozon, or None (task #461).

    The Oysho job (oysho_daily.py) writes {date, at, finished_at, apply, stock: {live, decided,
    pushed, ...}, new: {stock_pushed, ...}, error?}. Counted: the live offers' decided rows when
    stock.pushed is true, plus the new offers' stock_pushed. A dry run, an error or a line with
    nothing pushed -> None (not a stock run)."""
    if not isinstance(record, dict) or record.get("apply") is not True or record.get("error"):
        return None
    st, nw = record.get("stock"), record.get("new")
    n = 0
    seen = False
    if isinstance(st, dict) and st.get("pushed") is True and _is_count(st.get("decided")):
        n += st["decided"]
        seen = True
    if isinstance(nw, dict) and _is_count(nw.get("stock_pushed")) and nw["stock_pushed"] > 0:
        n += nw["stock_pushed"]
        seen = True
    return n if seen else None


def warehouse_label(wid):
    if wid is None:
        return UNASSIGNED
    n = _as_int(wid)
    if n is not None:
        if n == SMALL_WAREHOUSE_ID:
            return "Small items"
        if n == REGULAR_WAREHOUSE_ID:
            return "Regular"
        return f"Other {n}"
    return f"Other {wid}"


def _count_field(d, key):
    if not isinstance(d, dict):
        return None
    v = d.get(key)
    return v if _is_count(v) else None


def _live_ids_from(live_ids):
    """List of str offer_ids, or None when the input isn't usable."""
    if not isinstance(live_ids, dict):
        return None
    live_ids = live_ids.get("offer_ids")
    if not isinstance(live_ids, list):
        return None
    return [o for o in live_ids if isinstance(o, str)]


def _prices_from(prices):
    """{offer_id: float} of the valid prices, or None when the input isn't usable."""
    if not isinstance(prices, dict) or not isinstance(prices.get("prices"), dict):
        return None
    out = {}
    for oid, p in prices["prices"].items():
        p = _valid_price(p)
        if isinstance(oid, str) and p is not None:
            out[oid] = p
    return out


def _source(info, key):
    info = info if isinstance(info, dict) else {}
    v = info.get(key)
    return v if isinstance(v, dict) else {}


def _src(sources, key, **extra):
    s = _source(sources, key)
    out = {"path": s.get("path"), "status": s.get("status"), "mtime": s.get("mtime")}
    out.update(extra)
    return out


def _str_or_none(d, key):
    v = d.get(key) if isinstance(d, dict) else None
    return v if isinstance(v, str) else None


def _sum_or_none(vals):
    return sum(vals) if all(_is_count(v) for v in vals) else None


def _price_stats(values):
    if not values:
        return {"price_count": 0, "avg_price": None, "min_price": None, "max_price": None}
    return {"price_count": len(values), "avg_price": round(sum(values) / len(values), 2),
            "min_price": round(min(values), 2), "max_price": round(max(values), 2)}


def offers_source_is_live(catalog_status, live_ids, ids):
    """True when offer counts should come from the live offer_id list: the
    list is readable and its "built" stamp is strictly newer than
    catalog_status.json's. Equal, unparseable or missing stamps keep
    catalog_status (the old behaviour)."""
    if ids is None or not isinstance(catalog_status, dict) or not isinstance(live_ids, dict):
        return False
    cs_t = parse_when(catalog_status.get("built"))
    live_t = parse_when(live_ids.get("built"))
    return cs_t is not None and live_t is not None and live_t > cs_t


def build_snapshot(catalog_status, live_ids, assignments, sources, now=None, *,
                   prices=None, overview_metrics=None, stock_history=None,
                   price_history=None, hm_last_run=None, oysho_history=None):
    """Pure merge of the already-loaded inputs; never raises on bad inputs.
    None means "not available" (missing/corrupt). stock_history and
    price_history are lists of dict lines (see load_jsonl_tail)."""
    now = now if isinstance(now, datetime) else datetime.now()
    built_at = now.isoformat(timespec="seconds")

    cs_ok = isinstance(catalog_status, dict)
    cs_brands = catalog_status.get("brands") if cs_ok else None
    cs_brands = cs_brands if isinstance(cs_brands, dict) else {}
    ids = _live_ids_from(live_ids)
    asg = assignments if isinstance(assignments, dict) else {}
    price_map = _prices_from(prices)
    om = overview_metrics if isinstance(overview_metrics, dict) else None
    hm = hm_last_run if isinstance(hm_last_run, dict) else None
    stock_hist = stock_history if isinstance(stock_history, list) else None
    price_hist = price_history if isinstance(price_history, list) else None
    oysho_hist = oysho_history if isinstance(oysho_history, list) else None

    out_sources = {
        "catalog_status": _src(sources, "catalog_status", built=_str_or_none(catalog_status, "built")),
        "warehouse_assignments": _src(sources, "warehouse_assignments",
                                      count=len(assignments) if isinstance(assignments, dict) else None),
        "live_offer_ids": _src(sources, "live_offer_ids", built=_str_or_none(live_ids, "built")),
        "live_prices": _src(sources, "live_prices", built=_str_or_none(prices, "built"),
                            count=len(price_map) if price_map is not None else None),
        "overview_metrics": _src(sources, "overview_metrics", built=_str_or_none(om, "built_at")),
        "stock_history": _src(sources, "stock_history",
                              lines=len(stock_hist) if stock_hist is not None else None),
        "price_history": _src(sources, "price_history",
                              lines=len(price_hist) if price_hist is not None else None),
        "hm_last_run": _src(sources, "hm_last_run", date=_str_or_none(hm, "date")),
        "oysho_history": _src(sources, "oysho_history",
                              lines=len(oysho_hist) if oysho_hist is not None else None),
    }

    brands = {}
    for b in BRANDS:
        bd = cs_brands.get(b)
        brands[b] = {"offers": _count_field(bd, "live"), "for_sale": _count_field(bd, "for_sale"),
                     "live_ids_count": None, "stock_up_to_date": None, "price_up_to_date": None}

    total = {"offers": None, "for_sale": None, "live_ids_count": None,
             "stock_up_to_date": None, "price_up_to_date": None}
    if cs_ok:
        cs_total = catalog_status.get("total")
        for key, src_key in (("offers", "live"), ("for_sale", "for_sale")):
            v = _count_field(cs_total, src_key)
            if v is None and not isinstance(cs_total, dict):
                # an older catalog_status.json has no Oysho entry (task #461): leave it out of the sum
                v = (_sum_or_none([brands[b][key] for b in BRANDS if b != "Oysho" or b in cs_brands])
                     if cs_brands else None)
            total[key] = v

    # --- live ids: per-brand counts, warehouses -----------------------------------
    by_wh = warehouses = live_by_brand = None
    if ids is not None:
        live_by_brand = {b: [] for b in BRANDS}
        wh_counts = {b: Counter() for b in BRANDS}
        wh_prices = {}
        for oid in ids:
            b = overview_brand(oid)
            b = b if b in live_by_brand else "Other"
            live_by_brand[b].append(oid)
            label = warehouse_label(asg.get(oid))
            wh_counts[b][label] += 1
            p = price_map.get(oid) if price_map is not None else None
            if p is not None:
                wh_prices.setdefault(label, []).append(p)
        all_wh = Counter()
        for b in BRANDS:
            brands[b]["live_ids_count"] = len(live_by_brand[b])
            all_wh += wh_counts[b]
        total["live_ids_count"] = len(ids)
        by_wh = {"total": dict(sorted(all_wh.items())),
                 "by_brand": {b: dict(sorted(wh_counts[b].items())) for b in BRANDS}}
        warehouses = {}
        for label in sorted(all_wh):
            entry = {"skus": all_wh[label],
                     "by_brand": {b: wh_counts[b].get(label, 0) for b in BRANDS}}
            if price_map is None:
                entry.update({"price_count": None, "avg_price": None,
                              "min_price": None, "max_price": None})
            else:
                entry.update(_price_stats(wh_prices.get(label, [])))
            warehouses[label] = entry

    # --- offers from the fresher live list -------------------------------------------
    # catalog_status.py (the only writer of catalog_status.json) is no longer
    # scheduled, while the live offer_id list is refreshed daily. When both
    # stamps parse and the list is strictly newer, offers (and so the
    # up-to-date caps) come from the list; for_sale stays from catalog_status.
    offers_from_live = offers_source_is_live(catalog_status, live_ids, ids)
    if offers_from_live:
        for b in BRANDS:
            brands[b]["offers"] = brands[b]["live_ids_count"]
        total["offers"] = total["live_ids_count"]
    out_sources["catalog_status"]["used_for_offers"] = (
        False if offers_from_live else (True if cs_ok else None))

    # --- up to date (last UP_TO_DATE_HOURS) -------------------------------------------
    ms_live = brands["M&S"]["offers"]
    if ms_live is None:
        ms_live = brands["M&S"]["live_ids_count"]

    runs = {"stock_ms": None, "price_ms": None, "stock_hm": None, "price_hm": None, "stock_oysho": None,
            "price_oysho": None}
    for key, hist, ok_key, field in (("stock_ms", stock_hist, "products_pushed_ok", "stock_up_to_date"),
                                     ("price_ms", price_hist, lambda r: price_pushed_ok(r, "M&S"),
                                      "price_up_to_date")):
        if hist is None:
            continue  # source missing/corrupt: unknown
        hours = STOCK_UP_TO_DATE_HOURS if field == "stock_up_to_date" else UP_TO_DATE_HOURS
        run = newest_run_in_window(hist, ok_key, now, hours)
        runs[key] = run
        if run is None:
            brands["M&S"][field] = 0
        elif ms_live is not None:
            brands["M&S"][field] = min(run["ok"], ms_live)

    hm_stock_not_pushed = False
    if hm is not None:
        when = hm.get("date")
        fresh = is_up_to_date(when, now, STOCK_UP_TO_DATE_HOURS)
        pushed = hm.get("pushed")
        pushed = pushed if isinstance(pushed, bool) else None  # older files have no key
        hm_stock_not_pushed = pushed is False  # aborted or dry run: its decisions never reached Ozon
        decisions = hm.get("decisions")
        decisions = decisions if isinstance(decisions, dict) else {}
        n = None
        if not fresh or hm_stock_not_pushed:
            n = 0
        elif live_by_brand is not None:
            n = 0
            # task #401: the rolling job's decisions carry their own "at": count only the last STOCK_UP_TO_DATE_HOURS (72h)
            per_decision = any(isinstance(d, dict) and d.get("at") for d in decisions.values())
            for oid in live_by_brand["H&M"]:
                d = decisions.get(oid)
                if isinstance(d, dict) and _is_number(d.get("stock")):
                    if per_decision and not is_up_to_date(d.get("at"), now, STOCK_UP_TO_DATE_HOURS):
                        continue
                    n += 1
        brands["H&M"]["stock_up_to_date"] = n
        runs["stock_hm"] = {"date": when if isinstance(when, str) else None, "fresh": fresh, "ok": n,
                            "pushed": pushed}

    # H&M price: the same newest-run-in-window rule over the record's by_brand["H&M"].
    notes = {"stock_up_to_date": {"Other": NO_STOCK_RUN},
             "price_up_to_date": {"Other": NO_PRICE_RUN}}
    if offers_from_live:
        notes["offers"] = OFFERS_FROM_LIVE_NOTE
    if hm_stock_not_pushed:
        notes["stock_up_to_date"]["H&M"] = HM_STOCK_NOT_PUSHED
    if price_hist is not None:
        hm_live = brands["H&M"]["offers"]
        if hm_live is None:
            hm_live = brands["H&M"]["live_ids_count"]
        run = newest_run_in_window(price_hist, lambda r: price_pushed_ok(r, "H&M"), now)
        runs["price_hm"] = run
        if run is None:
            brands["H&M"]["price_up_to_date"] = 0
            notes["price_up_to_date"]["H&M"] = HM_PRICE_NOT_PUSHED
        elif hm_live is not None:
            brands["H&M"]["price_up_to_date"] = min(run["ok"], hm_live)

    # H&M stock counts live H&M ids, so it never exceeds live_ids_count; cap it
    # at the offers figure as well so no up-to-date count exceeds offers.
    hm_offers = brands["H&M"]["offers"]
    if _is_count(brands["H&M"]["stock_up_to_date"]) and _is_count(hm_offers):
        brands["H&M"]["stock_up_to_date"] = min(brands["H&M"]["stock_up_to_date"], hm_offers)

    # Oysho (task #461): price = the H&M rule over by_brand["Oysho"] (the price job prices Oysho since
    # task #462); none in the window -> 0 with the note "prices not pushed in the last 24h" (task #463).
    # Stock = the newest oysho_history.jsonl line within 72h that pushed stock, capped at Oysho live.
    oy_live = brands["Oysho"]["offers"]
    if oy_live is None:
        oy_live = brands["Oysho"]["live_ids_count"]
    oy_price = (newest_run_in_window(price_hist, lambda r: price_pushed_ok(r, "Oysho"), now)
                if price_hist is not None else None)
    runs["price_oysho"] = oy_price
    if oy_price is None:
        brands["Oysho"]["price_up_to_date"] = 0
        # task #463: the price job prices Oysho since task #462, so say what H&M says
        notes["price_up_to_date"]["Oysho"] = HM_PRICE_NOT_PUSHED
    else:
        brands["Oysho"]["price_up_to_date"] = (min(oy_price["ok"], oy_live) if _is_count(oy_live)
                                               else oy_price["ok"])
    oy_run = (newest_run_in_window(oysho_hist, oysho_stock_pushed, now, STOCK_UP_TO_DATE_HOURS)
              if oysho_hist is not None else None)
    runs["stock_oysho"] = oy_run
    if oy_run is None:
        brands["Oysho"]["stock_up_to_date"] = 0
        notes["stock_up_to_date"]["Oysho"] = NO_STOCK_RUN
    else:
        brands["Oysho"]["stock_up_to_date"] = min(oy_run["ok"], oy_live) if _is_count(oy_live) else oy_run["ok"]

    # No price run exists for Other, and no stock run for Other: 0, not a guess.
    brands["Other"]["stock_up_to_date"] = 0
    brands["Other"]["price_up_to_date"] = 0
    for field in ("stock_up_to_date", "price_up_to_date"):
        total[field] = _sum_or_none([brands[b][field] for b in BRANDS])

    return {"version": VERSION, "built_at": built_at, "sources": out_sources,
            "brands": brands, "total": total,
            "up_to_date": {"hours": UP_TO_DATE_HOURS, "stock_hours": STOCK_UP_TO_DATE_HOURS,
                           "runs": runs}, "notes": notes,
            "warehouses": warehouses, "offers_by_warehouse": by_wh,
            "campaigns": om.get("campaigns") if om is not None else None,
            "sales": om.get("sales") if om is not None else None,
            "lowest_margin": om.get("lowest_margin") if om is not None else None,
            "metrics_built_at": _str_or_none(om, "built_at")}


def write_atomic(path, data):
    path = os.path.abspath(path)
    d = os.path.dirname(path)
    tmp = os.path.join(d, "." + os.path.basename(path) + ".tmp")
    try:
        text = json.dumps(data, ensure_ascii=False, indent=1)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _fmt(v):
    return "?" if v is None else str(v)


def _fmt_price(v):
    return "?" if v is None else f"${v:.2f}"


def _fmt_usd(v):
    return f"${v:.2f}" if _is_number(v) else "?"


def lowest_margin_line(snap):
    """'  Lowest margin: M&S <offer_id> 58.1% ($23.10 / $39.76), H&M none'; never raises."""
    try:
        lm = snap.get("lowest_margin") if isinstance(snap, dict) else None
        brands = lm.get("brands") if isinstance(lm, dict) else None
        if not isinstance(brands, dict):
            return "  Lowest margin: unknown"
        parts = []
        for b in ("M&S", "H&M"):
            e = brands.get(b)
            if isinstance(e, dict):
                parts.append(f"{b} {_fmt(e.get('offer_id'))} {_fmt(e.get('ratio_pct'))}% "
                             f"({_fmt_usd(e.get('cost_usd'))} / {_fmt_usd(e.get('price_usd'))})")
            else:
                parts.append(f"{b} none")
        return "  Lowest margin: " + ", ".join(parts)
    except Exception:
        return "  Lowest margin: unknown"


def format_summary(snap):
    lines = [f"Account snapshot {snap.get('built_at')}"]
    for b in BRANDS + ("total",):
        x = snap["total"] if b == "total" else snap["brands"][b]
        name = "Total" if b == "total" else b
        lines.append(f"  {name}: offers {_fmt(x.get('offers'))}, for sale {_fmt(x.get('for_sale'))}, "
                     f"stock up to date {_fmt(x.get('stock_up_to_date'))}, "
                     f"price up to date {_fmt(x.get('price_up_to_date'))}")
    offers_note = (snap.get("notes") or {}).get("offers")
    if isinstance(offers_note, str):
        lines.append(f"  Note: {offers_note}")
    wh = snap.get("warehouses")
    if wh is None:
        lines.append("  Warehouses: unknown (no live offer_id list)")
    elif not wh:
        lines.append("  Warehouses: none")
    else:
        for label, e in wh.items():
            if e.get("price_count") is None:
                price = "prices unknown"
            else:
                price = (f"{e['price_count']} priced, avg {_fmt_price(e.get('avg_price'))}, "
                         f"min {_fmt_price(e.get('min_price'))}, max {_fmt_price(e.get('max_price'))}")
            lines.append(f"  Warehouse {label}: {e.get('skus')} SKUs, {price}")
    camp = snap.get("campaigns")
    if isinstance(camp, dict):
        lines.append(f"  Campaigns: live SKUs {_fmt(camp.get('live_skus'))}, "
                     f"avg ratio {_fmt(camp.get('avg_ratio_pct'))}%")
    else:
        lines.append("  Campaigns: unknown")
    lines.append(lowest_margin_line(snap))
    sales = snap.get("sales")
    if isinstance(sales, dict):
        lines.append(f"  Sales: orders {_fmt(sales.get('orders'))}, units {_fmt(sales.get('units'))}, "
                     f"revenue {_fmt(sales.get('revenue_usd'))} USD")
    else:
        lines.append("  Sales: unknown")
    bad = [f"{k} {v.get('status')}" for k, v in snap.get("sources", {}).items()
           if v.get("status") != "ok"]
    if bad:
        lines.append("  Sources not ok: " + ", ".join(bad))
    return "\n".join(lines)


def _resolve(p):
    return p if os.path.isabs(p) else os.path.join(SCRIPT_DIR, p)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline, read-only account snapshot.")
    ap.add_argument("--print", dest="print_only", action="store_true",
                    help="print the summary only, write nothing")
    ap.add_argument("--out", default=OUT_FILE)
    ap.add_argument("--catalog-status", default=CATALOG_STATUS_FILE)
    ap.add_argument("--warehouses", default=WAREHOUSE_FILE)
    ap.add_argument("--live-ids", default=LIVE_IDS_FILE)
    ap.add_argument("--prices", default=LIVE_PRICES_FILE)
    ap.add_argument("--overview-metrics", default=OVERVIEW_METRICS_FILE)
    ap.add_argument("--stock-history", default=STOCK_HISTORY_FILE)
    ap.add_argument("--price-history", default=PRICE_HISTORY_FILE)
    ap.add_argument("--hm-last-run", default=HM_LAST_RUN_FILE)
    ap.add_argument("--oysho-history", default=OYSHO_HISTORY_FILE)
    args = ap.parse_args(argv)

    json_paths = {"catalog_status": _resolve(args.catalog_status),
                  "warehouse_assignments": _resolve(args.warehouses),
                  "live_offer_ids": _resolve(args.live_ids),
                  "live_prices": _resolve(args.prices),
                  "overview_metrics": _resolve(args.overview_metrics),
                  "hm_last_run": _resolve(args.hm_last_run)}
    jsonl_paths = {"stock_history": _resolve(args.stock_history),
                   "price_history": _resolve(args.price_history),
                   "oysho_history": _resolve(args.oysho_history)}
    loaded, sources = {}, {}
    for key, p in json_paths.items():
        data, status = load_json_safe(p)
        if status == "ok" and not isinstance(data, dict):
            data, status = None, "corrupt"  # wrong top-level type: unusable, say so
        loaded[key] = data
        sources[key] = {"path": p, "status": status, "mtime": file_timestamp(p)}
    for key, p in jsonl_paths.items():
        loaded[key], status = load_jsonl_tail(p)
        if key == "oysho_history" and status == "missing":
            # no Oysho run recorded yet: not a broken source, just no stock run (task #461)
            loaded[key], status = [], "ok"
        sources[key] = {"path": p, "status": status, "mtime": file_timestamp(p)}

    try:
        snap = build_snapshot(loaded["catalog_status"], loaded["live_offer_ids"],
                              loaded["warehouse_assignments"], sources,
                              prices=loaded["live_prices"],
                              overview_metrics=loaded["overview_metrics"],
                              stock_history=loaded["stock_history"],
                              price_history=loaded["price_history"],
                              hm_last_run=loaded["hm_last_run"],
                              oysho_history=loaded["oysho_history"])
        print(format_summary(snap))
        if not args.print_only:
            out = _resolve(args.out)
            write_atomic(out, snap)
            print(f"Wrote {out}")
    except Exception as e:  # a bug, not an input problem
        print(f"account_snapshot failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
