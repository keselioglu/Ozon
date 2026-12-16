"""Offline tests for hm_catalog.py (H&M -> Ozon mapping) -- Ozon dictionaries are stubbed."""
import pytest

import hm_catalog as hc
from ozon_mapping import TYPE_ID_DRESS, TYPE_ID_SOCKS


@pytest.fixture(autouse=True)
def dicts(monkeypatch):
    sizes = {str(n): 1000 + n for n in range(32, 66, 2)}
    sizes["universal"] = 35646
    monkeypatch.setattr(hc, "_load_size_dict", lambda: sizes)
    monkeypatch.setattr(hc, "_load_color_dict", lambda: {"black": 1, "dark grey": 2, "red": 3, "dark brown": 4})


def test_colour_strips_patterns_and_takes_base():
    assert hc.hm_color("Siyah") == "black"
    assert hc.hm_color("Koyu gri kırçıllı") == "dark grey"
    assert hc.hm_color("Kırmızı/Desenli") == "red"
    assert hc.hm_color("Koyu kahverengi/Leopar desenli") == "dark brown"
    assert hc.hm_color("Gri-bej") is None          # compound -> skip, don't guess
    assert hc.hm_color("Leopar desenli") is None   # pattern only
    assert hc.hm_color(None) is None


def test_sizes_letter_numeric_socks():
    assert hc.ru_size("XS") == (1042, "42", "XS")
    assert hc.ru_size("M") == (1046, "46", "M")
    assert hc.ru_size("36") == (1042, "42", "36")   # EU 36 -> RU 42, same chart as M&S
    assert hc.ru_size("35") == (None, None, None)   # odd EU -> skip
    assert hc.ru_size("32B") == (None, None, None)  # bra size -> skip
    assert hc.ru_size("M/L") == (None, None, None)
    assert hc.ru_size("37-39", is_socks=True) == (35646, "universal", "3739")


def test_classify_and_tights_excluded():
    assert hc.classify("Lastik Örgülü Elbise")[1] == TYPE_ID_DRESS
    assert hc.classify("5'li Paket Çorap")[1] == TYPE_ID_SOCKS
    assert hc.classify("20 Denye Külotlu Çorap") == (200001517, 93100)   # 2026-12-15: Ozon's Pantyhose type
    assert hc.classify("Sütyen") == (200001517, 93065)                   # ... and Bra
    assert hc.classify("Deri Çanta") == (None, None)                     # a bag is not clothing: still skipped
    assert hc.classify("Takım Elbise") == (None, None)                   # a men's suit is not a dress or a set
    assert hc.classify("Kapüşonlu Sweatshirt")[1] == 93253               # was listed as a T-Shirt until 12-15
    assert hc.classify("Jean Şort")[1] == 93272 and hc.classify("Slim Jean")[1] == 93080
    assert hc.classify("Drapeli Tişört Elbise")[1] == TYPE_ID_DRESS  # a t-shirt DRESS is a dress


@pytest.mark.parametrize("title,expected", [
    ("Saten Slip Etek", "Skirt"), ("MAMA Dantel Şeritli Slip Etek", "Skirt"),
    ("Kloş Etekli Midi Elbise", "Dress"), ("Sweatshirt Elbise", "Dress"),
    ("Etek Ucu Balon Kesimli Ceket", "Jacket"), ("Etek Ucu Balon Kesimli Üst", "Top"),
    ("Bluzon Ceket", "Jacket"), ("Saten Bluz", "Blouse"),
    ("Pijama Üstü", "Pajama"), ("Atletli Pijama Takımı", "Pajama"),
    ("3'lü Hipster Külot", "Underwear Set"), ("Brazilian Külot", "Underwear"), ("Slip Elbise", "Dress"),
    ("Pantolon Çorabı", "Socks"), ("Takım Elbise Ceketi", "Jacket"), ("Triko Tişört", "T-Shirt"),
])
def test_last_garment_word_wins(title, expected):
    from daily_plan import CATEGORY_LABELS
    assert CATEGORY_LABELS.get(hc.classify(title)[1]) == expected


def test_tights_skipped_for_ms_too():
    from ozon_mapping import resolve_category_and_type
    assert resolve_category_and_type("3'lü 15 Denye Külotlu Çorap Seti", True) == (200001517, 93100)


def _hit(**kw):
    h = {"articleCode": "1375249001", "title": "Lastik Örgülü Elbise", "category": "ladies_dresses",
         "productColor": {"colorName": "Siyah"}, "prices": [{"price": 2299}],
         "sizes": [{"name": "XS", "stock": 2}, {"name": "S", "stock": 1}, {"name": "M", "stock": 0},
                   {"name": "32B", "stock": 2}]}
    h.update(kw)
    return h


def test_summarize_and_skip_rules():
    rec = hc.summarize_hit(_hit())
    assert rec["ozon_color"] == "black" and rec["type_id"] == TYPE_ID_DRESS and rec["price_try"] == 2299
    sell = hc.sellable_sizes(rec)
    assert [(s["token"], s["stock"]) for s in sell] == [("XS", 2), ("S", 1)]  # 2 -> 2, 1 -> 1, 0 dropped
    assert hc.skip_reason(rec, set()) is None
    assert hc.skip_reason(rec, {"1375249001"}) == "already on Ozon"
    assert hc.skip_reason(hc.summarize_hit(_hit(productColor={"colorName": "Gri-bej"})), set()) == "colour not mapped"
    assert hc.skip_reason(hc.summarize_hit(_hit(title="Deri Çanta")), set()) == "category not mapped"
    assert hc.skip_reason(hc.summarize_hit(_hit(sizes=[{"name": "XS", "stock": 0}])), set()) == "no in-stock mappable size"


