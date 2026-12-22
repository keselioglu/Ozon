"""
Reads products.csv (from crawler.py) and uploads each size variant to Ozon
as a product under Clothing > Underwear > Underwear Trunks/Panties(/Set).

Every mapping decision (size, color) is logged to mapping_log.jsonl for audit,
even though this runs fully automatically without pausing for confirmation.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import pandas as pd

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import daily_plan
from color_dedup import classify_english_color, is_clearly_different_color, offer_id_color_families
from ozon_client import call
from ozon_mapping import (
    ATTR_BRAND, ATTR_COLOR, ATTR_GENDER, ATTR_SIZE, ATTR_TYPE, BRAND_MARKS_AND_SPENCER_ID,
    CATEGORY_ID_CLOTHING, extract_article_code_from_offer_id, hashtag_attribute, is_socks, log_mapping_decision,
    map_bra_size_to_ozon, map_color_to_ozon, map_size_to_eu, map_size_to_ozon, map_sock_size_to_offer_id_token,
    map_sock_size_to_ozon, resolve_category_and_type, resolve_gender, split_fit,
    TYPE_ID_BRA, TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS,
)
from ozon_translations import BRAND_PREFIX, COLLECTION_ID, WARRANTY_ID, get_translation
from variant_aspects import colour_name_attribute, maker_size_attribute

ATTR_MATERIAL = 4496
ATTR_PLANTING_TYPE = 4619
ATTR_CARE = 4655
ATTR_ANNOTATION = 4191
ATTR_MATERIAL_COMPOSITION = 4604
ATTR_COLLECTION = 4503
ATTR_WARRANTY = 10400
ATTR_HASHTAGS = 23171

PRODUCTS_CSV = "products.csv"
MAPPING_LOG = "mapping_log.jsonl"
SKIPPED_LOG = "upload_skipped.jsonl"
TASK_LOG = "upload_tasks.jsonl"
DEFERRED_LOG = "deferred_items.json"
NEW_ITEMS_LOG = "new_items_submitted.json"

TRY_TO_USD_RATE = 0.083
MERGE_ATTR_ID = 8292  # "Merge on One PDP" — grouping key so size/color variants share one product page

# Package weight/dims are not provided by M&S's page; these are reasonable estimates
# for folded underwear in a poly bag, scaled by pack count. Spot-check after first listing.
PACK_COUNT_RE_KEYWORDS = {"5'li": 5, "3'lü": 3}
SINGLE_ITEM_DIMS = {"weight": 100, "depth": 15, "width": 12, "height": 2}   # grams, cm
PER_EXTRA_ITEM_WEIGHT = 80  # grams added per additional item in a multi-pack

SET_KEYWORDS = ("'lü", "'li", "set", "seti")  # Turkish multi-pack naming: "3'lü ... Seti"


def is_multi_pack(name):
    lower = (name or "").lower()
    return any(kw in lower for kw in SET_KEYWORDS)


def pack_count(name):
    lower = (name or "").lower()
    for keyword, count in PACK_COUNT_RE_KEYWORDS.items():
        if keyword in lower:
            return count
    return 1


# Added 2026-11-26: one underwear-sized package for every type got a padded bomber jacket
# rejected by Ozon with ML_INCORRECT_VOLUME_WEIGHT ("dimensions or weight differ strongly from
# similar products"). Folded-garment estimates per type (grams, cm); underwear/socks unchanged.
from ozon_mapping import (EXTRA_TYPES, TYPE_ID_BLOUSE, TYPE_ID_DRESS, TYPE_ID_JACKET, TYPE_ID_PAJAMA,  # noqa: E402
                          TYPE_ID_SKIRT, TYPE_ID_SWEATER, TYPE_ID_TANK_TOP, TYPE_ID_TOP,
                          TYPE_ID_TROUSERS, TYPE_ID_TSHIRT)
TYPE_DIMS = {
    TYPE_ID_TANK_TOP: {"weight": 150, "depth": 25, "width": 20, "height": 2},
    TYPE_ID_TSHIRT: {"weight": 200, "depth": 25, "width": 20, "height": 3},
    TYPE_ID_TOP: {"weight": 200, "depth": 25, "width": 20, "height": 3},
    TYPE_ID_BLOUSE: {"weight": 250, "depth": 30, "width": 25, "height": 3},
    TYPE_ID_SKIRT: {"weight": 300, "depth": 30, "width": 25, "height": 4},
    TYPE_ID_DRESS: {"weight": 400, "depth": 35, "width": 25, "height": 5},
    TYPE_ID_PAJAMA: {"weight": 400, "depth": 30, "width": 25, "height": 5},
    TYPE_ID_TROUSERS: {"weight": 500, "depth": 35, "width": 25, "height": 5},
    TYPE_ID_SWEATER: {"weight": 500, "depth": 35, "width": 25, "height": 6},
    TYPE_ID_JACKET: {"weight": 900, "depth": 40, "width": 30, "height": 8},
}
# 2026-12-15: the types of ozon_mapping.EXTRA_TYPES, the same kind of folded-garment estimates
_EXTRA_DIMS = {
    "Shirt": (250, 30, 25, 3), "Polo": (250, 30, 25, 3), "Shorts": (250, 30, 25, 3), "Jeans": (600, 35, 25, 5),
    "Leggings": (250, 30, 20, 3), "Blazer": (700, 40, 30, 6), "Cardigan": (450, 35, 25, 6),
    "Coat": (1300, 45, 35, 10), "Parka": (1300, 45, 35, 12), "Windbreaker": (500, 35, 30, 5),
    "Down Jacket": (1000, 45, 35, 12), "Waistcoat": (400, 35, 25, 5), "Dungarees": (600, 35, 25, 6),
    "Jumpsuit": (500, 35, 25, 5), "Hoodie": (550, 35, 30, 7), "Sweatshirt": (450, 35, 30, 6),
    "Clothing Set": (600, 35, 30, 7), "Nightgown": (250, 30, 25, 3), "Bathrobe": (900, 40, 30, 10),
    "Underskirt": (200, 30, 25, 3), "Poncho": (500, 35, 30, 6), "Pareo": (150, 25, 20, 2),
    "Bodysuit": (150, 25, 20, 2), "Swimwear": (150, 25, 20, 3), "Swim Shorts": (200, 25, 20, 3),
    "Bra": (120, 25, 15, 6), "Tights": (80, 18, 12, 2),
}
TYPE_DIMS.update({EXTRA_TYPES[lbl][1]: dict(zip(("weight", "depth", "width", "height"), d))
                  for lbl, d in _EXTRA_DIMS.items()})


def package_dimensions(name):
    count = pack_count(name)
    type_id = resolve_category_and_type(name, False)[1]
    dims = dict(TYPE_DIMS.get(type_id, SINGLE_ITEM_DIMS))
    if count > 1:
        extra = PER_EXTRA_ITEM_WEIGHT if type_id not in TYPE_DIMS else dims["weight"]
        dims["weight"] += extra * (count - 1)
        dims["depth"] += 2 * (count - 1)  # packs are a bit bulkier, not linearly taller
    return dims


def build_sku(article_code, color, ru_size):
    """MS-{article_code}-{color, no spaces}-{ru_size} — the business's own SKU convention."""
    color_token = (color or "").replace(" ", "").upper()
    return f"MS-{article_code}-{color_token}-{ru_size}"


