"""
Daily stock refresh for M&S-sourced products already live on Ozon.

Unlike update_stocks.py (which only pushes stock for rows already sitting in
products.csv from a crawl), this re-fetches each live product's actual M&S page
today and pushes a fresh stock count — covering products this pipeline never
directly crawled (older manual uploads), as long as their M&S source URL is
known.

Covers every offer_id prefix legacy_product_urls.csv has a mapping for (MS-,
MAR-, SML-, MARKS-, MARK- observed live), not just this pipeline's own MS-
convention — the same M&S product line is sold under several different past
manual-upload naming conventions (see upload_to_ozon.py's duplicate-prevention
check), and each of those offer_ids sells real inventory that needs its own
correct stock. legacy_product_urls.csv maps each offer_id directly to its own
M&S URL, so no color/prefix guessing is needed — each offer_id's size is
matched against ITS OWN page independently.

Source of URLs, in priority order:
  1. legacy_product_urls.csv — a direct offer_id -> M&S URL mapping the business
     supplied for products uploaded before this pipeline tracked source URLs.
     Covers multiple prefixes (MS-, MAR-, SML-, MARKS-, MARK-).
  2. products.csv — this pipeline's own crawl history (ms_article_code/parent_sku
     matched against live MS-* offer_ids only, same logic as category_priority.py)
     — this source only ever applies to our own MS- uploads, since only those
     rows carry a recorded crawl URL.

Live offer_ids with no URL in either source at all are left completely
untouched — not modified, not reported as broken (nothing to check them
against). Two other discrepancy cases DO get a stock value written, but it's
always 0 rather than a real re-fetched number, since there's no reliable
source for their actual stock (business decision, 2026-08-26):

  - "wrong URL": the offer_id's mapped URL is verified (via article code/SKU
    — see verify_url_matches_offer_id) to belong to a DIFFERENT product. The
    mapping data itself is wrong and needs correcting — logged separately so
    it's actionable, not just silently zeroed.
  - "unmatched": the page is confirmed correct, but this specific size no
    longer appears on it — treated as effectively sold out.

A third case gets NO stock value at all (task #344, after 2026-12-02..08, when
~510 M&S pages lost data-unique-product-id and ~1,800 offers were zeroed as
"wrong URL"):

  - "unverifiable": the page reads fine but lacks the identifier this offer
    needs to be checked (the article code for T-coded offers, parent_sku for
    legacy numeric-SKU offers; see page_identity_missing). The page is
    re-fetched once after UNVERIFIABLE_REFETCH_WAIT_S (at most
    MAX_UNVERIFIABLE_REFETCHES per run); if it still has no identifier, those
    offers are left as they are on Ozon (not pushed, not routed, not zeroed),
    logged to UNVERIFIABLE_LOG / UNVERIFIABLE_SUMMARY_FILE and counted in the
    history line's `unverifiable_left_unchanged`. A page whose code is a
    DIFFERENT product is still "wrong URL" -> 0, as before.

Stock urgency (owner, 2026-12-14, task #394): the stock pushed is only 0, 1
or 2. main() caps the page counts with stock_urgency.cap_stock_map() before
routing (2 or more -> 2, 1 -> 1, sold out / unmatched / wrong URL -> 0), so
the before/after comparison and the examples show the value really pushed;
build_stock_updates_for_url() still returns the raw page counts. The history
line adds stock_cap (2), stock_levels ({"0", "1", "2"} offer counts),
stock_capped (offers whose page count was above 2) and max_stock_pushed (the
largest stock in the routed rows; 0 when nothing was pushed).

Stock is routed to the correct warehouse (regular vs. small-items) via
warehouse_routing.py — price-only rule: final sale price below $60 goes to
the small-items warehouse, $60+ to the regular one (business instruction,
2026-11-24, task #47; see that module). Routing is re-evaluated every run, not
just once at upload, since a special-offer price change can move a product
in or out of eligibility.

Products list (task #400), additive: after the history line (and on the
"Nothing to push" path) main() writes MS_LAST_RUN_FILE (ms_stock_last_run.json,
gitignored, atomic): {version 1, date, started_at, finished_at, pushed, pages:
{url: {offers, warning, read_failed}}, stock: {offer_id: the capped stock sent
to the push}, failed_push, routing_skipped, unverifiable, wrong_url,
unmatched}, then rebuilds the products list (product_register.
refresh_from_local) from the local files. Any error there is one "WARNING:
products list not updated: ..." line; the Done line, the exit code and the
history line are unchanged.

Read budget (task #471): main() stops reading new pages MAX_READ_MINUTES (255) after its start, pushes what it
read, leaves the offers of the pages not read at their Ozon stock and saves those URLs to UNREAD_PAGES_FILE, read
first by the next run. History keys pages_not_read_time_limit / read_minutes / read_limit_minutes /
pages_read_carried_over. `--max-read-minutes N` (0 = no limit).
"""
import json
import os
import random
import re
import sys
import time
from datetime import datetime
from urllib.parse import urljoin

import pandas as pd

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from crawler import extract_product
from ozon_client import call
from ozon_offers import is_created
from ozon_mapping import (extract_article_code_from_offer_id, extract_eu_size, extract_letter_size,
                          map_size_to_eu, map_sock_size_to_offer_id_token, split_fit)
from category_priority import fetch_live_ms_identifiers
from stock_urgency import STOCK_CAP, cap_stock_map, level_counts, levels_line, max_stock
from warehouse_routing import build_routed_stock_updates

LEGACY_URL_MAP_FILE = "legacy_product_urls.csv"
PRODUCTS_CSV = "products.csv"
FALLBACK_STOCK = 20
BATCH_SIZE = 100  # Ozon's max per /v2/products/stocks call
REFETCH_LOG = "stock_refresh_skipped.jsonl"
WRONG_URL_LOG = "stock_refresh_wrong_url.jsonl"
UNMATCHED_SUMMARY_FILE = "unmatched_offer_ids.txt"
WRONG_URL_SUMMARY_FILE = "wrong_url_offer_ids.txt"
# One JSON line per run: pages/products checked and how stock moved vs. what
# Ozon held just before the push. Read by the app's Daily tasks tab. Reporting only —
# any failure building it is logged and never blocks the actual stock push.
STOCK_SUMMARY_HISTORY = "stock_update_history.jsonl"
# Offers with a known URL that Ozon never created (sku 0): skipped, counted in the summary.
NOT_CREATED_SKIPPED = set()
# offer_id -> Ozon's numeric SKU, from the same /v3/product/list pass. Only used for the
# run-history `examples` (task #200).
SKU_BY_OFFER_ID = {}
# offer_id -> the M&S page size label that matched it (e.g. "42 (UK 14REG)"). Only used for
# the run-history `examples` (task #226); filled by build_stock_updates_for_url.
SIZE_BY_OFFER_ID = {}
# Longest size text kept in an example.
STOCK_EXAMPLE_SIZE_MAX = 40
# How many stock-updated examples each run records in its history line.
STOCK_EXAMPLES_COUNT = 3
# Task #344: a page that reads fine but lacks the identifier an offer needs (no article code /
# no parent_sku) is "unverifiable", not "wrong URL". It is re-fetched once after this wait, at
# most MAX_UNVERIFIABLE_REFETCHES times per run (caps the extra time when the code disappears
# site-wide); offers still unverifiable are left as they are on Ozon (nothing pushed).
UNVERIFIABLE_REFETCH_WAIT_S = 3
MAX_UNVERIFIABLE_REFETCHES = 100
# Re-fetches done in this run (reset by main()).
UNVERIFIABLE_REFETCHES = 0
# One record per page whose offers were left unchanged: {url, offer_ids, page_parent_sku,
# refetched}. Filled by build_stock_updates_for_url, cleared by main().
UNVERIFIABLE_PAGES = []
UNVERIFIABLE_LOG = "stock_refresh_unverifiable.jsonl"       # appended, one line per such page
UNVERIFIABLE_SUMMARY_FILE = "unverifiable_offer_ids.txt"    # rewritten every run, empty when none
# Task #400: this run's pages and stocks for the products list (product_register.py), rewritten every run.
# The products list is rebuilt in the folder that holds this file.
MS_LAST_RUN_FILE = "ms_stock_last_run.json"
MS_LAST_RUN_VERSION = 1

# Task #466: every page this job reads with product data -> its identity and price, saved to PAGE_PRICES_FILE
# (gitignored) so the 05:00 price refresh (refresh_prices.py) reuses today's reads instead of fetching every M&S
# page again (12-23: 5,164 pages, 05:00-08:46, the price job past its 4 h task limit). Written by main() every
# PAGE_PRICES_SAVE_EVERY pages and at the end (never by --compare); a write failure is one WARNING line.
PAGE_PRICES_FILE = "ms_page_prices_today.json"
PAGE_PRICES_VERSION = 1
PAGE_PRICES_SAVE_EVERY = 200
PAGE_PRICES = {}   # url -> {read_at, article_code, parent_sku, code_source, price, currency}

