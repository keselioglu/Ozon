"""Offline tests for task #439 (epic #435 phase 4): the map status per product (product_mapping.py), the mapping
worklist, and petite / leg-length M&S sizes (ozon_mapping.split_fit): the same Russian size as the regular size,
their own offer_id token and maker size, the fit word in the name. No site or Ozon call anywhere."""
import json
from datetime import datetime
from pathlib import Path

import pytest

import health_product_db_check as hc
import hm_catalog
import ozon_client
import ozon_mapping as om
import product_db as pdb
import product_details_reader as pdr
import product_mapping as pm
import refresh_live_stock as rls
import ru_size_rules as rs
import update_stocks as us
import upload_to_ozon as up
from variant_aspects import variant_key

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "ms_size_labels_before_439.json"
BUILT = "2026-12-19T00:30:00"
NOW = "2026-12-20T10:20:00"
SIZES = {str(n): 1000 + n for n in range(36, 82, 2)}
COLOURS = {"black": 1, "dark blue": 2, "deep red": 3, "navy": 4}
RULES = {"min_sale_usd": 0, "max_sale_usd": 0}


@pytest.fixture
def dicts(monkeypatch):
    """Ozon's dictionaries in memory, and any Ozon call is a test failure."""
    def no_call(*a, **k):
        raise AssertionError(f"Ozon called: {a[:1]}")
    monkeypatch.setattr(om, "call", no_call)
    monkeypatch.setattr(ozon_client, "call", no_call)
    monkeypatch.setattr(om, "_size_dict_cache", dict(SIZES))
    monkeypatch.setattr(om, "_color_dict_cache", dict(COLOURS))
    monkeypatch.setattr(om, "_type_size_dict_cache", {om.TYPE_ID_BRA: {"75B": 5075}})
    monkeypatch.setattr(pm, "_load_rules", lambda: dict(RULES))
    monkeypatch.setattr(up, "log_mapping_decision", lambda *a, **k: None)
    monkeypatch.setattr(up, "get_translation", lambda art: {
        "name": "Брюки", "description": "Описание", "care_text": "Уход", "material_composition": "Хлопок",
        "hashtags": "#a"})


# --- C. the mappers: petite and leg lengths ----------------------------------------------------------------

def test_every_label_mapped_before_maps_the_same(dicts):
    """The real size labels of products.csv (2026-12-20, 775 labels) with their results before this task: a label
    that had a Russian size and an offer_id token then has the same ones now."""
    before = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mapped = {lab: v for lab, v in before.items() if v[0] and v[1]}
    assert len(before) > 700 and len(mapped) > 100
    for label, (ru, token) in mapped.items():
        size_id, ru_now, _w = om.map_size_to_ozon(label)
        assert (ru_now if size_id else None, om.map_size_to_eu(label)[0]) == (ru, token), label
    newly = [lab for lab, v in before.items() if not (v[0] and v[1])
             and om.map_size_to_ozon(lab)[0] and om.map_size_to_eu(lab)[0]]
    assert newly and all(om.split_fit(lab)[1] for lab in newly)      # only fit sizes were added


@pytest.mark.parametrize("label,regular,ru,token", [
    ("36 (UK 8SHT)", "36 (UK 8)", "42", "36SHT"),
    ("36 (UK 8SHT) - Short", "36 (UK 8)", "42", "36SHT"),
    ("34 (UK 6LNG) - Long", "34 (UK 6)", "40", "34LNG"),
    (" (UK 8PET)", "36 (UK 8)", "42", "36PET"),
    ("8 (UK 8PET) - Petite", "36 (UK 8)", "42", "36PET"),
    ("20 (UK 20PET)", "48 (UK 20)", "54", "48PET"),         # the leading 20 is the UK number, not an EU size
    ("38 (UK 10XSH) - Extra-Short", "38 (UK 10)", "44", "38XSH"),
    (" (UK 20TAL)", "48 (UK 20)", "54", "48TAL"),
    ("40 (UK 12XL) - Extra Long", "40 (UK 12)", "46", "40XL"),
    ("38 (UK 10XL)", "38 (UK 10)", "44", "38XL"),
    (" (UK MLNG)", "M (UK M)", "46", "MLNG"),
    ("M (UK MSHT) - Short", "M (UK M)", "46", "MSHT"),
    ("L (UK LMID)", "L (UK L)", "48", "LMID"),
    ("XL (UK XLLNG) - Long", "XL (UK XL)", "50", "XLLNG"),
])
def test_fit_sizes_get_the_regular_russian_size_and_their_own_token(dicts, label, regular, ru, token):
    size_id, ru_now, warning = om.map_size_to_ozon(label)
    assert (size_id, ru_now, warning) == (SIZES[ru], ru, None)
    assert om.map_size_to_ozon(regular)[1] == ru                    # the same Russian size as the regular size
    assert om.map_size_to_eu(label) == (token, None)
    assert om.map_size_to_eu(regular)[0] != token and "-" not in token
    assert om.split_fit(label)[1] in om.FIT_CODES and om.split_fit(regular) == (None, None)


@pytest.mark.parametrize("label,ru,token", [
    ("42 (UK 14REG)", "48", "42"), ("34 (UK 6REG) - Regular", "40", "34"), ("M (UK MREG)", "46", "40"),
    ("M (UK M)", "46", "M"), ("40 (UK 12)", "46", "40"), (" (UK 8)", "42", "36"),
])
def test_regular_labels_are_unchanged(dicts, label, ru, token):
    assert om.split_fit(label) == (None, None)
    assert om.map_size_to_ozon(label)[1] == ru and om.map_size_to_eu(label)[0] == token


@pytest.mark.parametrize("label", [
    "30 (UK 3029)", "36 (UK 819) - 19 in", " (UK 1629) - 29 in", "38 (UK 1026) - 26", "29 in (UK 29)",
    "9-10 Yaş (UK 9-10YLNG) - Long", " (UK 5-6-YXL)", "9-12 Ay (UK 9-12M)", "6XL (UK 6XL)",
    "6XL (UK 6XL) - Extra Long", "6 (UK 6XL) - Extra Long", " (UK 36XL)", "XL (UK XLNG) - Long",
    "XXXL (UK XXXLLNG) - Long", "XXXXXL (UK 5XLSHT)", "S (UK SSTD) - Standart", "44 (UK 8SHT)", "L (UK MSHT)",
    "70 (UK 32E)", None, "",
])
def test_unclear_labels_stay_unmapped(dicts, label):
    assert om.split_fit(label) == (None, None)
    assert om.map_size_to_ozon(label)[0] is None


def _ms_row(size, stock=3, name="Geniş Paça Pantolon", color="BLACK", **kw):
    row = {"ms_article_code": "T42001234", "stock_count": stock, "name": name, "size_label": size, "color": color,
           "price": 1000.0, "image_urls": "https://a/1.jpg",
           "url": "https://www.marksandspencer.com.tr/kadin-pantolon-1/", "parent_sku": "900000001"}
    row.update(kw)
    return row


