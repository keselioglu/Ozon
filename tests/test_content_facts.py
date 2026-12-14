"""content_facts (task #396): the M&S page facts normalized for the description / label writers; task #397: the
H&M side (synthetic fixture tests/fixtures/hm_variation_1351001001.json, never read from H&M). Pure, offline."""
import json
from pathlib import Path

import pytest

import content_facts as cf

ROOT = Path(__file__).resolve().parent.parent

JUMPER_SPECS = {
    "Renk": "DARK AUBERGINE", "Materyal": "Yün", "Desen": "Solid", "Cinsiyet": "kadin", "Kol Boyu": "Uzun Kollu",
    cf.MS_DESC_KEY: "Bu kazak tamamen merinos yününden yapılmıştır, crew yaka ve ribana detayına sahiptir.",
    cf.MS_DETAILS_KEY: ["Normal kesim", "Bisiklet yaka", "Uzun kollu", "Fitilli kenar detayları", "Saf merino yünü"],
    cf.MS_COMPOSITION_KEY: "%100 merino kuzu yünü",
    cf.MS_CARE_KEY: ["40°C'de yıkayınız", "Orta sıcaklıkta kurutma makinesinde kurutunuz",
                     "Düşük sıcaklıkta ütüleyiniz", "Profesyonel kuru temizleme yapılabilir."],
}


def test_key_names():
    assert cf.MS_DESC_KEY == "Ürün Açıklaması"
    assert cf.MS_DETAILS_KEY == "Ürün Detayı"
    assert cf.MS_COMPOSITION_KEY == "Kumaş İçeriği"
    assert cf.MS_CARE_KEY == "Bakım Talimatları"


def test_ms_facts_from_specs_dict_and_json_text():
    facts = cf.ms_facts_from_specs(JUMPER_SPECS)
    assert facts == {
        "colour": "DARK AUBERGINE",
        "description": JUMPER_SPECS[cf.MS_DESC_KEY],
        "details": JUMPER_SPECS[cf.MS_DETAILS_KEY],
        "composition": "%100 merino kuzu yünü",
        "care": JUMPER_SPECS[cf.MS_CARE_KEY],
        "other": {"Materyal": "Yün", "Desen": "Solid", "Cinsiyet": "kadin", "Kol Boyu": "Uzun Kollu"},
    }
    assert cf.ms_facts_from_specs(json.dumps(JUMPER_SPECS, ensure_ascii=False)) == facts
    assert cf.has_source_facts(facts)
    assert cf.describe_facts(facts) == "description, 5 detail line(s), composition, 4 care line(s)"


def test_measurement_lines_are_dropped_and_caps_apply():
    specs = {cf.MS_DETAILS_KEY: ["Boy: 65 cm (beden 12)", "Normal kesim", "Kemer 3mm", "Uzunluk 70 см"]
                                + [f"detay {i}" for i in range(40)],
             cf.MS_DESC_KEY: "x" * 5000}
    facts = cf.ms_facts_from_specs(specs)
    assert "Normal kesim" in facts["details"]
    assert not any("cm" in d or "mm" in d or "см" in d for d in facts["details"])
    assert len(facts["details"]) <= cf.MAX_ITEMS
    assert len(facts["description"]) == cf.MAX_STR


def test_json_ld_props_alone_are_not_source_facts():
    thin = cf.ms_facts_from_specs({"Renk": "GREY", "Materyal": "Synthetic", "Desen": "Solid", "Cinsiyet": "kadin"})
    assert thin["other"] == {"Materyal": "Synthetic", "Desen": "Solid", "Cinsiyet": "kadin"}
    assert thin["colour"] == "GREY"
    assert not cf.has_source_facts(thin)
    assert cf.describe_facts(thin) == "none"
    # composition / care alone don't count either: the paragraph or the detail lines must be there
    assert not cf.has_source_facts(cf.ms_facts_from_specs({cf.MS_COMPOSITION_KEY: "%100 pamuk"}))
    assert cf.has_source_facts(cf.ms_facts_from_specs({cf.MS_DETAILS_KEY: ["Normal kesim"]}))
    assert cf.has_source_facts(cf.ms_facts_from_specs({cf.MS_DESC_KEY: "Bir ceket."}))


def test_loaders_never_raise():
    for bad in (None, "", "not json", "[1, 2]", 42, ["x"], {"Renk": None, cf.MS_DETAILS_KEY: "tek satır",
                                                             cf.MS_CARE_KEY: [None, 3, {"a": 1}],
                                                             cf.MS_DESC_KEY: float("nan")}):
        facts = cf.ms_facts_from_specs(bad)
        assert set(facts) == {"colour", "description", "details", "composition", "care", "other"}
    odd = cf.ms_facts_from_specs({cf.MS_DETAILS_KEY: "tek satır", cf.MS_CARE_KEY: [None, 3, {"a": 1}]})
    assert odd["details"] == ["tek satır"] and odd["care"] == ["3"]
    assert cf.has_source_facts(None) is False and cf.describe_facts(None) == "none"
    assert cf.merge_facts(None, None) == cf.empty_facts()


