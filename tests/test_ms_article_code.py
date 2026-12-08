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


# --- task #344: refresh_live_stock keeps "unverifiable" pages apart from "wrong URL" -----------

import re  # noqa: E402

import refresh_live_stock as rls  # noqa: E402

OTHER = "T60001111"
PARENT = "10000001457042"
CODED = ["MS-T53001347U-LACIVERT-36", "MS-T53001347U-LACIVERT-38"]


def ms_rows(code=CODE, source="unique_product_id", parent=PARENT):
    """extract_product-shaped rows for a page with sizes 36 (3 in stock) and 38 (5)."""
    return [{"ms_article_code": code, "ms_article_code_source": source if code else None,
             "parent_sku": parent, "url": URL, "size_label": label, "stock_count": stock}
            for label, stock in (("36 (UK 8)", 3), ("38 (UK 10)", 5))]


class FakeExtract:
    """Returns (or raises) the queued results one call at a time; records the calls."""
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr(rls.time, "sleep", lambda s: waited.append(s))
    monkeypatch.setattr(rls, "SIZE_BY_OFFER_ID", {})
    return waited


def _build(monkeypatch, fake, offer_ids, url=URL):
    monkeypatch.setattr(rls, "extract_product", fake)
    return rls.build_stock_updates_for_url(url, list(offer_ids))


def _not_a_failed_page(warning):
    assert warning is not None
    assert not warning.startswith("fetch error") and "fetch error" not in warning
    assert warning != "no product data found on page"


@pytest.mark.parametrize("offer_id, code, parent, missing", [
    ("MS-T53001347U-LACIVERT-36", None, PARENT, True),
    ("MS-T53001347U-LACIVERT-36", "", PARENT, True),
    ("MS-T53001347U-LACIVERT-36", "  ", None, True),
    ("MS-T53001347U-LACIVERT-36", float("nan"), PARENT, True),
    ("MS-T53001347U-LACIVERT-36", CODE, None, False),       # has its code: verify decides
    ("MS-T53001347U-LACIVERT-36", OTHER, PARENT, False),    # a different code: wrong URL
    ("MS-10000001457042-S", CODE, None, True),              # legacy offer, page without SKU
    ("MS-10000001457042-S", None, "", True),
    ("MS-10000001457042-S", None, PARENT, False),
    ("MS-10000001457042-S", None, "10000009999999", False),
    ("MS-X-WRONG-42", None, None, False),                   # no identifier of its own: wrong URL
    ("MAR-12345678-46EU", None, None, False),               # 8 digits is not a legacy SKU
    ("", None, None, False),
    (None, None, None, False),
])
def test_page_identity_missing(offer_id, code, parent, missing):
    assert rls.page_identity_missing(offer_id, code, parent) is missing


def test_constants():
    assert rls.UNVERIFIABLE_REFETCH_WAIT_S == 3
    assert rls.MAX_UNVERIFIABLE_REFETCHES == 100
    assert rls.UNVERIFIABLE_LOG.endswith("stock_refresh_unverifiable.jsonl")
    assert rls.UNVERIFIABLE_SUMMARY_FILE.endswith("unverifiable_offer_ids.txt")


def test_a_no_code_on_both_reads_leaves_the_offers_unchanged(monkeypatch, sleeps):
    fake = FakeExtract(ms_rows(code=None), ms_rows(code=None))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED)
    assert updates == [] and unmatched == [] and wrong == []
    assert fake.calls == [URL, URL]
    assert sleeps == [rls.UNVERIFIABLE_REFETCH_WAIT_S]
    assert rls.UNVERIFIABLE_REFETCHES == 1
    assert rls.UNVERIFIABLE_PAGES == [{"url": URL, "offer_ids": CODED, "page_parent_sku": PARENT,
                                       "refetched": True}]
    _not_a_failed_page(warning)
    assert warning.startswith("2 offer_id(s) left unchanged: no article code on the page")
    assert f"page SKU '{PARENT}'" in warning and "re-fetched once" in warning
    assert "stock not pushed" in warning
    assert rls.SIZE_BY_OFFER_ID == {}