def _attr(item, attr_id):
    for a in item["attributes"]:
        if a["id"] == attr_id:
            v = a["values"][0]
            return v.get("dictionary_value_id", v.get("value"))
    return None


def test_regular_short_and_long_of_one_colour_build_without_a_clash(dicts):
    labels = ["36 (UK 8REG)", "36 (UK 8SHT) - Short", "36 (UK 8LNG) - Long", " (UK 8PET)"]
    items = [up.build_ozon_item(_ms_row(lab))[0] for lab in labels]
    assert all(items)
    assert [it["offer_id"] for it in items] == [
        "MS-T42001234-BLACK-36", "MS-T42001234-BLACK-36SHT", "MS-T42001234-BLACK-36LNG",
        "MS-T42001234-BLACK-36PET"]
    assert {_attr(it, 4295) for it in items} == {SIZES["42"]}              # one Russian size, never the fit
    assert [_attr(it, 9533) for it in items] == [lab.strip() for lab in labels]   # the maker size tells them apart
    assert len({variant_key(it) for it in items}) == 4                     # no variant clash on the page
    assert [it["name"] for it in items] == [
        up.BRAND_PREFIX + "Брюки", up.BRAND_PREFIX + "Брюки, укороченная длина",
        up.BRAND_PREFIX + "Брюки, удлинённая длина", up.BRAND_PREFIX + "Брюки, для невысоких (петит)"]
    assert set(up.FIT_NAME_RU) == set(om.FIT_CODES)
    assert all(len(w) <= 25 and not any("a" <= c.lower() <= "z" for c in w) for w in up.FIT_NAME_RU.values())


def test_russian_size_rules_treat_a_fit_as_its_regular_size(dicts):
    assert rs.size_key("M&S", "women", "36 (UK 8SHT) - Short", "MS-T1-BLACK-36SHT") == "UK 8"
    assert rs.size_key("M&S", "women", " (UK 8PET)", "") == "UK 8"
    assert rs.size_key("M&S", "women", " (UK MLNG)", "") == "M" == rs.size_key("M&S", "men", "M (UK MSHT)", "")
    assert rs.size_key("M&S", "women", "", "MS-T1-BLACK-36SHT") == "UK 8"          # no maker size: the token
    assert rs.size_key("M&S", "men", "", "MS-T1-BLACK-MLNG") == "M"
    assert rs.size_key("M&S", "women", "42 (UK 14REG)", "MS-T1-BLACK-42") == "UK 14"   # unchanged
    assert rs.fit_of("36 (UK 8SHT)") == "SHT" and rs.fit_of("36 (UK 8REG)") == "" and rs.fit_of("", "x-XL") == ""
    # regular + short of one colour share a Russian size on purpose: the product is not held for it
    items = [up.build_ozon_item(_ms_row(lab))[0] for lab in ("36 (UK 8REG)", "36 (UK 8SHT)", "38 (UK 10LNG)")]
    table = {"charts": {"ms_women_trousers": {"brand": "M&S", "gender": "women", "measure": "hips", "sizes": {
        "UK 8": {"ru": 44, "ok": [44]}, "UK 10": {"ru": 46, "ok": [46]}}}}}
    changes, held = rs.new_item_sizes(items, table, SIZES)
    assert held == "" and [new for _it, _id, new in changes] == ["44", "44", "46"]
    # two REGULAR sizes that would share a size are still held
    two = [up.build_ozon_item(_ms_row(lab))[0] for lab in ("36 (UK 8REG)", "38 (UK 10REG)")]
    table["charts"]["ms_women_trousers"]["sizes"]["UK 10"] = {"ru": 44, "ok": [44]}
    assert rs.new_item_sizes(two, table, SIZES) == ([], rs.new_item_sizes(two, table, SIZES)[1]) \
        and "same Russian size" in rs.new_item_sizes(two, table, SIZES)[1]


def test_stock_job_gives_each_fit_its_own_stock(monkeypatch, dicts):
    rows = [_ms_row("36 (UK 8SHT) - Short", 0), _ms_row("36 (UK 8REG)", 2), _ms_row("36 (UK 8LNG) - Long", 7),
            _ms_row("38 (UK 10LNG) - Long", 4)]
    monkeypatch.setattr(rls, "extract_product", lambda url: rows)
    monkeypatch.setattr(rls, "verify_url_matches_offer_id", lambda *a: True)
    base = "MS-T42001234-BLACK-"
    ids = [base + t for t in ("36", "36SHT", "36LNG", "38", "38LNG", "36XSH")]
    updates, unmatched, wrong, _w = rls.build_stock_updates_for_url("u", ids)
    got = {u["offer_id"][len(base):]: u["stock"] for u in updates}
    # "-36" is the regular row (before: the last row of that number won, here the long one's 7);
    # "-38" has no regular row on the page and keeps the old matching
    assert got == {"36": 2, "36SHT": 0, "36LNG": 7, "38": 4, "38LNG": 4, "36XSH": 0}
    assert unmatched == [base + "36XSH"] and wrong == []


def test_update_stocks_builds_the_fit_offer_ids(dicts):
    import pandas as pd
    df = pd.DataFrame([_ms_row("36 (UK 8REG)", 2), _ms_row("36 (UK 8SHT)", 1), _ms_row("30 (UK 3029)", 5)])
    got = {u["offer_id"]: u["stock"] for u in us.build_stock_updates(df)}
    assert got["MS-T42001234-BLACK-36"] == 2 and got["MS-T42001234-BLACK-36SHT"] == 1


# --- the dictionary cache ----------------------------------------------------------------------------------

def test_dictionaries_are_saved_when_loaded_and_read_back_offline(monkeypatch):
    calls = []

    def fake_call(path, body, **kw):
        calls.append(body["attribute_id"])
        return {"result": [{"value": "42", "id": 7}] if body["attribute_id"] == om.ATTR_SIZE
                else [{"value": "black", "id": 9}]}
    monkeypatch.setattr(om, "call", fake_call)
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    monkeypatch.setattr(om, "_type_size_dict_cache", {})
    assert om.use_cached_dictionaries() is False                      # nothing on file yet
    with om.offline_dictionaries():
        assert om._load_size_dict() == {} and om.load_size_dict_for(om.TYPE_ID_BRA) == {} and calls == []
    assert om._load_size_dict() == {"42": 7} and om._load_color_dict() == {"black": 9}
    saved = json.load(open(om.DICT_CACHE_FILE, encoding="utf-8"))
    assert saved["sizes"] == {"42": 7} and saved["colours"] == {"black": 9}
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    monkeypatch.setattr(om, "call", lambda *a, **k: 1 / 0)
    assert om.use_cached_dictionaries() is True and om._load_size_dict() == {"42": 7}


# --- A. the map status ------------------------------------------------------------------------------------

def ms_entry(n, label="Trousers", **kw):
    e = {"brand": "M&S", "url": f"https://www.marksandspencer.com.tr/kadin-pantolon-{n}/", "article": f"T4200{n:04d}",
         "sku": f"90000{n:04d}", "name": "Geniş Paça Pantolon", "department": "Women", "category": label,
         "label": label, "supported": True, "on_ozon": False, "price_try": 999.0, "sizes": 3, "offers": 2,
         "source": "tum-urunler"}
    e["key"] = e["url"]
    e.update(kw)
    return e


