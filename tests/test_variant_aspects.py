"""Task #223: colour name (10097) / maker size (9533) on new uploads + the same-run clash check.
Offline: Ozon dictionaries, translations and the network are stubbed."""
import importlib.util
import math

import pytest

import content_attributes
import hm_catalog
import run_new_products as rnp
import upload_to_ozon as up
import variant_aspects as va


# --- helpers -----------------------------------------------------------------------------------

def test_attribute_shape_and_whitespace():
    assert va.colour_name_attribute("  Koyu kırmızı/Puantiyeli ") == [
        {"id": 10097, "complex_id": 0, "values": [{"value": "Koyu kırmızı/Puantiyeli"}]}]
    assert va.maker_size_attribute("42  (UK\t14REG)") == [
        {"id": 9533, "complex_id": 0, "values": [{"value": "42 (UK 14REG)"}]}]
    assert va.ATTR_COLOR_NAME == 10097 and va.ATTR_MAKER_SIZE == 9533


@pytest.mark.parametrize("bad", [None, "", "   ", float("nan"), math.nan, "x" * 101, 5])
def test_empty_nan_long_give_nothing(bad):
    assert va.colour_name_attribute(bad) == []
    assert va.maker_size_attribute(bad) == []


def test_cap_is_inclusive():
    assert va.maker_size_attribute("x" * 100)[0]["values"][0]["value"] == "x" * 100


def test_protected_attr_ids():
    assert 10097 in content_attributes.PROTECTED_ATTR_IDS
    assert 9533 in content_attributes.PROTECTED_ATTR_IDS
    assert 10097 in content_attributes.EXCLUDED_ATTR_IDS and 9533 in content_attributes.EXCLUDED_ATTR_IDS


def _item(merge="HM-1346497", colour_name="Koyu kırmızı/Puantiyeli", size="L", type_id=1):
    attrs = [{"id": 8292, "values": [{"value": merge}]}, {"id": 10096, "values": [{"dictionary_value_id": 3}]},
             {"id": 4295, "values": [{"dictionary_value_id": 77}]}]
    attrs += va.colour_name_attribute(colour_name) + va.maker_size_attribute(size)
    return {"offer_id": "x", "type_id": type_id, "attributes": attrs}


def test_variant_key_and_find_clash():
    assert va.variant_key(_item()) == ("HM-1346497", 1, 3, "Koyu kırmızı/Puantiyeli", 77, "L")
    seen = va.keys_for([_item()])
    assert va.find_clash([_item()], seen)
    assert not va.find_clash([_item(colour_name="Siyah")], seen)
    assert not va.find_clash([_item(size="XL")], seen)
    assert not va.find_clash([_item(merge="HM-9999999")], seen)
    assert va.find_clash([_item(), _item()], set())                           # repeats inside one product
    assert not va.find_clash([{"offer_id": "a"}, {"offer_id": "b"}], set())   # no 8292 -> never a clash


# --- M&S build_ozon_item -----------------------------------------------------------------------

@pytest.fixture
def ms_stubs(monkeypatch):
    monkeypatch.setattr(up, "map_size_to_ozon", lambda lbl: (111, "48", None))
    monkeypatch.setattr(up, "map_size_to_eu", lambda lbl: ("42", None))
    monkeypatch.setattr(up, "map_color_to_ozon", lambda c: (222, "green", None))
    monkeypatch.setattr(up, "log_mapping_decision", lambda *a, **k: None)
    monkeypatch.setattr(up, "resolve_gender", lambda url: 333)
    # real runs never reach build_sku with an unmapped colour; the stubbed colour map does
    monkeypatch.setattr(up, "build_sku", lambda art, color, size: f"MS-{art}-X-{size}")
    monkeypatch.setattr(up, "get_translation", lambda art: {
        "name": "Платье", "description": "Описание", "care_text": "Уход", "material_composition": "Хлопок",
        "hashtags": "#a #b"})


def _row(**kw):
    row = {"ms_article_code": "T42001234", "stock_count": 3, "name": "Midi Elbise", "size_label": "42 (UK 14REG)",
           "color": "DARK GREEN MIX", "price": 1000.0, "image_urls": "https://a/1.jpg|https://a/2.jpg",
           "url": "https://www.marksandspencer.com.tr/x"}
    row.update(kw)
    return row