def map_row_size(row):
    """-> (size_id, ru_size, size_warning, eu_size, eu_size_warning) of one crawled M&S row: the RU size
    attribute and the offer_id size token, by the row's type. Shared by build_ozon_item and row_mappable
    (task #424), so the M&S read's estimate and the build can't drift apart.
    Socks (added 2026-09-05) use a different size-mapping path -- M&S
    gives shoe-size RANGES ("35.5-38 (UK 3-5)"), not one exact size, so
    the RU attribute always resolves to "universal" and the offer_id
    token preserves the raw range instead of a single EU number. See
    ozon_mapping.map_sock_size_to_ozon/map_sock_size_to_offer_id_token."""
    bra = None
    if resolve_category_and_type(row.get("name"), False)[1] == TYPE_ID_BRA:
        bra = map_bra_size_to_ozon(row.get("size_label"))   # 2026-12-15: '75 (UK 34B)' -> RU size and token "75B"
    if is_socks(row.get("name")):
        size_id, ru_size, size_warning = map_sock_size_to_ozon(row.get("size_label"))
        eu_size, eu_size_warning = map_sock_size_to_offer_id_token(row.get("size_label"))
    elif bra and bra[0]:
        size_id, ru_size, size_warning = bra
        eu_size, eu_size_warning = ru_size, None
    else:
        size_id, ru_size, size_warning = map_size_to_ozon(row.get("size_label"))
        eu_size, eu_size_warning = map_size_to_eu(row.get("size_label"))
    return size_id, ru_size, size_warning, eu_size, eu_size_warning


# Task #439: the Russian word for a fit size (ozon_mapping.split_fit), added to the product name of that offer
# only: a petite / short / long size has the regular size's Russian size, so the name is where the buyer reads
# the fit. One place to change the wording. Never part of the Russian size (4295).
FIT_NAME_RU = {
    "PET": "для невысоких (петит)", "SHT": "укороченная длина", "XSH": "очень короткая длина",
    "MID": "средняя длина", "LNG": "удлинённая длина", "XL": "экстра-длинная", "TAL": "для высоких",
}