def hm_entry(n, label="Dress", **kw):
    art = f"13{n:05d}001"
    e = {"brand": "H&M", "key": art, "article": art, "sku": None, "name": "Örme Elbise",
         "url": f"https://www2.hm.com/tr_tr/productpage.{art}.html", "department": "Women", "category": label,
         "label": label, "supported": True, "on_ozon": False, "price_try": 799.0, "sizes": 4, "offers": 3,
         "source": "view-all"}
    e.update(kw)
    return e


def make_db(entries, built=BUILT):
    _result, err = pdb.sync_from_site_products({"built_at": built, "sources": {}, "products": entries}, now=built)
    assert err is None, err
    return pdb.db_path()


def product(brand, key):
    conn = pdb.connect(pdb.db_path(), readonly=True)
    try:
        return dict(conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?",
                                 (brand, key)).fetchone())
    finally:
        conn.close()


def ms_page(entry, sizes, color="BLACK", name=None, price="1299.95"):
    base = {"url": entry["url"], "parent_sku": entry["sku"], "ms_article_code": entry["article"],
            "name": name or entry["name"], "brand": "M&S", "color": color, "price": price, "currency": "TRY",
            "image_urls": "https://img/a.jpg | https://img/b.jpg", "specs_json": "{}"}
    return [{**base, "variant_sku": f"{entry['sku']}{i}", "size_value": label.split("(")[0].strip(),
             "size_label": label, "stock_count": stock, "in_stock": bool(stock)}
            for i, (label, stock) in enumerate(sizes)]


def store_ms(entry, sizes, at=NOW, **kw):
    row = product("M&S", entry["sku"])
    conn = pdb.connect(pdb.db_path())
    try:
        pdr.store_ok(conn, row, pdr.ms_details(row, ms_page(entry, sizes, **kw)), datetime.fromisoformat(at))
    finally:
        conn.close()
    return product("M&S", entry["sku"])


def hm_variation(article, sizes=("S", "M"), colour="Siyah"):
    v = {"name": colour, "description": "Rahat kesim.", "compositions": [], "careInstructions": [],
         "sizes": [{"sizeCode": f"{article}{i:03d}", "name": s} for i, s in enumerate(sizes)],
         "whitePriceValue": "999.00", "redPriceValue": None, "priceCurrency": "TRY",
         "images": [{"baseUrl": "https://image.hm.com/1.jpg"}], "productAttributes": {}}
    return {"details": {"productName": "Örme Elbise"}, "variation": v}


def store_hm(entry, sizes=("S", "M"), stock=None, colour="Siyah", at=NOW):
    row = product("H&M", entry["article"])
    conn = pdb.connect(pdb.db_path())
    try:
        data = pdr.hm_details(row, hm_variation(entry["article"], sizes, colour), stock)
        pdr.store_ok(conn, row, data, datetime.fromisoformat(at))
    finally:
        conn.close()
    return product("H&M", entry["article"])


def detail_of(row):
    return json.loads(row["size_map_detail"])


def test_a_detail_read_sets_the_three_map_statuses(dicts):
    a, b, c, d, e = (ms_entry(n) for n in range(1, 6))
    make_db([a, b, c, d, e])
    full = store_ms(a, [("36 (UK 8REG)", 2), ("36 (UK 8SHT) - Short", 1), ("38 (UK 10REG)", 0)])
    assert (full["category_map_status"], full["size_map_status"], full["colour_map_status"]) == ("ok",) * 3
    assert (full["status"], full["status_reason"], full["price_block"]) == ("ready", "", "")
    assert full["category_map_detail"] == "Trousers" and full["mapped_at"] == NOW
    assert detail_of(full) == {"mapped": ["36 (UK 8REG)", "36 (UK 8SHT) - Short"], "unmapped": [], "in_stock": 2,
                               "stock_known": True, "ru": {"36 (UK 8REG)": "42", "36 (UK 8SHT) - Short": "42"},
                               "ru_rules": detail_of(full)["ru_rules"]}

    part = store_ms(b, [("36 (UK 8REG)", 2), ("36 (UK 819) - 19 in", 3), ("30 (UK 3029)", 0)])
    assert (part["size_map_status"], part["status"]) == ("partial", "ready")        # partial counts as ready
    assert detail_of(part)["unmapped"] == ["36 (UK 819) - 19 in"]                   # out-of-stock sizes don't count

    none = store_ms(c, [("30 (UK 3029)", 2), ("32 (UK 3231)", 1), ("36 (UK 8REG)", 0)])
    assert (none["size_map_status"], none["status"]) == ("check", "needs_mapping")
    assert none["status_reason"] == "size: none of 2 in-stock size(s) mapped (30 (UK 3029), 32 (UK 3231))"

    sold = store_ms(d, [("36 (UK 8REG)", 0)])
    assert (sold["size_map_status"], sold["status_reason"]) == ("check", "size: no size in stock")

    odd = store_ms(e, [("36 (UK 8REG)", 2)], color="XYZZY QWRT", name="Deri Kemer")
    assert (odd["category_map_status"], odd["colour_map_status"], odd["size_map_status"]) == ("check", "check", "ok")
    assert odd["status"] == "needs_mapping"
    assert odd["status_reason"] == ('category to confirm (Trousers: no Ozon type for the name); '
                                    'colour: "XYZZY QWRT" not mapped')
    for row in (full, part, none, sold, odd):
        assert row["category_map_status"] in pdb.CATEGORY_MAP and row["size_map_status"] in pdb.SIZE_MAP \
            and row["colour_map_status"] in pdb.COLOUR_MAP


def test_the_price_rule_keeps_a_product_from_ready(dicts, monkeypatch):
    a = ms_entry(1)
    make_db([a])
    monkeypatch.setattr(pm, "_load_rules", lambda: {"min_sale_usd": 0, "max_sale_usd": 50})   # 1299.95 TL = $107.9
    row = store_ms(a, [("36 (UK 8REG)", 2)])
    assert (row["status"], row["price_block"]) == ("needs_mapping", "sale price above max")
    assert row["status_reason"] == "price: sale price above max"
    monkeypatch.setattr(pm, "_load_rules", lambda: dict(RULES))
    result, err = pdb.remap(now=NOW)
    assert err is None and result["brands"]["M&S"]["changed"] == 1
    assert product("M&S", a["sku"])["status"] == "ready"


