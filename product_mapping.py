"""
Map status per product (task #439, epic #435 phase 4).

For every product whose details product_details_reader.py stored in product_db.sqlite this module works out,
with the Ozon build's OWN functions (so the database and the build can't drift apart):

  category_map_status  ok / check / not_supported
      M&S: ozon_mapping.resolve_category_and_type(name, upload_to_ozon.is_multi_pack(name)) as build_ozon_item
      calls it; H&M: hm_catalog.classify(title) as summarize_hit calls it. A type -> ok; none in a department
      the job adds -> check ("to confirm"); a department it does not add (Kids, Shoes, Accessories, ...) ->
      not_supported.
  size_map_status      ok (every in-stock size maps) / partial (some map) / check (none maps, or no size in
      stock). M&S: upload_to_ozon.map_row_size on the stored crawler rows; H&M: hm_catalog.ru_size as
      summarize_hit calls it. size_map_detail (JSON) = {mapped [labels], unmapped [labels], in_stock n,
      stock_known, ru {label: Russian size the build gives today}, ru_rules {label: the size by the approved
      rules of ru_size_rules.py, through ru_size_rules.new_item_sizes: what apply_to_new_items does}, note}.
      An H&M product whose stock is not known (no saved listing page) is judged over all its sizes.
  colour_map_status    ok / check, colour_map_detail = the colour text that did not map.
  price_block          '' or product_rules.price_block's reason (the owner's min / max sale price).

product_db.compute_status then says ready (category ok, colour ok, size ok or partial, price within the rules)
or needs_mapping with the parts that are not.

No request to Ozon or a site: the size / colour dictionaries come from ozon_dictionaries.json, which
ozon_mapping writes whenever a job loads them (python product_mapping.py --cache-dictionaries reads them once,
read-only). Without that file sizes and colours are not mapped and the callers say so. The category status
needs neither the file nor stored details: every product that is not on Ozon and not gone gets it from its list
name at every sync / remap (category_of), so the worklist's category groups fill from the first sync.

    remap(path, brands, now, dry_run)      every product (details: all columns; else the category), one transaction
    python product_mapping.py --demo-db PATH --repo FOLDER   a throwaway proof database, offline (demo_db)
    map_changes(row, details)              one product (product_details_reader calls it after a read)
    mapping_worklist(path)                 unmapped sizes / categories / colours grouped, most products first
Public helpers never raise.
"""
import contextlib
import csv
import json
import os
import re
import sys
from collections import Counter, OrderedDict
from datetime import datetime

import product_db as pdb

NO_DICTIONARIES = ("Sizes and colours not mapped: Ozon dictionaries not cached yet (ozon_dictionaries.json, "
                   "written by the 00:10 new products job; the category status is set without it)")
OWNER_NEXT_NOTE = "approved by the owner 2026-12-20 - to be added next"
MAP_COLS = ("category_map_status", "category_map_detail", "size_map_status", "size_map_detail",
            "colour_map_status", "colour_map_detail", "price_block")
ATTR_SIZE, ATTR_COLOUR, ATTR_COLOUR_NAME, ATTR_GENDER, ATTR_MAKER = 4295, 10096, 10097, 9163, 9533
LABELS_KEPT = 40            # size labels kept per list in size_map_detail
WORKLIST_LABELS = 8         # raw labels shown per worklist group
WORKLIST_EXAMPLES = 3
SIZE_MAPPED_STATUSES = ("ok", "partial")


def _json(value):
    try:
        if isinstance(value, (dict, list)):
            return value
        return json.loads(value) if value else None
    except Exception:
        return None


def _in_stock(v):
    try:
        return v is not None and v == v and not isinstance(v, bool) and int(v) > 0
    except Exception:
        return False


# --- one product ------------------------------------------------------------------------------------------

def ms_rows(row, details):
    """The crawler rows (one per size) of a stored M&S product, as build_ozon_item takes them: from raw_json
    ({"base", "variants"}), else rebuilt from the stored columns. [] when there is nothing."""
    raw = _json(details.get("raw_json"))
    try:
        rows = [{**raw["base"], **v} for v in raw["variants"]]
        if rows:
            return rows
    except Exception:
        pass
    colours = _json(details.get("colours_json")) or [{}]
    photos = _json(details.get("photos_json")) or []
    base = {"name": details.get("name") or row.get("name"), "color": (colours[0] or {}).get("name"),
            "ms_article_code": details.get("article_code") or row.get("code"), "url": row.get("url"),
            "price": details.get("price"), "image_urls": "|".join(photos)}
    return [{**base, "size_label": s.get("label"), "stock_count": s.get("stock")}
            for s in _json(details.get("sizes_json")) or [] if isinstance(s, dict)]


def _category_result(row, type_id):
    if not row.get("supported"):
        if row.get("label") is None:
            return "not_supported", "not a category the job adds"
        return "not_supported", f"{row.get('department') or 'Other'} product"
    if type_id:
        try:
            import daily_plan
            return "ok", daily_plan.CATEGORY_LABELS.get(type_id) or str(type_id)
        except Exception:
            return "ok", str(type_id)
    return "check", f"{row.get('category') or row.get('label') or 'kind not known'}: no Ozon type for the name"