# Task #471 (health check job-ms-stock 2026-12-24: the task ended 0x41306): on a slow-network night the job read
# pages for 10+ hours and Task Scheduler stopped it at its PT5H limit before anything was pushed. main() now
# stops reading new pages MAX_READ_MINUTES after its start (time.monotonic), pushes what it read and leaves the
# offers of the pages not read at their Ozon stock (never zeroed). Those pages are saved to UNREAD_PAGES_FILE
# (gitignored) and read first the next run. 255 min leaves ~45 min of the PT5H for the push, the history line and
# the products list. `--max-read-minutes N` overrides it for a manual run (0 = no limit); --compare has no limit
# unless the flag is given.
MAX_READ_MINUTES = 255
UNREAD_PAGES_FILE = "ms_stock_unread_pages.json"
UNREAD_PAGES_VERSION = 1
UNREAD_PAGES_MAX_AGE_DAYS = 3
NOT_READ_WARNING = "not read: time limit"


def _now_s():
    """The clock the read budget uses (tests replace it)."""
    return time.monotonic()


def load_unread_pages(path=None, now=None):
    """(urls in their saved order, the file's date) from UNREAD_PAGES_FILE; ([], None) for a missing, corrupt,
    malformed or more than UNREAD_PAGES_MAX_AGE_DAYS old file. Never raises."""
    try:
        with open(path or UNREAD_PAGES_FILE, encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or not isinstance(doc.get("pages"), list):
            return [], None
        day = datetime.strptime(str(doc.get("date")), "%Y-%m-%d")
        now = now if isinstance(now, datetime) else datetime.now()
        age = (now.date() - day.date()).days
        if age < 0 or age > UNREAD_PAGES_MAX_AGE_DAYS:
            return [], None
        seen, urls = set(), []
        for u in doc["pages"]:
            if isinstance(u, str) and u and u not in seen:
                seen.add(u)
                urls.append(u)
        return urls, doc.get("date")
    except Exception:
        return [], None


def write_unread_pages(urls, run_started_at=None, path=None, now=None):
    """Writes UNREAD_PAGES_FILE atomically (.tmp, then os.replace); an empty list on a full run. Returns True
    when written; a failure is one WARNING line, never raises."""
    target = path or UNREAD_PAGES_FILE
    try:
        now = now if isinstance(now, datetime) else datetime.now()
        payload = {"version": UNREAD_PAGES_VERSION, "date": now.strftime("%Y-%m-%d"),
                   "run_started_at": run_started_at, "pages": list(urls or [])}
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, target)
        return True
    except Exception as e:
        print(f"WARNING: could not write {os.path.basename(str(target))}: {type(e).__name__}: {e}")
        return False


def carried_over_first(offer_ids_by_url, carried):
    """offer_ids_by_url reordered: the carried-over URLs it holds first (in their saved order), then the rest in
    their own order. -> (new dict, how many were moved to the front)."""
    front = [u for u in carried if u in offer_ids_by_url]
    front_set = set(front)
    out = {u: offer_ids_by_url[u] for u in front}
    out.update((u, ids) for u, ids in offer_ids_by_url.items() if u not in front_set)
    return out, len(front)


def time_limit_line(minutes, pages_not_read, offers_not_read):
    return (f"Time limit: stopped reading after {minutes} min (MAX_READ_MINUTES), {pages_not_read} page(s) not read "
            f"({offers_not_read} offer(s) keep their Ozon stock) - read first next run.")