def _attrs(item):
    return {a["id"]: a["values"][0] for a in item["attributes"]}


def test_ms_item_carries_colour_name_and_maker_size(ms_stubs):
    item, _ = up.build_ozon_item(_row())
    attrs = _attrs(item)
    assert attrs[10097] == {"value": "DARK GREEN MIX"}
    assert attrs[9533] == {"value": "42 (UK 14REG)"}
    assert attrs[8292] == {"value": "mands-T42001234"}


@pytest.mark.parametrize("empty", ["", float("nan"), None])
def test_ms_item_without_source_text_has_neither(ms_stubs, empty):
    full, _ = up.build_ozon_item(_row())
    item, _ = up.build_ozon_item(_row(color=empty, size_label=empty))
    assert 10097 not in _attrs(item) and 9533 not in _attrs(item)
    # the rest of the item is unchanged
    strip = lambda it: {k: v for k, v in it.items() if k != "attributes"}  # noqa: E731
    assert strip(item) == strip(full)
    assert item["attributes"] == [a for a in full["attributes"] if a["id"] not in (10097, 9533)]


# --- H&M: run-level clash check ----------------------------------------------------------------

@pytest.fixture
def hm_real_build(monkeypatch):
    sizes = {str(n): 1000 + n for n in range(32, 66, 2)}
    sizes["universal"] = 35646
    monkeypatch.setattr(hm_catalog, "_load_size_dict", lambda: sizes)
    monkeypatch.setattr(hm_catalog, "_load_color_dict", lambda: {"red": 3, "black": 1})
    monkeypatch.setattr(rnp, "translate", lambda *a, **k: (
        {"name": "Платье", "description": "Описание", "care_text": "Уход", "material_composition": "Хлопок",
         "hashtags": "#a"}, None))
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")
    monkeypatch.setattr(up, "find_existing_offer_ids", lambda ids: set())
    monkeypatch.setattr(up, "package_dimensions", lambda title: {"weight": 1, "depth": 1, "width": 1, "height": 1})


def _hm_product(article, colour):
    hit = {"articleCode": article, "title": "Lastik Örgülü Elbise", "category": "ladies_dresses",
           "productColor": {"colorName": colour}, "prices": [{"price": 1000}],
           "sizes": [{"name": "L", "stock": 2}]}
    return {"rec": hm_catalog.summarize_hit(hit), "detail": {"variation": {"images": [{"baseUrl": "https://i/a.jpg"}]}}}


def _remaining(n):
    return {"total": n, "plan_total": n}


def test_same_colour_text_and_size_is_a_clash(hm_real_build):
    # two articles of one product (same 7-digit 8292), same colour text and size
    found = {"Dress": [_hm_product("1346497012", "Kırmızı"), _hm_product("1346497013", "Kırmızı")]}
    report = {}
    chosen, spares = rnp.pick_and_build({}, found, {("H&M", "Dress"): 10}, set(), _remaining(10), False, report)
    ids = [it["offer_id"] for e in chosen + spares for it in e[2]]
    assert ids == ["HM-1346497012-L"]
    assert report["skipped_at_build"]["variant clash with an item already built in this run"] == 1


def test_different_colour_text_passes(hm_real_build):
    found = {"Dress": [_hm_product("1346497012", "Kırmızı"), _hm_product("1346497013", "Kırmızı/Puantiyeli")]}
    report = {}
    chosen, spares = rnp.pick_and_build({}, found, {("H&M", "Dress"): 10}, set(), _remaining(10), False, report)
    ids = sorted(it["offer_id"] for e in chosen + spares for it in e[2])
    assert ids == ["HM-1346497012-L", "HM-1346497013-L"]
    assert "variant clash with an item already built in this run" not in report["skipped_at_build"]


def test_preload_has_variant_aspects():
    assert "variant_aspects" in rnp.PRELOAD
    for name in rnp.PRELOAD:
        assert importlib.util.find_spec(name) is not None
