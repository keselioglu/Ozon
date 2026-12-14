"""content_facts (task #396): the M&S page facts normalized for the description / label writers. Pure, offline."""
import json
from pathlib import Path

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