def test_merge_facts_page_wins_over_csv():
    csv = cf.ms_facts_from_specs({"Renk": "GREY", "Materyal": "Synthetic"})
    page = cf.ms_facts_from_specs({cf.MS_DESC_KEY: "Bir ceket.", "Desen": "Solid"})
    merged = cf.merge_facts(csv, page)
    assert merged["colour"] == "GREY" and merged["description"] == "Bir ceket."
    assert merged["other"] == {"Materyal": "Synthetic", "Desen": "Solid"}


def test_percentages_both_forms_and_decimals():
    assert cf.percentages("%64 polyester, %30 viskon ve %6 elastan (aksesuarlar hariç) Astarlama - %100 polyester") \
        == [6, 30, 64, 100]
    assert cf.percentages("Состав: полиэстер 64%, вискоза 30%, эластан 6%; подкладка: полиэстер 100%") == [6, 30, 64, 100]
    assert cf.percentages("хлопок 95,5%, эластан 4.5 %") == [4.5, 95.5]
    assert cf.percentages("% 12 и 7 %") == [7, 12]
    assert cf.percentages("без процентов 40°C") == []
    assert cf.percentages(None) == [] and cf.percentages(5) == []


def test_no_network_imports():
    src = (ROOT / "content_facts.py").read_text(encoding="utf-8")
    for name in ("requests", "ozon_client", "crawler", "cloudscraper", "urllib", "subprocess", "anthropic"):
        assert f"import {name}" not in src and f"from {name}" not in src, name


# --- task #397: H&M facts (synthetic fixture: the real productAttributes shape has not been seen) ---------

HM_FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "hm_variation_1351001001.json").read_text(encoding="utf-8"))
HM_DETAILS = HM_FIXTURE["productArticleDetails"]
LEFT_OUT = ("measurement", "modelHeightGarmentSize", "detailedDescriptions")


def test_hm_constants():
    assert cf.HM_FACTS_FILE == "hm_product_facts.json" and cf.FACTS_KEEP_DAYS == 30
    assert cf.HM_ATTR_KEYS == ("fits", "garmentLength", "sleeveLength", "neckLineStyle", "waistRise",
                               "clothingStyle", "weight", "materials")
    assert cf.HM_ATTR_SKIP == ("detailedDescriptions", "modelHeightGarmentSize", "measurement")


def test_hm_fixture_attributes_include_the_whitelist_and_leave_out_the_rest():
    v = HM_DETAILS["variations"]["1351001001"]
    attrs = cf.hm_attribute_facts(v["productAttributes"])
    for key in ("fits", "garmentLength", "sleeveLength", "neckLineStyle", "weight"):
        assert attrs.get(key), key
    assert attrs == {"fits": "Regular fit", "garmentLength": "Normal uzunluk", "sleeveLength": "Kısa kol",
                     "neckLineStyle": "Bisiklet yaka", "clothingStyle": "Basic; Casual",
                     "weight": "Orta kalınlıkta kumaş"}
    facts = cf.hm_facts_from_variation(v, HM_DETAILS)
    assert facts["attributes"] == attrs
    text = json.dumps(facts, ensure_ascii=False)
    for word in LEFT_OUT + ("62 cm", "Göğüs", "175", "Oversize"):   # no measurement, model height, details
        assert word not in text, word
    assert facts["description"] == ("Yumuşak pamuklu jarseden, bisiklet yakalı ve kısa kollu tişört. "
                                    "Normal kesim, düz kalıp.")                      # tags stripped
    assert facts["composition"] == ["Pamuk %100"] and cf.percentages(facts["composition"][0]) == [100]
    assert facts["care"] == ["Makinede 40°C'de yıkayın", "Ters çevirerek ütüleyin", "Kuru temizleme yapılabilir"]
    assert facts["colour"] == "Siyah"
    assert set(facts) == {"description", "composition", "care", "colour", "attributes"}
    assert cf.has_source_facts(facts)
    assert cf.describe_facts(facts) == "description, composition, 3 care line(s), 6 attribute(s)"