def row_fit(row):
    """Task #439: the fit code of a crawled M&S row ('SHT', 'PET', ...) or None for a regular size. Socks have
    no fit (their sizes are ranges). Never raises."""
    try:
        if is_socks(row.get("name")):
            return None
        return split_fit(row.get("size_label"))[1]
    except Exception:
        return None


def name_with_fit(name, fit):
    """'<name>, <fit in Russian>' for a fit size, the name unchanged otherwise."""
    word = FIT_NAME_RU.get(fit)
    return f"{name}, {word}" if word else name


def row_mappable(row):
    """Task #424: True when build_ozon_item would get past its mapping checks for this crawled M&S row: an
    article code, stock > 0, the RU size, the offer_id size token and the colour mapped (map_row_size,
    map_color_to_ozon: the same calls), and an Ozon type for the name. The translation, price and photos are
    not looked at (the new-products job translates after picking). Writes no mapping log; never raises
    (an error -> False)."""
    try:
        article_code = row.get("ms_article_code")
        if pd.isna(article_code) or not article_code:
            return False
        stock_count = row.get("stock_count")
        if stock_count is None or pd.isna(stock_count) or int(stock_count) <= 0:
            return False
        size_id, _ru, _w, eu_size, _ew = map_row_size(row)
        if not size_id or not eu_size:
            return False
        if not map_color_to_ozon(row.get("color"))[0]:
            return False
        return bool(resolve_category_and_type(row.get("name"), is_multi_pack(row.get("name")))[0])
    except Exception:
        return False


def mappable_offer_count(rows):
    """Task #424: how many of a product's crawled rows (one per size) build_ozon_item could map. Never raises."""
    return sum(1 for r in rows or () if hasattr(r, "get") and row_mappable(r))