def category_of(row, cache=None):
    """(category_map_status, detail) of a products row from its list name alone: needs neither stored details
    nor Ozon's dictionaries (the type is an offline keyword cascade on the name, the build's own: M&S
    ozon_mapping.resolve_category_and_type, H&M hm_catalog.classify). cache: {(brand, name): type id} of the
    caller's run. Never raises."""
    try:
        row = dict(row)
        if not row.get("supported"):
            return _category_result(row, None)
        key = (row.get("brand"), row.get("name"))
        if cache is not None and key in cache:
            return _category_result(row, cache[key])
        if row.get("brand") == "H&M":
            import hm_catalog as hc
            type_id = hc.classify(row.get("name"))[1]
        else:
            import ozon_mapping as om
            import upload_to_ozon as up
            type_id = om.resolve_category_and_type(row.get("name"), up.is_multi_pack(row.get("name")))[1]
        if cache is not None:
            cache[key] = type_id
        return _category_result(row, type_id)
    except Exception as e:
        return "check", f"not worked out ({type(e).__name__}: {str(e)[:80]})"


def _size_result(sizes, stock_known=True, note=""):
    """sizes: [(label, in stock, mapped, Russian size)] -> (status, detail dict)."""
    pool = [s for s in sizes if s[1]] if stock_known else list(sizes)
    mapped = [s[0] for s in pool if s[2]]
    unmapped = [s[0] for s in pool if not s[2]]
    if not pool:
        status, note = "check", note or ("no size in stock" if sizes else "no size on the page")
    elif not unmapped:
        status = "ok"
    elif mapped:
        status = "partial"
    else:
        status = "check"
    detail = {"mapped": mapped[:LABELS_KEPT], "unmapped": unmapped[:LABELS_KEPT], "in_stock": len(pool),
              "stock_known": bool(stock_known), "ru": {s[0]: s[3] for s in pool if s[2]}}
    if note:
        detail["note"] = note
    return status, detail


def _rules_sizes(items, labels, table, size_ids):
    """{label: the Russian size by the approved rules} for built-like items (one per mapped size), through
    ru_size_rules.new_item_sizes: the function apply_to_new_items uses. ({}, note) when it can't be worked out."""
    try:
        import ru_size_rules as rs
        value_of = {v: k for k, v in size_ids.items()}
        out = {lab: value_of.get(it["attributes"][0]["values"][0]["dictionary_value_id"])
               for it, lab in zip(items, labels)}
        changes, held = rs.new_item_sizes(items, table, size_ids)
        if held:
            return out, f"rules not applied: {held}"
        by_id = {id(it): new for it, _vid, new in changes}
        return {lab: by_id.get(id(it), out[lab]) for it, lab in zip(items, labels)}, ""
    except Exception as e:
        return {}, f"rules not worked out ({type(e).__name__})"


def _item(offer_id, type_id, size_id, colour_id, colour, gender_id, maker):
    return {"offer_id": offer_id, "type_id": type_id, "attributes": [
        {"id": ATTR_SIZE, "values": [{"dictionary_value_id": size_id}]},
        {"id": ATTR_COLOUR, "values": [{"dictionary_value_id": colour_id}]},
        {"id": ATTR_COLOUR_NAME, "values": [{"value": colour}]},
        {"id": ATTR_GENDER, "values": [{"dictionary_value_id": gender_id}]},
        {"id": ATTR_MAKER, "values": [{"value": maker}]}]}


def _apply_rules(detail, items, labels, type_id, table):
    """Adds ru_rules to the size detail; "ru" becomes the rules' size once they are live for new listings."""
    if not items:
        return
    try:
        import ozon_mapping as om
        import ru_size_rules as rs
        size_ids = om._type_size_dict_cache.get(type_id) or om._load_size_dict()
        by_rules, note = _rules_sizes(items, labels, table, size_ids)
        if by_rules:
            detail["ru_rules"] = by_rules
            if rs.NEW_PRODUCTS_LIVE and not note:
                detail["ru"] = dict(by_rules)
        if note:
            detail["rules_note"] = note
    except Exception:
        pass


def _map_ms(row, details, table):
    import ozon_mapping as om
    import upload_to_ozon as up
    rows = ms_rows(row, details)
    first = rows[0] if rows else {}
    name = first.get("name") or details.get("name") or row.get("name")
    type_id = om.resolve_category_and_type(name, up.is_multi_pack(name))[1]
    colour = first.get("color")
    colour_id, matched, _warn = om.map_color_to_ozon(colour) if colour else (None, None, None)
    note = ""
    if type_id == om.TYPE_ID_BRA and not om._type_size_dict_cache.get(om.TYPE_ID_BRA):
        note = "Ozon's bra size list not cached yet"
    sizes, items, labels = [], [], []
    for r in rows:
        label = r.get("size_label")
        size_id, ru, _w, token, _tw = up.map_row_size(r)
        ok = bool(size_id and token)
        stocked = _in_stock(r.get("stock_count"))
        sizes.append((str(label or ""), stocked, ok, ru if ok else None))
        if ok and stocked:
            items.append(_item(up.build_sku(first.get("ms_article_code") or row.get("code"), colour, token),
                               type_id, size_id, colour_id, colour, om.resolve_gender(first.get("url")), label))
            labels.append(str(label or ""))
    status, detail = _size_result(sizes, True, note if not any(s[2] for s in sizes) else "")
    _apply_rules(detail, items, labels, type_id, table)
    return type_id, status, detail, bool(colour_id), colour


