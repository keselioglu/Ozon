"""Offline tests (task #343): the M&S article code falls back to productBaseCode, then to the
brand line, when a page lacks data-unique-product-id; every row says where the code came from."""
import json

import pytest

import crawler

CODE = "T53001347U"

JSONLD = json.dumps({
    "@context": "https://schema.org",
    "@type": "Product",
    "sku": "10000001457042",
    "name": "Saten Pijama Takımı",
    "offers": {"@type": "Offer", "price": "1299.99", "priceCurrency": "TRY"},
    "additionalProperty": [{"@type": "PropertyValue", "name": "Renk", "value": "Lacivert"}],
}, ensure_ascii=False)

SIZES = (
    '<pz-variant class="size-picker" key="integration_size">'
    '<pz-variant-option data-sku="10000001457043" value="36" label="36 (UK 8)" data-stock="3">'
    '36</pz-variant-option>'
    '<pz-variant-option data-sku="10000001457044" value="38" label="38 (UK 10)" data-stock="0">'
    '38</pz-variant-option>'
    '</pz-variant>'
)

UNIQUE_ID = f'<div class="size-guide" data-unique-product-id="{CODE}"></div>'
BASE_CODE = f'<script>window.pageData = {{ productBaseCode: "{CODE}", stock: 3 }};</script>'
BRAND_LINE = f'<div class="product-info__brand"><span>Per Una | {CODE}</span></div>'
SOPHI = f'<script>window.SOPHI_PDP_ITEM_ID = "{CODE}QR";</script>'


def page(*parts, sizes=True):
    body = "".join(parts) + (SIZES if sizes else "")
    return (f'<html><head><script type="application/ld+json">{JSONLD}</script></head>'
            f'<body><h1>Saten Pijama Takımı</h1>{body}</body></html>')


# --- the helper ----------------------------------------------------------------------------

def test_a_unique_product_id_only():
    assert crawler.extract_ms_article_code(page(UNIQUE_ID)) == (CODE, "unique_product_id")


def test_b_product_base_code_only():
    assert crawler.extract_ms_article_code(page(BASE_CODE)) == (CODE, "product_base_code")


@pytest.mark.parametrize("snippet", [
    f'productBaseCode: "{CODE}"',
    f'"productBaseCode":"{CODE}"',
    f"'productBaseCode'  :  '{CODE}'",
    f'productBaseCode:"  {CODE}  "',
])
def test_b_product_base_code_tolerant_forms(snippet):
    html = page(f"<script>var d = {{{snippet}}};</script>")
    assert crawler.extract_ms_article_code(html) == (CODE, "product_base_code")


def test_b_product_base_code_first_well_shaped_match_wins():
    html = page('<script>a = {productBaseCode: ""}; b = {productBaseCode: "abc"};'
                f' c = {{productBaseCode: "{CODE}"}};</script>')
    assert crawler.extract_ms_article_code(html) == (CODE, "product_base_code")


def test_b_product_base_code_bad_shape_is_ignored():
    html = page('<script>var d = {productBaseCode: "10000001457042"};</script>')
    assert crawler.extract_ms_article_code(html) == (None, None)


def test_c_brand_line_only():
    assert crawler.extract_ms_article_code(page(BRAND_LINE)) == (CODE, "brand_line")


def test_c_brand_line_spaces_attributes_and_entities():
    html = page('<div class="col product-info__brand js-brand" data-x="1">\n  '
                f'<span class="brand-text">\n Marks &amp; Spencer |  {CODE} \n</span>\n</div>')
    assert crawler.extract_ms_article_code(html) == (CODE, "brand_line")


def test_c_brand_line_code_after_last_pipe():
    html = page(f'<div class="product-info__brand"><span>Per Una | Autograph | {CODE}</span></div>')
    assert crawler.extract_ms_article_code(html) == (CODE, "brand_line")


def test_d_sophi_id_only_gives_none():
    assert crawler.extract_ms_article_code(page(SOPHI)) == (None, None)


def test_d_nothing_at_all_gives_none():
    assert crawler.extract_ms_article_code(page()) == (None, None)
    assert crawler.extract_ms_article_code("") == (None, None)
    assert crawler.extract_ms_article_code(None) == (None, None)


def test_e_unique_id_wins_over_a_different_product_base_code():
    html = page(BASE_CODE.replace(CODE, "T60001111"), BRAND_LINE.replace(CODE, "T70002222"),
                UNIQUE_ID)
    assert crawler.extract_ms_article_code(html) == (CODE, "unique_product_id")