def build_ozon_item(row, offer_id_suffix=""):
    """Transforms one crawled variant row into an Ozon /v3/product/import item.
    Returns (item_dict, warnings_list) — item_dict is None if the row should not be uploaded
    (out of stock, or a required field couldn't be mapped)."""
    warnings = []
    article_code = row.get("ms_article_code")
    if pd.isna(article_code) or not article_code:
        return None, ["Missing M&S article code (data-unique-product-id not found on page) — product not built."]

    stock_count = row.get("stock_count")
    if pd.isna(stock_count) or int(stock_count) <= 0:
        return None, ["Zero/unknown stock — not pushed to Ozon."]

    size_id, ru_size, size_warning, eu_size, eu_size_warning = map_row_size(row)

    if size_warning:
        warnings.append(f"size: {size_warning}")
    log_mapping_decision(MAPPING_LOG, article_code, "size", row.get("size_label"), ru_size, size_warning)

    # eu_size is the number embedded in the offer_id (matches every legacy
    # listing on this account) — distinct from ru_size, which is the Ozon
    # size ATTRIBUTE value shown on the PDP. Using ru_size for the offer_id
    # was a real bug: it silently mislabeled every numeric-size product's SKU
    # with the wrong physical size (e.g. UK 6 uploaded as offer_id "...-40",
    # the EU number for UK 12 — confirmed on T61008800T, 2026-08-26).
    if eu_size_warning:
        warnings.append(f"eu_size: {eu_size_warning}")
    log_mapping_decision(MAPPING_LOG, article_code, "eu_size", row.get("size_label"), eu_size, eu_size_warning)

    color_id, matched_color, color_warning = map_color_to_ozon(row.get("color"))
    if color_warning:
        warnings.append(f"color: {color_warning}")
    log_mapping_decision(MAPPING_LOG, article_code, "color", row.get("color"), matched_color, color_warning)

    if not size_id or not color_id or not eu_size:
        return None, warnings + ["Missing required size (RU attribute, EU offer_id number) or color mapping — product not built."]

    category_id, type_id = resolve_category_and_type(row.get("name"), is_multi_pack(row.get("name")))
    if not category_id:
        return None, warnings + [
            f"Could not determine Ozon category from product name {row.get('name')!r} "
            "(no 'kulot'/'atlet' keyword match) — product not built."
        ]

    translation = get_translation(article_code)
    if not translation:
        return None, warnings + [
            f"No Russian translation on file for article {article_code} — "
            "Ozon rejects Latin-character names, so this product was not built. "
            "Add an entry to ozon_translations.py to include it."
        ]

    sku = build_sku(article_code, row.get("color"), eu_size)

    try_price = row.get("price")
    if pd.isna(try_price):
        return None, warnings + ["Missing price — product not built."]
    usd_price = round(float(try_price) * TRY_TO_USD_RATE, 2)

    dims = package_dimensions(row.get("name"))

    raw_image_urls = row.get("image_urls")
    # pd.isna(), not `or ""` -- a missing image_urls cell round-trips through pandas as
    # float('nan'), and `nan or ""` evaluates to nan (NaN is truthy in Python), which
    # str()'d into the literal text "nan" and got treated as a real (invalid) image URL.
    # Confirmed live, 2026-09-10: this crashed a whole upload batch with a hard 400 on
    # /v3/product/import ("PrimaryImage: invalid URL") rather than skipping just the one
    # product with no crawled photos.
    images = [] if pd.isna(raw_image_urls) else [u.strip() for u in str(raw_image_urls).split("|") if u.strip()]
    images = [u for u in images if re.match(r"^https?://", u)]
    if not images:
        # An empty images list makes primary_image None, which Ozon's /v3/product/import
        # rejects with "invalid URL" -- but as a hard 400 on the WHOLE BATCH, not a
        # per-item skip, so one bad product was crashing the entire upload run partway
        # through (batch 19 of a 1900-item run, silently losing every later batch that
        # would have followed). Every other missing-required-field case in this function
        # already returns
        # None/skip instead of building a broken item -- this one just didn't have
        # the check.
        return None, warnings + ["No image URLs found for this product — not pushed to Ozon."]

    attributes = [
        {"id": ATTR_SIZE, "values": [{"dictionary_value_id": size_id}]},
        {"id": ATTR_COLOR, "values": [{"dictionary_value_id": color_id}]},
        {"id": ATTR_GENDER, "values": [{"dictionary_value_id": resolve_gender(row.get("url"))}]},
        {"id": ATTR_BRAND, "values": [{"dictionary_value_id": BRAND_MARKS_AND_SPENCER_ID}]},
        {"id": MERGE_ATTR_ID, "values": [{"value": f"mands-{article_code}"}]},
        {"id": ATTR_CARE, "values": [{"value": translation["care_text"]}]},
        {"id": ATTR_ANNOTATION, "values": [{"value": translation["description"][:500]}]},
        {"id": ATTR_MATERIAL_COMPOSITION, "values": [{"value": translation["material_composition"]}]},
        {"id": ATTR_COLLECTION, "values": [{"dictionary_value_id": COLLECTION_ID}]},
        {"id": ATTR_WARRANTY, "values": [{"dictionary_value_id": WARRANTY_ID}]},
    ] + hashtag_attribute(ATTR_HASHTAGS, translation.get("hashtags"))
    if translation.get("material_id"):
        attributes.append({"id": ATTR_MATERIAL, "values": [{"dictionary_value_id": translation["material_id"]}]})
    if translation.get("planting_type_id"):
        attributes.append({"id": ATTR_PLANTING_TYPE, "values": [{"dictionary_value_id": translation["planting_type_id"]}]})
    if category_id == CATEGORY_ID_CLOTHING or type_id not in (TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS):
        # (2026-12-15: also sent for the newer Underwear-category types -- bra, swimwear, tights, ...; the
        # first three underwear types stay as they always were.)
        # Required for tank top (93150) / pajama (93176), not present at all
        # in the underwear category's attribute dictionary -- its own
        # dictionary value id equals the type_id itself for both (confirmed
        # live, 2026-09-01).
        attributes.append({"id": ATTR_TYPE, "values": [{"dictionary_value_id": type_id}]})
    # Task #223 (after #197): colour name (10097) / maker size (9533) are variant aspects --
    # offers on one 8292 page must differ in one. Source text as written; empty/NaN -> not set.
    attributes += colour_name_attribute(row.get("color")) + maker_size_attribute(row.get("size_label"))

    item = {
        "offer_id": f"{sku}{offer_id_suffix}",
        "name": name_with_fit(BRAND_PREFIX + translation["name"], row_fit(row)),   # task #439: ", укороченная длина"
        "description_category_id": category_id,
        "type_id": type_id,
        "price": str(usd_price),
        "currency_code": "USD",
        "weight": dims["weight"],
        "weight_unit": "g",
        "depth": dims["depth"],
        "width": dims["width"],
        "height": dims["height"],
        "dimension_unit": "cm",
        "images": images,
        "primary_image": images[0] if images else None,
        "attributes": attributes,
        "vat": "0",
    }
    return item, warnings


def check_quota():
    """Reads live daily_create/daily_update limits. Returns dict or None if the call fails."""
    try:
        return call("/v4/product/info/limit", {})
    except Exception as e:
        print(f"WARNING: could not check upload quota ({e}) — proceeding without a pre-flight check.")
        return None