def _map_hm(row, details, table):
    import hm_catalog as hc
    import ozon_mapping as om
    name = row.get("name") or details.get("name")
    type_id = hc.classify(name)[1]
    men = row.get("department") == "Men" or str(row.get("label") or "").startswith("Men ")
    colours = _json(details.get("colours_json")) or [{}]
    colour = (colours[0] or {}).get("name")
    value = hc.hm_color(colour)
    colour_id = om._load_color_dict().get(value) if value else None
    stored = [s for s in _json(details.get("sizes_json")) or [] if isinstance(s, dict)]
    stock_known = any(s.get("stock") in (0, 1, 2) and not isinstance(s.get("stock"), bool) for s in stored)
    note = ""
    if type_id == om.TYPE_ID_BRA and not om._type_size_dict_cache.get(om.TYPE_ID_BRA):
        note = "Ozon's bra size list not cached yet"
    sizes, items, labels = [], [], []
    for s in stored:
        label = s.get("label")
        size_id, ru, token = hc.ru_size(label, is_socks=(type_id == om.TYPE_ID_SOCKS), men=men, type_id=type_id)
        stocked = hc.STOCK_BY_CODE.get(s.get("stock"), 0) > 0
        sizes.append((str(label or ""), stocked, bool(size_id), ru if size_id else None))
        if size_id and (stocked or not stock_known):
            items.append(_item(hc.offer_id(row.get("product_key"), token), type_id, size_id, colour_id, colour,
                               om.GENDER_MALE_ID if men else om.GENDER_FEMALE_ID, label))
            labels.append(str(label or ""))
    status, detail = _size_result(sizes, stock_known, note if not any(s[2] for s in sizes) else "")
    if not stock_known and sizes:
        detail["note"] = (detail.get("note") or "stock not known (no saved listing page): judged over all sizes")
    _apply_rules(detail, items, labels, type_id, table)
    return type_id, status, detail, bool(colour_id), colour


def map_product(row, details, rules=None, table=None):
    """The map columns (MAP_COLS) of one product from its products row and its product_details row. The caller
    must have the dictionaries in memory (ozon_mapping.use_cached_dictionaries) and should be inside
    ozon_mapping.offline_dictionaries(). Never raises: a product that can't be worked out gets "check" with
    the error as its detail."""
    try:
        row, details = dict(row), dict(details or {})
        worker = _map_hm if row.get("brand") == "H&M" else _map_ms
        type_id, size_status, size_detail, colour_ok, colour = worker(row, details, table)
        cat_status, cat_detail = _category_result(row, type_id)
        price = details.get("price") if details.get("price") is not None else row.get("price_try")
        block = ""
        if rules is not None:
            import product_rules
            block = product_rules.price_block(price, rules) or ""
        return {"category_map_status": cat_status, "category_map_detail": cat_detail,
                "size_map_status": size_status,
                "size_map_detail": json.dumps(size_detail, ensure_ascii=False, sort_keys=True),
                "colour_map_status": "ok" if colour_ok else "check",
                "colour_map_detail": "" if colour_ok else (str(colour) if colour else "no colour on the page"),
                "price_block": block}
    except Exception as e:
        why = f"not worked out ({type(e).__name__}: {str(e)[:80]})"
        return {"category_map_status": "check", "category_map_detail": why, "size_map_status": "check",
                "size_map_detail": json.dumps({"mapped": [], "unmapped": [], "in_stock": 0, "note": why}),
                "colour_map_status": "check", "colour_map_detail": why, "price_block": ""}


def _load_rules():
    try:
        import product_rules
        return product_rules.load_rules()
    except Exception:
        return None


def _load_table():
    try:
        import ru_size_rules
        return ru_size_rules.load_table()
    except Exception:
        return None


def map_changes(row, details):
    """product_details_reader, right after a good read: the map columns of that one product, or {} when the
    dictionaries are not cached yet (the product then waits for the next remap). No request; never raises."""
    try:
        import ozon_mapping as om
        if not om.use_cached_dictionaries():
            return {}
        with om.offline_dictionaries():
            return map_product(row, details, _load_rules(), _load_table())
    except Exception:
        return {}


# --- every product with stored details ---------------------------------------------------------------------

def _empty(dry_run):
    return {"brands": {}, "dictionaries": True, "saved": False, "dry_run": bool(dry_run), "changed": 0}


def remap(path=None, brands=None, now=None, dry_run=False):
    """Work out the map columns and the status of every product with stored details (a good read), and the
    category map status of every other product that is not on Ozon and not gone (from its list name: no
    details and no dictionaries needed), in one transaction; updated_at / mapped_at change only where a row
    changed, so a second run changes nothing.
    -> (result, error or None); result = {brands: {brand: {with_details, changed, ready, needs_mapping,
    by_status, category_rows, category_changed}}, dictionaries, saved, dry_run, changed}. dictionaries False =
    ozon_dictionaries.json is not there yet: only the category status was set, sizes and colours wait.
    No request to Ozon or a site; never raises."""
    try:
        return _remap(path or pdb.db_path(), brands, pdb.parse_time(now) or datetime.now(), dry_run)
    except Exception as e:
        return _empty(dry_run), f"{type(e).__name__}: {e}"


