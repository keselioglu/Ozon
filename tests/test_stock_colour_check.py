"""M&S stock colour check (owner 2026-12-22): orders came in for colours sold out on the site because the 01:00 job
matched offers by T-code and size only. A size shown in another colour counts 0, an offer of another colour moves
to its colour's page, an unreadable data view pushes nothing, and products.csv maps each colour to its own page.
All behind refresh_live_stock.COLOUR_CHECK (on since the owner's go, 2026-12-22)."""
import json

import pandas as pd
import pytest

import refresh_live_stock as rls

PAGE = "https://www.marksandspencer.com.tr/ic-giyim-mavi-mix-5li-saf-pamuklu-kulot-10000001441244/"


def row(label, stock, sku):
    return {"ms_article_code": "T61008802L", "parent_sku": "10000001441244", "color": "BLUE MIX",
            "size_label": label, "stock_count": stock, "variant_sku": sku}


# the real 2026-12-22 page, shortened: size 42 is the BLACK pack, 34 BLACK MIX, 52 the page's own BLUE MIX
ROWS = [row("34 (UK 6)", 2, "S34"), row("42 (UK 14)", 31, "S42"), row("52 (UK 24)", 0, "S52")]
INFO = {"own": "BLUE MIX",
        "sku_colour": {"S34": "BLACK MIX", "S42": "BLACK", "S52": "BLUE MIX"},
        "colours": [{"value": "BLACK MIX", "label": "siyah mix", "url": "/ic-giyim-siyah-mix-10000001441178/"},
                    {"value": "BLUE MIX", "label": "mavi mix", "url": "/ic-giyim-mavi-mix-10000001441244/"},
                    {"value": "WHITE", "label": "beyaz", "url": "/ic-giyim-beyaz-10000000847460/"},
                    {"value": "BLACK", "label": "siyah", "url": "/ic-giyim-siyah-10000000847401/"}]}


@pytest.fixture
def colour_on(monkeypatch):
    monkeypatch.setattr(rls, "COLOUR_CHECK", True)
    monkeypatch.setattr(rls, "extract_product", lambda url: [dict(r) for r in ROWS])
    monkeypatch.setattr(rls, "verify_url_matches_offer_id", lambda *a: True)
    monkeypatch.setattr(rls, "fetch_page_colours", lambda url: INFO)
    for d in (rls.COLOUR_SKIPPED, rls.COLOUR_ZEROED, rls.COLOUR_MOVED, rls.SIZE_BY_OFFER_ID):
        d.clear()


def test_switch_is_on():
    # owner 2026-12-22: "push it for daily task" (conftest turns it off for the other tests, so read the source)
    import re
    src = open(rls.__file__, encoding="utf-8").read()
    assert re.search(r"^COLOUR_CHECK = True\b", src, re.M)


def test_colour_key_and_token():
    assert rls.colour_key("Blue Mix") == "BLUEMIX" and rls.colour_key("mavi mix") == "MAVIMIX"
    assert rls.colour_key("SİYAH") == "SIYAH" and rls.colour_key("açık gri") == "ACIKGRI"
    assert rls.offer_colour_token("MS-T61008802L-MAVI-42") == "MAVI"
    assert rls.offer_colour_token("MS-T38008820S-DARKAUBERGINE-L") == "DARKAUBERGINE"
    assert rls.offer_colour_token("MAR-T32006762H-1-36") == "1"
    assert rls.offer_colour_token("MS-10000000601019-S") == ""


def test_size_shown_in_another_colour_counts_zero(colour_on):
    ids = ["MS-T61008802L-MAVI-42", "MS-T61008802L-MAVI-52", "MS-T61008802L-MAVI-34"]
    updates, unmatched, wrong, _w = rls.build_stock_updates_for_url(PAGE, ids)
    got = {u["offer_id"]: u["stock"] for u in updates}
    assert got == {ids[0]: 0, ids[1]: 0, ids[2]: 0}           # every size of BLUE MIX is sold out
    assert rls.COLOUR_ZEROED[ids[0]] == {"size": "42 (UK 14)", "shown_colour": "BLACK", "shown_stock": 31}
    assert ids[1] not in rls.COLOUR_ZEROED and unmatched == [] and wrong == []


def test_own_colour_stock_is_kept(colour_on, monkeypatch):
    info = dict(INFO, sku_colour={"S34": "BLUE MIX", "S42": "BLACK", "S52": "BLUE MIX"})
    monkeypatch.setattr(rls, "fetch_page_colours", lambda url: info)
    updates, *_ = rls.build_stock_updates_for_url(PAGE, ["MS-T61008802L-BLUEMIX-34", "MS-T61008802L-BLUEMIX-42"])
    assert {u["offer_id"]: u["stock"] for u in updates} == {"MS-T61008802L-BLUEMIX-34": 2,
                                                           "MS-T61008802L-BLUEMIX-42": 0}