def test_hm_fixture_without_own_attributes_uses_the_products_list_form():
    v = HM_DETAILS["variations"]["1351001002"]
    facts = cf.hm_facts_from_variation(v, HM_DETAILS)
    assert facts["attributes"] == {"fits": "Regular fit", "sleeveLength": "Kısa kol",
                                   "neckLineStyle": "Bisiklet yaka", "weight": "Orta kalınlıkta"}
    assert "64 cm" not in json.dumps(facts, ensure_ascii=False)                   # the measurement item
    assert facts["description"] == HM_DETAILS["description"]                     # empty -> the product's
    assert facts["composition"] == ["Kumaş: Pamuk %95; Elastan %5"]
    assert cf.percentages(facts["composition"][0]) == [5, 95]
    assert facts["colour"] == "Beyaz"
    assert cf.hm_facts_from_variation(v)["attributes"] == {}                     # no details given


@pytest.mark.parametrize("shape", [
    {"fits": "Slim fit", "weight": 3},                                           # keys at the top
    {"a": {"b": {"fits": "Slim fit", "weight": 3}}},                             # nested 2 levels
    {"a": {"b": {"c": {"fits": "Slim fit", "weight": 3}}}},                      # nested 3 levels
    [{"key": "fits", "values": ["Slim fit"]}, {"id": "weight", "value": 3}],     # list of items
    {"values": [{"name": "fits", "value": {"title": "Slim fit"}}, {"code": "weight", "values": [3]}]},
    {"Fits": "Slim fit", "WEIGHT": "3"},                                         # any case
])
def test_hm_attribute_shapes(shape):
    assert cf.hm_attribute_facts(shape) == {"fits": "Slim fit", "weight": "3"}


def test_hm_attribute_values_to_text_and_limits():
    attrs = cf.hm_attribute_facts({
        "fits": ["Slim fit", "", None, "Slim fit", "<i>Bel oturan</i>"],          # joined, empties dropped
        "garmentLength": {"text": "Uzun"}, "sleeveLength": {"title": "Uzun kol"}, "neckLineStyle": {"name": "V yaka"},
        "waistRise": {"values": {"value": "Yüksek bel"}}, "clothingStyle": "x" * 500,
        "weight": "   ", "materials": [{"name": "Pamuk", "percentage": 60}, {"name": "Polyester", "amount": "40%"}],
    })
    assert attrs == {"fits": "Slim fit; Bel oturan", "garmentLength": "Uzun", "sleeveLength": "Uzun kol",
                     "neckLineStyle": "V yaka", "waistRise": "Yüksek bel", "clothingStyle": "x" * 300,
                     "materials": "Pamuk %60; Polyester %40"}


def test_hm_attributes_never_descend_into_the_skipped_keys():
    pa = {"measurement": {"fits": "from measurement"}, "modelHeightGarmentSize": [{"key": "fits", "value": "m"}],
          "detailedDescriptions": {"weight": "d"},
          "list": [{"key": "measurement", "values": [{"key": "fits", "value": "x"}]},
                   {"name": "detailedDescriptions", "value": {"weight": "y"}}]}
    assert cf.hm_attribute_facts(pa) == {}
    assert cf.hm_attribute_facts({"a": {"b": {"c": {"d": {"fits": "too deep"}}}}}) == {}
    # the first non-empty value of a key wins, shallow before deep
    assert cf.hm_attribute_facts({"x": {"fits": "deep"}, "fits": ""}) == {"fits": "deep"}
    assert cf.hm_attribute_facts({"fits": "top", "x": {"fits": "deep"}}) == {"fits": "top"}


def test_hm_has_source_facts_and_loaders_never_raise():
    assert cf.has_source_facts({"description": "Bir tişört."})
    assert cf.has_source_facts({"attributes": {"fits": "Slim fit"}})
    assert not cf.has_source_facts({"composition": ["Pamuk %100"], "care": ["40°C"], "colour": "Siyah"})
    assert not cf.has_source_facts(cf.empty_hm_facts())
    for bad in (None, "", 42, ["x"], {"productAttributes": "text"}, {"compositions": {"a": 1}, "name": 5},
                {"description": float("nan"), "careInstructions": [None, {"x": 1}]}):
        facts = cf.hm_facts_from_variation(bad, bad)
        assert set(facts) == {"description", "composition", "care", "colour", "attributes"}
        assert isinstance(cf.hm_attribute_facts(bad), dict)
    assert cf.hm_attribute_facts(None) == {} and cf.hm_attribute_raw("x") == {}


def test_hm_content_text_material_carries_the_attributes():
    import content_text as ct
    facts = cf.hm_facts_from_variation(HM_DETAILS["variations"]["1351001001"], HM_DETAILS)
    material = ct.annotation_material("Футболка", None, facts, colour="Siyah / черный")
    assert material["source attributes"]["fits"] == "Regular fit"
    assert material["source composition"] == ["Pamuk %100"] and len(material["source care"]) == 3
    assert "material" not in material and "care" not in material      # the H&M label is the source
    # M&S facts have no attributes: their material is unchanged
    assert "source attributes" not in ct.annotation_material("Свитер", None, cf.ms_facts_from_specs(JUMPER_SPECS))