def _remap(path, brands, now, dry_run):
    import ozon_mapping as om
    result = _empty(dry_run)
    if not dry_run and not os.path.isfile(path):
        return result, f"{os.path.basename(path)} missing"
    have = result["dictionaries"] = bool(om.use_cached_dictionaries())
    rules, table, now_s = _load_rules(), _load_table(), now.isoformat(timespec="seconds")
    conn = pdb._dry_run_connection(path) if dry_run else pdb.connect(path)
    try:
        err = pdb.migrate(conn)
        if err:
            return result, err
        todo = [b for b in pdb.BRANDS if brands is None or b in brands]
        conn.execute("BEGIN IMMEDIATE")
        try:
            with om.offline_dictionaries():
                for brand in todo:
                    result["brands"][brand] = _remap_brand(conn, brand, rules, table, now, now_s, have)
            counts = pdb._counts(conn)
            stored = {"at": now_s, "dictionaries": have, "brands": result["brands"]}
            for key, value in (("counts", json.dumps(counts, ensure_ascii=False)),
                               ("mapping", json.dumps(stored, ensure_ascii=False))):
                conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    result["changed"] = sum(s["changed"] + s["category_changed"] for s in result["brands"].values())
    result["saved"] = not dry_run
    return result, None


def _remap_brand(conn, brand, rules, table, now, now_s, dictionaries=True):
    stats = {"with_details": 0, "changed": 0, "ready": 0, "needs_mapping": 0, "by_status": {},
             "category_rows": 0, "category_changed": 0}
    products = {r["product_key"]: dict(r) for r in conn.execute("SELECT * FROM products WHERE brand = ?", (brand,))}
    updates, detailed, events = [], set(), []
    details = conn.execute("SELECT * FROM product_details WHERE brand = ? AND read_at IS NOT NULL",
                           (brand,)).fetchall() if dictionaries else []
    for d in details:
        row = products.get(d["product_key"])
        if row is None:
            continue
        detailed.add(d["product_key"])
        stats["with_details"] += 1
        new = map_product(row, dict(d), rules, table)
        merged = dict(row, **new)
        new["status"], new["status_reason"] = pdb.compute_status(merged, now)
        stats["by_status"][new["status"]] = stats["by_status"].get(new["status"], 0) + 1
        if new["status"] in ("ready", "needs_mapping"):
            stats[new["status"]] += 1
        changed = {c: v for c, v in new.items() if row.get(c) != v}
        if changed:
            changed.update(mapped_at=now_s, updated_at=now_s)
            updates.append((changed, d["product_key"]))
            ev = pdb.status_event(row, new["status"], now)    # task #442: became_ready / left_ready
            if ev:
                events.append(ev)
    stats["changed"] = len(updates)
    # every other product that could be added: the category status from the list name (no details needed)
    names = {}
    for key, row in products.items():
        if key in detailed or row.get("on_ozon") or row.get("gone_at"):
            continue
        stats["category_rows"] += 1
        status, detail = category_of(row, names)
        changed = {c: v for c, v in (("category_map_status", status), ("category_map_detail", detail))
                   if row.get(c) != v}
        if changed:
            changed.update(mapped_at=now_s, updated_at=now_s)
            updates.append((changed, key))
            stats["category_changed"] += 1
    for changed, key in updates:
        conn.execute(f"UPDATE products SET {', '.join(c + ' = ?' for c in changed)} "
                     f"WHERE brand = ? AND product_key = ?", list(changed.values()) + [brand, key])
    err = pdb.write_events(conn, events)
    if err:
        stats["events_error"] = err
    return stats


def remap_line(result):
    """'Product mapping: M&S ready a, needs_mapping b; H&M ready c, needs_mapping d; saved product_db.sqlite'
    (or the no-dictionaries line). Never raises."""
    try:
        if not result.get("dictionaries", True):
            n = sum(s.get("category_rows", 0) for s in (result.get("brands") or {}).values())
            return NO_DICTIONARIES + (f"; category status of {n:,} product(s) worked out" if n else "")
        parts = []
        for brand in pdb.BRANDS:
            s = (result.get("brands") or {}).get(brand)
            parts.append(f"{brand} ready {s['ready']:,}, needs_mapping {s['needs_mapping']:,}" if s
                         else f"{brand} not mapped")
        tail = f"saved {pdb.DB_FILE}" if result.get("saved") else "dry run, nothing saved"
        return f"Product mapping: {'; '.join(parts)}; {tail}"
    except Exception as e:
        return f"Product mapping: summary not available ({type(e).__name__})"


# --- the worklist -----------------------------------------------------------------------------------------

AGE_RE = re.compile(r"ya[sş]\b|\bay\b|yenido[gğ]an|\btiny\b|\d\s*-?\s*[ym]\s*[)+]|-y(?:lng|sht|xl)?\)|\bearly\b|\bnb\)",
                    re.IGNORECASE)