def test_a_verified_legacy_offer_is_pushed_next_to_unverifiable_ones(monkeypatch, sleeps):
    legacy = f"MS-{PARENT}-38"
    fake = FakeExtract(ms_rows(code=None))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED + [legacy])
    assert updates == [{"offer_id": legacy, "stock": 5}]
    assert unmatched == [] and wrong == []
    assert fake.calls == [URL, URL]
    assert rls.UNVERIFIABLE_PAGES[0]["offer_ids"] == CODED
    _not_a_failed_page(warning)


def test_b_code_back_on_the_refetch_gives_normal_stock(monkeypatch, sleeps):
    fake = FakeExtract(ms_rows(code=None), ms_rows())
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED + ["MS-T53001347U-LACIVERT-40"])
    assert {u["offer_id"]: u["stock"] for u in updates} == {
        CODED[0]: 3, CODED[1]: 5, "MS-T53001347U-LACIVERT-40": 0}
    assert unmatched == ["MS-T53001347U-LACIVERT-40"] and wrong == []
    assert fake.calls == [URL, URL]
    assert rls.UNVERIFIABLE_PAGES == []
    assert "left unchanged" not in (warning or "")


def test_b_refetch_stock_comes_from_the_second_read(monkeypatch, sleeps):
    second = ms_rows()
    second[0]["stock_count"] = 9
    fake = FakeExtract(ms_rows(code=None), second)
    updates, _u, _w, warning = _build(monkeypatch, fake, CODED)
    assert {u["offer_id"]: u["stock"] for u in updates} == {CODED[0]: 9, CODED[1]: 5}
    assert warning is None


def test_c_different_valid_code_is_wrong_url_without_refetch(monkeypatch, sleeps):
    fake = FakeExtract(ms_rows(code=OTHER))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED)
    assert updates == [{"offer_id": CODED[0], "stock": 0}, {"offer_id": CODED[1], "stock": 0}]
    assert wrong == CODED and unmatched == []
    assert fake.calls == [URL] and sleeps == []
    assert rls.UNVERIFIABLE_PAGES == [] and rls.UNVERIFIABLE_REFETCHES == 0
    assert warning.startswith("URL does not match ANY of the 2 offer_id(s) mapped to it")
    assert "[code from" not in warning


def test_c_wrong_url_warning_names_a_fallback_code_source(monkeypatch, sleeps):
    fake = FakeExtract(ms_rows(code=OTHER, source="product_base_code"))
    _u, _m, wrong, warning = _build(monkeypatch, fake, CODED)
    assert wrong == CODED and "[code from product_base_code]" in warning
    fake = FakeExtract(ms_rows(code=OTHER, source="brand_line"))
    _u, _m, wrong, warning = _build(monkeypatch, fake, CODED + [f"MS-{PARENT}-36"])
    assert wrong == CODED and "[code from brand_line]" in warning


def test_c_offer_without_identifier_on_a_code_less_page_stays_wrong_url(monkeypatch, sleeps):
    fake = FakeExtract(ms_rows(code=None))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, ["MS-X-WRONG-36"] + CODED)
    assert updates == [{"offer_id": "MS-X-WRONG-36", "stock": 0}]
    assert wrong == ["MS-X-WRONG-36"] and unmatched == []
    assert rls.UNVERIFIABLE_PAGES[0]["offer_ids"] == CODED
    assert warning.startswith("URL does not match ANY of the 1 offer_id(s)")
    assert "2 offer_id(s) left unchanged" in warning
    _not_a_failed_page(warning)


def test_d_legacy_numeric_sku_offer_verifies_on_parent_sku(monkeypatch, sleeps):
    legacy = [f"MS-{PARENT}-36", f"MS-{PARENT}-38"]
    fake = FakeExtract(ms_rows(code=None))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, legacy)
    assert {u["offer_id"]: u["stock"] for u in updates} == {legacy[0]: 3, legacy[1]: 5}
    assert unmatched == [] and wrong == [] and warning is None
    assert fake.calls == [URL] and sleeps == []
    assert rls.UNVERIFIABLE_PAGES == []