def test_db_size_verdict_equals_the_ms_build(dicts):
    """Drift test: the sizes the database calls mapped are exactly the rows upload_to_ozon.row_mappable accepts
    and build_ozon_item builds."""
    a = ms_entry(1)
    make_db([a])
    sizes = [("36 (UK 8REG)", 2), ("36 (UK 8SHT) - Short", 1), ("20 (UK 20PET)", 4), (" (UK MLNG)", 2),
             ("36 (UK 819) - 19 in", 3), ("30 (UK 3029)", 1), ("9-10 Yaş (UK 9-10YLNG) - Long", 2),
             ("6XL (UK 6XL)", 1), ("40 (UK 12REG)", 0)]
    row = store_ms(a, sizes)
    crawled = ms_page(a, sizes)
    accepted = [r["size_label"] for r in crawled if up.row_mappable(r)]
    built = [r["size_label"] for r in crawled if up.build_ozon_item(dict(r))[0] is not None]
    d = detail_of(row)
    assert d["mapped"] == accepted == built == ["36 (UK 8REG)", "36 (UK 8SHT) - Short", "20 (UK 20PET)",
                                                " (UK MLNG)"]
    assert d["in_stock"] == 8 and len(d["unmapped"]) == 4 and row["size_map_status"] == "partial"
    assert up.mappable_offer_count(crawled) == len(d["mapped"])
    # the Russian size the database shows is the one the build puts into 4295
    value_of = {v: k for k, v in SIZES.items()}
    for r in crawled:
        item = up.build_ozon_item(dict(r))[0]
        if item:
            assert d["ru"][r["size_label"]] == value_of[_attr(item, 4295)]


def test_db_size_verdict_equals_the_hm_build(dicts):
    """Drift test, H&M: mapped sizes = hm_catalog.sellable_sizes of the same product as summarize_hit sees it."""
    a, b = hm_entry(1), hm_entry(2)
    make_db([a, b])
    names = ("XS", "S", "36", "30/32", "ONESIZE", "M")
    stock = {"XS": 2, "S": 0, "36": 1, "30/32": 2, "ONESIZE": 2, "M": 1}
    row = store_hm(a, names, stock)
    hit = {"articleCode": a["article"], "title": a["name"], "productColor": {"colorName": "Siyah"},
           "prices": [{"price": 999.0}], "sizes": [{"name": n, "stock": stock[n]} for n in names]}
    rec = hm_catalog.summarize_hit(hit)
    d = detail_of(row)
    assert d["mapped"] == [s["name"] for s in hm_catalog.sellable_sizes(rec)] == ["XS", "36", "M"]
    assert d["unmapped"] == ["30/32", "ONESIZE"] and row["size_map_status"] == "partial"
    assert d["ru"] == {s["name"]: s["ru"] for s in hm_catalog.sellable_sizes(rec)}
    assert (row["colour_map_status"] == "ok") == bool(rec["ozon_color"]) is True
    assert (row["category_map_status"] == "ok") == bool(rec["type_id"]) is True
    assert row["status"] == "ready"
    # no saved listing page -> stock not known: judged over all sizes; a colour H&M names that we don't map
    other = store_hm(b, ("S", "M"), None, colour="Gri-bej")
    d = detail_of(other)
    assert (other["size_map_status"], d["stock_known"], d["mapped"]) == ("ok", False, ["S", "M"])
    assert (other["colour_map_status"], other["colour_map_detail"]) == ("check", "Gri-bej")
    assert other["status_reason"] == 'colour: "Gri-bej" not mapped'


def test_russian_size_follows_the_rules_once_they_are_live(dicts, monkeypatch):
    a = ms_entry(1)
    make_db([a])
    table = {"charts": {"ms_women_trousers": {"brand": "M&S", "gender": "women", "measure": "hips", "sizes": {
        "UK 8": {"ru": 44, "ok": [44]}}}}}
    monkeypatch.setattr(pm, "_load_table", lambda: table)
    row = store_ms(a, [("36 (UK 8REG)", 2), ("36 (UK 8SHT)", 1)])
    d = detail_of(row)
    assert d["ru"] == {"36 (UK 8REG)": "42", "36 (UK 8SHT)": "42"}          # the build's size today (not live)
    assert d["ru_rules"] == {"36 (UK 8REG)": "44", "36 (UK 8SHT)": "44"}    # what the approved rules give
    monkeypatch.setattr(rs, "NEW_PRODUCTS_LIVE", True)
    pdb.remap(now=NOW)
    assert detail_of(product("M&S", a["sku"]))["ru"] == {"36 (UK 8REG)": "44", "36 (UK 8SHT)": "44"}


def test_remap_is_offline_idempotent_and_reports(dicts, capsys):
    a, b, c = ms_entry(1), ms_entry(2), hm_entry(1)
    make_db([a, b, c, ms_entry(3)])
    store_ms(a, [("36 (UK 8REG)", 2)])
    store_ms(b, [("30 (UK 3029)", 2)])
    store_hm(c, ("S",), {"S": 2})
    conn = pdb.connect(pdb.db_path())
    conn.execute("UPDATE products SET category_map_status = NULL, size_map_status = NULL, colour_map_status = NULL, "
                 "size_map_detail = NULL, status = 'needs_details'")
    conn.close()
    dry, err = pdb.remap(now=NOW, dry_run=True)
    assert err is None and dry["changed"] == 4 and dry["saved"] is False     # 3 with details + 1 category only
    assert product("M&S", a["sku"])["size_map_status"] is None                # a dry run writes nothing
    result, err = pdb.remap(now=NOW)
    assert err is None and result["saved"] and result["changed"] == 4
    assert result["brands"]["M&S"] == {"with_details": 2, "changed": 2, "ready": 1, "needs_mapping": 1,
                                       "by_status": {"ready": 1, "needs_mapping": 1},
                                       "category_rows": 1, "category_changed": 1}
    assert pm.remap_line(result) == ("Product mapping: M&S ready 1, needs_mapping 1; H&M ready 1, needs_mapping 0; "
                                     "saved product_db.sqlite")
    stamps = {k: product(b_, k)["updated_at"] for b_, k in (("M&S", a["sku"]), ("M&S", b["sku"]))}
    again, err = pdb.remap(now="2026-12-20T12:00:00")
    assert err is None and again["changed"] == 0                              # a second run changes no row
    assert {k: product("M&S", k)["updated_at"] for k in stamps} == stamps
    bare = product("M&S", "900000003")                                        # no details: the category only
    assert (bare["status"], bare["category_map_status"], bare["size_map_status"]) == ("needs_details", "ok", None)
    assert pdb.meta()["mapping"]["brands"]["H&M"]["ready"] == 1
    assert pdb.counts()["M&S"] == {"ready": 1, "needs_mapping": 1, "needs_details": 1}
    # the CLI
    assert pdb.main(["--remap", "--dry-run"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1] == ("Product mapping: M&S ready 1, needs_mapping 1; H&M ready 1, needs_mapping 0; "
                       "dry run, nothing saved")


def test_without_cached_dictionaries_nothing_is_mapped_and_nothing_is_called(monkeypatch, capsys):
    def no_call(*a, **k):
        raise AssertionError("Ozon called")
    monkeypatch.setattr(om, "call", no_call)
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    a = ms_entry(1)
    make_db([a])
    row = store_ms(a, [("36 (UK 8REG)", 2)])
    assert row["details_read_at"] == NOW and row["size_map_status"] is None
    assert (row["status"], row["status_reason"]) == ("needs_mapping", "mapping not worked out yet")
    result, err = pdb.remap(now=NOW)
    assert err is None and result["dictionaries"] is False and result["changed"] == 0
    assert pdb.main(["--remap"]) == 1
    assert capsys.readouterr().out.strip().splitlines()[-1] ==         pm.NO_DICTIONARIES + "; category status of 1 product(s) worked out"
    assert product("M&S", a["sku"])["category_map_status"] == "ok"            # the category needs no dictionaries
    # once the dictionaries are on file the same remap maps it
    with open(om.DICT_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "sizes": SIZES, "colours": COLOURS}, f)
    monkeypatch.setattr(pm, "_load_rules", lambda: dict(RULES))
    result, err = pdb.remap(now=NOW)
    assert err is None and result["brands"]["M&S"]["ready"] == 1