PETITE_RE = re.compile(r"PET\)|petite", re.IGNORECASE)
INCH_RE = re.compile(r"\bin\b|\)\s*-\s*\d+\s*$|\(UK\s*\d{3,4}\)\s*-", re.IGNORECASE)
# men's trousers: waist + leg in one 4-digit UK code, "30 (UK 3029)", also with the leg as an inch tail,
# "34 (UK 3431) - 31 in" (the leading number is the waist, the tail the code's last two digits)
# Without a leading number (" (UK 3231)", " (UK 3231) - 31 in") the code must read as a waist 26-56 and a leg
# 27-37, so a women's length such as " (UK 1026) - 26" stays with the inch lengths.
WAIST_LEG_RE = re.compile(r"^\s*(\d{2})?\s*\(UK\s*(\d{2})(\d{2})\)\s*(?:-\s*(\d{2})\s*(?:in)?\s*)?$", re.IGNORECASE)
# men's waist-only sizes: the UK value is the waist in inches (26-56), the leading number the same value or the
# EU size (waist + 16): "38 (UK 38REG) - Regular", "48 (UK 32REG)", "38 (UK 38)"
MEN_WAIST_RE = re.compile(r"^\s*(\d{2})?\s*\(UK\s*(\d{2})(?:REG)?\)\s*(?:-\s*Regular\s*)?$", re.IGNORECASE)
# men's shirts by collar size in inches: the leading number IS the UK value, 14-20 in half steps
COLLAR_RE = re.compile(r"^\s*(\d{2}(?:[.,]5)?)\s*\(UK\s*(\d{2}(?:[.,]5)?)\)\s*$")
HM_WAIST_LEG_RE = re.compile(r"^\s*\d{2}\s*/\s*\d{2}\s*$")
LEG_RE = re.compile(r"(SHT|LNG|MID|XSH|TAL)\)|\d(XL)\)|\b(short|long|extra[- ]?short|extra[- ]?long|tall)\b",
                    re.IGNORECASE)
BRA_BIG_RE = re.compile(r"\(UK\s*(?:2[89]|3\d|4[0-6])\s*(E|F|FF|G|GG|H|HH|J|JJ|K)\)", re.IGNORECASE)
BRA_RE = re.compile(r"\(UK\s*\d{2}\s*(AA|A|B|C|D|DD)\)|^\s*\d{2,3}\s*[A-K]{1,2}\s*$", re.IGNORECASE)
BIG_LETTER_RE = re.compile(r"X{3,}L?\b|\b[2-9]XL\b|STD\)", re.IGNORECASE)
SHOE_RE = re.compile(r"^\s*\d{2}(\.5)?\+?\s*(-\s*\d{2}(\.5)?\+?)?\s*(\(UK\s*[\d.+ -]+W?\))?\s*$")
ONE_SIZE_RE = re.compile(r"one\s*size|onesize|nosize|standart|1SIZE|\bwide\b|geni[sş]", re.IGNORECASE)

# (group, shown name, owner-decision note)
SIZE_GROUPS = (
    ("age", "age sizes (kids / baby)", OWNER_NEXT_NOTE),
    ("petite", "petite (PET)", ""),
    ("waist_leg", "men's waist+leg, e.g. 30 (UK 3029) / 30/32", OWNER_NEXT_NOTE),
    ("inches", "length in inches, e.g. 36 (UK 819) - 19 in", ""),
    ("leg_length", "leg length (SHT / MID / LNG / XSH / TAL / extra long)", ""),
    ("bra_big", "bra cup E and above", ""),
    ("bra", "bra cup sizes", ""),
    ("big_letter", "letter sizes XXXL and above", ""),
    ("collar", "men's collar sizes (shirts), e.g. 15 (UK 15)", ""),
    ("men_waist", "men's waist sizes, e.g. 38 (UK 38REG)", ""),
    ("shoe", "shoe sizes / size ranges", OWNER_NEXT_NOTE),
    ("one_size", "one size / standard", ""),
    ("other", "other", ""),
)
OWNER_DEPARTMENTS = ("Kids", "Shoes", "Accessories")
# Fit sizes the build maps since task #439: shown at the end of the worklist as done (kind KIND_ADDED), so the
# owner sees how many products the petite / leg-length sizes opened. Nothing to do for these rows.
KIND_ADDED = "size (now added)"
ADDED_NOTE = "mapped since 2026-12-20: the regular size's Russian size, the fit in the name"
ADDED_GROUPS = ("petite", "leg_length")


def size_group(label):
    """The worklist group (a SIZE_GROUPS key) of an unmapped size label. Pure, never raises; 'other' when no
    pattern fits."""
    try:
        t = str(label or "").strip()
        if AGE_RE.search(t):
            return "age"
        if PETITE_RE.search(t):
            return "petite"
        m = WAIST_LEG_RE.match(t)
        if m and m.group(4) in (None, m.group(3)) and (
                m.group(1) == m.group(2)
                or (m.group(1) is None and 26 <= int(m.group(2)) <= 56 and 27 <= int(m.group(3)) <= 37)):
            return "waist_leg"
        if HM_WAIST_LEG_RE.match(t):
            return "waist_leg"
        if INCH_RE.search(t):
            return "inches"
        if BRA_BIG_RE.search(t):
            return "bra_big"
        if BRA_RE.search(t):
            return "bra"
        if BIG_LETTER_RE.search(t):
            return "big_letter"
        if LEG_RE.search(t):
            return "leg_length"
        if ONE_SIZE_RE.search(t):
            return "one_size"
        m = COLLAR_RE.match(t)
        if m and m.group(1) == m.group(2) and 14 <= float(m.group(1).replace(",", ".")) <= 20:
            return "collar"
        m = MEN_WAIST_RE.match(t)
        if m and 26 <= int(m.group(2)) <= 56 and (
                m.group(1) is None or int(m.group(1)) in (int(m.group(2)), int(m.group(2)) + 16)):
            return "men_waist"
        if SHOE_RE.match(t):
            return "shoe"
    except Exception:
        pass
    return "other"


