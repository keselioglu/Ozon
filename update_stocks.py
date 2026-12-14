"""
Pushes real stock counts (from products.csv) to Ozon for every already-uploaded
product (offer_id must already exist on Ozon — this does not create new products).
Falls back to FALLBACK_STOCK when the crawled stock_count is missing.

Recently-uploaded products can still be mid-moderation when this runs (observed:
"Product is not created" errors on offer_ids uploaded ~12h earlier, resolved on
their own a few minutes later) — those get one longer-delay retry alongside the
existing TOO_MANY_REQUESTS retry, rather than being reported as a hard failure.

Stock is routed to the correct warehouse (regular vs. small-items) via
warehouse_routing.py — price-only rule: final sale price below $60 goes to
the small-items warehouse, $60+ to the regular one (business instruction,
2026-11-24, task #47; see that module). Routing is re-evaluated every run, not
just once at upload, since a special-offer price change can move a product
in or out of eligibility.

Stock urgency (owner, 2026-12-14, task #394): the stock pushed is only 0, 1
or 2. push_stock_updates_for() caps the values with stock_urgency.cap_stock_map()
before routing (2 or more -> 2, 1 -> 1, else 0), so the 03:00 new-products
job's first push, check_todays_stock.py and main() (whose FALLBACK_STOCK 20
becomes 2) never send more than 2. build_stock_updates() still returns the raw
crawled counts.
"""
import sys
import time

import pandas as pd

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from ozon_client import call
from stock_urgency import cap_stock_map, level_counts, levels_line
from upload_to_ozon import build_sku, find_existing_offer_ids
from warehouse_routing import build_routed_stock_updates

PRODUCTS_CSV = "products.csv"
FALLBACK_STOCK = 20
BATCH_SIZE = 100  # Ozon's max per /v2/products/stocks call

# Transient errors worth a retry rather than an immediate hard failure.
# TOO_MANY_REQUESTS: per-offer rate limit, resolves in seconds.
# "Product is not created": a recently-uploaded product still mid-moderation —
# observed clearing on its own a few minutes after upload, so this needs a
# longer wait than the rate-limit case.
RETRYABLE_CODES = {"TOO_MANY_REQUESTS"}
RETRYABLE_MESSAGE_SUBSTRINGS = ("is not created",)


def _is_retryable(errors):
    for e in errors:
        if e.get("code") in RETRYABLE_CODES:
            return True
        message = (e.get("message") or "").lower()
        if any(sub in message for sub in RETRYABLE_MESSAGE_SUBSTRINGS):
            return True
    return False


def build_stock_updates(df):
    """Returns list of {offer_id, stock} for every row with a resolvable SKU,
    using the real crawled stock_count or FALLBACK_STOCK when missing."""
    updates = []
    for _, row in df.iterrows():
        article_code = row.get("ms_article_code")
        if pd.isna(article_code) or not article_code:
            continue

        # Re-derive the EU size the same way build_ozon_item does, so offer_id matches
        # exactly what was actually uploaded. NOT map_size_to_ozon's ru_size — that's
        # the Ozon size ATTRIBUTE value, a different number than what's embedded in
        # the offer_id (see ozon_mapping.map_size_to_eu for why).
        from ozon_mapping import is_socks, map_size_to_eu, map_sock_size_to_offer_id_token
        if is_socks(row.get("name")):   # socks embed the raw range token, as in build_ozon_item
            eu_size, _ = map_sock_size_to_offer_id_token(row.get("size_label"))
        else:
            eu_size, _ = map_size_to_eu(row.get("size_label"))
        if not eu_size:
            continue

        offer_id = build_sku(article_code, row.get("color"), eu_size)

        stock_count = row.get("stock_count")
        stock = int(stock_count) if pd.notna(stock_count) else FALLBACK_STOCK

        updates.append({"offer_id": offer_id, "stock": stock})
    return updates


def _key(entry):
    """(offer_id, warehouse_id) — routing can produce two payload rows per
    offer_id (target warehouse + zeroed other warehouse), so matching a
    result back to its request must include warehouse_id, not offer_id alone."""
    return (entry["offer_id"], entry["warehouse_id"])