def test_sync_remaps_and_keeps_its_own_result(dicts):
    a = ms_entry(1)
    make_db([a])
    store_ms(a, [("30 (UK 3029)", 2)])
    assert product("M&S", a["sku"])["status"] == "needs_mapping"
    conn = pdb.connect(pdb.db_path())
    conn.execute("UPDATE products SET size_map_status = 'ok', status = 'ready'")     # an out-of-date verdict
    conn.close()
    result, err = pdb.sync_from_site_products({"built_at": NOW, "sources": {}, "products": [a]}, now=NOW)
    assert err is None and result["mapping"]["brands"]["M&S"]["needs_mapping"] == 1
    assert product("M&S", a["sku"])["size_map_status"] == "check"


def test_map_product_never_raises():
    out = pm.map_product({"brand": "M&S"}, None)
    assert set(out) == set(pm.MAP_COLS)
    assert pm.map_product(None, None)["category_map_status"] == "check"
    assert pm.map_changes(None, None) in ({}, pm.map_changes(None, None))
    assert pdb.mapping_gaps(None) and pdb.mapping_gaps({"category_map_status": "ok", "colour_map_status": "ok",
                                                        "size_map_status": "partial"}) == []


def test_no_ozon_write_in_the_new_code():
    src = (ROOT / "product_mapping.py").read_text(encoding="utf-8")
    for needle in ("/v3/product/import", "/v1/product/import", "/v2/products/stocks", "requests.", "cloudscraper",
                   "playwright", "extract_product("):
        assert needle not in src


# --- B. the worklist --------------------------------------------------------------------------------------

@pytest.mark.parametrize("label,group", [
    (" (UK 8PET)", "petite"), ("8 (UK 8PET) - Petite", "petite"),
    ("36 (UK 8SHT) - Short", "leg_length"), (" (UK MLNG)", "leg_length"), ("38 (UK 10XL)", "leg_length"),
    ("L (UK LMID)", "leg_length"), (" (UK 20TAL)", "leg_length"),
    ("30 (UK 3029)", "waist_leg"), ("30/32", "waist_leg"),
    ("36 (UK 819) - 19 in", "inches"), ("38 (UK 1026) - 26", "inches"), ("29 in (UK 29)", "inches"),
    ("9-10 Yaş (UK 9-10YLNG) - Long", "age"), ("12-18 Ay (UK 12-18)", "age"), (" (UK 5-6-YXL)", "age"),
    (" (UK 0-3 M)", "age"), ("Yenidoğan (UK NB)", "age"),
    ("70 (UK 32E)", "bra_big"), ("75 (UK 34GG) - GG", "bra_big"), ("70 (UK 32B)", "bra"), ("75B", "bra"),
    ("XXXL (UK XXXLREG)", "big_letter"), ("XXXL (UK XXXLLNG) - Long", "big_letter"), ("6XL (UK 6XL)", "big_letter"),
    ("39.5 (UK 6)", "shoe"), ("ONESIZE", "one_size"), ("Standart (UK 1SIZE)", "one_size"),
    # men's waist+leg with the leg as an inch tail is the same group as the plain 4-digit form
    ("34 (UK 3431) - 31 in", "waist_leg"), ("32 (UK 3229) - 29", "waist_leg"), ("34 (UK 3431) - 33 in", "inches"),
    # men's shirts by collar size: the leading number is the UK value, 14-20 in half steps
    ("15 (UK 15)", "collar"), ("16.5 (UK 16.5)", "collar"), ("16 (UK 16)", "collar"), ("14 (UK 14)", "collar"),
    ("20 (UK 20)", "collar"), ("39-42", "shoe"), ("37.5", "shoe"), ("35.5-38", "shoe"), ("21 (UK 21)", "shoe"),
    ("44 (UK 16)", "shoe"),
    # no leading number: a waist + leg code only when it reads as one
    (" (UK 3231)", "waist_leg"), (" (UK 3231) - 31 in", "waist_leg"), (" (UK 1026) - 26", "inches"),
    # men's waist-only sizes (the UK value is the waist; the leading number the same or the EU size)
    ("38 (UK 38REG) - Regular", "men_waist"), ("48 (UK 32REG) - Regular", "men_waist"), ("38 (UK 38)", "men_waist"),
    ("42 (UK 14REG)", "other"), ("36 (UK 8REG)", "other"),
    ("Tuhaf beden", "other"), ("", "other"), (None, "other"),
])
def test_size_labels_are_grouped_by_pattern(label, group):
    assert pm.size_group(label) == group
    assert group in {k for k, _t, _n in pm.SIZE_GROUPS}