class _Group:
    def __init__(self, brand, kind, group, note=""):
        self.brand, self.kind, self.group, self.note = brand, kind, group, note
        self.products, self.labels, self.examples = 0, Counter(), []

    def add(self, row, labels=()):
        self.products += 1
        self.labels.update(labels)
        if len(self.examples) < WORKLIST_EXAMPLES:
            self.examples.append({"code": row.get("code"), "name": row.get("name"), "url": row.get("url")})

    def as_row(self):
        return {"brand": self.brand, "kind": self.kind, "group": self.group, "products": self.products,
                "labels": self.labels.most_common(WORKLIST_LABELS), "examples": self.examples, "note": self.note}


def worklist_from_rows(rows):
    """The worklist of an iterable of products rows (dicts). Sizes / colours / unmapped categories come from the
    products that are supported, not on Ozon, not gone and have a map status; the departments the job does not
    add (Kids, Shoes, Accessories, ...) are counted over every product still on the site. -> [{brand, kind
    ('size' | 'category' | 'colour' | KIND_ADDED), group, products, labels [(raw label, products)], examples
    [{code, name, url}], note}], most products first; the KIND_ADDED groups (petite / leg-length sizes that
    map now, with the products that have one in stock) come last: they are done, not work. Pure."""
    names = {k: (title, note) for k, title, note in SIZE_GROUPS}
    groups = OrderedDict()

    def group(brand, kind, name, note=""):
        key = (brand, kind, name)
        if key not in groups:
            groups[key] = _Group(brand, kind, name, note)
        return groups[key]

    for row in rows:
        brand = row.get("brand")
        if row.get("gone_at") or row.get("on_ozon"):
            continue
        if not row.get("supported"):
            dep = row.get("department") or "Other"
            name = f"{dep}: not added by the job" if row.get("label") is not None or dep in OWNER_DEPARTMENTS \
                else "not a category the job adds"
            group(brand, "category", name, OWNER_NEXT_NOTE if dep in OWNER_DEPARTMENTS else "") \
                .add(row, [row.get("category") or "?"])
            continue
        if row.get("category_map_status") == "check":
            group(brand, "category", "category to confirm").add(row, [row.get("category") or "?"])
        if row.get("colour_map_status") == "check":
            group(brand, "colour", "colour not mapped").add(row, [row.get("colour_map_detail") or "?"])
        detail = _json(row.get("size_map_detail")) or {}
        if row.get("size_map_status") in SIZE_MAPPED_STATUSES:
            added = {}
            for label in detail.get("mapped") or []:
                key = size_group(label)
                if key in ADDED_GROUPS:
                    added.setdefault(key, []).append(label)
            for key, labels in added.items():
                group(brand, KIND_ADDED, names[key][0], ADDED_NOTE).add(row, labels)
        if row.get("size_map_status") in ("partial", "check"):
            by_group = {}
            for label in detail.get("unmapped") or []:
                by_group.setdefault(size_group(label), []).append(label)
            if not by_group and row.get("size_map_status") == "check":
                group(brand, "size", detail.get("note") or "no size in stock").add(row)
            for key, labels in by_group.items():
                title, note = names[key]
                group(brand, "size", title, note).add(row, labels)
    out = [g.as_row() for g in groups.values()]
    out.sort(key=lambda r: (r["kind"] == KIND_ADDED, -r["products"], r["brand"] or "", r["kind"], r["group"]))
    return out


def _worklist(path=None):
    conn = pdb.connect(path or pdb.db_path(), readonly=True)
    try:
        return worklist_from_rows(dict(r) for r in conn.execute("SELECT * FROM products"))
    finally:
        conn.close()


def mapping_worklist(path=None):
    """The mapping worklist of the database (read-only). [] on any problem (missing file, a database from
    before the map columns). Never raises."""
    try:
        return _worklist(path)
    except Exception:
        return []


def _labels_text(labels, limit=WORKLIST_LABELS):
    return ", ".join(f"{lab} ({n:,})" if n > 1 else str(lab) for lab, n in list(labels)[:limit])


def worklist_cells(row):
    """One worklist row as the app's Treeview cells: Brand | Kind | Group | Products | Labels | Examples."""
    try:
        group = row["group"] + (f" - {row['note']}" if row.get("note") else "")
        examples = "; ".join(f"{e.get('code') or '?'} {e.get('name') or ''}".strip() for e in row["examples"])
        return (row["brand"], row["kind"], group, f"{row['products']:,}", _labels_text(row["labels"]), examples)
    except Exception:
        return ("", "", "", "", "", "")