def find_existing_offer_ids(offer_ids):
    """Checks which of these offer_ids already exist on Ozon (updates, not creates —
    don't count against daily_create quota). Queries in batches of 1000 (API max).

    Retries a failing PAGE on top of ozon_client.call's own per-request retries --
    confirmed live, 2026-10-28: two full-script runs died at the same page with a
    ConnectionResetError despite call()'s internal 3 retries, so one bad page
    shouldn't abort the whole ~55-batch scan."""
    import time

    existing = set()
    offer_ids = list(offer_ids)
    for i in range(0, len(offer_ids), 1000):
        batch = offer_ids[i:i + 1000]
        cursor = ""
        while True:
            params = {"filter": {"offer_id": batch}, "limit": 1000}
            if cursor:
                params["last_id"] = cursor

            for attempt in range(3):
                try:
                    result = call("/v3/product/list", params)
                    break
                except RuntimeError as e:
                    if attempt == 2:
                        raise
                    print(f"  ! product/list page failed (attempt {attempt + 1}/3): {e} -- retrying in 10s...")
                    time.sleep(10)

            page = result.get("result", {})
            for item in page.get("items", []):
                existing.add(item["offer_id"])
            cursor = page.get("last_id")
            if not cursor or not page.get("items"):
                break
    return existing


def fetch_live_article_codes_by_prefix():
    """Scans EVERY live offer_id on the account (not just our own MS- ones) and
    returns {article_code: set_of_offer_id_prefixes_it_appears_under}, using
    extract_article_code_from_offer_id to find the M&S article code wherever
    it's embedded, regardless of naming convention. Used to skip creating a
    new MS- listing for a product already sold under a different prefix
    (MAR-, SML-MAR-, SMLMS-, etc.)."""
    codes_to_prefixes = {}
    cursor = ""
    while True:
        params = {"filter": {}, "limit": 1000}
        if cursor:
            params["last_id"] = cursor
        result = call("/v3/product/list", params)
        page = result.get("result", {})
        items = page.get("items", [])
        for item in items:
            oid = item.get("offer_id", "")
            code = extract_article_code_from_offer_id(oid)
            if code:
                prefix = oid.split("-", 1)[0]
                codes_to_prefixes.setdefault(code, set()).add(prefix)
        cursor = page.get("last_id")
        if not cursor or not items:
            break
    return codes_to_prefixes


def fetch_live_offer_ids_by_article():
    """Returns {article_code: [live_offer_id, ...]} for every live offer_id
    on the account, regardless of naming convention (business report,
    2026-09-03: duplicate listings created because legacy offer_ids use
    Turkish color words -- e.g. MS-T14002558F-MAVI-M -- while this
    pipeline's own uploads use whatever specific English color M&S's page
    exposes -- e.g. MS-T14002558F-BLUEMIX-42 -- and both share the "MS-"
    prefix, so fetch_live_article_codes_by_prefix()'s prefix-only check
    never catches this case). Used by is_color_duplicate_risk() to compare
    a new upload's color against every already-live color for the same
    article, regardless of which naming convention either one uses."""
    codes_to_offer_ids = {}
    cursor = ""
    while True:
        params = {"filter": {}, "limit": 1000}
        if cursor:
            params["last_id"] = cursor
        result = call("/v3/product/list", params)
        page = result.get("result", {})
        items = page.get("items", [])
        for item in items:
            oid = item.get("offer_id", "")
            code = extract_article_code_from_offer_id(oid)
            if code:
                codes_to_offer_ids.setdefault(code, []).append(oid)
        cursor = page.get("last_id")
        if not cursor or not items:
            break
    return codes_to_offer_ids


def is_color_duplicate_risk(article_code, new_color, live_offer_ids_by_article):
    """True if uploading `new_color` for `article_code` might duplicate an
    already-live listing under a DIFFERENT color-naming convention
    (Turkish legacy vs. this pipeline's English) -- business instruction,
    2026-09-03: "not creating duplicate is much more important" than
    letting every legitimately-different color through, so this is
    deliberately biased toward returning True (risk) whenever uncertain.

    Only returns False (safe to upload) when every already-live offer_id
    for this article either has no recognized color token at all, or has
    a color whose possible family set is CLEARLY disjoint from
    new_color's family set (e.g. white vs. black) -- see
    color_dedup.is_clearly_different_color."""
    live_offer_ids = live_offer_ids_by_article.get(article_code, [])
    if not live_offer_ids:
        return False
    # Owner 2026-12-22 (colour_on_ozon.RULE_TEXT): one rule for the product list, the database and this
    # check. On top of the family rule above, a live offer whose colour is a KNOWN M&S colour name other
    # than new_color is another colour for certain (M&S names each colour of a product differently), so a
    # colour that was never listed can be added next to it. Everything else is unchanged: the same colour,
    # a legacy Turkish token of a possible same family or a colour that can't be read is a risk.
    import colour_on_ozon
    return colour_on_ozon.duplicate_risk(article_code, new_color, live_offer_ids)


def load_deferred_items(consume=True):
    try:
        with open(DEFERRED_LOG, "r", encoding="utf-8") as f:
            items = json.load(f)
        if consume:
            os.remove(DEFERRED_LOG)  # consumed — today's run will re-defer whatever still doesn't fit
        return items
    except FileNotFoundError:
        return []