def test_d_legacy_offer_on_a_page_without_sku_is_unverifiable(monkeypatch, sleeps):
    fake = FakeExtract(ms_rows(parent=None))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, [f"MS-{PARENT}-36"] + CODED)
    assert {u["offer_id"]: u["stock"] for u in updates} == {CODED[0]: 3, CODED[1]: 5}
    assert wrong == [] and unmatched == []
    assert rls.UNVERIFIABLE_PAGES == [{"url": URL, "offer_ids": [f"MS-{PARENT}-36"],
                                       "page_parent_sku": None, "refetched": True}]
    assert "1 offer_id(s) left unchanged: no SKU on the page" in warning


def test_e_refetch_cap_reached_no_second_read(monkeypatch, sleeps):
    monkeypatch.setattr(rls, "UNVERIFIABLE_REFETCHES", rls.MAX_UNVERIFIABLE_REFETCHES)
    fake = FakeExtract(ms_rows(code=None), ms_rows())
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED)
    assert updates == [] and unmatched == [] and wrong == []
    assert fake.calls == [URL] and sleeps == []
    assert rls.UNVERIFIABLE_REFETCHES == rls.MAX_UNVERIFIABLE_REFETCHES
    assert rls.UNVERIFIABLE_PAGES == [{"url": URL, "offer_ids": CODED, "page_parent_sku": PARENT,
                                       "refetched": False}]
    assert "not re-fetched" in warning
    _not_a_failed_page(warning)


def test_e_counter_counts_refetches_up_to_the_cap(monkeypatch, sleeps):
    monkeypatch.setattr(rls, "MAX_UNVERIFIABLE_REFETCHES", 2)
    fake = FakeExtract(ms_rows(code=None))
    for _ in range(3):
        _build(monkeypatch, fake, CODED)
    assert len(fake.calls) == 2 + 2 + 1
    assert rls.UNVERIFIABLE_REFETCHES == 2
    assert [p["refetched"] for p in rls.UNVERIFIABLE_PAGES] == [True, True, False]


@pytest.mark.parametrize("second", [RuntimeError("fetch error: timeout"), None, []])
def test_failed_or_empty_refetch_keeps_first_rows_never_zeroes(monkeypatch, sleeps, second):
    fake = FakeExtract(ms_rows(code=None), second)
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED)
    assert updates == [] and unmatched == [] and wrong == []
    assert fake.calls == [URL, URL]
    assert rls.UNVERIFIABLE_PAGES[0]["refetched"] is True
    _not_a_failed_page(warning)


def test_first_read_failures_are_unchanged(monkeypatch, sleeps):
    fake = FakeExtract(RuntimeError("boom"))
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED)
    assert updates == [{"offer_id": o, "stock": 0} for o in CODED] and unmatched == CODED
    assert warning == "fetch error: boom" and fake.calls == [URL]
    fake = FakeExtract(None)
    updates, unmatched, wrong, warning = _build(monkeypatch, fake, CODED)
    assert updates == [{"offer_id": o, "stock": 0} for o in CODED] and unmatched == CODED
    assert warning == "no product data found on page" and fake.calls == [URL]
    assert rls.UNVERIFIABLE_PAGES == [] and sleeps == []


# --- main() end to end -----------------------------------------------------------------

URL_CODED = "https://www.marksandspencer.com.tr/coded-p/"
URL_BARE = "https://www.marksandspencer.com.tr/bare-p/"
BARE = ["MS-T60001111-SIYAH-36", "MS-T60001111-SIYAH-38", "MS-T60001111-SIYAH-40"]

PRE_TASK_KEYS = {"date", "pages_checked", "pages_failed", "products_checked", "products_untouched_no_url",
                 "skipped_not_created", "sizes_gone_set_to_zero", "wrong_url_set_to_zero",
                 "routing_skipped", "push_rows_ok", "push_rows_failed", "products_pushed_ok",
                 "products_push_failed", "examples", "comparison", "finished_at"}