def test_worklist_groups_counts_and_owner_groups(dicts, capsys):
    ms = [ms_entry(n) for n in range(1, 8)]
    kids = ms_entry(20, department="Kids", category="Kids T-Shirt", label="T-Shirt", supported=False)
    shoes = [ms_entry(n, department="Shoes", category="Trainers", label=None, supported=False) for n in (21, 22)]
    belt = hm_entry(30, department="Accessories", category="Belt", label=None, supported=False)
    hm = hm_entry(1)
    make_db(ms + [kids, belt, hm] + shoes)
    for e in ms[:3]:
        store_ms(e, [("30 (UK 3029)", 2), ("32 (UK 3231)", 1)])
    store_ms(ms[3], [("36 (UK 8REG)", 2), ("36 (UK 819) - 19 in", 1)])
    store_ms(ms[4], [("9-10 Yaş (UK 9-10YLNG) - Long", 1), ("Tuhaf beden", 1)])
    store_ms(ms[5], [("36 (UK 8REG)", 2)], color="XYZZY QWRT")
    store_ms(ms[6], [("36 (UK 8REG)", 2), ("36 (UK 8SHT)", 1), ("20 (UK 20PET)", 1)])   # fully mapped
    store_hm(hm, ("30/32", "S"), {"30/32": 2, "S": 2}, colour="Gri-bej")
    rows = pm.mapping_worklist()
    by = {(r["brand"], r["kind"], r["group"]): r for r in rows}
    todo = [r for r in rows if r["kind"] != pm.KIND_ADDED]
    assert [r["products"] for r in todo] == sorted((r["products"] for r in todo), reverse=True)
    assert rows[:len(todo)] == todo                                        # the done groups come last
    waist = by[("M&S", "size", "men's waist+leg, e.g. 30 (UK 3029) / 30/32")]
    assert waist["products"] == 3 and waist["note"] == pm.OWNER_NEXT_NOTE
    assert waist["labels"] == [("30 (UK 3029)", 3), ("32 (UK 3231)", 3)] and len(waist["examples"]) == 3
    assert waist["examples"][0] == {"code": "T42000001", "name": "Geniş Paça Pantolon", "url": ms[0]["url"]}
    assert by[("M&S", "size", "length in inches, e.g. 36 (UK 819) - 19 in")]["products"] == 1
    assert by[("M&S", "size", "age sizes (kids / baby)")]["note"] == pm.OWNER_NEXT_NOTE
    assert by[("M&S", "size", "other")]["labels"] == [("Tuhaf beden", 1)]
    assert by[("M&S", "colour", "colour not mapped")]["labels"] == [("XYZZY QWRT", 1)]
    assert by[("H&M", "colour", "colour not mapped")]["labels"] == [("Gri-bej", 1)]
    assert by[("H&M", "size", "men's waist+leg, e.g. 30 (UK 3029) / 30/32")]["products"] == 1
    # the four groups the owner decided on stay unmapped and are counted
    assert by[("M&S", "category", "Kids: not added by the job")]["note"] == pm.OWNER_NEXT_NOTE
    assert by[("M&S", "category", "Shoes: not added by the job")]["products"] == 2
    assert by[("H&M", "category", "Accessories: not added by the job")]["note"] == pm.OWNER_NEXT_NOTE
    # petite / leg-length sizes map now: nothing to do, shown last as "now added" with their product counts
    assert not any("leg length" in r["group"] or "petite" in r["group"] for r in todo)
    leg = by[("M&S", pm.KIND_ADDED, "leg length (SHT / MID / LNG / XSH / TAL / extra long)")]
    assert leg["products"] == 1 and leg["labels"] == [("36 (UK 8SHT)", 1)] and leg["note"] == pm.ADDED_NOTE
    assert by[("M&S", pm.KIND_ADDED, "petite (PET)")]["labels"] == [("20 (UK 20PET)", 1)]
    assert [r["kind"] for r in rows[len(todo):]] == [pm.KIND_ADDED, pm.KIND_ADDED]
    assert pm.worklist_cells(waist) == (
        "M&S", "size", f"men's waist+leg, e.g. 30 (UK 3029) / 30/32 - {pm.OWNER_NEXT_NOTE}", "3",
        "30 (UK 3029) (3), 32 (UK 3231) (3)", "T42000001 Geniş Paça Pantolon; T42000002 Geniş Paça Pantolon; "
        "T42000003 Geniş Paça Pantolon")
    progress = pm.mapping_progress()
    assert progress["M&S"] == {"with_details": 7, "category_ok": 7, "size_ok": 3, "colour_ok": 6, "ready": 2}
    # the CLI prints the same groups and writes nothing
    before = product("M&S", ms[0]["sku"])
    assert pdb.main(["--worklist"]) == 0
    out = capsys.readouterr().out
    assert "M&S:" in out and "H&M:" in out
    assert f"  size: men's waist+leg, e.g. 30 (UK 3029) / 30/32: 3 product(s) [{pm.OWNER_NEXT_NOTE}]" in out
    assert "      labels: 30 (UK 3029) (3), 32 (UK 3231) (3)" in out
    assert product("M&S", ms[0]["sku"]) == before


def test_worklist_never_raises_on_a_bad_database(tmp_path):
    assert pm.mapping_worklist(str(tmp_path / "none.sqlite")) == []
    junk = tmp_path / "junk.sqlite"
    junk.write_text("not a database", encoding="utf-8")
    assert pm.mapping_worklist(str(junk)) == [] and pm.mapping_progress(str(junk)) == {}
    assert pm.worklist_from_rows([{"brand": "M&S", "supported": 1, "size_map_status": "check",
                                   "size_map_detail": "{broken"}])[0]["group"] == "no size in stock"
    assert pm.worklist_lines([])[0].startswith("Mapping worklist: nothing to map")


# --- the health check -------------------------------------------------------------------------------------

def run_check(capsys, now="2026-12-20T11:00:00"):
    code = hc.main(["--now", now])
    return code, capsys.readouterr().out.strip().splitlines()


def test_health_check_passes_on_a_mapped_database(dicts, capsys):
    a, b = ms_entry(1), ms_entry(2)
    make_db([a, b, hm_entry(1)], built="2026-12-20T00:30:00")
    code, out = run_check(capsys)
    assert code == 0 and "map status: no product with fresh details yet - sizes and colours not checked" in out
    assert "category status: 3 product(s) not on Ozon have one" in out
    store_ms(a, [("36 (UK 8REG)", 2)])
    store_ms(b, [("30 (UK 3029)", 2)])
    code, out = run_check(capsys)
    assert code == 0 and out[-1] == "Product database OK"
    assert ("map status: 2 of 2 product(s) with fresh details mapped - category ok 2, sizes ok 1 (partial 0), "
            "colour ok 2, ready 1") in out
    assert "mapping worklist: 1 group(s): M&S men's waist+leg, e.g. 30 (UK 3029) / 30/32 1" in out


def test_health_check_names_missing_and_unknown_map_statuses(dicts, capsys):
    a, b, c = ms_entry(1), ms_entry(2), ms_entry(3)
    make_db([a, b, c, hm_entry(1)], built="2026-12-20T00:30:00")
    for e in (a, b, c):
        store_ms(e, [("36 (UK 8REG)", 2)])
    conn = pdb.connect(pdb.db_path())
    conn.execute("UPDATE products SET colour_map_status = NULL WHERE product_key = ?", (a["sku"],))
    conn.execute("UPDATE products SET size_map_status = 'maybe' WHERE product_key = ?", (b["sku"],))
    conn.execute("DELETE FROM meta WHERE key = 'mapping'")
    conn.close()
    # no remap has run yet: products waiting for their first mapping are a note
    code, out = run_check(capsys)
    assert code == 1 and sum(line.startswith("PROBLEM:") for line in out) == 1
    assert any(line.startswith("map status: 1 product(s) with details wait for their first mapping") for line in out)
    assert "PROBLEM: 1 map status value(s) outside the allowed sets: M&S 900000002 (size 'maybe')" in out
    # after a remap a product without a status is a problem
    conn = pdb.connect(pdb.db_path())
    conn.execute("INSERT INTO meta (key, value) VALUES ('mapping', '{}')")
    conn.close()
    code, out = run_check(capsys)
    assert code == 1 and out[-1] == "Product database: 2 problem(s)"
    assert ("PROBLEM: 1 product(s) with fresh details have no category / size / colour map status: "
            "M&S 900000001") in out
    # details older than 14 days are not checked (the product is needs_details again)
    code, out = run_check(capsys, now="2027-01-10T11:00:00")
    assert not any("map status value" in line or "have no category" in line for line in out)


