"""
Follow-up stock push for today's new M&S offers (owner 2026-12-18).

Why: the new-products job (00:10-08:00) pushes stock about 30 s after the
Ozon import, while Ozon is still moderating the cards; Ozon refuses those
rows ("Product is not moderated") and the job retries once after 3 min. On
2026-12-18 806 rows still failed and 664 of the day's 958 new M&S offers sat
at stock 0 until the next 01:00 M&S stock run (500-1,100 failed rows every
day since 12-15). The old 06:00 `check_todays_stock.py` follow-up was never
scheduled on this PC.

What it does (scheduled 08:30 by OzonSales_NewProductsStock, after the
new-products window closes at 08:00):
  1. today's new offer_ids from new_items_submitted.json (written by the
     upload; its "date" is the UTC day and must be today's UTC day);
  2. keeps the M&S ones (H&M new offers are covered by the H&M rolling job);
  3. reads their stock on Ozon and keeps those with 0 in every warehouse
     (an offer that already has stock was pushed fine, leave it);
  4. reads each one's M&S page live with refresh_live_stock's own page reader
     (same identity check, unmatched size -> 0, wrong URL -> 0, unverifiable
     -> left as is), caps to 0/1/2 (stock_urgency), routes by price to the
     warehouse (warehouse_routing) and pushes with refresh_live_stock's push.
It never writes stock_update_history.jsonl or ms_stock_last_run.json (those
are the full 01:00 run's: the Overview reads them); one line per run goes to
new_products_stock_history.jsonl instead.

    python push_new_products_stock.py            # push
    python push_new_products_stock.py --dry-run  # read pages, push nothing
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

NEW_ITEMS_LOG = "new_items_submitted.json"
HISTORY_FILE = "new_products_stock_history.jsonl"
INFO_BATCH = 1000


def todays_new_ms_offer_ids(new_items, today_utc):
    """(offer_ids, reason): M&S offer_ids from new_items_submitted.json when it is today's (UTC)."""
    from daily_plan import brand_for_offer_id
    if not isinstance(new_items, dict):
        return [], "new_items_submitted.json unreadable"
    if new_items.get("date") != today_utc:
        return [], f"new_items_submitted.json is from {new_items.get('date')}, not today ({today_utc})"
    ids = [o for o in new_items.get("new_offer_ids") or [] if isinstance(o, str)]
    return sorted({o for o in ids if brand_for_offer_id(o) == "M&S"}), None


def present_total(item):
    """Stock present over every warehouse in a /v3/product/info/list item (0 when absent)."""
    stocks = ((item.get("stocks") or {}).get("stocks")) or []
    return sum(s.get("present") or 0 for s in stocks if isinstance(s, dict))


def zero_stock_offer_ids(items):
    """Offer_ids Ozon created (sku set) that have no stock in any warehouse."""
    return sorted(i["offer_id"] for i in items
                  if i.get("offer_id") and i.get("sku") and present_total(i) == 0)


def read_ozon_items(offer_ids):
    from ozon_client import call
    items = []
    for i in range(0, len(offer_ids), INFO_BATCH):
        res = call("/v3/product/info/list", {"offer_id": offer_ids[i:i + INFO_BATCH]})
        items += res.get("items") or (res.get("result") or {}).get("items") or []
    return items


def url_map_for(offer_ids):
    import refresh_live_stock as rls
    pipeline = rls.load_pipeline_url_map([o for o in offer_ids if o.startswith("MS-")])
    legacy = rls.load_legacy_url_map()
    merged = {**pipeline, **legacy}  # same priority as the 01:00 run
    return {o: merged[o] for o in offer_ids if o in merged}


def write_history(line, path=HISTORY_FILE):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def done_line(line):
    """The log's last line (the log-new-products-stock check needs it)."""
    head = "Done (dry run)." if line.get("dry_run") else "Done."
    text = (f"{head} New products stock {line.get('date')}: {line.get('new_ms', 0)} new M&S offer(s), "
            f"{line.get('zero_on_ozon', 0)} at stock 0, {line.get('pages', 0)} page(s) read "
            f"({line.get('pages_failed', 0)} failed), pushed {line.get('offers_pushed_ok', 0)} offer(s), "
            f"{line.get('push_rows_failed', 0)} row(s) failed")
    return text + (f" ({line['note']})" if line.get("note") else "") + "."