def test_e_unique_id_is_not_shape_checked():
    html = page('<div data-unique-product-id="10000001457042"></div>', BASE_CODE)
    assert crawler.extract_ms_article_code(html) == ("10000001457042", "unique_product_id")


def test_e_product_base_code_wins_over_brand_line():
    html = page(BRAND_LINE.replace(CODE, "T70002222"), BASE_CODE)
    assert crawler.extract_ms_article_code(html) == (CODE, "product_base_code")


@pytest.mark.parametrize("text", [
    "Per Una",
    CODE,                       # no '|' at all: not the brand line's "brand | code" form
    "Per Una | Autograph",
    "Per Una | ",
    "Per Una | T12",            # too few digits
    "Per Una | T53001347UQR",   # SOPHI-like 2-character colour suffix on top
    "Per Una | X53001347U",
])
def test_f_brand_line_without_a_t_code_gives_none(text):
    html = page(f'<div class="product-info__brand"><span>{text}</span></div>', SOPHI)
    assert crawler.extract_ms_article_code(html) == (None, None)


def test_shape_matches_ozon_mapping():
    import ozon_mapping
    assert crawler.ARTICLE_CODE_SHAPE_RE.pattern == ozon_mapping.ARTICLE_CODE_IN_OFFER_ID_RE.pattern


# --- extract_product end to end ----------------------------------------------------------

class FakeResponse:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


class FakeScraper:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, timeout=None):
        self.calls.append((url, timeout))
        return FakeResponse(self.pages[url])


URL = "https://www.marksandspencer.com.tr/saten-pijama-takimi-10000001457042/"

EXPECTED_VARIANTS = [
    {"variant_sku": "10000001457043", "size_value": "36", "size_label": "36 (UK 8)",
     "stock_count": 3, "in_stock": True},
    {"variant_sku": "10000001457044", "size_value": "38", "size_label": "38 (UK 10)",
     "stock_count": 0, "in_stock": False},
]


def _extract(monkeypatch, html):
    fake = FakeScraper({URL: html})
    monkeypatch.setattr(crawler, "scraper", fake)
    rows = crawler.extract_product(URL)
    assert fake.calls == [(URL, 20)]
    return rows


def _without_code(row):
    return {k: v for k, v in row.items() if k not in ("ms_article_code", "ms_article_code_source")}


@pytest.mark.parametrize("parts, code, source", [
    ((UNIQUE_ID,), CODE, "unique_product_id"),
    ((BASE_CODE,), CODE, "product_base_code"),
    ((BRAND_LINE,), CODE, "brand_line"),
    ((SOPHI,), None, None),
    ((BASE_CODE.replace(CODE, "T60001111"), UNIQUE_ID), CODE, "unique_product_id"),
])
def test_extract_product_rows_carry_code_and_source(monkeypatch, parts, code, source):
    rows = _extract(monkeypatch, page(*parts))
    assert len(rows) == 2
    for row, expected in zip(rows, EXPECTED_VARIANTS):
        assert row["ms_article_code"] == code
        assert row["ms_article_code_source"] == source
        assert row["url"] == URL
        assert row["parent_sku"] == "10000001457042"
        assert row["name"] == "Saten Pijama Takımı"
        assert row["color"] == "Lacivert"
        assert row["price"] == "1299.99"
        assert row["currency"] == "TRY"
        for key, value in expected.items():
            assert row[key] == value


def test_extract_product_other_fields_same_whatever_the_source(monkeypatch):
    baseline = [_without_code(r) for r in _extract(monkeypatch, page(UNIQUE_ID))]
    for parts in ((BASE_CODE,), (BRAND_LINE,), (SOPHI,)):
        assert [_without_code(r) for r in _extract(monkeypatch, page(*parts))] == baseline


def test_extract_product_source_key_follows_the_code_key(monkeypatch):
    row = _extract(monkeypatch, page(BASE_CODE))[0]
    keys = list(row)
    assert keys[keys.index("ms_article_code") + 1] == "ms_article_code_source"


def test_extract_product_no_size_block_row_carries_the_source(monkeypatch):
    rows = _extract(monkeypatch, page(BRAND_LINE, sizes=False))
    assert len(rows) == 1
    row = rows[0]
    assert row["ms_article_code"] == CODE
    assert row["ms_article_code_source"] == "brand_line"
    assert row["variant_sku"] == "10000001457042"
    assert row["size_value"] is None and row["stock_count"] is None and row["in_stock"] is None


def test_extract_product_no_product_jsonld_still_none(monkeypatch):
    monkeypatch.setattr(crawler, "scraper", FakeScraper({URL: f"<html>{BASE_CODE}</html>"}))
    assert crawler.extract_product(URL) is None
