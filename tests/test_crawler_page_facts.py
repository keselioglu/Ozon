"""crawler.extract_page_facts / extract_product (task #396): the M&S page texts (description paragraph, detail
lines, composition, care) join specs_json. The fixtures are the two real M&S pages fetched once on 2026-12-14
(tests/fixtures/ms_page_*.html, trimmed to what extract_product reads); a fake scraper serves them, no network."""
import json
import re
from pathlib import Path

import pytest

import content_facts as cf
import crawler

FIXTURES = Path(__file__).resolve().parent / "fixtures"
JACKET = "ms_page_T59003241J.html"
JUMPER = "ms_page_T38007089.html"


def _html(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class _Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


class _FakeScraper:
    def __init__(self, html):
        self.html = html
        self.urls = []

    def get(self, url, timeout=20):
        self.urls.append(url)
        return _Resp(self.html)


def _rows(monkeypatch, html, url="https://www.marksandspencer.com.tr/x-10000001435196/"):
    monkeypatch.setattr(crawler, "scraper", _FakeScraper(html))
    return crawler.extract_product(url)


def _strip_page_blocks(html):
    """The page as it looked to the crawler before task #396 mattered: no pz-expandable, no description div."""
    html = re.sub(r"<pz-expandable\b.*?</pz-expandable>", "", html, flags=re.S)
    return re.sub(r'<div class="product-info__description">.*?</div>', "", html, flags=re.S)


def _json_ld_specs(html):
    product = crawler.find_product_jsonld(html)
    specs = {}
    for prop in product.get("additionalProperty", []) or []:
        if prop.get("name"):
            specs[prop["name"]] = prop.get("value", prop.get("unitText"))
    return json.dumps(specs, ensure_ascii=False)


def test_jacket_page_facts(monkeypatch):
    rows = _rows(monkeypatch, _html(JACKET))
    assert rows and rows[0]["ms_article_code"] == "T59003241J" and rows[0]["color"] == "GREY"
    specs = json.loads(rows[0]["specs_json"])
    # the JSON-LD properties are kept as they were
    assert {k: specs[k] for k in ("Renk", "Materyal", "Desen", "Cinsiyet")} == {
        "Renk": "GREY", "Materyal": "Synthetic", "Desen": "Solid", "Cinsiyet": "kadin"}
    assert specs[cf.MS_DESC_KEY].startswith("Bu sofistike yakasız ceket, hoş bir kum saati silueti")
    assert specs[cf.MS_DESC_KEY].endswith("pürüzsüz bir his için astarlıdır.")
    assert "%64 polyester, %30 viskon ve %6 elastan" in specs[cf.MS_COMPOSITION_KEY]
    assert specs[cf.MS_COMPOSITION_KEY] == ("%64 polyester, %30 viskon ve %6 elastan (aksesuarlar hariç) "
                                            "Astarlama - %100 polyester")
    # the jacket page's "Ürün Detayı" has no bullet lines (only "<name> - <sku>" and the composition)
    assert cf.MS_DETAILS_KEY not in specs and cf.MS_CARE_KEY not in specs
    assert not any("10000001435191" in str(v) for v in specs.values())   # the "<name> - <sku>" line is skipped
    facts = cf.ms_facts_from_specs(specs)
    assert cf.has_source_facts(facts) and cf.percentages(facts["composition"]) == [6, 30, 64, 100]


def test_jumper_page_facts(monkeypatch):
    rows = _rows(monkeypatch, _html(JUMPER))
    assert rows[0]["ms_article_code"] == "T38007089" and len(rows) == 5
    specs = json.loads(rows[0]["specs_json"])
    assert specs["Kol Boyu"] == "Uzun Kollu"
    assert specs[cf.MS_DESC_KEY].startswith("Bu kazak tamamen merinos yününden yapılmıştır")
    assert "&amp;" not in specs[cf.MS_DESC_KEY] and "M&S" in specs[cf.MS_DESC_KEY]   # unescaped
    assert specs[cf.MS_DETAILS_KEY] == ["Normal kesim", "Bisiklet yaka", "Uzun kollu", "Fitilli kenar detayları",
                                        "Saf merino yünü"]
    assert specs[cf.MS_COMPOSITION_KEY] == "%100 merino kuzu yünü"
    assert specs[cf.MS_CARE_KEY] == ["40°C'de yıkayınız", "Orta sıcaklıkta kurutma makinesinde kurutunuz",
                                     "Düşük sıcaklıkta ütüleyiniz", "Profesyonel kuru temizleme yapılabilir."]
    # every size row carries the same specs_json; the other columns are unchanged
    assert {r["specs_json"] for r in rows} == {rows[0]["specs_json"]}
    assert [r["size_label"] for r in rows] == ["XS (UK XS)", "S (UK S)", "M (UK M)", "L (UK L)", "XL (UK XL)"]


@pytest.mark.parametrize("name", [JACKET, JUMPER])
def test_page_without_the_blocks_gives_the_old_specs_json(monkeypatch, name):
    html = _strip_page_blocks(_html(name))
    assert "<pz-expandable" not in html and "product-info__description\"" not in html
    assert crawler.extract_page_facts(html) == {}
    rows = _rows(monkeypatch, html)
    assert rows[0]["specs_json"] == _json_ld_specs(html)          # byte for byte the JSON-LD-only output
    full = _rows(monkeypatch, _html(name))
    # only specs_json differs from the full page's rows
    for a, b in zip(rows, full):
        assert {k: v for k, v in a.items() if k != "specs_json"} == {k: v for k, v in b.items() if k != "specs_json"}


def test_description_div_is_used_when_the_block_is_missing():
    html = re.sub(r'<pz-expandable title="Ürün Açıklaması".*?</pz-expandable>', "", _html(JACKET), flags=re.S)
    facts = crawler.extract_page_facts(html)
    assert facts[cf.MS_DESC_KEY].startswith("Bu sofistike yakasız ceket")
    assert cf.MS_COMPOSITION_KEY in facts


def test_li_bullets_and_care_words():
    html = ('<pz-expandable title="&Uuml;r&uuml;n Detay&#305;" scrollable><div class="product-info__expands-box">'
            "<ul><li>Rahat kesim</li><li>Boy: 65 cm</li></ul></div>"
            '<div class="product-info__expands-box"><p>Elbise - 10000001111111</p></div>'
            "<div><p>Hassas yıkama, ağartmayınız</p></div>"
            "<div><p>%95 pamuk,<br>%5 elastan</p></div><div><p>Ters çevirerek</p></div></pz-expandable>")
    facts = crawler.extract_page_facts(html)
    assert facts[cf.MS_DETAILS_KEY] == ["Rahat kesim", "Boy: 65 cm"]       # raw; content_facts drops the cm line
    assert facts[cf.MS_COMPOSITION_KEY] == "%95 pamuk, %5 elastan"
    assert facts[cf.MS_CARE_KEY] == ["Hassas yıkama, ağartmayınız", "Ters çevirerek"]
    assert cf.ms_facts_from_specs(facts)["details"] == ["Rahat kesim"]


@pytest.mark.parametrize("html", [
    None, "", 42, "<pz-expandable", "<pz-expandable title='Ürün Detayı'><p>%5 x",      # unclosed
    "<pz-expandable title=\"Ürün Açıklaması\"></pz-expandable>",                     # empty block
    "<pz-expandable title=\"Ürün Detayı\"><<<>>></pz-expandable>",
    "<div class=\"product-info__description\">" + "<p>" * 500,
    "<pz-expandable title=\"Ürün Detayı\">" + "<br>" * 2000 + "</pz-expandable>",
])
def test_malformed_blocks_never_raise(html):
    facts = crawler.extract_page_facts(html)
    assert isinstance(facts, dict)
    json.dumps(facts, ensure_ascii=False)


def test_a_parse_error_leaves_specs_as_before(monkeypatch):
    html = _html(JUMPER)
    monkeypatch.setattr(crawler, "extract_page_facts", lambda h: (_ for _ in ()).throw(RuntimeError("boom")))
    rows = _rows(monkeypatch, html)
    assert rows[0]["specs_json"] == _json_ld_specs(html)
    monkeypatch.setattr(crawler, "extract_page_facts", lambda h: {"Renk": "OTHER", cf.MS_DESC_KEY: "Bir kazak."})
    specs = json.loads(_rows(monkeypatch, html)[0]["specs_json"])
    assert specs["Renk"] == "DARK AUBERGINE" and specs[cf.MS_DESC_KEY] == "Bir kazak."   # existing keys win


def test_fixtures_are_trimmed_but_complete():
    for name, code in ((JACKET, "T59003241J"), (JUMPER, "T38007089")):
        html = _html(name)
        assert len(html.encode("utf-8")) < 300_000
        assert crawler.extract_ms_article_code(html) == (code, "unique_product_id")
        assert crawler.find_product_jsonld(html) is not None
        assert crawler.extract_size_variants(html)
        assert html.count("<pz-expandable") >= 2