def finish(line):
    line["finished_at"] = datetime.now().isoformat(timespec="seconds")
    write_history(line)
    print(done_line(line))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="read pages, push nothing")
    args = ap.parse_args(argv)
    started = datetime.now().isoformat(timespec="seconds")
    line = {"date": datetime.now().strftime("%Y-%m-%d"), "started_at": started, "dry_run": args.dry_run,
            "new_ms": 0, "zero_on_ozon": 0, "with_url": 0, "pages": 0, "pages_failed": 0,
            "unmatched": 0, "wrong_url": 0, "unverifiable": 0, "stock_levels": {},
            "push_rows_ok": 0, "push_rows_failed": 0, "offers_pushed_ok": 0, "note": None}

    try:
        with open(NEW_ITEMS_LOG, encoding="utf-8") as f:
            new_items = json.load(f)
    except (OSError, ValueError):
        new_items = None
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    offer_ids, reason = todays_new_ms_offer_ids(new_items, today_utc)
    line["new_ms"] = len(offer_ids)
    if reason or not offer_ids:
        line["note"] = reason or "no new M&S offers today"
        print(line["note"] + " -- nothing to do.")
        return finish(line)
    print(f"{len(offer_ids)} new M&S offer(s) uploaded today.")

    zero = zero_stock_offer_ids(read_ozon_items(offer_ids))
    line["zero_on_ozon"] = len(zero)
    print(f"{len(zero)} of them have stock 0 on Ozon.")
    if not zero:
        line["note"] = "every new M&S offer already has stock"
        return finish(line)

    import refresh_live_stock as rls
    from stock_urgency import cap_stock_map, level_counts, levels_line
    from warehouse_routing import build_routed_stock_updates

    url_for = url_map_for(zero)
    line["with_url"] = len(url_for)
    if len(url_for) < len(zero):
        print(f"{len(zero) - len(url_for)} have no known M&S URL -- left as they are.")
    by_url = {}
    for oid, url in url_for.items():
        by_url.setdefault(url, []).append(oid)
    line["pages"] = len(by_url)
    print(f"{len(by_url)} M&S page(s) to read.\n")

    all_updates, unmatched, wrong = [], [], []
    for i, (url, oids) in enumerate(by_url.items(), 1):
        print(f"[{i}/{len(by_url)}] {url} ({len(oids)} offer_id(s))")
        updates, um, wu, warning = rls.build_stock_updates_for_url(url, oids)
        if warning:
            print(f"  ! {warning}")
            if warning.startswith("fetch error") or warning == "no product data found on page":
                line["pages_failed"] += 1
        all_updates += updates
        unmatched += um
        wrong += wu
        time.sleep(1.2)  # same pacing as the 01:00 run
    line["unmatched"], line["wrong_url"] = len(set(unmatched)), len(set(wrong))
    line["unverifiable"] = len(rls.unverifiable_offer_ids())

    stock, capped = cap_stock_map({u["offer_id"]: u["stock"] for u in all_updates})
    levels = level_counts(stock.values())
    line["stock_levels"] = levels
    print("\n" + levels_line(levels, capped))
    routed, skipped = build_routed_stock_updates(stock)
    if skipped:
        print(f"{len(skipped)} offer_id(s) skipped for routing (missing price).")
    print(f"{len(routed)} warehouse-routed stock update(s).")

    if args.dry_run:
        line["note"] = "dry run: nothing pushed"
        print("Dry run: nothing pushed.")
    elif routed:
        ok, failed = rls.push_stock_updates(routed)
        line["push_rows_ok"], line["push_rows_failed"] = ok, failed
        line["offers_pushed_ok"] = len({u["offer_id"] for u in routed} - rls.FAILED_OFFER_IDS)
        print(f"\n{ok} row(s) updated, {failed} failed.")
    return finish(line)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
