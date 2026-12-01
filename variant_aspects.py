"""Variant (aspect) attributes for new Ozon uploads (task #223, follow-up of #197).

Offers sharing the "Merge on One PDP" value (8292) share one product page, and Ozon needs
them to differ in at least one aspect attribute. Our uploads set colour (10096) and RU size
(4295); the #197 report showed colour name (10097) and maker size (9533) are aspects on every
clothing type too, so new H&M / M&S items also carry those, filled with the source text as
the site writes it (never translated or invented).

Pure: no Tk, no network.
"""
import math

ATTR_COLOR_NAME = 10097   # "Название цвета" -- the source colour text
ATTR_MAKER_SIZE = 9533    # "Размер производителя" -- the source size label
MERGE_ATTR_ID = 8292
ATTR_COLOR = 10096
ATTR_SIZE = 4295

MAX_TEXT_LEN = 100        # safe cap; longer text is left out rather than cut


def clean_text(text):
    """Stripped, whitespace-collapsed text, or None if empty / None / NaN / not text / too long."""
    if text is None:
        return None
    if isinstance(text, float) and math.isnan(text):
        return None
    if not isinstance(text, str):
        return None
    out = " ".join(text.split())
    if not out or len(out) > MAX_TEXT_LEN or out.lower() == "nan":
        return None
    return out


def _attribute(attr_id, text):
    value = clean_text(text)
    if value is None:
        return []
    return [{"id": attr_id, "complex_id": 0, "values": [{"value": value}]}]


def colour_name_attribute(text):
    """-> [10097 attribute] with the source colour text, or [] when there is nothing safe to set."""
    return _attribute(ATTR_COLOR_NAME, text)


def maker_size_attribute(text):
    """-> [9533 attribute] with the source size label, or [] when there is nothing safe to set."""
    return _attribute(ATTR_MAKER_SIZE, text)


def _first_value(item, attr_id):
    for a in item.get("attributes") or []:
        if not isinstance(a, dict) or a.get("id") != attr_id:
            continue
        for v in a.get("values") or []:
            if isinstance(v, dict):
                if v.get("dictionary_value_id"):
                    return v["dictionary_value_id"]
                if v.get("value") not in (None, ""):
                    return v["value"]
        return None
    return None


def variant_key(item):
    """-> (8292 value, type_id, colour dictionary id, colour name, RU size id, maker size)
    read from an Ozon /v3/product/import item. Two items with the same key would land on one
    product page without any aspect telling them apart."""
    return (
        _first_value(item, MERGE_ATTR_ID),
        item.get("type_id"),
        _first_value(item, ATTR_COLOR),
        _first_value(item, ATTR_COLOR_NAME),
        _first_value(item, ATTR_SIZE),
        _first_value(item, ATTR_MAKER_SIZE),
    )


def find_clash(items, seen):
    """-> True if any item's variant key is already in `seen` (or repeats within `items`).
    Items without an 8292 value are never on a shared page, so they never clash.
    Does not change `seen`."""
    local = set()
    for it in items:
        key = variant_key(it)
        if key[0] is None:
            continue
        if key in seen or key in local:
            return True
        local.add(key)
    return False


def keys_for(items):
    """-> set of variant keys for the items that have an 8292 value."""
    return {k for k in (variant_key(it) for it in items) if k[0] is not None}