def _json_value(value):
    """A price / code value as JSON keeps it: str, int or finite float as is; anything else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, (int, str)):
        return value
    return None


def remember_page_price(url, variant_rows, now=None):
    """Records one page read (the FINAL rows, after any re-read) in PAGE_PRICES, from the first row like
    refresh_prices._page_fields. Never raises."""
    try:
        if not url or not variant_rows:
            return
        first = variant_rows[0] or {}
        now = now if isinstance(now, datetime) else datetime.now()
        PAGE_PRICES[str(url)] = {
            "read_at": now.isoformat(timespec="seconds"),
            "article_code": _json_value(first.get("ms_article_code")),
            "parent_sku": _json_value(first.get("parent_sku")),
            "code_source": _json_value(first.get("ms_article_code_source")),
            "price": _json_value(first.get("price")),
            "currency": _json_value(first.get("currency")),
        }
    except Exception:
        pass


def save_page_prices(started_at=None, path=None, now=None):
    """Writes PAGE_PRICES to PAGE_PRICES_FILE atomically (.tmp, then os.replace). An existing file of the same
    local date keeps its other pages (a re-run the same day adds to it); another date's file is replaced.
    Returns True when written; a failure is one 'WARNING: could not write ...' line, never raises."""
    target = path or PAGE_PRICES_FILE
    try:
        now = now if isinstance(now, datetime) else datetime.now()
        today = now.strftime("%Y-%m-%d")
        pages = {}
        try:
            with open(target, encoding="utf-8") as f:
                old = json.load(f)
            if isinstance(old, dict) and old.get("date") == today and isinstance(old.get("pages"), dict):
                pages.update(old["pages"])
                started_at = started_at or old.get("started_at")
        except (OSError, ValueError):
            pass
        pages.update(PAGE_PRICES)
        payload = {"version": PAGE_PRICES_VERSION, "date": today, "started_at": started_at,
                   "updated_at": now.isoformat(timespec="seconds"), "pages": pages}
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, target)
        return True
    except Exception as e:
        print(f"WARNING: could not write {os.path.basename(str(target))}: {type(e).__name__}: {e}")
        return False


def _example_size(size_for, oid):
    """Cleaned size text for an example: stripped, at most STOCK_EXAMPLE_SIZE_MAX chars, else None."""
    try:
        value = (size_for or {}).get(oid)
        if value is None or isinstance(value, bool):
            return None
        text = str(value).strip()
        return text[:STOCK_EXAMPLE_SIZE_MAX] or None
    except Exception:
        return None


def pick_stock_examples(before, after, url_for, sku_for, exclude=(), k=STOCK_EXAMPLES_COUNT, rng=None,
                        size_for=None):
    """Up to k random offers whose stock changed in this run (before[oid] != after[oid]),
    leaving out `exclude` (failed / routing-skipped offers). Each one is
    {"offer_id", "sku", "url", "stock_before", "stock_after", "size"}; size comes from
    `size_for` (task #226) and is None when unknown. Reporting only: returns []
    when `before` is None and never raises."""
    try:
        if before is None or not after:
            return []
        excluded = set(exclude or ())
        url_for = url_for or {}
        sku_for = sku_for or {}
        changed = sorted(oid for oid, new in after.items()
                         if oid not in excluded and before.get(oid) is not None and before[oid] != new)
        if not changed:
            return []
        picked = (rng or random).sample(changed, min(int(k), len(changed)))
        examples = []
        for oid in picked:
            sku = sku_for.get(oid)
            try:
                sku = int(sku) if sku not in (None, "", 0, "0") else None
            except (TypeError, ValueError):
                sku = None
            examples.append({"offer_id": oid, "sku": sku, "url": url_for.get(oid) or None,
                             "stock_before": before[oid], "stock_after": after[oid],
                             "size": _example_size(size_for, oid)})
        return examples
    except Exception as e:
        print(f"(summary) couldn't pick stock examples: {e}")
        return []


def snapshot_ozon_stock(offer_ids):
    """offer_id -> total stock Ozon holds right now (all warehouses), or None
    if it couldn't be read. Uses margin_pricing.get_real_stock — the repo's one
    reliable stock source (/v4/product/info/stocks)."""
    try:
        from margin_pricing import get_real_stock
        return get_real_stock(list(offer_ids))
    except Exception as e:
        print(f"(summary) couldn't read current Ozon stock for comparison: {e}")
        return None


def write_stock_summary(stats, before, after, skipped):
    """Compares Ozon's pre-push stock (before) with the values pushed (after)
    and appends one line to STOCK_SUMMARY_HISTORY."""
    try:
        cmp = {"increased": 0, "decreased": 0, "unchanged": 0,
               "zero_to_stock": 0, "stock_to_zero": 0, "no_prior_value": 0,
               "units_before": 0, "units_after": 0}
        if before is not None:
            for oid, new in after.items():
                if oid in skipped:
                    continue
                if oid not in before:
                    cmp["no_prior_value"] += 1
                    continue
                old = before[oid]
                cmp["units_before"] += old
                cmp["units_after"] += new
                if new > old:
                    cmp["increased"] += 1
                elif new < old:
                    cmp["decreased"] += 1
                else:
                    cmp["unchanged"] += 1
                if old == 0 and new > 0:
                    cmp["zero_to_stock"] += 1
                elif old > 0 and new == 0:
                    cmp["stock_to_zero"] += 1
        stats["comparison"] = cmp if before is not None else None
        stats["finished_at"] = datetime.now().isoformat(timespec="seconds")
        with open(STOCK_SUMMARY_HISTORY, "a", encoding="utf-8") as f:
            f.write(json.dumps(stats, ensure_ascii=False) + "\n")
        print(f"(summary) written to {STOCK_SUMMARY_HISTORY}: {json.dumps(stats.get('comparison'))}")
    except Exception as e:
        print(f"(summary) couldn't write stock summary: {e}")


def load_legacy_url_map(path=LEGACY_URL_MAP_FILE):
    """offer_id -> M&S URL, from the business-supplied mapping. Returns {} if the
    file doesn't exist yet (it's optional)."""
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")
        url_map = dict(zip(df["ID"], df["URL"]))
    except FileNotFoundError:
        url_map = {}
    # Overlay pages find_missing_costs.py found via M&S search and verified as the
    # same product (2026-11-23) — they replace dead / wrong legacy URLs.
    try:
        found = pd.read_csv("found_product_urls.csv", encoding="utf-8-sig")
        url_map.update(zip(found["ID"], found["URL"]))
    except FileNotFoundError:
        pass
    return url_map


def fetch_live_offer_ids_matching(candidate_offer_ids):
    """Returns (matching_live_offer_ids, total_live_count) — the subset of
    candidate_offer_ids that are currently live on Ozon (any prefix), plus
    the total live product count from the same pagination pass. Avoids
    assuming a prefix, since legacy_product_urls.csv covers MS-, MAR-,
    SML-, MARKS-, and MARK- offer_ids."""
    candidates = set(candidate_offer_ids)
    live_matches = set()
    total_live = 0
    NOT_CREATED_SKIPPED.clear()
    SKU_BY_OFFER_ID.clear()
    cursor = ""
    while True:
        params = {"filter": {}, "limit": 1000}
        if cursor:
            params["last_id"] = cursor
        result = call("/v3/product/list", params)
        page = result.get("result", {})
        items = page.get("items", [])
        total_live += len(items)
        for item in items:
            oid = item.get("offer_id", "")
            if oid in candidates:
                if item.get("sku"):
                    SKU_BY_OFFER_ID[oid] = item.get("sku")
                # Owner rule 2026-11-30: only offers Ozon actually created (sku != 0). Ozon
                # rejects every stock push to the others ("Product is not created").
                if is_created(item):
                    live_matches.add(oid)
                else:
                    NOT_CREATED_SKIPPED.add(oid)
        cursor = page.get("last_id")
        if not cursor or not items:
            break
    return live_matches, total_live


def load_pipeline_url_map(live_offer_ids, path=PRODUCTS_CSV, by_colour=None):
    """offer_id -> M&S URL, derived by matching products.csv's ms_article_code/
    parent_sku against live offer_ids (substring match, same as category_priority's
    product_already_live), for products this pipeline itself crawled."""
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")
    except FileNotFoundError:
        return {}

    # Owner 2026-12-22: one page per COLOUR. Before, the first page of each T-code went to every colour of it
    # (drop_duplicates on the code), so 771 pages carried the offers of several colours. A T-coded offer now gets
    # the page of its exact code whose colour is its colour token; without one, the code's first page as before
    # (the read-time colour check moves it to its colour's page or skips it). Offers without a T-code keep the
    # old substring rule on the parent SKU.
    if not (COLOUR_CHECK if by_colour is None else by_colour):
        url_map = {}
        for _, row in df.drop_duplicates("ms_article_code").iterrows():
            article_code = row.get("ms_article_code")
            parent_sku = row.get("parent_sku")
            url = row.get("url")
            if pd.isna(url):
                continue
            for oid in live_offer_ids:
                if oid in url_map:
                    continue
                if (article_code and str(article_code) in oid) or (parent_sku and str(parent_sku) in oid):
                    url_map[oid] = url
        return url_map
    url_map = {}
    pages_by_code = {}     # code -> [(colour key, url)] in file order, one per page
    first_rows = []
    for _, row in df.drop_duplicates("url").iterrows():
        url = row.get("url")
        code = row.get("ms_article_code")
        if pd.isna(url):
            continue
        if isinstance(code, str) and code:
            pages_by_code.setdefault(code, []).append((colour_key(row.get("color")), url))
    for _, row in df.drop_duplicates("ms_article_code").iterrows():
        if not pd.isna(row.get("url")):
            first_rows.append(row)
    for oid in live_offer_ids:
        code = extract_article_code_from_offer_id(oid)
        pages = pages_by_code.get(code) if code else None
        if pages:
            tok = offer_colour_token(oid)
            same = [u for c, u in pages if tok and c == tok]
            url_map[oid] = same[0] if same else pages[0][1]
    for row in first_rows:
        parent_sku = row.get("parent_sku")
        if not parent_sku or pd.isna(parent_sku):
            continue
        for oid in live_offer_ids:
            if oid not in url_map and not extract_article_code_from_offer_id(oid) and str(parent_sku) in oid:
                url_map[oid] = row.get("url")
    return url_map


def extract_size_token(offer_id):
    """MS-T61004100-KAHVE-34 -> '34', MS-T81006849L-PINKMIX-40 -> '40',
    MAR-T61005100X-46EU -> '46' (legacy MAR- offer_ids append a literal 'EU'
    suffix on numeric sizes — confirmed on real data — which this strips so
    it lines up with the plain EU number extracted from a fresh M&S page).
    The size token is always the last hyphen-separated segment."""
    if "-" not in offer_id:
        return None
    token = offer_id.rsplit("-", 1)[-1]
    if token.endswith("EU") and token[:-2].isdigit():
        return token[:-2]
    return token


def verify_url_matches_offer_id(offer_id, page_article_code, page_parent_sku):
    """Confirms the page we're about to trust for offer_id's stock is actually
    THIS product, not some other product that happens to share a URL mapping
    entry (e.g. a stale/wrong row in legacy_product_urls.csv, or two products
    whose SKUs were transposed when the mapping was compiled). Checks the
    offer_id's own embedded identifier — article code for T-coded products,
    parent_sku for legacy numeric-SKU offer_ids — against what the fresh page
    itself reports. Returns True only when we have a positive match; an
    offer_id with neither identifier resolvable is treated as unverifiable
    (False) rather than trusted by default."""
    offer_article_code = extract_article_code_from_offer_id(offer_id)
    if offer_article_code:
        return page_article_code is not None and str(page_article_code) == offer_article_code

    # Legacy numeric-SKU offer_id (e.g. "MS-10000000601019-S") — the SKU is
    # embedded directly, check it against the page's own parent_sku.
    for token in offer_id.split("-"):
        if token.isdigit() and len(token) >= 9 and page_parent_sku and str(page_parent_sku) == token:
            return True
    return False


def _blank(value):
    """True for None, NaN and empty / whitespace-only text."""
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN
        return True
    return not str(value).strip()


def page_identity_missing(offer_id, page_article_code, page_parent_sku):
    """True when the page lacks the identifier THIS offer needs to be verified
    (task #344): the article code for a T-coded offer, parent_sku for a legacy
    numeric-SKU offer (a hyphen token of 9+ digits). Such an offer is
    "unverifiable", not "wrong URL". False otherwise, including offers with no
    identifier of their own (they stay "wrong URL" -> 0). Pure, never raises."""
    try:
        offer_id = str(offer_id or "")
        if extract_article_code_from_offer_id(offer_id):
            return _blank(page_article_code)
        if any(t.isdigit() and len(t) >= 9 for t in offer_id.split("-")):
            return _blank(page_parent_sku)
        return False
    except Exception:
        return False


def _classify_offers(offer_ids, page_article_code, page_parent_sku):
    """(verified, unverifiable, wrong_url) lists, in offer_ids order."""
    verified, unverifiable, wrong_url = [], [], []
    for offer_id in offer_ids:
        if verify_url_matches_offer_id(offer_id, page_article_code, page_parent_sku):
            verified.append(offer_id)
        elif page_identity_missing(offer_id, page_article_code, page_parent_sku):
            unverifiable.append(offer_id)
        else:
            wrong_url.append(offer_id)
    return verified, unverifiable, wrong_url


def _page_identity(variant_rows):
    """(article code, parent_sku, code source) from a page's first row."""
    first = variant_rows[0] or {}
    return first.get("ms_article_code"), first.get("parent_sku"), first.get("ms_article_code_source")


def _code_source_note(source):
    """' [code from product_base_code]' when the article code came from a fallback source."""
    if not source or source == "unique_product_id":
        return ""
    return f" [code from {source}]"


def _remember_size(offer_id, label):
    """Records the matched page size label for the history examples. Never raises."""
    try:
        if label:
            SIZE_BY_OFFER_ID[offer_id] = label
    except Exception:
        pass


# ---- Colour check (owner 2026-12-22) ------------------------------------------------------------------------
# Four Ozon orders came in for M&S colours that were sold out on the site. The job matched an offer to its page by
# T-code and size only, never by colour:
#  - a colour page's size buttons fill a size that colour does not have with ANOTHER colour's variant and that
#    variant's data-stock (the BLUE MIX 5-pack page: size 42 = the BLACK pack, stock 31);
#  - products.csv gave every colour of a T-code the same (first) page, so 771 pages carried the offers of several
#    colours (12-22: 8,662 offers) and every colour got the page colour's stock.
# Now each page's data view (`<page>?format=json`, M&S's Akinon shop) is read as well: it names the page's own
# colour (integration_color), every size option's variant SKU and colour, and every colour's page. A size shown
# in another colour counts as 0 for this page's offers; an offer whose colour token is another colour of the
# product moves to that colour's page (main() reads it there); a page whose data view can't be read pushes
# nothing for its offers (left as they are on Ozon, never zeroed: the 12-02 incident zeroed 1,800 offers).
# THE SWITCH: ON since 2026-12-22 (owner, after the --compare run: 515 offers to 0 whose size exists only in
# another colour, 425 read on their own colour's page; "push it for daily task"). It applies to the nightly 01:00
# run and the 08:30 new-products stock job. False = exactly the old behaviour (no colour check, the old
# one-page-per-T-code map): the quick undo.
COLOUR_CHECK = True
COLOUR_JSON_TIMEOUT_S = 20
COLOUR_SKIPPED = {}            # offer_id -> why nothing was pushed (colour unknown / page data view unreadable)
COLOUR_ZEROED = {}             # offer_id -> {"size", "shown_colour", "shown_stock"}: a size shown in another colour
COLOUR_MOVED = {}              # offer_id -> {"from", "to", "colour"}: read on its own colour's page instead
_TR_FOLD = str.maketrans("ıİşŞçÇğĞöÖüÜ", "iIsScCgGoOuU")


def colour_key(text):
    """'Blue Mix' / 'BLUEMIX' / 'mavi mix' -> 'BLUEMIX' / 'MAVIMIX': Turkish letters folded, only A-Z and 0-9."""
    return re.sub(r"[^A-Z0-9]", "", str(text or "").translate(_TR_FOLD).upper())


def offer_colour_token(offer_id):
    """The colour part of an MS-<T-code>-<COLOUR>-<size> offer ('MAVI', 'DARKAUBERGINE'); '' for any other shape."""
    parts = str(offer_id or "").split("-")
    if len(parts) < 4 or not extract_article_code_from_offer_id(parts[1]) or parts[1] != \
            extract_article_code_from_offer_id(parts[1]):
        return ""
    return colour_key(parts[2])


def colour_json_url(url):
    return url + ("&" if "?" in url else "?") + "format=json"


def fetch_page_colours(url):
    """The page's data view -> {"own": its colour, "sku_colour": {size variant SKU: colour}, "colours": [{value,
    label, url}]}. Raises on a failed read; tests replace it."""
    from crawler import scraper
    # M&S redirects a sold-out variant's page (302) to another size of the same colour and drops ?format=json on
    # the way (seen 2026-12-22), so the redirects are followed here with format=json put back on every hop.
    target = colour_json_url(url)
    for _hop in range(6):
        resp = scraper.get(target, timeout=COLOUR_JSON_TIMEOUT_S, allow_redirects=False)
        if resp.status_code not in (301, 302, 303, 307, 308) or not resp.headers.get("location"):
            break
        nxt = urljoin(target, resp.headers["location"])
        target = nxt if "format=json" in nxt else colour_json_url(nxt.rstrip("&"))
    resp.raise_for_status()
    data = resp.json()
    product = data.get("product") or {}
    own = (product.get("attributes") or {}).get("integration_color")
    sku_colour, colours = {}, []
    for variant in data.get("variants") or []:
        key = variant.get("attribute_key")
        for opt in variant.get("options") or []:
            prod = opt.get("product") or {}
            colour = (prod.get("attributes") or {}).get("integration_color")
            if key == "integration_size" and prod.get("sku"):
                sku_colour[str(prod["sku"])] = colour
            elif key == "integration_color":
                colours.append({"value": opt.get("value"), "label": opt.get("label"), "url": prod.get("absolute_url")})
    return {"own": own, "sku_colour": sku_colour, "colours": colours}


def apply_colour_check(url, offer_ids, variant_rows, info, move_to=None):
    """(offers kept on this page, rows with other colours' sizes at 0, {size label: (shown colour, shown stock)}).
    Pure apart from COLOUR_SKIPPED / COLOUR_MOVED and `move_to` ({colour page url: [offer_id]}, given by main()).
    An offer is this page's colour when its colour token is the page colour (English value or Turkish label) or
    names no colour of the product (old Turkish tokens such as MAVI for "BLUE MIX": the URL mapping is trusted);
    one naming exactly one other colour moves to that colour's page (once); anything else is skipped."""
    own = colour_key(info.get("own"))
    kept = []
    for oid in offer_ids:
        tok = offer_colour_token(oid)
        hits = [c for c in info.get("colours") or []
                if tok and tok in (colour_key(c.get("value")), colour_key(c.get("label")))]
        if not tok or tok == own or not hits or any(colour_key(c.get("value")) == own for c in hits):
            kept.append(oid)
            continue
        if len(hits) > 1 or not hits[0].get("url"):
            COLOUR_SKIPPED[oid] = f"colour {tok} matches {len(hits)} colours of the product - not pushed"
            continue
        target = urljoin(url, hits[0]["url"])
        if move_to is None or oid in COLOUR_MOVED:
            COLOUR_SKIPPED[oid] = f"belongs to colour {hits[0].get('value')} ({target}), read on another page"
            continue
        COLOUR_MOVED[oid] = {"from": url, "to": target, "colour": hits[0].get("value")}
        move_to.setdefault(target, []).append(oid)
    rows, zeroed = [], {}
    sku_colour = info.get("sku_colour") or {}
    for v in variant_rows:
        shown = sku_colour.get(str(v.get("variant_sku") or ""))
        if shown and colour_key(shown) != own:
            label = (v.get("size_label") or "").strip()
            zeroed[label] = (shown, v.get("stock_count"))
            v = dict(v, stock_count=0)
        rows.append(v)
    return kept, rows, zeroed


def build_stock_updates_for_url(url, offer_ids_for_url, move_to=None):
    """Re-fetches one M&S product page and returns (updates, unmatched,
    wrong_url, warning): updates is [{offer_id, stock}, ...] for every
    offer_id in offer_ids_for_url except the "unverifiable" ones (see
    below), since both discrepancy cases below still get a stock value (0),
    just via a different path than a real page match; unmatched and
    wrong_url are reported alongside for visibility even though their
    offer_ids are also present in updates.

    unmatched = identity matches but the specific size doesn't appear on the
    page (e.g. a size Ozon still lists that M&S no longer sells in this
    color, confirmed on real data, see MS-T61008800T-ROSEQUARTZ-54).
    wrong_url = the offer_id's embedded article code/SKU does NOT match this
    page at all — the URL mapping entry itself is wrong and needs correcting.

    Business decision (2026-08-26): for both cases there's no reliable stock
    source for that offer_id right now, so it's set to 0 (treated as sold
    out) rather than left at a possibly-stale prior value. The distinction
    still matters operationally: unmatched is usually a discontinued size,
    wrong_url means the mapping data itself needs fixing — hence both stay
    separately logged even though the resulting stock action is the same.

    Unverifiable (task #344): an offer that fails the identity check only
    because the page lacks the identifier it needs (page_identity_missing:
    no article code for a T-coded offer, no parent_sku for a legacy
    numeric-SKU one) is NOT wrong_url. The page is re-fetched once after
    UNVERIFIABLE_REFETCH_WAIT_S (while UNVERIFIABLE_REFETCHES is under
    MAX_UNVERIFIABLE_REFETCHES); good rows from the second read replace the
    first for the code and the stock, and every offer is re-classified. A
    failed or empty second read keeps the first rows. Offers still
    unverifiable are in none of updates / unmatched / wrong_url (their stock
    on Ozon is left as it is), get one record in UNVERIFIABLE_PAGES and are
    named in the warning; a page with only such offers returns
    ([], [], [], warning). The warning never starts with / contains
    "fetch error" and is never "no product data found on page", the two
    strings main() counts as failed pages. Fetch errors and pages without
    product data on the FIRST read are unchanged (zeroed as unmatched)."""
    global UNVERIFIABLE_REFETCHES
    try:
        variant_rows = extract_product(url)
    except Exception as e:
        zeroed = [{"offer_id": oid, "stock": 0} for oid in offer_ids_for_url]
        return zeroed, list(offer_ids_for_url), [], f"fetch error: {e}"

    if not variant_rows:
        zeroed = [{"offer_id": oid, "stock": 0} for oid in offer_ids_for_url]
        return zeroed, list(offer_ids_for_url), [], "no product data found on page"

    all_offer_ids = list(offer_ids_for_url)
    page_article_code, page_parent_sku, code_source = _page_identity(variant_rows)
    verified_offer_ids, unverifiable, wrong_url = _classify_offers(
        all_offer_ids, page_article_code, page_parent_sku)

    refetched, refetch_note = False, ""
    if unverifiable and UNVERIFIABLE_REFETCHES < MAX_UNVERIFIABLE_REFETCHES:
        # The identifier may only be missing from this one response: read the page once more.
        time.sleep(UNVERIFIABLE_REFETCH_WAIT_S)
        UNVERIFIABLE_REFETCHES += 1
        refetched = True
        try:
            second_rows = extract_product(url)
        except Exception as e:
            second_rows = None
            refetch_note = f" (second read failed: {type(e).__name__})"
        if second_rows:
            variant_rows = second_rows
            page_article_code, page_parent_sku, code_source = _page_identity(variant_rows)
            verified_offer_ids, unverifiable, wrong_url = _classify_offers(
                all_offer_ids, page_article_code, page_parent_sku)
        elif not refetch_note:
            refetch_note = " (second read had no product data)"

    remember_page_price(url, variant_rows)   # task #466: for the 05:00 price refresh

    unverifiable_warning = None
    if unverifiable:
        try:
            UNVERIFIABLE_PAGES.append({"url": url, "offer_ids": list(unverifiable),
                                       "page_parent_sku": page_parent_sku, "refetched": refetched})
        except Exception:
            pass
        missing = []
        if _blank(page_article_code):
            missing.append("no article code")
        if _blank(page_parent_sku):
            missing.append("no SKU")
        reason = " / ".join(missing or ["no identifier"]) + " on the page"
        how = (f"re-fetched once{refetch_note}" if refetched
               else f"not re-fetched (limit of {MAX_UNVERIFIABLE_REFETCHES} re-fetches per run reached)")
        unverifiable_warning = (f"{len(unverifiable)} offer_id(s) left unchanged: {reason} "
                                f"(page SKU {page_parent_sku!r}), {how} — stock not pushed")

    code_note = _code_source_note(code_source)
    if not verified_offer_ids:
        if not wrong_url:
            # Only unverifiable offers: nothing to push for this page.
            return [], [], [], unverifiable_warning
        zeroed = [{"offer_id": oid, "stock": 0} for oid in wrong_url]
        warning = (
            f"URL does not match ANY of the {len(wrong_url)} offer_id(s) mapped to it "
            f"(page is article {page_article_code!r} / SKU {page_parent_sku!r}){code_note} — mapping entry needs correcting."
        )
        if unverifiable_warning:
            warning += "; " + unverifiable_warning
        return zeroed, [], wrong_url, warning

    wrong_url_updates = [{"offer_id": oid, "stock": 0} for oid in wrong_url]
    offer_ids_for_url = verified_offer_ids

    zeroed_by_label = {}
    if COLOUR_CHECK and offer_ids_for_url:
        try:
            info = fetch_page_colours(url)
            problem = None if info and info.get("own") else "the page's data view names no colour"
        except Exception as e:
            info, problem = None, f"page data view unreadable ({type(e).__name__}: {str(e)[:120]})"
        if problem:
            for oid in offer_ids_for_url:
                COLOUR_SKIPPED[oid] = f"colour not checked: {problem} - not pushed"
            offer_ids_for_url = []
        else:
            offer_ids_for_url, variant_rows, zeroed_by_label = apply_colour_check(
                url, offer_ids_for_url, variant_rows, info, move_to)

    # Match each fresh page variant to an offer_id by its size token. This can't
    # assume the offer_id's trailing token was built via ozon_mapping's UK->RU
    # conversion table — legacy/manually-uploaded offer_ids were confirmed (on
    # real data) to instead use the EU size number M&S displays directly on the
    # page (e.g. label "46 (UK 18)" -> offer_id ends "-46", not "-52" as the
    # UK->RU table would give for UK 18). So we match on BOTH candidates: the
    # label's own leading EU number, and the letter size when present. Whichever
    # one is present on the label is tried; a numeric offer_id token only matches
    # a numeric label EU number, a letter token only matches a letter label.
    fresh_by_size_token = {}
    # Socks: the offer_id ends in the whole range token ("-3-6Yaş", "-355-38", see
    # ozon_mapping.map_sock_size_to_offer_id_token), which extract_size_token cuts at the last
    # "-" -- found 2026-11-27: every M&S sock offer was zeroed nightly. Matched on the suffix.
    sock_tokens = {}
    # Same keys -> the page's size label; reporting only (examples, task #226).
    label_by_size_token, label_by_sock_token = {}, {}
    # Task #439: M&S lists one size in several fits on a page ("36 (UK 8REG)", "36 (UK 8SHT)", "36 (UK 8LNG)";
    # 706 colour pages on 2026-12-20). A fit row belongs to its own offer ("-36SHT", the token the build makes),
    # so it is keyed by that token, and it gives the plain "36" / letter key only when no regular row of the
    # page does (a page that lists fit sizes only: as before). Before, the last row won, so a regular "-36"
    # offer could get the short or long row's stock.
    plain_from_regular = set()
    for v in variant_rows:
        label = (v.get("size_label") or "").strip()
        stock = v.get("stock_count")
        stock = stock if stock is not None else 0

        fit = split_fit(label)[1]
        if fit:
            fit_token = map_size_to_eu(label)[0]
            if fit_token:
                fresh_by_size_token[fit_token.upper()] = stock
                label_by_size_token[fit_token.upper()] = label
        eu_size = extract_eu_size(label)
        letter_size = extract_letter_size(label)

        for plain in (eu_size, letter_size):
            if not plain or (fit and plain in plain_from_regular):
                continue
            fresh_by_size_token[plain] = stock
            label_by_size_token[plain] = label
            if not fit:
                plain_from_regular.add(plain)
        sock_token, _w = map_sock_size_to_offer_id_token(label)
        if sock_token and "-" in sock_token:
            sock_tokens["-" + sock_token.upper()] = stock
            label_by_sock_token["-" + sock_token.upper()] = label

    updates = []
    unmatched = []
    for offer_id in offer_ids_for_url:
        size_token = extract_size_token(offer_id)
        sock_hit = next((s for t, s in sock_tokens.items() if offer_id.upper().endswith(t)), None)
        if sock_hit is not None:
            updates.append({"offer_id": offer_id, "stock": sock_hit})
            sock_key = next((t for t in sock_tokens if offer_id.upper().endswith(t)), None)
            _remember_size(offer_id, label_by_sock_token.get(sock_key))
        elif size_token and size_token.upper() in fresh_by_size_token:
            updates.append({"offer_id": offer_id, "stock": fresh_by_size_token[size_token.upper()]})
            _remember_size(offer_id, label_by_size_token.get(size_token.upper()))
        elif size_token and size_token in fresh_by_size_token:
            updates.append({"offer_id": offer_id, "stock": fresh_by_size_token[size_token]})
            _remember_size(offer_id, label_by_size_token.get(size_token))
        else:
            # Right product (identity verified above), but this exact size
            # doesn't appear on the page at all today — treated as sold out /
            # discontinued rather than "unknown", so stock is zeroed rather
            # than left at a possibly-stale prior value (business decision,
            # 2026-08-26). Still logged as unmatched for visibility.
            updates.append({"offer_id": offer_id, "stock": 0})
            unmatched.append(offer_id)

    for u in updates:
        shown = zeroed_by_label.get(SIZE_BY_OFFER_ID.get(u["offer_id"]) or "")
        if shown:
            COLOUR_ZEROED[u["offer_id"]] = {"size": SIZE_BY_OFFER_ID.get(u["offer_id"]), "shown_colour": shown[0],
                                            "shown_stock": shown[1]}
    updates.extend(wrong_url_updates)

    warnings = []
    if unmatched:
        warnings.append(f"{len(unmatched)} offer_id(s) had no matching size on the fresh page — stock set to 0")
    if wrong_url:
        warnings.append(
            f"{len(wrong_url)} offer_id(s) mapped to this URL do NOT belong to it "
            f"(page is article {page_article_code!r} / SKU {page_parent_sku!r}){code_note} — mapping entry needs correcting"
        )
    if unverifiable_warning:
        warnings.append(unverifiable_warning)
    warning = "; ".join(warnings) if warnings else None
    return updates, unmatched, wrong_url, warning


def _key(entry):
    """(offer_id, warehouse_id) — routing can produce two payload rows per
    offer_id (target warehouse + zeroed other warehouse), so matching a
    result back to its request must include warehouse_id, not offer_id alone."""
    return (entry["offer_id"], entry["warehouse_id"])


# offer_ids with at least one failed warehouse row in this run — routing sends
# 2 rows per product (target warehouse + zeroed other one), so row counts are
# ~2x product counts; this lets the summary report PRODUCTS, not rows.
FAILED_OFFER_IDS = set()


def push_stock_updates(updates):
    total_ok, total_failed = 0, 0
    retry_queue = []
    for i in range(0, len(updates), BATCH_SIZE):
        batch = updates[i:i + BATCH_SIZE]
        print(f"Updating batch {i // BATCH_SIZE + 1} ({len(batch)} items)...")
        result = call("/v2/products/stocks", {"stocks": batch})
        for r in result.get("result", []):
            key = (r["offer_id"], r["warehouse_id"])
            if r.get("updated"):
                total_ok += 1
            elif any(e.get("code") == "TOO_MANY_REQUESTS" for e in r.get("errors", [])):
                retry_queue.append(next(u for u in batch if _key(u) == key))
            else:
                total_failed += 1
                FAILED_OFFER_IDS.add(r.get("offer_id"))
                errors = "; ".join(e.get("message", str(e)) for e in r.get("errors", []))
                print(f"  FAIL {r.get('offer_id')} @ {r.get('warehouse_id')}: {errors}")

    if retry_queue:
        print(f"\n{len(retry_queue)} item(s) hit the per-offer rate limit — waiting 20s and retrying once...")
        time.sleep(20)
        # /v2/products/stocks caps at 100 items per call -- batch the retry
        # the same way as the initial pass (same bug/fix as update_stocks.py,
        # confirmed live 2026-08-28: an unbatched retry queue over 100 items
        # crashes the whole step with a 400 error).
        for i in range(0, len(retry_queue), BATCH_SIZE):
            batch = retry_queue[i:i + BATCH_SIZE]
            result = call("/v2/products/stocks", {"stocks": batch})
            for r in result.get("result", []):
                if r.get("updated"):
                    total_ok += 1
                else:
                    total_failed += 1
                    FAILED_OFFER_IDS.add(r.get("offer_id"))
                    errors = "; ".join(e.get("message", str(e)) for e in r.get("errors", []))
                    print(f"  FAIL (after retry) {r.get('offer_id')} @ {r.get('warehouse_id')}: {errors}")

    return total_ok, total_failed


def unverifiable_offer_ids(pages=None):
    """Sorted distinct offer_ids of the UNVERIFIABLE_PAGES records."""
    ids = set()
    for rec in (UNVERIFIABLE_PAGES if pages is None else pages) or []:
        try:
            ids.update(rec.get("offer_ids") or [])
        except Exception:
            continue
    return sorted(ids)


def write_unverifiable_files(pages, offer_ids, today=None):
    """Appends one UNVERIFIABLE_LOG line per page and rewrites UNVERIFIABLE_SUMMARY_FILE
    (empty when none). Reporting only: never raises."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    try:
        if pages:
            with open(UNVERIFIABLE_LOG, "a", encoding="utf-8") as f:
                for rec in pages:
                    f.write(json.dumps({
                        "date": today, "url": rec.get("url"), "offer_ids": rec.get("offer_ids"),
                        "page_parent_sku": rec.get("page_parent_sku"), "refetched": rec.get("refetched"),
                    }, ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        print(f"(summary) couldn't write {UNVERIFIABLE_LOG}: {e}")
    try:
        with open(UNVERIFIABLE_SUMMARY_FILE, "w", encoding="utf-8") as f:
            for oid in offer_ids:
                f.write(f"{oid}\n")
    except Exception as e:
        print(f"(summary) couldn't write {UNVERIFIABLE_SUMMARY_FILE}: {e}")


def _sorted_ids(ids):
    return sorted({str(i) for i in (ids or ()) if i is not None})


def ms_last_run_payload(pages, stock, pushed, failed_push=(), routing_skipped=(), unverifiable=(),
                        wrong_url=(), unmatched=(), started_at=None, now=None, not_read=None):
    """MS_LAST_RUN_FILE content (task #400). pages: {url: {"offers", "warning", "read_failed"}}; stock:
    {offer_id: the capped stock sent to the push} (routing-skipped offers left out); pushed: the push step
    ran. not_read (task #472): {url: offers} of the pages the read budget left out, in queue order ->
    `pages_not_read` (URLs) and `offers_not_read` (additive keys)."""
    now = now if isinstance(now, datetime) else datetime.now()
    skipped = set(_sorted_ids(routing_skipped))
    return {"version": MS_LAST_RUN_VERSION, "date": now.strftime("%Y-%m-%d"), "started_at": started_at,
            "finished_at": now.isoformat(timespec="seconds"), "pushed": bool(pushed),
            "pages": pages or {},
            "stock": {o: s for o, s in sorted((stock or {}).items()) if o not in skipped},
            "failed_push": _sorted_ids(failed_push), "routing_skipped": sorted(skipped),
            "unverifiable": _sorted_ids(unverifiable), "wrong_url": _sorted_ids(wrong_url),
            "unmatched": _sorted_ids(unmatched),
            "pages_not_read": list((not_read or {}).keys()),
            "offers_not_read": {u: _sorted_ids(ids) for u, ids in (not_read or {}).items()}}


def write_ms_last_run(payload, path=None):
    """Writes MS_LAST_RUN_FILE atomically (a .tmp file, then os.replace). Raises OSError on failure."""
    target = path or MS_LAST_RUN_FILE
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, target)


def update_products_list(payload):
    """Task #400: writes MS_LAST_RUN_FILE, then rebuilds the products list (product_register.py) from the
    local files in that file's folder. Reporting only: any error is one "WARNING: products list not
    updated: ..." line; never raises."""
    try:
        write_ms_last_run(payload)
        import product_register
        res = product_register.refresh_from_local(repo=os.path.dirname(os.path.abspath(MS_LAST_RUN_FILE)))
        if not isinstance(res, dict) or not res.get("ok"):
            print(f"WARNING: products list not updated: {(res or {}).get('error') or 'unknown error'}")
            return
        print(product_register.result_line(res))
    except Exception as e:
        print(f"WARNING: products list not updated: {type(e).__name__}: {e}")


def main(compare=False, max_read_minutes=None):
    """max_read_minutes: the read budget (task #471); None = MAX_READ_MINUTES (no limit with --compare), 0 = no
    limit. compare=True (`--compare`, owner 2026-12-22): read every page with the colour check, push NOTHING, write no
    run file or log the app reads; compare the decided stock with the last real run (ms_stock_last_run.json) and
    write COMPARE_FILE."""
    global UNVERIFIABLE_REFETCHES
    global COLOUR_CHECK
    run_start_s = _now_s()   # task #471: the read budget counts from here
    if max_read_minutes is None:
        max_read_minutes = 0 if compare else MAX_READ_MINUTES
    if compare:
        COLOUR_CHECK = True   # this run only (the process ends after it)
    SIZE_BY_OFFER_ID.clear()
    COLOUR_SKIPPED.clear()
    COLOUR_ZEROED.clear()
    COLOUR_MOVED.clear()
    UNVERIFIABLE_PAGES.clear()
    PAGE_PRICES.clear()
    UNVERIFIABLE_REFETCHES = 0
    print("Fetching live MS-* offer_ids from Ozon (for products.csv-derived matching)...")
    live_ms_offer_ids = fetch_live_ms_identifiers()
    print(f"{len(live_ms_offer_ids)} MS-* offer_id(s) live.\n")

    legacy_map = load_legacy_url_map()
    print(f"{len(legacy_map)} offer_id(s) have a known URL via {LEGACY_URL_MAP_FILE} "
          f"(covers MS-, MAR-, SML-, MARKS-, MARK- prefixes).")

    pipeline_map = load_pipeline_url_map(live_ms_offer_ids)
    print(f"{len(pipeline_map)} offer_id(s) have a known URL via {PRODUCTS_CSV} crawl history.\n")

    # legacy map takes priority since it's an exact per-offer_id mapping;
    # pipeline map fills in anything legacy didn't cover. Confirm each
    # candidate is actually still live before including it — legacy_product_urls.csv
    # isn't prefix-filtered, so this is the only place scope narrows to "live now".
    url_for_offer_id = {**pipeline_map, **legacy_map}
    print("Confirming which of those offer_ids are actually live right now...")
    known_offer_ids, total_live = fetch_live_offer_ids_matching(url_for_offer_id.keys())
    live_read_at = datetime.now().isoformat(timespec="seconds")   # task #400: when the live list was read
    unknown_count = total_live - len(known_offer_ids) - len(NOT_CREATED_SKIPPED)

    print(f"{total_live} product(s) live on the account in total.")
    print(f"{len(known_offer_ids)} of them have a resolvable M&S URL — will be refreshed today.")
    print(f"{unknown_count} have no known source URL — left untouched.")
    print(f"{len(NOT_CREATED_SKIPPED)} have a URL but were never created on Ozon (sku 0) — skipped.\n")

    if not known_offer_ids:
        return print("Nothing to refresh.")

    # Group offer_ids by URL so each product page is only fetched once.
    offer_ids_by_url = {}
    for oid in known_offer_ids:
        url = url_for_offer_id[oid]
        offer_ids_by_url.setdefault(url, []).append(oid)

    print(f"{len(offer_ids_by_url)} distinct product page(s) to re-fetch.\n")

    # Task #471: pages the last run did not read (time limit) are read first.
    carried_count = 0
    if not compare:
        carried, carried_date = load_unread_pages()
        if carried:
            offer_ids_by_url, carried_count = carried_over_first(offer_ids_by_url, carried)
            print(f"{carried_count} page(s) not read in the last run ({carried_date}) - reading them first.\n")

    all_updates = []
    all_unmatched = []
    all_wrong_url = []
    fetch_failures = 0
    pages_failed = 0  # pages that errored or returned no data (their offer_ids were zeroed)
    page_records = {}  # task #400: url -> {offers, warning, read_failed} for ms_stock_last_run.json
    # A queue, so an offer the colour check moves to its own colour's page is read there (once): added to that
    # page's entry while it still waits, else as an extra entry at the end.
    queue = [[url, list(ids)] for url, ids in offer_ids_by_url.items()]
    waiting = {entry[0]: entry for entry in queue}
    i = 0
    limit_s = max_read_minutes * 60 if max_read_minutes and max_read_minutes > 0 else None
    stopped_at_limit = False
    while i < len(queue):
        if limit_s is not None and _now_s() - run_start_s >= limit_s:
            stopped_at_limit = True
            break
        url, offer_ids = queue[i]
        i += 1
        waiting.pop(url, None)
        print(f"[{i}/{len(queue)}] {url} ({len(offer_ids)} offer_id(s))")
        moves = {}
        updates, unmatched, wrong_url, warning = build_stock_updates_for_url(
            url, offer_ids, **({"move_to": moves} if COLOUR_CHECK else {}))
        for target, moved_ids in moves.items():
            print(f"  -> {len(moved_ids)} offer_id(s) belong to another colour: read on {target}")
            for oid in moved_ids:
                url_for_offer_id[oid] = target
            if target in waiting:
                waiting[target][1].extend(moved_ids)
            else:
                entry = [target, list(moved_ids)]
                queue.append(entry)
                waiting[target] = entry
        page_failed = bool(warning and (warning.startswith("fetch error")
                                        or warning == "no product data found on page"))
        page_records[url] = {"offers": sorted(offer_ids), "warning": warning, "read_failed": page_failed}
        if page_failed:
            pages_failed += 1
        if warning:
            print(f"  ! {warning}")
            if compare:
                pass
            elif unmatched or wrong_url:
                with open(REFETCH_LOG, "a", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "url": url, "offer_ids": offer_ids, "warning": warning,
                        "unmatched_offer_ids": unmatched,
                    }, ensure_ascii=False) + "\n")
            if wrong_url and not compare:
                with open(WRONG_URL_LOG, "a", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "url": url, "wrong_offer_ids": wrong_url,
                    }, ensure_ascii=False) + "\n")
        if not updates and warning and "fetch error" in warning:
            fetch_failures += 1
        all_updates.extend(updates)
        all_unmatched.extend(unmatched)
        all_wrong_url.extend(wrong_url)
        if not compare and i % PAGE_PRICES_SAVE_EVERY == 0:
            save_page_prices(started_at=live_read_at)   # task #466: a run still going at 05:00 has saved most
        time.sleep(1.2)  # be polite to M&S, same pacing as crawler.py

    read_minutes = round((_now_s() - run_start_s) / 60, 1)
    unread_entries = queue[i:] if stopped_at_limit else []
    unread_urls = []
    for url, ids in unread_entries:
        if url not in unread_urls:
            unread_urls.append(url)
        if url not in page_records:
            page_records[url] = {"offers": sorted(ids), "warning": NOT_READ_WARNING, "read_failed": False,
                                 "not_read": True}
        elif page_records[url].get("not_read"):
            page_records[url]["offers"] = sorted(set(page_records[url]["offers"]) | set(ids))
    unread_offer_count = len({o for _u, ids in unread_entries for o in ids})
    not_read_offers = {}   # task #472: url -> offers, queue order, for ms_stock_last_run.json
    for url, ids in unread_entries:
        not_read_offers.setdefault(url, set()).update(ids)
    pages_planned = len(queue)
    read_urls = {e[0] for e in queue[:i]}
    pages_read_orig = len([u for u in offer_ids_by_url if u in read_urls])
    limit_text = (time_limit_line(int(max_read_minutes), len(unread_urls), unread_offer_count)
                  if stopped_at_limit else "")
    if limit_text:
        print(f"\n{limit_text}")

    if not compare:
        save_page_prices(started_at=live_read_at)   # task #466: today's page prices for refresh_prices.py
        write_unread_pages(unread_urls, run_started_at=live_read_at)   # task #471: read first next run

    print(f"\n{len(all_updates)} stock update(s) ready to push ({fetch_failures} page(s) failed to fetch entirely).\n")
    print(colour_line())
    if compare:
        offer_id_to_stock, _capped = cap_stock_map({u["offer_id"]: u["stock"] for u in all_updates})
        report = compare_with_last_run(offer_id_to_stock, url_for_offer_id)
        report.update(pages_read=len(queue), pages_failed=pages_failed, wrong_url=len(set(all_wrong_url)),
                      unmatched=len(set(all_unmatched)), unverifiable=len(unverifiable_offer_ids()),
                      started_at=live_read_at, finished_at=datetime.now().isoformat(timespec="seconds"))
        with open(COMPARE_FILE, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        print(compare_text(report))
        print(f"Done (compare, nothing pushed). Details in {COMPARE_FILE}.")
        return report

    if all_wrong_url:
        print(f"{len(all_wrong_url)} offer_id(s) are mapped to a URL that does NOT belong to them — "
              f"their stock was set to 0 (business decision: no reliable source for their real stock, so "
              f"treat as sold out rather than leave a possibly-stale value). This means "
              f"legacy_product_urls.csv (or the crawl-derived mapping) has a wrong entry for these — "
              f"the mapping itself still needs correcting. Full list in {WRONG_URL_LOG}.\n")
        with open(WRONG_URL_SUMMARY_FILE, "w", encoding="utf-8") as f:
            for oid in sorted(set(all_wrong_url)):
                f.write(oid + "\n")

    if all_unmatched:
        print(f"{len(all_unmatched)} live offer_id(s) had NO matching size on their M&S page today — "
              f"their stock was set to 0 (business decision: treat as sold out/discontinued rather than "
              f"leaving a possibly-stale value). This usually means the offer_id represents a size/color "
              f"combination M&S no longer sells. Full list in {UNMATCHED_SUMMARY_FILE}.\n")
        with open(UNMATCHED_SUMMARY_FILE, "w", encoding="utf-8") as f:
            for oid in sorted(set(all_unmatched)):
                f.write(oid + "\n")

    unverifiable_ids = unverifiable_offer_ids()
    write_unverifiable_files(UNVERIFIABLE_PAGES, unverifiable_ids)
    if unverifiable_ids:
        print(f"{len(unverifiable_ids)} offer_id(s) on {len(UNVERIFIABLE_PAGES)} page(s) could not be checked: "
              f"the M&S page read fine but had no article code (or SKU) to verify them against, even after "
              f"one re-fetch ({UNVERIFIABLE_REFETCHES} page(s) re-fetched, at most "
              f"{MAX_UNVERIFIABLE_REFETCHES} per run). Their stock was left as it is on Ozon (nothing pushed, "
              f"not counted as wrong URL). Many of these at once means M&S changed or dropped the code on "
              f"its pages. Full list in {UNVERIFIABLE_SUMMARY_FILE}, details in {UNVERIFIABLE_LOG}.\n")

    # Task #394 (owner 2026-12-14): the stock pushed is only 0, 1 or 2; filled in below once capped.
    urgency = {"stock_cap": STOCK_CAP, "stock_levels": level_counts(()), "stock_capped": 0,
               "max_stock_pushed": 0}

    def run_stats(**push):
        """The history line's counts; `push` adds the push-step keys in their usual order, then the
        task #394 stock-level keys."""
        return {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "pages_checked": pages_read_orig,
            "pages_failed": pages_failed,
            "products_checked": len(known_offer_ids),
            "products_untouched_no_url": unknown_count,
            "skipped_not_created": len(NOT_CREATED_SKIPPED),
            "sizes_gone_set_to_zero": len(set(all_unmatched)),
            "wrong_url_set_to_zero": len(set(all_wrong_url)),
            "unverifiable_left_unchanged": len(unverifiable_ids),
            # owner 2026-12-22: the colour check's counts (additive; health check ms-stock-colour)
            "colour_check": {"on": bool(COLOUR_CHECK), "zeroed": len(COLOUR_ZEROED), "moved": len(COLOUR_MOVED),
                             "not_pushed": len(COLOUR_SKIPPED)},
            # task #471: the read budget (additive; health check ms-stock-coverage)
            "pages_not_read_time_limit": len(unread_urls),
            "read_minutes": read_minutes,
            "read_limit_minutes": int(max_read_minutes) if limit_s is not None else None,
            "pages_read_carried_over": min(carried_count, pages_read_orig),
            # task #472: the same read budget in the words of that task (additive)
            "read_stopped": bool(stopped_at_limit),
            "pages_not_read": len(unread_urls),
            "pages_planned": pages_planned,
            "read_budget_s": int(max_read_minutes * 60) if limit_s is not None else None,
            **push,
            **urgency,
        }

    if not all_updates:
        if unverifiable_ids:
            # Still record the run, so a site-wide loss of the article code shows in the history.
            write_stock_summary(run_stats(routing_skipped=0, push_rows_ok=0, push_rows_failed=0,
                                          products_pushed_ok=0, products_push_failed=0, examples=[]),
                                None, {}, set())
        print("Nothing to push.")
        # Task #400: the products list still learns which pages were read (nothing pushed).
        update_products_list(ms_last_run_payload(
            page_records, {}, pushed=False, unverifiable=unverifiable_ids, wrong_url=all_wrong_url,
            unmatched=all_unmatched, started_at=live_read_at,
            not_read=not_read_offers))
        return None

    # Task #394: 2 or more on the M&S page -> 2, 1 -> 1, 0 -> 0; the comparison and examples use these.
    offer_id_to_stock, stock_capped = cap_stock_map({u["offer_id"]: u["stock"] for u in all_updates})
    urgency.update(stock_levels=level_counts(offer_id_to_stock.values()), stock_capped=stock_capped)
    print(levels_line(urgency["stock_levels"], stock_capped))
    print("Deciding target warehouse per product (price routing, $60 threshold)...")
    routed_updates, routing_skipped = build_routed_stock_updates(offer_id_to_stock)
    urgency["max_stock_pushed"] = max_stock(routed_updates)
    if routing_skipped:
        print(f"{len(routing_skipped)} offer_id(s) skipped for routing (missing price) — "
              f"stock not pushed for these; existing warehouse assignment left as-is.")
    print(f"{len(routed_updates)} warehouse-routed stock update(s) to push.\n")

    skipped_ids = {s if isinstance(s, str) else (s.get("offer_id") if isinstance(s, dict) else str(s))
                   for s in (routing_skipped or [])}
    print("(summary) reading Ozon's current stock for before/after comparison...")
    before = snapshot_ozon_stock(offer_id_to_stock.keys())

    total_ok, total_failed = push_stock_updates(routed_updates)
    left_unchanged = (f", {len(unverifiable_ids)} left unchanged (no article code on the page)"
                      if unverifiable_ids else "")
    if limit_text:
        print(f"\n{limit_text}")
    print(f"\nDone. {total_ok} updated, {total_failed} failed, {unknown_count} skipped (no known URL)"
          f"{left_unchanged}.")

    try:
        examples = pick_stock_examples(before, offer_id_to_stock, url_for_offer_id, SKU_BY_OFFER_ID,
                                       exclude=FAILED_OFFER_IDS | skipped_ids,
                                       size_for=SIZE_BY_OFFER_ID)
    except Exception as e:  # never let the examples stop the summary
        print(f"(summary) couldn't pick stock examples: {e}")
        examples = []

    write_stock_summary(run_stats(
        routing_skipped=len(skipped_ids),
        push_rows_ok=total_ok,
        push_rows_failed=total_failed,
        products_pushed_ok=len({u["offer_id"] for u in routed_updates} - FAILED_OFFER_IDS),
        products_push_failed=len(FAILED_OFFER_IDS),
        examples=examples,
    ), before, offer_id_to_stock, skipped_ids)

    # Task #400: this run's pages and pushed stocks -> ms_stock_last_run.json -> the products list.
    update_products_list(ms_last_run_payload(
        page_records, offer_id_to_stock, pushed=True, failed_push=FAILED_OFFER_IDS,
        routing_skipped=skipped_ids, unverifiable=unverifiable_ids, wrong_url=all_wrong_url,
        unmatched=all_unmatched, started_at=live_read_at,
        not_read=not_read_offers))


def colour_line():
    """One log line about the colour check. Never raises."""
    try:
        return (f"Colour check (owner 2026-12-22): {len(COLOUR_ZEROED)} offer(s) at 0 because their size is only "
                f"shown in another colour, {len(COLOUR_MOVED)} read on their own colour's page, "
                f"{len(COLOUR_SKIPPED)} not pushed (colour not checked or unclear).")
    except Exception:
        return "Colour check: no counts."


COMPARE_FILE = "stock_colour_compare.json"


def compare_with_last_run(new_stock, url_for_offer_id=None, path=None):
    """The --compare report: the decided stock (capped 0/1/2) against the last real run's pushed stock, per
    offer, with why. Never raises."""
    try:
        with open(path or MS_LAST_RUN_FILE, encoding="utf-8") as f:
            last = json.load(f)
        old = last.get("stock") or {}
    except Exception:
        last, old = {}, {}
    counts = {"same": 0, "down_to_0": 0, "down": 0, "up": 0, "new": 0, "not_pushed_now": 0}
    why = {"size shown in another colour": 0, "read on own colour page": 0, "other (site changed since the run)": 0}
    changed = []
    for oid in sorted(set(old) | set(new_stock) | set(COLOUR_SKIPPED)):
        o, n = old.get(oid), new_stock.get(oid)
        if n is None:
            counts["not_pushed_now"] += 1
            if oid in COLOUR_SKIPPED:
                changed.append({"offer_id": oid, "old": o, "new": None, "why": COLOUR_SKIPPED[oid]})
            continue
        if o is None:
            counts["new"] += 1
            continue
        if o == n:
            counts["same"] += 1
            continue
        counts["down_to_0" if n == 0 else ("down" if n < o else "up")] += 1
        if oid in COLOUR_ZEROED:
            reason = "size shown in another colour"
        elif oid in COLOUR_MOVED:
            reason = "read on own colour page"
        else:
            reason = "other (site changed since the run)"
        why[reason] += 1
        changed.append({"offer_id": oid, "old": o, "new": n, "why": reason,
                        "detail": COLOUR_ZEROED.get(oid) or COLOUR_MOVED.get(oid),
                        "url": (url_for_offer_id or {}).get(oid)})
    skipped_why = {}
    for r in COLOUR_SKIPPED.values():
        if r.startswith("colour not checked"):
            key = r.split(" (")[0]
        elif " matches " in r:
            key = "colour token matches several colours of the product"
        else:
            key = "belongs to another colour, already moved once"
        skipped_why[key] = skipped_why.get(key, 0) + 1
    return {"last_run_date": last.get("date"), "counts": counts, "changed_by_reason": why,
            "colour_zeroed": len(COLOUR_ZEROED), "colour_moved": len(COLOUR_MOVED),
            "colour_skipped": len(COLOUR_SKIPPED), "colour_skipped_by_reason": skipped_why, "changed": changed}


def compare_text(report):
    c, w = report.get("counts", {}), report.get("changed_by_reason", {})
    return (f"Compared with the run of {report.get('last_run_date')}: same {c.get('same', 0)}, "
            f"to 0 {c.get('down_to_0', 0)}, lower {c.get('down', 0)}, higher {c.get('up', 0)}, "
            f"newly pushed {c.get('new', 0)}, not pushed now {c.get('not_pushed_now', 0)}. Changed because: "
            + ", ".join(f"{k} {v}" for k, v in w.items()))


if __name__ == "__main__":
    import argparse
    _ap = argparse.ArgumentParser(description="Daily M&S stock refresh")
    _ap.add_argument("--compare", action="store_true", help="read with the colour check, push nothing")
    _ap.add_argument("--max-read-minutes", type=float, default=None, metavar="N",
                     help=f"stop reading pages after N min (default {MAX_READ_MINUTES}; 0 = no limit)")
    _args = _ap.parse_args()
    main(compare=_args.compare, max_read_minutes=_args.max_read_minutes)
