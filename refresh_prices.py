"""
Daily M&S price tracking for products already live on Ozon (business
instruction, 2026-09-02: "do we have a data of updated prices on marks&spencer
daily? ... yes build it and update it daily").

Nothing in this pipeline previously re-checked M&S's price after a product
was first crawled -- update_stocks.py/refresh_live_stock.py re-check STOCK
daily but reuse whatever price was captured at crawl time. This script closes
that gap for price specifically, without touching stock or pushing anything
to Ozon (this pipeline has never pushed prices to Ozon; that's a separate,
not-yet-requested feature).

Reuses refresh_live_stock.py's own offer_id -> M&S URL resolution (legacy
mapping + products.csv crawl history, confirmed-live filtering) rather than
duplicating it, so "which live products have a known source URL" stays a
single source of truth. Each distinct URL is fetched once (already required
for accuracy at this catalog's scale -- see refresh_live_stock.py's polite
1.2s pacing) via crawler.extract_product(), which returns price/currency per
product already (previously discarded by refresh_live_stock.py since it only
needed stock).

Writes two files:
  - price_history.jsonl (append-only, one line per offer_id per run: date,
    offer_id, url, price, currency) -- the full daily record, so a price
    trend can be reconstructed for any product later.
  - price_changes_today.json (overwritten each run) -- only offer_ids whose
    price differs from their last known value in price_history.jsonl, for a
    quick daily read without scanning the full history.

Also appends one run summary per run to price_refresh_history.jsonl (date,
finished_at, urls_checked, urls_failed, urls_unverifiable, prices_checked,
prices_changed), read by the Ozon Sales app's Daily tasks tab.

Page identity (task #345, same rules as refresh_live_stock.py's task #344
after 2026-12-02..08, when ~510 M&S pages lost data-unique-product-id): a
price is only recorded for an offer_id whose identity verifies against the
page (verify_url_matches_offer_id). crawler.extract_product() already falls
back to productBaseCode / the brand line for the article code. An offer the
page can't verify only because the page lacks the identifier it needs
(page_identity_missing: no article code for a T-coded offer, no parent_sku
for a legacy numeric-SKU one) is "unverifiable", not "wrong URL": the page is
re-fetched once after UNVERIFIABLE_REFETCH_WAIT_S (at most
MAX_UNVERIFIABLE_REFETCHES re-fetches per run), and offers still unverifiable
get no price that day. Such a page is counted in `urls_unverifiable`, not in
`urls_failed`; `urls_failed` still counts pages that gave no price for any
other reason (fetch error, no product data, no price, every offer a wrong
URL).

Wired into daily_run.py as its own step (after refresh_live_stock.py, so
both share the "known offer_id -> URL" resolution logic and run
back-to-back).
"""
import json
import sys
import time
from datetime import date, datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from crawler import extract_product
from category_priority import fetch_live_ms_identifiers
from refresh_live_stock import (
    MAX_UNVERIFIABLE_REFETCHES,
    UNVERIFIABLE_REFETCH_WAIT_S,
    fetch_live_offer_ids_matching,
    load_legacy_url_map,
    load_pipeline_url_map,
    page_identity_missing,
    verify_url_matches_offer_id,
)

PRICE_HISTORY_FILE = "price_history.jsonl"
PRICE_CHANGES_FILE = "price_changes_today.json"
PRICE_REFRESH_HISTORY_FILE = "price_refresh_history.jsonl"  # one run-summary line per run
# Unverifiable-page re-fetches done in this run (task #345; reset by main(), capped at
# MAX_UNVERIFIABLE_REFETCHES). This job's own counter, apart from refresh_live_stock's.
UNVERIFIABLE_REFETCHES = 0