def worklist_lines(rows):
    """The --worklist text: per brand, the groups with their product counts, labels and examples."""
    if not rows:
        return ["Mapping worklist: nothing to map (no product with a map status yet, or everything is mapped)."]
    lines = []
    for brand in pdb.BRANDS:
        mine = [r for r in rows if r["brand"] == brand]
        if not mine:
            continue
        lines.append(f"{brand}:")
        for r in mine:
            note = f" [{r['note']}]" if r.get("note") else ""
            lines.append(f"  {r['kind']}: {r['group']}: {r['products']:,} product(s){note}")
            if r["labels"]:
                lines.append(f"      labels: {_labels_text(r['labels'])}")
            for e in r["examples"]:
                lines.append(f"      e.g. {e.get('code') or '?'} {e.get('name') or ''} {e.get('url') or ''}".rstrip())
    return lines


def mapping_progress(path=None):
    """{brand: {with_details, category_ok, size_ok (ok + partial), colour_ok, ready}} over the products that are
    supported, not on Ozon and not gone: the numbers behind the app's 'category mapped' / 'sizes mapped' /
    'ready to push' bars. {} on any problem. Never raises."""
    def fn(conn):
        out = {}
        for r in conn.execute(
                "SELECT brand, COUNT(details_read_at), SUM(category_map_status = 'ok'), "
                "SUM(size_map_status IN ('ok', 'partial')), SUM(colour_map_status = 'ok'), "
                "SUM(status = 'ready') FROM products WHERE supported = 1 AND on_ozon = 0 AND gone_at IS NULL "
                "GROUP BY brand"):
            out[r[0]] = {"with_details": r[1] or 0, "category_ok": r[2] or 0, "size_ok": r[3] or 0,
                         "colour_ok": r[4] or 0, "ready": r[5] or 0}
        return out
    return pdb._read(path, fn, {})


# --- CLI --------------------------------------------------------------------------------------------------

def cache_dictionaries(out=None):
    """Read Ozon's size, colour and bra-size dictionaries once (read-only) so ozon_mapping saves them to
    ozon_dictionaries.json (out: also to that file). -> (ok, text)."""
    try:
        import ozon_mapping as om
        sizes, colours = om._load_size_dict(), om._load_color_dict()
        bra = om.load_size_dict_for(om.TYPE_ID_BRA)
        om._save_dictionaries()
        if out:
            om._save_dictionaries(out)
        return True, (f"Ozon dictionaries saved: {len(sizes):,} sizes, {len(colours):,} colours, "
                      f"{len(bra):,} bra sizes -> {out or om.DICT_CACHE_FILE}")
    except Exception as e:
        return False, f"Ozon dictionaries not saved: {type(e).__name__}: {str(e)[:200]}"


# --- the offline proof database (a dev tool, never scheduled) ----------------------------------------------
# python product_mapping.py --demo-db PATH --repo LIVE_FOLDER: a throwaway database built from the folder's
# site_products.json, with the crawler rows of its products.csv as the stored details of the M&S products that
# wait for details. No site or Ozon request; writes only PATH; never the live product_db.sqlite.

DEMO_STOCK_SOURCE = "products.csv"
CSV_FILE = "products.csv"


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _inside(path, folder):
    try:
        p, f = (os.path.normcase(os.path.abspath(x)) for x in (path, folder))
        return os.path.commonpath([p, f]) == f
    except Exception:
        return False


def demo_path_refusal(path, repo):
    """Why PATH can't be the demo database (a text), or None: never the live database of the repo folder or of
    this code's folder, and never an existing file inside either folder."""
    live = [pdb.db_path(), os.path.join(pdb.HERE, pdb.DB_FILE), os.path.join(repo, pdb.DB_FILE)]
    if any(_same(path, p) for p in live):
        return f"{path} is the live product database - the demo database must be another file"
    if os.path.exists(path) and any(_inside(path, f) for f in (repo, pdb.HERE)):
        return f"{path} is an existing file inside the project folder - the demo database must be another file"
    return None


def _csv_number(text):
    try:
        f = float(text)
        return int(f) if f == f else None
    except Exception:
        return None


def csv_pages(path, wanted):
    """{page SKU or url: [crawler rows, one per size]} of the pages in products.csv whose parent_sku or url is
    wanted, as crawler.extract_product gives them (stock_count an int, in_stock a bool; the last crawl of a
    size wins). Raises OSError when the file can't be read."""
    pages = {}
    csv.field_size_limit(2 ** 31 - 1)
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            keys = [k for k in ((r.get("parent_sku") or "").strip(), (r.get("url") or "").strip())
                    if k and k in wanted]
            if not keys:
                continue
            r["stock_count"] = _csv_number(r.get("stock_count"))
            r["in_stock"] = str(r.get("in_stock")).strip().lower() == "true"
            for key in keys:
                pages.setdefault(key, {})[r.get("variant_sku") or r.get("size_label")] = r
    return {sku: list(rows.values()) for sku, rows in pages.items()}