def test_other_colour_offer_moves_to_its_page(colour_on):
    moves = {}
    ids = ["MS-T61008802L-BLUEMIX-52", "MS-T61008802L-WHITE-40", "MS-T61008802L-SIYAH-42"]
    updates, *_ = rls.build_stock_updates_for_url(PAGE, ids, move_to=moves)
    assert [u["offer_id"] for u in updates] == ["MS-T61008802L-BLUEMIX-52"]
    base = "https://www.marksandspencer.com.tr"
    assert moves == {base + "/ic-giyim-beyaz-10000000847460/": ["MS-T61008802L-WHITE-40"],
                     base + "/ic-giyim-siyah-10000000847401/": ["MS-T61008802L-SIYAH-42"]}   # Turkish label
    assert rls.COLOUR_MOVED["MS-T61008802L-WHITE-40"]["colour"] == "WHITE"


def test_without_a_queue_or_moved_twice_it_is_skipped(colour_on):
    updates, *_ = rls.build_stock_updates_for_url(PAGE, ["MS-T61008802L-WHITE-40"])     # 08:30 job: no queue
    assert updates == [] and "belongs to colour WHITE" in rls.COLOUR_SKIPPED["MS-T61008802L-WHITE-40"]


def test_unreadable_data_view_pushes_nothing(colour_on, monkeypatch):
    def boom(url):
        raise RuntimeError("HTTP 503")
    monkeypatch.setattr(rls, "fetch_page_colours", boom)
    updates, unmatched, wrong, _w = rls.build_stock_updates_for_url(PAGE, ["MS-T61008802L-MAVI-42"])
    assert updates == [] and unmatched == [] and wrong == []
    assert rls.COLOUR_SKIPPED["MS-T61008802L-MAVI-42"].startswith("colour not checked: page data view unreadable")


def test_switch_off_is_the_old_behaviour(colour_on, monkeypatch):
    monkeypatch.setattr(rls, "COLOUR_CHECK", False)
    monkeypatch.setattr(rls, "fetch_page_colours", lambda url: pytest.fail("no data view read when off"))
    updates, *_ = rls.build_stock_updates_for_url(PAGE, ["MS-T61008802L-MAVI-42"])
    assert updates == [{"offer_id": "MS-T61008802L-MAVI-42", "stock": 31}]


def test_products_csv_map_by_colour(tmp_path):
    csv = tmp_path / "products.csv"
    pd.DataFrame([
        {"url": "u-white", "parent_sku": "10000001123731", "ms_article_code": "T61004958J", "color": "WHITE"},
        {"url": "u-white", "parent_sku": "10000001123731", "ms_article_code": "T61004958J", "color": "WHITE"},
        {"url": "u-praline", "parent_sku": "10000001439597", "ms_article_code": "T61004958J", "color": "PRALINE"},
        {"url": "u-black", "parent_sku": "10000001123718", "ms_article_code": "T61004958J", "color": "BLACK"},
        {"url": "u-legacy", "parent_sku": "10000000601019", "ms_article_code": None, "color": "X"},
    ]).to_csv(csv, index=False)
    live = ["MS-T61004958J-PRALINE-36", "MS-T61004958J-BLACK-42", "MS-T61004958J-BEYAZ-38",
            "MS-T61004958JX-WHITE-38", "MS-10000000601019-S"]
    new = rls.load_pipeline_url_map(live, path=str(csv), by_colour=True)
    assert new == {"MS-T61004958J-PRALINE-36": "u-praline", "MS-T61004958J-BLACK-42": "u-black",
                   "MS-T61004958J-BEYAZ-38": "u-white",            # no English match: first page, checked when read
                   "MS-10000000601019-S": "u-legacy"}              # exact code only: T61004958JX gets none
    old = rls.load_pipeline_url_map(live, path=str(csv), by_colour=False)
    assert old["MS-T61004958J-PRALINE-36"] == "u-white" and old["MS-T61004958J-BLACK-42"] == "u-white"


def test_compare_report(tmp_path, monkeypatch):
    last = tmp_path / "last.json"
    last.write_text(json.dumps({"date": "2026-12-22", "stock": {"A-1": 2, "B-1": 1, "C-1": 2, "D-1": 0}}))
    for d in (rls.COLOUR_SKIPPED, rls.COLOUR_ZEROED, rls.COLOUR_MOVED):
        d.clear()
    rls.COLOUR_ZEROED["A-1"] = {"size": "42", "shown_colour": "BLACK", "shown_stock": 31}
    rls.COLOUR_SKIPPED["C-1"] = "colour not checked: page data view unreadable (x) - not pushed"
    rep = rls.compare_with_last_run({"A-1": 0, "B-1": 1, "D-1": 2, "E-1": 1}, path=str(last))
    assert rep["counts"] == {"same": 1, "down_to_0": 1, "down": 0, "up": 1, "new": 1, "not_pushed_now": 1}
    assert rep["changed_by_reason"]["size shown in another colour"] == 1
    assert rep["colour_skipped_by_reason"] == {"colour not checked: page data view unreadable": 1}
    assert "to 0 1" in rls.compare_text(rep)