def test_build_items_offer_ids_and_attributes():
    rec = hc.summarize_hit(_hit())
    detail = {"variation": {"images": [{"baseUrl": "https://image.hm.com/a.jpg"}, {"baseUrl": "https://image.hm.com/a.jpg"},
                                       {"baseUrl": "//bad"}]}}
    tr = {"name": "Платье", "description": "Описание", "care_text": "Уход", "material_composition": "Состав: хлопок",
          "hashtags": "#a #b #c #d #e", "material_id": None}
    items = hc.build_items(rec, detail, tr, 0.083, {"weight": 100, "depth": 15, "width": 12, "height": 2})
    assert [i["offer_id"] for i in items] == ["HM-1375249001-XS", "HM-1375249001-S"]
    it = items[0]
    assert it["name"] == "H&M Платье" and it["price"] == str(round(2299 * 0.083, 2))
    assert it["images"] == ["https://image.hm.com/a.jpg"] and it["_stock"] == 2
    attrs = {a["id"]: a["values"][0] for a in it["attributes"]}
    assert attrs[31] == {"dictionary_value_id": hc.BRAND_HM_ID}
    assert attrs[8292] == {"value": "HM-1375249"}
    assert hc.build_items(rec, {"variation": {"images": []}}, tr, 0.083, {"weight": 1, "depth": 1, "width": 1, "height": 1}) == []
    # task #223: colour name (10097) / maker size (9533) = the H&M text as written
    assert attrs[10097] == {"value": "Siyah"} and attrs[9533] == {"value": "XS"}


def test_build_items_colour_name_and_maker_size(monkeypatch):
    # task #223, acceptance (2): full H&M colour text in 10097, size name in 9533, 8292 unchanged
    rec = hc.summarize_hit(_hit(articleCode="1346497012", productColor={"colorName": "Koyu kırmızı/Puantiyeli"},
                                sizes=[{"name": "L", "stock": 2}]))
    assert rec["ozon_color"] == "deep red"
    monkeypatch.setattr(hc, "_load_color_dict", lambda: {"deep red": 5})
    detail = {"variation": {"images": [{"baseUrl": "https://image.hm.com/a.jpg"}]}}
    tr = {"name": "Платье", "description": "Описание", "care_text": "Уход", "material_composition": "Хлопок",
          "hashtags": "#a"}
    items = hc.build_items(rec, detail, tr, 0.083, {"weight": 100, "depth": 15, "width": 12, "height": 2})
    assert [i["offer_id"] for i in items] == ["HM-1346497012-L"]
    attrs = {a["id"]: a for a in items[0]["attributes"]}
    assert attrs[10097] == {"id": 10097, "complex_id": 0, "values": [{"value": "Koyu kırmızı/Puantiyeli"}]}
    assert attrs[9533]["values"] == [{"value": "L"}]
    assert attrs[8292]["values"] == [{"value": "HM-1346497"}]


# --- task #398: the H&M product attributes reach auto_translate ------------------------------------------------

def _stored_detail(article="1351001001"):
    """The stored H&M fixture as hm_site.HMBrowser.product() returns it: {details, variation}."""
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parent / "fixtures" / "hm_variation_1351001001.json"
    d = json.loads(path.read_text(encoding="utf-8"))["productArticleDetails"]
    return {"details": d, "variation": d["variations"][article]}


def test_specs_for_translation_adds_the_attributes_never_the_measurements():
    import json
    specs = json.loads(hc.specs_for_translation(_stored_detail()))
    attrs = specs["Özellikler"]
    assert attrs["fits"] == "Regular fit" and attrs["garmentLength"] == "Normal uzunluk"
    assert attrs["sleeveLength"] == "Kısa kol" and attrs["neckLineStyle"] == "Bisiklet yaka"
    assert attrs["weight"] == "Orta kalınlıkta kumaş"
    for key in ("measurement", "modelHeightGarmentSize", "detailedDescriptions"):
        assert key not in attrs
    text = hc.specs_for_translation(_stored_detail())
    for left_out in ("62 cm", "Göğüs", "175 cm", "Mankenin", "Oversize"):
        assert left_out not in text
    # the other keys are unchanged
    v = _stored_detail()["variation"]
    assert {k: specs[k] for k in ("Açıklama", "Materyal", "Bakım", "Renk", "Marka")} == {
        "Açıklama": v["description"], "Materyal": "Pamuk %100",
        "Bakım": "Makinede 40°C'de yıkayın; Ters çevirerek ütüleyin; Kuru temizleme yapılabilir",
        "Renk": "Siyah", "Marka": "H&M"}


def test_specs_for_translation_falls_back_to_the_product_attributes():
    import json
    detail = _stored_detail("1351001002")          # no productAttributes of its own: the product's list form
    detail["variation"] = dict(detail["variation"], compositions=["Pamuk %95", "Elastan %5"])
    attrs = json.loads(hc.specs_for_translation(detail))["Özellikler"]
    assert attrs == {"fits": "Regular fit", "sleeveLength": "Kısa kol", "neckLineStyle": "Bisiklet yaka",
                     "weight": "Orta kalınlıkta"}
    assert "measurement" not in attrs
    # no attributes anywhere (or no details at all): an empty dict, the rest as before
    specs = json.loads(hc.specs_for_translation({"variation": {"name": "Siyah"}}))
    assert specs["Özellikler"] == {} and specs["Renk"] == "Siyah" and specs["Materyal"] == ""