def _patch_main(monkeypatch, tmp_path, url_map, pages):
    """Every Ozon call mocked; extract_product answers from `pages` (url -> list of results)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(tmp_path / "stock_update_history.jsonl"))
    for name in ("REFETCH_LOG", "WRONG_URL_LOG", "UNMATCHED_SUMMARY_FILE", "WRONG_URL_SUMMARY_FILE"):
        monkeypatch.setattr(rls, name, str(tmp_path / getattr(rls, name)))
    monkeypatch.setattr(rls, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("live call")))
    monkeypatch.setattr(rls.time, "sleep", lambda s: None)
    monkeypatch.setattr(rls, "fetch_live_ms_identifiers", lambda: set(url_map))
    monkeypatch.setattr(rls, "load_legacy_url_map", lambda: dict(url_map))
    monkeypatch.setattr(rls, "load_pipeline_url_map", lambda live: {})

    def fake_live(oids):
        rls.NOT_CREATED_SKIPPED.clear()
        rls.SKU_BY_OFFER_ID.clear()
        rls.SKU_BY_OFFER_ID.update({o: i for i, o in enumerate(sorted(url_map), 1)})
        return set(url_map), len(url_map)
    monkeypatch.setattr(rls, "fetch_live_offer_ids_matching", fake_live)

    calls = []

    def fake_extract(url):
        calls.append(url)
        queue = pages[url]
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(rls, "extract_product", fake_extract)
    monkeypatch.setattr(rls, "build_routed_stock_updates",
                        lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], []))
    seen = {"snapshot": [], "pushed": []}

    def fake_snapshot(oids):
        seen["snapshot"].append(set(oids))
        return {o: 1 for o in oids}
    monkeypatch.setattr(rls, "snapshot_ozon_stock", fake_snapshot)

    def fake_push(updates):
        rls.FAILED_OFFER_IDS.clear()
        seen["pushed"].append(list(updates))
        return len(updates), 0
    monkeypatch.setattr(rls, "push_stock_updates", fake_push)
    return calls, seen


def _history(tmp_path):
    lines = (tmp_path / "stock_update_history.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def test_f_main_leaves_code_less_page_unchanged_and_records_it(tmp_path, monkeypatch, capsys):
    url_map = {**{o: URL_CODED for o in CODED}, **{o: URL_BARE for o in BARE}}
    calls, seen = _patch_main(monkeypatch, tmp_path, url_map, {
        URL_CODED: [ms_rows()],
        URL_BARE: [ms_rows(code=None, parent="10000002222222")],
    })
    rls.UNVERIFIABLE_PAGES.append({"url": "stale", "offer_ids": ["MS-STALE"]})
    monkeypatch.setattr(rls, "UNVERIFIABLE_REFETCHES", 7)

    rls.main()

    assert calls.count(URL_CODED) == 1 and calls.count(URL_BARE) == 2
    line = _history(tmp_path)
    assert PRE_TASK_KEYS <= set(line)
    assert line["unverifiable_left_unchanged"] == len(BARE)
    assert line["wrong_url_set_to_zero"] == 0 and line["pages_failed"] == 0
    assert line["sizes_gone_set_to_zero"] == 0 and line["pages_checked"] == 2
    assert line["products_checked"] == len(CODED) + len(BARE)
    assert line["products_pushed_ok"] == len(CODED)
    pushed = {u["offer_id"] for batch in seen["pushed"] for u in batch}
    assert pushed == set(CODED)
    assert seen["snapshot"] == [set(CODED)]
    assert all(e["offer_id"] in CODED for e in line["examples"])
    assert line["comparison"]["increased"] == 2

    summary = (tmp_path / "unverifiable_offer_ids.txt").read_text(encoding="utf-8").split()
    assert summary == sorted(BARE)
    log = [json.loads(x) for x in
           (tmp_path / "stock_refresh_unverifiable.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(log) == 1
    assert log[0]["url"] == URL_BARE and sorted(log[0]["offer_ids"]) == sorted(BARE)
    assert log[0]["page_parent_sku"] == "10000002222222" and log[0]["refetched"] is True
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", log[0]["date"])
    assert not (tmp_path / "wrong_url_offer_ids.txt").exists()

    out = capsys.readouterr().out
    done = [x for x in out.splitlines() if x.startswith("Done.")]
    assert len(done) == 1 and re.match(r"^Done\. \d+ updated", done[0])
    assert done[0] == (f"Done. {len(CODED) * 1} updated, 0 failed, 0 skipped (no known URL), "
                       f"{len(BARE)} left unchanged (no article code on the page).")
    assert "left as it is on Ozon" in out


def test_f_main_without_unverifiable_pages_keeps_the_done_line_and_empties_the_list(tmp_path, monkeypatch,
                                                                                    capsys):
    (tmp_path / "unverifiable_offer_ids.txt").write_text("MS-OLD-1\n", encoding="utf-8")
    monkeypatch.setattr(rls, "UNVERIFIABLE_SUMMARY_FILE", "unverifiable_offer_ids.txt")
    monkeypatch.setattr(rls, "UNVERIFIABLE_LOG", "stock_refresh_unverifiable.jsonl")
    calls, seen = _patch_main(monkeypatch, tmp_path, {o: URL_CODED for o in CODED}, {URL_CODED: [ms_rows()]})
    rls.main()
    line = _history(tmp_path)
    assert PRE_TASK_KEYS <= set(line) and line["unverifiable_left_unchanged"] == 0
    assert (tmp_path / "unverifiable_offer_ids.txt").read_text(encoding="utf-8") == ""
    assert not (tmp_path / "stock_refresh_unverifiable.jsonl").exists()
    done = [x for x in capsys.readouterr().out.splitlines() if x.startswith("Done.")]
    assert done == ["Done. 2 updated, 0 failed, 0 skipped (no known URL)."]
    assert calls == [URL_CODED]


def test_f_main_with_only_code_less_pages_still_writes_the_history_line(tmp_path, monkeypatch, capsys):
    calls, seen = _patch_main(monkeypatch, tmp_path, {o: URL_BARE for o in BARE},
                              {URL_BARE: [ms_rows(code=None)]})
    rls.main()
    line = _history(tmp_path)
    assert PRE_TASK_KEYS <= set(line)
    assert line["unverifiable_left_unchanged"] == len(BARE) and line["wrong_url_set_to_zero"] == 0
    assert line["push_rows_ok"] == 0 and line["products_pushed_ok"] == 0 and line["routing_skipped"] == 0
    assert line["comparison"] is None and line["examples"] == []
    assert seen["pushed"] == [] and seen["snapshot"] == []
    assert "Nothing to push." in capsys.readouterr().out
    assert (tmp_path / "unverifiable_offer_ids.txt").read_text(encoding="utf-8").split() == sorted(BARE)


# --- task #345: refresh_prices uses the same identity rules, new key urls_unverifiable ---------

import refresh_prices as rp  # noqa: E402

PRICE_KEYS = {"date", "finished_at", "urls_checked", "urls_failed", "prices_checked", "prices_changed"}
URL_OTHER = "https://www.marksandspencer.com.tr/other-p/"
OTHER_IDS = ["MS-T60002222-MAVI-36", "MS-T60002222-MAVI-38"]


def price_rows(code=CODE, source="unique_product_id", parent=PARENT, price=1299.99, currency="TRY"):
    """extract_product-shaped rows with a price, for refresh_prices."""
    return [{"ms_article_code": code, "ms_article_code_source": source if code else None,
             "parent_sku": parent, "url": URL, "size_label": label, "stock_count": stock,
             "price": price, "currency": currency}
            for label, stock in (("36 (UK 8)", 3), ("38 (UK 10)", 5))]


@pytest.fixture
def rp_env(tmp_path, monkeypatch):
    """refresh_prices.main() offline in tmp_path with the REAL verify_url_matches_offer_id.
    Set env["pages"] (url -> queued extract_product results) and env["url_for"] before main()."""
    monkeypatch.chdir(tmp_path)
    env = {"tmp": tmp_path, "pages": {}, "url_for": {}, "calls": [], "sleeps": []}
    monkeypatch.setattr(rp, "fetch_live_ms_identifiers", lambda: set(env["url_for"]))
    monkeypatch.setattr(rp, "load_legacy_url_map", lambda: {})
    monkeypatch.setattr(rp, "load_pipeline_url_map", lambda live: dict(env["url_for"]))
    monkeypatch.setattr(rp, "fetch_live_offer_ids_matching", lambda ids: (sorted(ids), len(env["url_for"])))

    def fake_extract(url):
        env["calls"].append(url)
        queue = env["pages"][url]
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(rp, "extract_product", fake_extract)
    monkeypatch.setattr(rp.time, "sleep", lambda s: env["sleeps"].append(s))
    return env


def _price_record(env):
    recs = [json.loads(x) for x in
            (env["tmp"] / rp.PRICE_REFRESH_HISTORY_FILE).read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(recs) == 1
    return recs[0]


def _priced_ids(env):
    path = env["tmp"] / rp.PRICE_HISTORY_FILE
    if not path.exists():
        return []
    return [json.loads(x)["offer_id"] for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _done(out):
    done = [x for x in out.splitlines() if x.startswith("Done.")]
    assert len(done) == 1
    return done[0]


def test_price_imports_the_stock_job_rules():
    assert rp.page_identity_missing is rls.page_identity_missing
    assert rp.UNVERIFIABLE_REFETCH_WAIT_S == rls.UNVERIFIABLE_REFETCH_WAIT_S == 3
    assert rp.MAX_UNVERIFIABLE_REFETCHES == rls.MAX_UNVERIFIABLE_REFETCHES == 100
    assert rp.verify_url_matches_offer_id is rls.verify_url_matches_offer_id


def test_price_no_code_on_both_reads_is_unverifiable_not_failed(rp_env, capsys):
    rp_env["url_for"] = {**{o: URL for o in CODED}, **{o: URL_OTHER for o in OTHER_IDS}}
    rp_env["pages"] = {URL: [price_rows(code=None)], URL_OTHER: [price_rows(code="T60002222", price=50.0)]}
    rls_refetches_before = rls.UNVERIFIABLE_REFETCHES
    rp.main()
    rec = _price_record(rp_env)
    assert PRICE_KEYS <= set(rec)
    assert rec["urls_checked"] == 2
    assert rec["urls_unverifiable"] == 1
    assert rec["urls_failed"] == 0
    assert rec["prices_checked"] == 2
    priced = _priced_ids(rp_env)
    assert sorted(priced) == sorted(OTHER_IDS) and not set(priced) & set(CODED)
    assert rp_env["calls"].count(URL) == 2 and rp_env["calls"].count(URL_OTHER) == 1
    assert rp_env["sleeps"].count(rp.UNVERIFIABLE_REFETCH_WAIT_S) == 1
    assert rp.UNVERIFIABLE_REFETCHES == 1
    assert rls.UNVERIFIABLE_REFETCHES == rls_refetches_before   # the stock job's counter is apart
    out = capsys.readouterr().out
    assert "  ! no article code on page (2 offer_id(s) not price-checked)" in out.splitlines()
    assert _done(out) == ("Done. 2 checked, 0 changed, 0 page(s) failed to fetch, 0 skipped (no known URL), "
                          "1 page(s) without an article code (prices not checked).")


def test_price_code_back_on_the_refetch_is_priced(rp_env, capsys):
    rp_env["url_for"] = {o: URL for o in CODED}
    rp_env["pages"] = {URL: [price_rows(code=None, price=10.0), price_rows(price=12.5)]}
    rp.main()
    rec = _price_record(rp_env)
    assert rec["urls_unverifiable"] == 0 and rec["urls_failed"] == 0 and rec["prices_checked"] == 2
    lines = [json.loads(x) for x in
             (rp_env["tmp"] / rp.PRICE_HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
    assert sorted(x["offer_id"] for x in lines) == sorted(CODED)
    assert {x["price"] for x in lines} == {12.5}           # the price comes from the second read
    assert rp_env["calls"] == [URL, URL]
    out = capsys.readouterr().out
    assert "no article code on page" not in out
    assert _done(out).endswith(", 0 page(s) without an article code (prices not checked).")


def test_price_different_code_is_failed_not_unverifiable(rp_env):
    rp_env["url_for"] = {o: URL for o in CODED}
    rp_env["pages"] = {URL: [price_rows(code=OTHER)]}
    rp.main()
    rec = _price_record(rp_env)
    assert rec["urls_failed"] == 1 and rec["urls_unverifiable"] == 0 and rec["prices_checked"] == 0
    assert _priced_ids(rp_env) == []
    assert rp_env["calls"] == [URL] and rp_env["sleeps"].count(rp.UNVERIFIABLE_REFETCH_WAIT_S) == 0
    assert rp.UNVERIFIABLE_REFETCHES == 0


def test_price_first_read_failures_still_count_as_failed(rp_env):
    url_err, url_empty, url_noprice = URL + "err", URL + "empty", URL + "noprice"
    rp_env["url_for"] = {CODED[0]: url_err, CODED[1]: url_empty, OTHER_IDS[0]: url_noprice}
    rp_env["pages"] = {url_err: [RuntimeError("connection reset")], url_empty: [[]],
                       url_noprice: [price_rows(code="T60002222", price=None)]}
    rp.main()
    rec = _price_record(rp_env)
    assert rec["urls_checked"] == 3 and rec["urls_failed"] == 3 and rec["urls_unverifiable"] == 0
    assert rp_env["calls"] == [url_err, url_empty, url_noprice]   # sorted offer ids, no re-fetch


def test_price_nothing_to_check_writes_urls_unverifiable_zero(rp_env):
    rp.main()   # no offers with a URL
    rec = _price_record(rp_env)
    assert PRICE_KEYS <= set(rec) and rec["urls_unverifiable"] == 0 and rec["urls_checked"] == 0


def test_price_main_resets_the_refetch_counter(rp_env, monkeypatch):
    monkeypatch.setattr(rp, "UNVERIFIABLE_REFETCHES", rp.MAX_UNVERIFIABLE_REFETCHES)
    rp_env["url_for"] = {o: URL for o in CODED}
    rp_env["pages"] = {URL: [price_rows(code=None), price_rows()]}
    rp.main()
    assert rp_env["calls"] == [URL, URL] and rp.UNVERIFIABLE_REFETCHES == 1
    assert _price_record(rp_env)["urls_unverifiable"] == 0


# fetch_prices_for_url on its own (main() is its only caller) -----------------------------------

def _fetch(rp_env, offer_ids, *results):
    rp_env["pages"] = {URL: list(results)}
    return rp.fetch_prices_for_url(URL, list(offer_ids))


def test_fetch_prices_returns_prices_and_unverifiable(rp_env):
    assert _fetch(rp_env, CODED, price_rows(price=99.0)) == ({o: (99.0, "TRY") for o in CODED}, [])
    assert rp_env["calls"] == [URL]


@pytest.mark.parametrize("first", [RuntimeError("boom"), [], None])
def test_fetch_prices_first_read_failure_gives_empty_pair(rp_env, first):
    assert _fetch(rp_env, CODED, first) == ({}, [])
    assert rp_env["calls"] == [URL]


def test_fetch_prices_no_price_gives_empty_pair_without_refetch(rp_env):
    assert _fetch(rp_env, CODED, price_rows(code=None, price=None)) == ({}, [])
    assert rp_env["calls"] == [URL]


def test_fetch_prices_verified_legacy_offer_priced_next_to_unverifiable(rp_env, capsys):
    legacy = f"MS-{PARENT}-38"
    prices, unverifiable = _fetch(rp_env, CODED + [legacy], price_rows(code=None, price=7.0))
    assert prices == {legacy: (7.0, "TRY")} and unverifiable == CODED
    assert rp_env["calls"] == [URL, URL]
    assert "  ! no article code on page (2 offer_id(s) not price-checked)" in capsys.readouterr().out


def test_fetch_prices_legacy_offer_on_a_page_without_sku(rp_env, capsys):
    legacy = f"MS-{PARENT}-38"
    prices, unverifiable = _fetch(rp_env, CODED + [legacy], price_rows(parent=None, price=7.0))
    assert prices == {o: (7.0, "TRY") for o in CODED} and unverifiable == [legacy]
    assert "  ! no SKU on page (1 offer_id(s) not price-checked)" in capsys.readouterr().out


def test_fetch_prices_offer_without_identifier_stays_wrong_url(rp_env):
    prices, unverifiable = _fetch(rp_env, ["MS-X-WRONG-36"], price_rows(code=None))
    assert prices == {} and unverifiable == []
    assert rp_env["calls"] == [URL]   # nothing unverifiable: no re-fetch


@pytest.mark.parametrize("second", [RuntimeError("timeout"), None, [],
                                    "no-price"])
def test_fetch_prices_failed_or_unusable_refetch_keeps_first_rows(rp_env, capsys, second):
    if second == "no-price":
        second = price_rows(price=None)      # a code but no price: not used
    prices, unverifiable = _fetch(rp_env, CODED, price_rows(code=None), second)
    assert prices == {} and unverifiable == CODED
    assert rp_env["calls"] == [URL, URL] and rp.UNVERIFIABLE_REFETCHES == 1
    assert "  ! no article code on page (2 offer_id(s) not price-checked)" in capsys.readouterr().out


def test_fetch_prices_refetch_cap_reached_no_second_read(rp_env, monkeypatch, capsys):
    monkeypatch.setattr(rp, "UNVERIFIABLE_REFETCHES", rp.MAX_UNVERIFIABLE_REFETCHES)
    prices, unverifiable = _fetch(rp_env, CODED, price_rows(code=None), price_rows())
    assert prices == {} and unverifiable == CODED
    assert rp_env["calls"] == [URL] and rp_env["sleeps"] == []
    assert rp.UNVERIFIABLE_REFETCHES == rp.MAX_UNVERIFIABLE_REFETCHES
    out = capsys.readouterr().out
    assert "  ! no article code on page (2 offer_id(s) not price-checked)" in out
    assert "not re-fetched" in out


def test_fetch_prices_counter_counts_refetches_up_to_the_cap(rp_env, monkeypatch):
    monkeypatch.setattr(rp, "MAX_UNVERIFIABLE_REFETCHES", 2)
    rp_env["pages"] = {URL: [price_rows(code=None)]}
    for _ in range(3):
        assert rp.fetch_prices_for_url(URL, list(CODED)) == ({}, CODED)
    assert len(rp_env["calls"]) == 2 + 2 + 1
    assert rp.UNVERIFIABLE_REFETCHES == 2
    assert rp_env["sleeps"] == [rp.UNVERIFIABLE_REFETCH_WAIT_S] * 2


def test_append_refresh_record_positional_calls_unchanged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rp.append_refresh_record("2026-12-08", 4, 2, 3, 1)
    rp.append_refresh_record("2026-12-08", 5, 1, 2, 0, urls_unverifiable=3)
    recs = [json.loads(x) for x in (tmp_path / rp.PRICE_REFRESH_HISTORY_FILE).read_text(
        encoding="utf-8").splitlines()]
    assert set(recs[0]) == PRICE_KEYS | {"urls_unverifiable"}
    assert {k: recs[0][k] for k in ("urls_checked", "urls_failed", "prices_checked", "prices_changed",
                                    "urls_unverifiable")} == {
        "urls_checked": 4, "urls_failed": 2, "prices_checked": 3, "prices_changed": 1, "urls_unverifiable": 0}
    assert recs[1]["urls_unverifiable"] == 3 and recs[1]["urls_failed"] == 1