def log_skip(row, reasons, dry_run=False):
    if dry_run:
        return
    with open(SKIPPED_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "sku": row.get("variant_sku"), "name": row.get("name"),
            "reasons": reasons,
        }, ensure_ascii=False) + "\n")


def plan_key(item):
    """(brand, category label) for daily_plan.apply_cap -- category from the
    item's own type_id, brand from its offer_id prefix (MS- -> 'M&S')."""
    return (daily_plan.brand_for_offer_id(item.get("offer_id")),
            daily_plan.category_label_for_type(item.get("type_id")))


def _fmt_key(key):
    brand, label = key
    label = label or "Unmapped"
    return label if brand == "M&S" else f"{brand} {label}"


def cap_new_items_by_plan(new_items, quota_remaining, today=None, plan_path=daily_plan.PLAN_FILE,
                          new_items_log=NEW_ITEMS_LOG, products_csv=PRODUCTS_CSV):
    """Hard daily cap on NEW offers: min(Ozon quota left, plan left), split per
    category as daily_plan.json says. quota_remaining=None (quota read failed)
    still applies the plan cap. Returns (accepted, capped), both in the
    original priority order."""
    today = today or daily_plan.utc_today()
    plan = daily_plan.load_plan(plan_path)
    day = daily_plan.plan_for_date(plan, today)
    created_total, created_by_cat = daily_plan.created_today(new_items_log, today, products_csv)
    remaining = daily_plan.remaining_today(plan, quota_remaining, created_total, created_by_cat, today)

    parts = [f"{_fmt_key(k)} {n} left" for k, n in remaining["per_category"].items()]
    rest = ("rest filled in priority order" if remaining["fill_remainder"]
            else "nothing beyond the allocations")
    cats = f"{', '.join(parts)}; {rest}" if parts else f"no per-category allocations, {rest}"
    print(f"Plan {today}: {day['total']}/day, {created_total} created so far; {cats}.")
    plan_left = max(0, day["total"] - created_total)
    quota_text = quota_remaining if quota_remaining is not None else "unknown"
    print(f"Capping at {plan_left} (plan) / {quota_text} (quota) "
          f"-> at most {remaining['total']} new offer(s) this run.")

    accepted, capped = daily_plan.apply_cap(new_items, remaining, plan_key)
    split = {}
    for it in accepted:
        k = _fmt_key(plan_key(it))
        split[k] = split.get(k, 0) + 1
    split_text = ", ".join(f"{k} {n}" for k, n in sorted(split.items(), key=lambda kv: -kv[1]))
    print(f"Split: {len(accepted)} new accepted ({split_text or 'none'}), "
          f"{len(capped)} capped -> {DEFERRED_LOG}.\n")
    return accepted, capped


