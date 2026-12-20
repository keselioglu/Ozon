"""Task #424: 2026-12-18 the new-products run made 1,590 of 2,000 offers. 190 M&S products were dropped at build
("no size/colour could be mapped"): M&S T-shirt bras were planned as T-Shirts (their cup sizes never map), and the
M&S read stopped early because it counted sizes the build can't map (leg lengths "SHT" / "LNG", no number)."""
import pytest

import ozon_mapping as om
import product_rules as pr
import run_new_products as rnp
import upload_to_ozon as up
from ozon_mapping import TYPE_ID_BRA, TYPE_ID_TSHIRT, resolve_category_and_type


# --- the cascade ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "Flexifit™ Full Cup T-Shirt Sütyeni", "3'lü Pamuklu T-Shirt Sütyeni Seti", "Push Up T-Shirt Sütyeni",
    "Destekli T-Shirt Sütyeni", "Bralet", "Dantelli Bralet", "Pamuklu Büstiyer",
])
def test_bra_names_resolve_to_bra(name):
    assert resolve_category_and_type(name, False) == (200001517, TYPE_ID_BRA)
    assert resolve_category_and_type(name, True) == (200001517, TYPE_ID_BRA)


@pytest.mark.parametrize("name", ["Saf Pamuklu T-Shirt", "Bisiklet Yaka Kısa Kollu T-Shirt", "Oversize Tişört"])
def test_real_t_shirts_stay_t_shirts(name):
    assert resolve_category_and_type(name, False)[1] == TYPE_ID_TSHIRT


def test_underwear_and_sets_unchanged():
    assert resolve_category_and_type("5'li Pamuklu Külot", False) == (om.CATEGORY_ID, om.TYPE_ID_PANTIES)
    assert resolve_category_and_type("5'li Pamuklu Külot", True) == (om.CATEGORY_ID, om.TYPE_ID_PANTIES_SET)
    # the garment noun comes last: a bra-and-briefs set stays underwear
    assert resolve_category_and_type("Sütyen ve Külot Takımı", True) == (om.CATEGORY_ID, om.TYPE_ID_PANTIES_SET)
    # "bra" only as a whole word
    assert resolve_category_and_type("Brazilian Külot", False) == (om.CATEGORY_ID, om.TYPE_ID_PANTIES)


def test_a_lingerie_accessory_is_not_made_a_bra():
    assert resolve_category_and_type("Şeffaf Sütyen Desteği", False)[1] != TYPE_ID_BRA


# --- the mappable count agrees with build_ozon_item -----------------------------------------------------

@pytest.fixture
def dicts(monkeypatch):
    monkeypatch.setattr(om, "_size_dict_cache", {str(n): 1000 + n for n in range(38, 64, 2)})
    monkeypatch.setattr(om, "_color_dict_cache", {"black": 1, "green": 2, "navy": 3})
    monkeypatch.setitem(om._type_size_dict_cache, TYPE_ID_BRA, {"75B": 5075, "80C": 5080})
    monkeypatch.setattr(up, "log_mapping_decision", lambda *a, **k: None)
    monkeypatch.setattr(up, "get_translation", lambda art: {
        "name": "Товар", "description": "Описание", "care_text": "Уход", "material_composition": "Хлопок",
        "hashtags": "#a"})
    monkeypatch.setattr(up, "package_dimensions", lambda name: {"weight": 1, "depth": 1, "width": 1, "height": 1})


def _row(name, size, color="BLACK", **kw):
    row = {"ms_article_code": "T42001234", "stock_count": 3, "name": name, "size_label": size, "color": color,
           "price": 1000.0, "image_urls": "https://a/1.jpg", "url": "https://www.marksandspencer.com.tr/x"}
    row.update(kw)
    return row