def test_health_check_notes_a_database_from_before_the_map_columns(tmp_path, capsys):
    import sqlite3
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    for version, statements in pdb.MIGRATIONS[:2]:
        for sql in statements:
            conn.execute(sql)
    conn.commit()
    conn.close()
    lines, problems, notes = hc.mapping_check(str(path), "2026-12-20T11:00:00")
    assert problems == [] and lines == [] and "from before task #439" in notes[0]
    assert hc.mapping_check(str(tmp_path / "none.sqlite")) == ([], [], [])


def test_schema_version_3_adds_the_map_columns_to_an_older_database(tmp_path):
    import sqlite3
    path = str(tmp_path / "v2.sqlite")
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    for version, statements in pdb.MIGRATIONS[:2]:
        for sql in statements:
            conn.execute(sql)
    conn.execute("INSERT INTO schema_version (version) VALUES (2)")
    conn.execute("INSERT INTO products (brand, product_key, supported, on_ozon) VALUES ('M&S', 'k', 1, 0)")
    conn.close()
    conn = pdb.connect(path)
    assert pdb.migrate(conn) is None and pdb.schema_version(conn) == 3 == pdb.SCHEMA_VERSION
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
    assert set(pdb.ALL_COLS) <= cols and conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 1
    conn.close()


# --- re-plan 2026-12-20: groups, category status without details, the offline demo database -------------------

def test_collar_group_has_no_owner_note_and_waist_leg_is_one_group(dicts):
    notes = {k: note for k, _title, note in pm.SIZE_GROUPS}
    assert notes["collar"] == "" and notes["waist_leg"] == pm.OWNER_NEXT_NOTE and notes["shoe"] == pm.OWNER_NEXT_NOTE
    ms = [ms_entry(n) for n in range(1, 5)]
    make_db(ms)
    store_ms(ms[0], [("30 (UK 3029)", 2)])
    store_ms(ms[1], [("34 (UK 3431) - 31 in", 2), ("36 (UK 3633) - 33 in", 1)])
    store_ms(ms[2], [("15 (UK 15)", 2), ("17 (UK 17)", 1)])    # odd collar sizes: the ones no mapper reads
    store_ms(ms[3], [("36 (UK 819) - 19 in", 2)])
    by = {r["group"]: r for r in pm.mapping_worklist() if r["kind"] == "size"}
    assert by["men's waist+leg, e.g. 30 (UK 3029) / 30/32"]["products"] == 2          # both forms, one group
    assert by["men's collar sizes (shirts), e.g. 15 (UK 15)"]["products"] == 1
    assert by["men's collar sizes (shirts), e.g. 15 (UK 15)"]["note"] == ""
    assert by["length in inches, e.g. 36 (UK 819) - 19 in"]["products"] == 1
    for row in (product("M&S", e["sku"]) for e in ms):                                # the mappers did not move
        assert row["size_map_status"] == "check"


def test_category_status_is_set_at_the_sync_without_details_or_dictionaries(monkeypatch, capsys):
    def no_call(*a, **k):
        raise AssertionError("Ozon called")
    monkeypatch.setattr(om, "call", no_call)
    monkeypatch.setattr(ozon_client, "call", no_call)
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    ok, odd = ms_entry(1), ms_entry(2, name="Deri Kemer")
    kids = ms_entry(3, department="Kids", category="Kids T-Shirt", label="T-Shirt", supported=False)
    live = ms_entry(4, on_ozon=True)
    dress = hm_entry(1)
    doc = {"built_at": "2026-12-20T00:30:00", "sources": {}, "products": [ok, odd, kids, live, dress]}
    result, err = pdb.sync_from_site_products(doc, now="2026-12-20T00:40:00")
    assert err is None and result["saved"]                       # no dictionary cache: the sync still succeeds
    assert result["mapping"]["dictionaries"] is False
    assert result["mapping"]["brands"]["M&S"]["category_rows"] == 3
    rows = {e["sku"] or e["article"]: product(e["brand"], e["sku"] or e["article"]) for e in doc["products"]}
    assert [(r["category_map_status"], r["status"]) for r in rows.values()] == [
        ("ok", "needs_details"), ("check", "needs_details"), ("not_supported", "not_supported"),
        (None, "on_ozon"), ("ok", "needs_details")]
    assert rows[odd["sku"]]["category_map_detail"] == "Trousers: no Ozon type for the name"
    assert all(r["size_map_status"] is None and r["colour_map_status"] is None for r in rows.values())
    # the worklist's category groups and the tab's 'category mapped' bar carry these numbers at once
    groups = {(r["brand"], r["group"]): r["products"] for r in pm.mapping_worklist()}
    assert groups == {("M&S", "category to confirm"): 1, ("M&S", "Kids: not added by the job"): 1}
    bar = pdb.progress_summary(pdb.load_view())["brands"]["M&S"]["category_mapped"]
    assert (bar["n"], bar["of"]) == (2, 4)                       # on Ozon 1 + category ok 1, of 4 on the site
    # a second sync changes no row; the CLI prints one note line for the missing dictionaries
    stamps = {k: r["updated_at"] for k, r in rows.items()}
    again, err = pdb.sync_from_site_products(doc, now="2026-12-20T09:00:00")
    assert err is None and again["mapping"]["changed"] == 0
    assert {k: product(r["brand"], k)["updated_at"] for k, r in rows.items()} == stamps
    assert pm.remap_line(again["mapping"]) == pm.NO_DICTIONARIES + "; category status of 4 product(s) worked out"
    # the health check: sizes / colours waiting for the dictionaries are a note, never a problem
    conn = pdb.connect(pdb.db_path())
    pdr.store_ok(conn, rows[ok["sku"]], pdr.ms_details(rows[ok["sku"]], ms_page(ok, [("36 (UK 8REG)", 2)])),
                 datetime.fromisoformat("2026-12-20T10:20:00"))
    conn.close()
    code, out = run_check(capsys)
    assert code == 0 and out[-1] == "Product database OK"
    assert any(line.startswith("map status: 1 product(s) with details wait for their first mapping") and
               "ozon_dictionaries.json" in line and "python " not in line for line in out)
    assert "category status: 4 product(s) not on Ozon have one" in out
    # a product not on Ozon without a category status after a remap is a problem
    conn = pdb.connect(pdb.db_path())
    conn.execute("UPDATE products SET category_map_status = NULL WHERE product_key = ?", (odd["sku"],))
    conn.close()
    code, out = run_check(capsys)
    assert code == 1
    assert ("PROBLEM: 1 product(s) not on Ozon have no category map status after a remap: "
            f"M&S {odd['sku']}") in out