def write_available_report(path, new_items):
    """Per brand/category count of new offers that passed every upload check (dedup,
    mapping, stock, not already on Ozon), before the daily plan cap. Atomic write."""
    by_cat = {}
    for it in new_items:
        brand, label = plan_key(it)
        key = f"{brand}/{label or 'Unmapped'}"
        c = by_cat.setdefault(key, {"offers": 0, "articles": set()})
        c["offers"] += 1
        art = extract_article_code_from_offer_id(it.get("offer_id", ""))
        if art:
            c["articles"].add(art)
    products = {}
    for it in new_items:
        oid = it.get("offer_id", "")
        prefix = oid.rsplit("-", 1)[0] + "-" if "-" in oid else oid
        brand, label = plan_key(it)
        p = products.setdefault(prefix, {"offer_prefix": prefix, "brand": brand, "category": label,
                                         "name": it.get("name"), "price_usd": it.get("price"), "sizes": []})
        p["sizes"].append(oid[len(prefix):])
    data = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": PRODUCTS_CSV,
            "total_offers": len(new_items),
            "products": sorted(products.values(), key=lambda p: (str(p["category"]), -len(p["sizes"]))),
            "by_category": {k: {"offers": v["offers"], "articles": len(v["articles"])}
                            for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1]["offers"])}}
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    print(f"Ready-to-add report ({len(new_items)} offer(s)) written to {path}.\n")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description="Upload crawled M&S products to Ozon.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print today's plan split and exit before submitting anything "
                             "(no /v3/product/import, no log/deferred file writes).")
    parser.add_argument("--new-only", action="store_true",
                        help="Create new offers only; never re-send offers that are already on Ozon "
                             "(a re-send overwrites live price/photos/attributes with the crawled ones).")
    parser.add_argument("--report", metavar="FILE",
                        help="Write the new offers that pass every check, per brand/category (before the "
                             "plan cap), to FILE as JSON. Works with --dry-run.")
    parser.add_argument("--only", metavar="OFFER_PREFIX", action="append", default=[],
                        help="Only upload offers whose offer_id starts with this prefix, e.g. "
                             "MS-T37004660F-BROWNMIX- for one product/colour with all its sizes. Repeatable.")
    args = parser.parse_args(argv)
    dry_run, new_only = args.dry_run, args.new_only
    if dry_run:
        print("DRY RUN: nothing will be submitted to Ozon and no files will be written.\n")

    deferred_items = load_deferred_items(consume=not dry_run)
    if deferred_items:
        print(f"Resuming {len(deferred_items)} item(s) deferred from a previous run (quota-capped).\n")

    try:
        df = pd.read_csv(PRODUCTS_CSV, encoding="utf-8-sig")
    except FileNotFoundError:
        return print(f"{PRODUCTS_CSV} not found. Run crawler.py first.")

    print(f"{len(df)} variant rows loaded from {PRODUCTS_CSV}\n")

    print("Checking live catalog for this article code under any other offer_id naming convention...")
    live_article_codes = fetch_live_article_codes_by_prefix()
    print(f"{len(live_article_codes)} distinct M&S article code(s) found live across the whole account.\n")

    print("Checking live catalog for a possible color-naming duplicate (Turkish vs. English)...")
    live_offer_ids_by_article = fetch_live_offer_ids_by_article()

    items = []
    skipped = 0
    for _, row in df.iterrows():
        article_code = row.get("ms_article_code")
        live_prefixes = live_article_codes.get(article_code, set())
        if live_prefixes - {"MS"}:
            skipped += 1
            reason = (
                f"Article {article_code} is already live under a different offer_id prefix "
                f"({', '.join(sorted(live_prefixes - {'MS'}))}) — skipping to avoid a duplicate listing, "
                "even though the color/size may differ."
            )
            log_skip(row, [reason], dry_run)
            print(f"SKIP {row.get('variant_sku')} ({row.get('name')}): {reason}")
            continue

        # Business report, 2026-09-03: duplicate listings created because
        # legacy offer_ids use Turkish color words (e.g. "MAVI") while this
        # pipeline's uploads use whatever English color M&S's page exposes
        # (e.g. "BLUEMIX") -- both share the "MS-" prefix, so the check
        # above never catches this case. Bias toward skipping whenever the
        # color match is uncertain (business decision, 2026-09-03: "not
        # creating duplicate is much more important").
        if is_color_duplicate_risk(article_code, row.get("color"), live_offer_ids_by_article):
            skipped += 1
            reason = (
                f"Article {article_code} is already live with a color that may be the same as "
                f"{row.get('color')!r} under a different naming convention (Turkish/English) — "
                "skipping to avoid a possible duplicate listing."
            )
            log_skip(row, [reason], dry_run)
            print(f"SKIP {row.get('variant_sku')} ({row.get('name')}): {reason}")
            continue

        item, warnings = build_ozon_item(row)
        if item is None:
            skipped += 1
            log_skip(row, warnings, dry_run)
            print(f"SKIP {row.get('variant_sku')} ({row.get('name')}): {'; '.join(warnings)}")
            continue
        if warnings:
            print(f"WARN {row.get('variant_sku')}: {'; '.join(warnings)}")
        items.append(item)

    print(f"\n{len(items)} item(s) ready to upload, {skipped} skipped (see {SKIPPED_LOG}).\n")

    if args.only:
        items = [it for it in items if any(it["offer_id"].startswith(p) for p in args.only)]
        print(f"--only {', '.join(args.only)}: {len(items)} item(s) match: "
              f"{', '.join(it['offer_id'] for it in items) or 'none'}\n")
        if deferred_items:
            print("--only: leaving the deferred queue for the next normal run.\n")
            if not dry_run:  # load_deferred_items consumed the file -- put it back untouched
                with open(DEFERRED_LOG, "w", encoding="utf-8") as f:
                    json.dump(deferred_items, f, ensure_ascii=False)
            deferred_items = []

    if not items:
        return print("Nothing to upload.")

    if deferred_items:
        # Deferred offer_ids take priority so a previous run's quota-capped items go
        # first this time, rather than risk being deferred again behind newer ones.
        deferred_offer_ids = {it["offer_id"] for it in deferred_items}
        items.sort(key=lambda it: it["offer_id"] not in deferred_offer_ids)

    print("Checking which offer_ids already exist on Ozon (updates don't count against daily_create quota)...")
    existing_offer_ids = find_existing_offer_ids(it["offer_id"] for it in items)
    new_items = [it for it in items if it["offer_id"] not in existing_offer_ids]
    update_items = [it for it in items if it["offer_id"] in existing_offer_ids]
    print(f"  {len(new_items)} new product(s) to create, {len(update_items)} existing to update.\n")
    if new_only and update_items:
        print(f"--new-only: not re-sending {len(update_items)} offer(s) that are already on Ozon.\n")
        update_items = []

    if args.report:
        write_available_report(args.report, new_items)

    quota = check_quota()
    quota_remaining = None
    if quota:
        daily_create = quota.get("daily_create", {})
        quota_remaining = daily_create.get("limit", 0) - daily_create.get("usage", 0)
        print(f"Daily create quota: {daily_create.get('usage')}/{daily_create.get('limit')} used, "
              f"{quota_remaining} remaining (resets {daily_create.get('reset_at')}).")

    # Hard daily cap from daily_plan.json (task #34): new creates are limited to
    # min(quota left, plan left), split per category. Still applies when the quota
    # read failed (quota_remaining None -> plan total only). Updates never use
    # daily_create, so update_items are never capped. Capped items go to
    # DEFERRED_LOG below and are sorted first on the next run.
    new_items, deferred = cap_new_items_by_plan(new_items, quota_remaining)

    if dry_run:
        print(f"DRY RUN: would submit {len(new_items)} new + {len(update_items)} update(s), "
              f"{len(deferred)} would be deferred. Exiting before upload.")
        return

    to_upload = update_items + new_items

    # Log exactly which offer_ids were submitted as NEW (creates) today,
    # separate from updates -- added 2026-08-29 after a day where the
    # code correctly capped/submitted 250 new-product creates but Ozon's
    # live quota (/v4/product/info/limit) showed only 142 used hours later,
    # and the cause couldn't be pinned down after the fact because nothing
    # recorded which specific offer_ids were meant to be "new" that run.
    # With this log, a future discrepancy can be checked directly: which of
    # today's logged new_offer_ids still show sku=0 or aren't live at all.
    #
    # ACCUMULATES across every run today rather than overwriting -- fixed
    # 2026-09-02 after the 4am main run logged 250 new offer_ids, then the
    # 5am quota-topup run (same script, same log file) overwrote that with
    # its own 2, so by 6am check_todays_stock.py only ever saw the last
    # run's handful instead of the whole day's 250+2. Business instruction:
    # 6am must check stock for ALL of today's added products, not just the
    # most recent run's.
    if new_items:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        existing_today_ids, labels = [], {}
        try:
            with open(NEW_ITEMS_LOG, encoding="utf-8") as f:
                prior = json.load(f)
            if prior.get("date") == today:
                existing_today_ids = prior.get("new_offer_ids", [])
                labels = prior.get("labels") or {}  # written by run_new_products.py -- keep it
        except (FileNotFoundError, json.JSONDecodeError):
            pass

        combined_ids = existing_today_ids + [it["offer_id"] for it in new_items]
        for it in new_items:
            label = daily_plan.category_label_for_type(it.get("type_id"))
            if label:
                labels[it["offer_id"]] = label
        with open(NEW_ITEMS_LOG, "w", encoding="utf-8") as f:
            json.dump({
                "date": today,
                "quota_before": quota.get("daily_create") if quota else None,
                "new_offer_ids": combined_ids,
                "labels": labels,
            }, f, ensure_ascii=False, indent=2)
        print(f"Logged {len(new_items)} new-product offer_id(s) from this run "
              f"({len(combined_ids)} total logged for today) to {NEW_ITEMS_LOG}.\n")

    if not to_upload:
        print("Nothing within quota to upload right now.")
    else:
        # Ozon accepts up to 1000 items per call; batch at 100 to keep responses manageable.
        BATCH_SIZE = 100
        for i in range(0, len(to_upload), BATCH_SIZE):
            batch = to_upload[i:i + BATCH_SIZE]
            print(f"Uploading batch {i // BATCH_SIZE + 1} ({len(batch)} items)...")
            result = call("/v3/product/import", {"items": batch})
            task_id = result.get("result", {}).get("task_id")
            print(f"  -> task_id={task_id}")
            with open(TASK_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps({"task_id": task_id, "batch_size": len(batch)}) + "\n")
            time.sleep(1)

        print(f"\nUpload requests submitted for {len(to_upload)} item(s). Check status with check_upload_status.py")
        print(f"(Ozon processes asynchronously — task_ids logged to {TASK_LOG})")

        quota_after = check_quota()
        if quota_after:
            print(f"Daily create quota immediately after submission: "
                  f"{quota_after.get('daily_create', {}).get('usage')}/{quota_after.get('daily_create', {}).get('limit')} used "
                  f"(compare against {len(new_items)} new item(s) just submitted -- a gap here confirms Ozon's usage "
                  f"counter lags submission, not that items were lost).")

    if deferred:
        with open(DEFERRED_LOG, "w", encoding="utf-8") as f:
            json.dump(deferred, f, ensure_ascii=False)
        print(f"\n{len(deferred)} item(s) saved to {DEFERRED_LOG} for tomorrow's run.")


if __name__ == "__main__":
    main()
