"""
Which Ozon offers can actually be sold ("live and for sale"), shared by the daily jobs.

Owner rule, 2026-11-30: the stock jobs (refresh_live_stock.py, refresh_hm_stock.py) and the
price job (daily_price_update.py) only work on offers that are live AND created on Ozon.

An offer that Ozon never created (failed import / moderation, e.g. ML_INCORRECT_VOLUME_WEIGHT,
SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT) still shows up in /v3/product/list, but with sku 0. Ozon
rejects every stock push to it ("Product is not created"), which made the M&S stock job fail
~1,500 rows a day for the same ~760 offers. Those offers are skipped and counted instead.

/v3/product/list item -> created when it carries a non-zero sku. An item without a "sku" key at
all (older API shape, test doubles) counts as created, so nothing is skipped by accident.
"""
from ozon_client import call


def is_created(item):
    """True if Ozon created this offer (it has a SKU); False only when Ozon says sku 0/empty."""
    if "sku" not in item:
        return True
    return bool(item.get("sku"))


def list_live_items(page_size=1000):
    """Every non-archived /v3/product/list item (visibility ALL), all pages."""
    items, last = [], ""
    while True:
        params = {"filter": {"visibility": "ALL"}, "limit": page_size}
        if last:
            params["last_id"] = last
        res = call("/v3/product/list", params).get("result", {})
        page = res.get("items", [])
        items += [i for i in page if not i.get("archived")]
        last = res.get("last_id")
        if not page or not last:
            return items


def split_created(items):
    """(created_offer_ids, not_created_offer_ids) for /v3/product/list items."""
    created, not_created = set(), set()
    for i in items:
        oid = i.get("offer_id", "")
        if not oid:
            continue
        (created if is_created(i) else not_created).add(oid)
    return created, not_created