CASES = [
    (_row("Midi Elbise", "42 (UK 14REG)"), True),
    # task #439: leg lengths and petite map (the regular size's Russian size, their own offer_id token)
    (_row("Geniş Paça Pantolon", "34 (UK 6LNG) - Long"), True),
    (_row("Geniş Paça Pantolon", " (UK 20SHT)"), True),
    # a length in inches / a men's waist+leg size stays unmapped
    (_row("Geniş Paça Pantolon", "36 (UK 819) - 19 in"), False),
    (_row("Chino Pantolon", "30 (UK 3029)"), False),
    (_row("Pamuklu T-Shirt", "M (UK M)"), True),
    (_row("Flexifit Full Cup T-Shirt Sütyeni", "75 (UK 34B)"), True),
    (_row("Flexifit Full Cup T-Shirt Sütyeni", "75 (UK 34E)"), False),
    (_row("5'li Pamuklu Çorap", "35.5-38 (UK 3-5)"), True),
    (_row("Midi Elbise", "42 (UK 14REG)", color=None), False),
    (_row("Midi Elbise", "42 (UK 14REG)", stock_count=0), False),
    (_row("Midi Elbise", "42 (UK 14REG)", ms_article_code=None), False),
]


@pytest.mark.parametrize("row,expected", CASES)
def test_row_mappable_agrees_with_build(dicts, row, expected):
    built = up.build_ozon_item(dict(row))[0] is not None
    assert up.row_mappable(dict(row)) is expected
    assert built is expected


def test_mappable_offer_count(dicts):
    rows = [r for r, _ok in CASES]
    assert up.mappable_offer_count(rows) == sum(ok for _r, ok in CASES)
    assert up.mappable_offer_count(None) == 0
    assert up.mappable_offer_count([None, "x"]) == 0


def test_row_mappable_never_raises(monkeypatch):
    monkeypatch.setattr(up, "map_row_size", lambda row: 1 / 0)
    assert up.row_mappable(_row("Midi Elbise", "42 (UK 14REG)")) is False


# --- ms_candidates reads on past unmappable products ----------------------------------------------------

def test_ms_candidates_skips_unmappable_products_and_keeps_reading(monkeypatch, dicts):
    import category_priority as cp
    import crawler
    reads = []
    pages = {
        "a": [_row("Geniş Paça Pantolon", f" (UK {n}29) - 29 in", ms_article_code="Ta") for n in (8, 10, 12)],
        "b": [_row("Geniş Paça Pantolon", f"{n} (UK {u})", ms_article_code="Tb") for n, u in ((36, 8), (38, 10))],
        "c": [_row("Geniş Paça Pantolon", f"{n} (UK {u}19) - 19 in", ms_article_code="Tc") for n, u in ((36, 8), (38, 10))],
        "d": [_row("Geniş Paça Pantolon", f"{n} (UK {u})", ms_article_code="Td") for n, u in ((36, 8), (38, 10))],
        "e": [_row("Geniş Paça Pantolon", "40 (UK 12)", ms_article_code="Te")],
    }

    def extract(url):
        reads.append(url)
        return pages[url]
    monkeypatch.setattr(crawler, "extract_product", extract)
    monkeypatch.setattr(cp, "fetch_live_ms_identifiers", lambda: set())
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    rules = dict(pr.default_rules(), min_sale_usd=0, max_sale_usd=0)
    cached = {("M&S", "Trousers"): [{"url": u, "name": "t"} for u in "abcde"]}
    remaining = {"total": 1, "rules": rules, "cached": cached}
    report = {"ms_found": {}}
    # goal (1 + reserve 1) x 1.5 = 3 mappable offers: a (3 sizes, none mappable) and c (inch lengths) don't count
    out = rnp.ms_candidates(["Trousers"], {("M&S", "Trousers"): 1}, remaining, report)
    assert reads == ["a", "b", "c", "d"]
    assert [p["url"] for p in out["Trousers"]] == ["b", "d"]
    assert report["ms_found"]["Trousers"] == {"products": 2, "offers_est": 4}
    assert report["ms_unmappable"] == {"Trousers": 2}


def test_ms_candidates_falls_back_to_in_stock_count(monkeypatch):
    def broken(rows):
        raise RuntimeError("boom")
    monkeypatch.setattr(up, "mappable_offer_count", broken)
    count = rnp.ms_offer_counter()
    assert count([{"stock_count": 2}, {"stock_count": 0}, {"stock_count": 1}]) == 2