@contextlib.contextmanager
def old_mappers(on=True):
    """The size mapping as it was before task #439, for the BEFORE numbers: a fit size (petite, leg length:
    ozon_mapping.split_fit) maps to nothing. The regression fixture shows that no fit label had a Russian size
    before and no other label changed."""
    import upload_to_ozon as up
    real = up.map_row_size

    def before(row):
        try:
            if up.row_fit(row):
                return None, None, "fit size: not mapped before task #439", None, None
        except Exception:
            pass
        return real(row)
    if on:
        up.map_row_size = before
    try:
        yield
    finally:
        up.map_row_size = real


def fill_demo_details(path, repo, now, log=print):
    """Stored details for the M&S products of the demo database that wait for details and have a page in the
    folder's products.csv, in the shape product_details_reader stores (its own ms_identity / ms_details /
    store_ok). -> products stored."""
    import product_details_reader as pdr
    conn = pdb.connect(path)
    try:
        waiting = [dict(r) for r in conn.execute(
            "SELECT * FROM products WHERE brand = 'M&S' AND status = 'needs_details'")]
        try:
            pages = csv_pages(os.path.join(repo, CSV_FILE),
                              {k for r in waiting for k in (r.get("sku"), r.get("url")) if k})
        except (OSError, csv.Error, ValueError) as e:
            log(f"{CSV_FILE} not readable ({type(e).__name__}: {str(e)[:120]}) - no details stored")
            return 0
        stored = 0
        for row in waiting:
            rows = pages.get(row.get("sku")) or pages.get(row.get("url"))
            if not rows or pdr.ms_identity(row, rows)[0] != "ok":
                continue
            data = pdr.ms_details(row, rows)
            data["stock_source"] = DEMO_STOCK_SOURCE
            pdr.store_ok(conn, row, data, now)
            stored += 1
        return stored
    finally:
        conn.close()


def demo_db(path, repo=None, dictionaries=None, before=False, now=None, log=print):
    """Build the demo database at path. -> exit code: 0 done, 1 no dictionaries / no list / an error, 2 a
    refused path. No site or Ozon request."""
    import ozon_mapping as om
    repo = repo or pdb.HERE
    refusal = demo_path_refusal(path, repo)
    if refusal:
        log(f"Demo database not built: {refusal}")
        return 2
    files = [dictionaries] if dictionaries else [os.path.join(repo, os.path.basename(om.DICT_CACHE_FILE)),
                                                 om.DICT_CACHE_FILE]
    if not any(om.use_cached_dictionaries(f) for f in files):
        log(NO_DICTIONARIES)
        log("Demo database not built: give --dictionaries FILE (python product_mapping.py --cache-dictionaries "
            "--out FILE reads Ozon's lists once, read-only)")
        return 1
    doc = pdb.load_list(repo)
    if doc is None:
        log(f"Demo database not built: {pdb.LIST_FILE} missing or unreadable in {repo}")
        return 1
    now = pdb.parse_time(now) or datetime.now()
    with old_mappers(before):
        result, err = pdb.sync_from_site_products(doc, now, path=path)
        if err:
            log(f"Demo database not built: {err}")
            return 1
        log(pdb.summary_line(result).replace(pdb.DB_FILE, path))
        stored = fill_demo_details(path, repo, now, log)
        log("H&M: no offline source of product pages - no H&M details in the demo database")
        result, err = remap(path, now=now)
    if err:
        log(f"Product mapping not updated: {err}")
        return 1
    for line in worklist_lines(mapping_worklist(path)):
        log(line)
    log(remap_line(result).replace(pdb.DB_FILE, path))
    ms = (result.get("brands") or {}).get("M&S") or {}
    log(f"Demo database{' (mappers as before task #439)' if before else ''}: M&S {ms.get('with_details', stored):,} products with "
        f"details, ready {ms.get('ready', 0):,}, needs_mapping {ms.get('needs_mapping', 0):,}")
    return 0


def main(argv=None):
    import argparse
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="Map status of the product database (task #439). The daily use is python product_db.py "
                    "--remap | --worklist; this file's own commands are a manual dictionary read and a dev tool.")
    ap.add_argument("--cache-dictionaries", action="store_true",
                    help="read Ozon's size / colour lists once (read-only) into ozon_dictionaries.json")
    ap.add_argument("--out", metavar="FILE", help="with --cache-dictionaries: also save them to FILE")
    ap.add_argument("--demo-db", metavar="PATH",
                    help="build a throwaway database at PATH from the folder's site_products.json and "
                         "products.csv (no site / Ozon request; never the live database)")
    ap.add_argument("--repo", default=None, metavar="FOLDER", help="with --demo-db: the folder with the files")
    ap.add_argument("--dictionaries", metavar="FILE", help="with --demo-db: the dictionary cache to use")
    ap.add_argument("--old-mappers", action="store_true",
                    help="with --demo-db: fit sizes map to nothing, as before task #439 (the BEFORE numbers)")
    a = ap.parse_args(argv)
    if a.cache_dictionaries:
        ok, text = cache_dictionaries(a.out)
        print(text)
        return 0 if ok else 1
    if a.demo_db:
        return demo_db(a.demo_db, a.repo, a.dictionaries, a.old_mappers)
    ap.print_usage()
    print("       python product_db.py --remap [--dry-run] | --worklist")
    return 2


if __name__ == "__main__":
    sys.exit(main())