def push_stock_updates_for(existing_updates):
    """Takes [{offer_id, stock}, ...] for offer_ids ALREADY confirmed to
    exist on Ozon, applies warehouse routing, and pushes with the same
    batch/retry logic as the full daily run. Shared by main() (whole
    catalog) and check_todays_stock.py (today's newly created offer_ids
    only, GitHub instruction 2026-08-31: check at 6am whether today's new
    products have stock and open it if not)."""
    if not existing_updates:
        return print("Nothing to update.")

    # Task #394 (owner 2026-12-14): stock on Ozon is only 0, 1 or 2.
    offer_id_to_stock, capped = cap_stock_map({u["offer_id"]: u["stock"] for u in existing_updates})
    print(levels_line(level_counts(offer_id_to_stock.values()), capped))
    print("Deciding target warehouse per product (price routing, $60 threshold)...")
    updates, routing_skipped = build_routed_stock_updates(offer_id_to_stock)
    if routing_skipped:
        print(f"{len(routing_skipped)} offer_id(s) skipped for routing (missing price) — "
              f"stock not pushed for these; existing warehouse assignment left as-is.")
    print(f"{len(updates)} warehouse-routed stock update(s) to push.\n")

    total_ok, total_failed = 0, 0
    rate_limit_retry_queue = []
    moderation_retry_queue = []
    for i in range(0, len(updates), BATCH_SIZE):
        batch = updates[i:i + BATCH_SIZE]
        print(f"Updating batch {i // BATCH_SIZE + 1} ({len(batch)} items)...")
        result = call("/v2/products/stocks", {"stocks": batch})
        for r in result.get("result", []):
            errors = r.get("errors", [])
            key = (r["offer_id"], r["warehouse_id"])
            if r.get("updated"):
                total_ok += 1
            elif any(e.get("code") == "TOO_MANY_REQUESTS" for e in errors):
                rate_limit_retry_queue.append(next(u for u in batch if _key(u) == key))
            elif _is_retryable(errors):
                moderation_retry_queue.append(next(u for u in batch if _key(u) == key))
            else:
                total_failed += 1
                error_text = "; ".join(e.get("message", str(e)) for e in errors)
                print(f"  FAIL {r.get('offer_id')} @ {r.get('warehouse_id')}: {error_text}")

    if rate_limit_retry_queue:
        print(f"\n{len(rate_limit_retry_queue)} item(s) hit the per-offer rate limit — waiting 20s and retrying once...")
        time.sleep(20)
        result = call("/v2/products/stocks", {"stocks": rate_limit_retry_queue})
        for r in result.get("result", []):
            errors = r.get("errors", [])
            key = (r["offer_id"], r["warehouse_id"])
            if r.get("updated"):
                total_ok += 1
            elif _is_retryable(errors):
                moderation_retry_queue.append(next(u for u in rate_limit_retry_queue if _key(u) == key))
            else:
                total_failed += 1
                error_text = "; ".join(e.get("message", str(e)) for e in errors)
                print(f"  FAIL (after rate-limit retry) {r.get('offer_id')} @ {r.get('warehouse_id')}: {error_text}")

    if moderation_retry_queue:
        print(f"\n{len(moderation_retry_queue)} item(s) still mid-moderation ('not created' yet) — "
              f"waiting 3 minutes and retrying once...")
        time.sleep(180)
        # /v2/products/stocks caps at 100 items per call -- the retry queue
        # can exceed that on a day with many new uploads (confirmed live,
        # 2026-08-28: 427 queued items crashed this call with a 400 "must
        # contain between 1 and 100 items" error, aborting the ENTIRE stock
        # sync step -- including every other already-batched update below
        # this point never running -- which is why that day's newly
        # uploaded products were left showing 0 stock instead of their real
        # count).
        for i in range(0, len(moderation_retry_queue), BATCH_SIZE):
            batch = moderation_retry_queue[i:i + BATCH_SIZE]
            result = call("/v2/products/stocks", {"stocks": batch})
            for r in result.get("result", []):
                if r.get("updated"):
                    total_ok += 1
                else:
                    total_failed += 1
                    error_text = "; ".join(e.get("message", str(e)) for e in r.get("errors", []))
                    print(f"  FAIL (after moderation retry) {r.get('offer_id')} @ {r.get('warehouse_id')}: {error_text}")

    print(f"\nDone. {total_ok} updated, {total_failed} failed.")
    return total_ok, total_failed


def main():
    try:
        df = pd.read_csv(PRODUCTS_CSV, encoding="utf-8-sig")
    except FileNotFoundError:
        return print(f"{PRODUCTS_CSV} not found.")

    all_updates = build_stock_updates(df)
    print(f"{len(all_updates)} candidate stock update(s) from {PRODUCTS_CSV}.")

    # Only push stock for offer_ids that actually exist on Ozon — this script
    # updates, it never creates.
    offer_ids = [u["offer_id"] for u in all_updates]
    existing = find_existing_offer_ids(offer_ids)
    existing_updates = [u for u in all_updates if u["offer_id"] in existing]
    skipped_not_uploaded = len(all_updates) - len(existing_updates)

    print(f"{len(existing_updates)} of those already exist on Ozon (will be updated).")
    print(f"{skipped_not_uploaded} skipped — not yet uploaded as a product.\n")

    push_stock_updates_for(existing_updates)


if __name__ == "__main__":
    main()