def test_the_build_path_writes_the_dictionary_cache(monkeypatch):
    """The 00:10 job needs no manual step: the first size / colour the build maps loads Ozon's lists and
    ozon_mapping saves them, so the next sync / detail read can map offline."""
    def fake_call(path, body, **kw):
        assert path == "/v1/description-category/attribute/values"           # a read
        return {"result": [{"value": "42", "id": 7}] if body["attribute_id"] == om.ATTR_SIZE
                else [{"value": "black", "id": 9}]}
    monkeypatch.setattr(om, "call", fake_call)
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    monkeypatch.setattr(om, "_type_size_dict_cache", {})
    row = ms_page(ms_entry(1), [("36 (UK 8REG)", 2)])[0]
    assert up.map_row_size(row)[:2] == (7, "42") and om.map_color_to_ozon("BLACK")[0] == 9
    saved = json.load(open(om.DICT_CACHE_FILE, encoding="utf-8"))
    assert saved["sizes"] == {"42": 7} and saved["colours"] == {"black": 9}
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    monkeypatch.setattr(om, "call", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(pm, "_load_rules", lambda: dict(RULES))
    a = ms_entry(1)
    make_db([a])
    assert store_ms(a, [("36 (UK 8REG)", 2)])["status"] == "ready"           # mapped offline from the file


CSV_COLS = ["url", "parent_sku", "ms_article_code", "gtin", "name", "brand", "description", "color", "price",
            "currency", "availability", "rating_value", "review_count", "image_urls", "specs_json", "variant_sku",
            "size_value", "size_label", "stock_count", "in_stock", "ms_article_code_source"]


def _live_folder(tmp_path, entries, pages, dictionaries=True):
    import csv
    folder = tmp_path / "live"
    folder.mkdir()
    (folder / "site_products.json").write_text(json.dumps(
        {"built_at": "2026-12-20T00:30:00", "sources": {}, "products": entries}), encoding="utf-8")
    with open(folder / "products.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS, extrasaction="ignore")
        w.writeheader()
        for rows in pages:
            for r in rows:      # as pandas wrote it: stock as a float text, the flag as True / False
                w.writerow(dict(r, stock_count=f"{float(r['stock_count']):.1f}", in_stock=str(r["in_stock"])))
    if dictionaries:
        (folder / "ozon_dictionaries.json").write_text(json.dumps(
            {"version": 1, "sizes": SIZES, "colours": COLOURS}), encoding="utf-8")
    return folder


def test_demo_database_is_offline_and_stores_details_like_the_reader(tmp_path, monkeypatch, capsys):
    import os
    import socket

    def no_net(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket, "create_connection", no_net)
    monkeypatch.setattr(socket.socket, "connect", no_net)
    monkeypatch.setattr(om, "call", no_net)
    monkeypatch.setattr(ozon_client, "call", no_net)
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    monkeypatch.setattr(pm, "_load_rules", lambda: dict(RULES))
    reg, fit, men, bare, live = (ms_entry(n) for n in range(1, 6))
    live["on_ozon"] = True
    pages = [ms_page(reg, [("36 (UK 8REG)", 2), ("38 (UK 10REG)", 0)]),
             ms_page(fit, [("36 (UK 8SHT) - Short", 1), ("34 (UK 6LNG) - Long", 3)]),
             ms_page(men, [("30 (UK 3029)", 2)]),
             ms_page(live, [("36 (UK 8REG)", 2)]),
             ms_page(dict(bare, article="T99999999"), [("36 (UK 8REG)", 2)])]      # another product's page
    folder = _live_folder(tmp_path, [reg, fit, men, bare, live, hm_entry(1)], pages)
    before_files = sorted(p.name for p in folder.iterdir())
    demo = str(tmp_path / "demo.sqlite")
    assert pm.main(["--demo-db", demo, "--repo", str(folder)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1] == "Demo database: M&S 3 products with details, ready 2, needs_mapping 1"
    assert out[-2] == f"Product mapping: M&S ready 2, needs_mapping 1; H&M ready 0, needs_mapping 0; saved {demo}"
    assert "H&M: no offline source of product pages - no H&M details in the demo database" in out
    assert any("men's waist+leg" in line and "1 product(s)" in line for line in out)
    assert sorted(p.name for p in folder.iterdir()) == before_files          # the folder is only read
    assert not os.path.exists(pdb.db_path())                                 # and the default database untouched
    conn = pdb.connect(demo, readonly=True)
    stored = {r["product_key"]: dict(r) for r in conn.execute("SELECT * FROM product_details")}
    status = {r["product_key"]: r["status"] for r in conn.execute("SELECT product_key, status FROM products")}
    conn.close()
    assert sorted(stored) == sorted(e["sku"] for e in (reg, fit, men))        # not the live one, not a wrong page
    assert status[bare["sku"]] == "needs_details" and status[fit["sku"]] == "ready"
    # the same shape the reader stores for the same crawler rows
    row = dict(reg, product_key=reg["sku"], code=reg["article"])
    want = pdr.ms_details(row, ms_page(reg, [("36 (UK 8REG)", 2), ("38 (UK 10REG)", 0)]))
    got = stored[reg["sku"]]
    assert got["stock_source"] == "products.csv" and got["result"] == "ok"
    for col, value in want.items():
        if col == "stock_source":
            continue
        if col == "raw_json":                 # the csv carries a few more (empty) columns per row: same variants
            assert json.loads(got[col])["variants"] == json.loads(value)["variants"]
            continue
        assert got[col] == value, col
    assert pdr.rows_from_raw(got["raw_json"])[0]["size_label"] == "36 (UK 8REG)"
    # the health check passes on it, a second remap changes no row, the BEFORE numbers leave the fit sizes out
    assert hc.main(["--db", demo, "--now", datetime.now().isoformat(timespec="seconds")]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == "Product database OK"
    assert pdb.remap(demo)[0]["changed"] == 0
    old = str(tmp_path / "before.sqlite")
    assert pm.main(["--demo-db", old, "--repo", str(folder), "--old-mappers"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == (
        "Demo database (mappers as before task #439): M&S 3 products with details, ready 1, needs_mapping 2")
    assert up.map_row_size(pages[1][0])[0] is not None                        # the real mapper is back


def test_demo_database_refuses_the_live_database_and_needs_dictionaries(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(om, "_size_dict_cache", None)
    monkeypatch.setattr(om, "_color_dict_cache", None)
    monkeypatch.setattr(om, "call", lambda *a, **k: 1 / 0)
    folder = _live_folder(tmp_path, [ms_entry(1)], [], dictionaries=False)
    live = folder / pdb.DB_FILE
    other = folder / "notes.txt"
    other.write_text("keep", encoding="utf-8")
    for path in (str(live), pdb.db_path(), str(ROOT / pdb.DB_FILE), str(other)):
        assert pm.main(["--demo-db", path, "--repo", str(folder)]) == 2
        assert capsys.readouterr().out.startswith("Demo database not built: ")
    assert not live.exists() and other.read_text(encoding="utf-8") == "keep"
    demo = tmp_path / "demo.sqlite"
    assert pm.main(["--demo-db", str(demo), "--repo", str(folder)]) == 1      # no dictionary cache anywhere
    assert capsys.readouterr().out.splitlines()[0] == pm.NO_DICTIONARIES and not demo.exists()
    cache = tmp_path / "dicts.json"
    cache.write_text(json.dumps({"version": 1, "sizes": SIZES, "colours": COLOURS}), encoding="utf-8")
    monkeypatch.setattr(pm, "_load_rules", lambda: dict(RULES))
    assert pm.main(["--demo-db", str(demo), "--repo", str(folder), "--dictionaries", str(cache)]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("Demo database: M&S 0 products with details")