def append_refresh_record(today, urls_checked, urls_failed, prices_checked, prices_changed,
                          urls_unverifiable=0):
    """Appends one run summary to PRICE_REFRESH_HISTORY_FILE (read by the
    Ozon Sales app's Daily tasks tab). `urls_unverifiable` (task #345) is
    written on every record: pages where an offer could not be checked
    because the page had no article code / SKU."""
    rec = {"date": today, "finished_at": datetime.now().isoformat(timespec="seconds"),
           "urls_checked": urls_checked, "urls_failed": urls_failed,
           "urls_unverifiable": urls_unverifiable,
           "prices_checked": prices_checked, "prices_changed": prices_changed}
    with open(PRICE_REFRESH_HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def load_last_known_prices(path=PRICE_HISTORY_FILE):
    """offer_id -> (price, currency, date) from the most recent entry for
    that offer_id in the history file. Returns {} if the file doesn't exist
    yet (first run)."""
    last = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                entry = json.loads(line)
                last[entry["offer_id"]] = (entry.get("price"), entry.get("currency"), entry.get("date"))
    except FileNotFoundError:
        pass
    return last


def _classify_offers(offer_ids, page_article_code, page_parent_sku):
    """(verified, unverifiable, wrong_url) lists, in offer_ids order, with this
    module's verify_url_matches_offer_id (same rules as refresh_live_stock)."""
    verified, unverifiable, wrong_url = [], [], []
    for offer_id in offer_ids:
        if verify_url_matches_offer_id(offer_id, page_article_code, page_parent_sku):
            verified.append(offer_id)
        elif page_identity_missing(offer_id, page_article_code, page_parent_sku):
            unverifiable.append(offer_id)
        else:
            wrong_url.append(offer_id)
    return verified, unverifiable, wrong_url


def _page_fields(variant_rows):
    """(article code, parent_sku, price, currency) from a page's first row."""
    first = variant_rows[0] or {}
    return (first.get("ms_article_code"), first.get("parent_sku"),
            first.get("price"), first.get("currency"))


def _blank(value):
    """True for None, NaN and empty / whitespace-only text."""
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN
        return True
    return not str(value).strip()


def fetch_prices_for_url(url, offer_ids_for_url):
    """Re-fetches one M&S product page and returns (prices, unverifiable):
    prices is {offer_id: (price, currency)} for every offer_id in
    offer_ids_for_url whose identity verifies against the page (same
    verify_url_matches_offer_id check refresh_live_stock.py uses) -- an
    offer_id that fails verification is omitted rather than assigned a price
    from the wrong product.

    unverifiable (task #345) lists the offer_ids the page could not verify
    only because it lacks the identifier they need (page_identity_missing:
    no article code for a T-coded offer, no parent_sku for a legacy
    numeric-SKU one). When there are any, the page is re-fetched once after
    UNVERIFIABLE_REFETCH_WAIT_S (while UNVERIFIABLE_REFETCHES is under
    MAX_UNVERIFIABLE_REFETCHES); rows from the second read that carry a price
    replace the first (code and price) and every offer is re-classified. A
    failed, empty or price-less second read keeps the first rows. Offers
    still unverifiable get no price. A fetch error, no product data or no
    price on the first read gives ({}, []) as before."""
    global UNVERIFIABLE_REFETCHES
    try:
        variant_rows = extract_product(url)
    except Exception as e:
        print(f"  ! fetch error: {e}")
        return {}, []

    if not variant_rows:
        print("  ! no product data found on page")
        return {}, []

    page_article_code, page_parent_sku, price, currency = _page_fields(variant_rows)

    if price is None:
        print("  ! no price found on page")
        return {}, []

    all_offer_ids = list(offer_ids_for_url)
    verified, unverifiable, _wrong_url = _classify_offers(all_offer_ids, page_article_code, page_parent_sku)

    refetched = False
    if unverifiable and UNVERIFIABLE_REFETCHES < MAX_UNVERIFIABLE_REFETCHES:
        # The identifier may only be missing from this one response: read the page once more.
        time.sleep(UNVERIFIABLE_REFETCH_WAIT_S)
        UNVERIFIABLE_REFETCHES += 1
        refetched = True
        try:
            second_rows = extract_product(url)
        except Exception as e:
            second_rows = None
            print(f"  ! second read failed: {type(e).__name__}")
        if second_rows:
            fields = _page_fields(second_rows)
            if fields[2] is not None:
                page_article_code, page_parent_sku, price, currency = fields
                verified, unverifiable, _wrong_url = _classify_offers(
                    all_offer_ids, page_article_code, page_parent_sku)

    if unverifiable:
        missing = "article code" if _blank(page_article_code) else "SKU"
        print(f"  ! no {missing} on page ({len(unverifiable)} offer_id(s) not price-checked)")
        if not refetched:
            print(f"    (not re-fetched: limit of {MAX_UNVERIFIABLE_REFETCHES} re-fetches per run reached)")

    result = {offer_id: (price, currency) for offer_id in verified}
    return result, unverifiable


def main():
    global UNVERIFIABLE_REFETCHES
    UNVERIFIABLE_REFETCHES = 0
    today = date.today().isoformat()
    print("Fetching live MS-* offer_ids from Ozon (for products.csv-derived matching)...")
    live_ms_offer_ids = fetch_live_ms_identifiers()

    legacy_map = load_legacy_url_map()
    pipeline_map = load_pipeline_url_map(live_ms_offer_ids)
    url_for_offer_id = {**pipeline_map, **legacy_map}

    print("Confirming which of those offer_ids are actually live right now...")
    known_offer_ids, total_live = fetch_live_offer_ids_matching(url_for_offer_id.keys())
    print(f"{total_live} product(s) live on the account in total.")
    print(f"{len(known_offer_ids)} of them have a resolvable M&S URL — price will be checked today.\n")

    if not known_offer_ids:
        append_refresh_record(today, 0, 0, 0, 0)
        return print("Nothing to check.")

    offer_ids_by_url = {}
    for oid in known_offer_ids:
        url = url_for_offer_id[oid]
        offer_ids_by_url.setdefault(url, []).append(oid)

    print(f"{len(offer_ids_by_url)} distinct product page(s) to re-fetch for price.\n")

    last_known = load_last_known_prices()
    changes = []
    history_lines = []
    fetch_failures = 0
    urls_unverifiable = 0        # pages with an offer that had no article code / SKU to check
    offers_unverifiable = 0

    for i, (url, offer_ids) in enumerate(offer_ids_by_url.items(), 1):
        print(f"[{i}/{len(offer_ids_by_url)}] {url} ({len(offer_ids)} offer_id(s))")
        prices, unverifiable = fetch_prices_for_url(url, offer_ids)
        if unverifiable:
            urls_unverifiable += 1
            offers_unverifiable += len(unverifiable)
        elif not prices:
            fetch_failures += 1
        for offer_id, (price, currency) in prices.items():
            history_lines.append(json.dumps({
                "date": today, "offer_id": offer_id, "url": url,
                "price": price, "currency": currency,
            }, ensure_ascii=False))

            prev_price, prev_currency, prev_date = last_known.get(offer_id, (None, None, None))
            if prev_price is not None and float(prev_price) != float(price):
                changes.append({
                    "offer_id": offer_id, "url": url,
                    "old_price": prev_price, "new_price": price, "currency": currency,
                    "old_date": prev_date,
                })
        time.sleep(1.2)  # be polite to M&S, same pacing as refresh_live_stock.py

    with open(PRICE_HISTORY_FILE, "a", encoding="utf-8") as f:
        for line in history_lines:
            f.write(line + "\n")

    with open(PRICE_CHANGES_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today, "changes": changes}, f, ensure_ascii=False, indent=2)

    append_refresh_record(today, len(offer_ids_by_url), fetch_failures, len(history_lines), len(changes),
                          urls_unverifiable=urls_unverifiable)

    print(f"\n{len(history_lines)} price(s) recorded to {PRICE_HISTORY_FILE}.")
    print(f"{len(changes)} price change(s) vs. last known value — see {PRICE_CHANGES_FILE}.")
    if urls_unverifiable:
        print(f"{offers_unverifiable} offer_id(s) on {urls_unverifiable} page(s) were not price-checked: "
              f"the page had no article code (or SKU) to verify them ({UNVERIFIABLE_REFETCHES} page(s) "
              f"re-fetched once, at most {MAX_UNVERIFIABLE_REFETCHES} re-fetches per run). "
              f"No price recorded for them today.")
    print(f"\nDone. {len(history_lines)} checked, {len(changes)} changed, "
          f"{fetch_failures} page(s) failed to fetch, "
          f"{len(known_offer_ids) - sum(len(v) for v in offer_ids_by_url.values())} skipped (no known URL), "
          f"{urls_unverifiable} page(s) without an article code (prices not checked).")


if __name__ == "__main__":
    main()
