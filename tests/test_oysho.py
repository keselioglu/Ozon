"""Oysho mapping and stock decisions (oysho_catalog, oysho_daily), offline."""
import pytest

import hm_catalog as hc
import oysho_catalog as oc
import oysho_daily as od


@pytest.fixture(autouse=True)
def size_dict(monkeypatch):
    """No Ozon call: the RU size dictionary is stubbed (hm_catalog.ru_size reads it)."""
    sizes = {str(n): 1000 + n for n in range(32, 66, 2)}
    sizes["universal"] = 35646
    monkeypatch.setattr(hc, "_load_size_dict", lambda: sizes)


def rec(**kw):
    base = {"article": "7593896800", "display_reference": "7593/896", "colour": "SİYAH", "name": "Dikişsiz tayt",
            "family": "Tayt", "price_try": 999.0, "photos": ["https://static.oysho.net/a.jpg"],
            "sizes": [{"label": "XS", "in_stock": True}, {"label": "S", "in_stock": False}]}
    base.update(kw)
    return base


def test_turkish_upper_case_colours():
    assert oc.oysho_color("KIRMIZI") == "red"
    assert oc.oysho_color("DENİZCİ MAVİSİ") == "dark blue"
    assert oc.oysho_color("SİYAH") == "black"
    assert oc.oysho_color("KIRÇILLI GRİ") == "Grey Melange"
    assert oc.oysho_color("SOLUK YEŞİL") == "pale green"
    assert oc.oysho_color("-") is None
    assert oc.oysho_color("3-764") is None


def test_families():
    assert oc.classify(rec(family="Külot Paketİ", name="2 shortie pamuklu karışımlı külot"))[1:3] == (970617577, "Underwear Set")
    assert oc.classify(rec(family="Parmak Arasi Terlİk", name="Platform plaj sandalet"))[1:3] == (oc.TYPE_ID_FLIPFLOPS, "Flip-flops")
    assert oc.classify(rec(family="Ayakkabı", name="Süet mule terlik"))[1:3] == (oc.TYPE_ID_SLIPPERS, "Slippers")
    assert oc.classify(rec(family="Ayakkabı", name="Deri sandalet"))[3].startswith("not added")
    assert oc.classify(rec(family="Sutyen", name="Comfortlux spor sütyen"))[2] == "Bra"
    assert oc.classify(rec(family="Çanta", name="Anne çantası"))[3].startswith("not added")
    assert oc.classify(rec(family="Tayt", name="20 cm high rise Comfortlux bisikletçi taytı"))[2] == "Leggings"


def test_shoe_pair_sizes_give_two_offers():
    r = rec(family="Parmak Arasi Terlİk", sizes=[{"label": "36/37", "in_stock": True},
                                                 {"label": "38/39", "in_stock": False}])
    sizes, unmapped = oc.sizes_for(r, oc.TYPE_ID_FLIPFLOPS)
    assert [(s["token"], s["size_id"], s["attr"]) for s in sizes] == [("36", 23539, 4298), ("37", 23545, 4298)]
    assert unmapped == []
    all_sizes, _ = oc.sizes_for(r, oc.TYPE_ID_FLIPFLOPS, in_stock_only=False)
    assert {s["token"]: s["in_stock"] for s in all_sizes} == {"36": True, "37": True, "38": False, "39": False}


def test_on_ozon_new_and_old_offers():
    idx = oc.on_ozon_index(["OYSH-7593896800-XS", "OYSH-2013/598/990-XL", "OYS-1048/180-VIZON-V3", "HM-1234567001-S"])
    assert oc.is_on_ozon(rec(), idx)
    assert oc.is_on_ozon(rec(article="2013598990", display_reference="2013/598"), idx)
    assert oc.is_on_ozon(rec(article="1048180500", display_reference="1048/180"), idx)   # colour unknown: on Ozon
    assert not oc.is_on_ozon(rec(article="1048181500", display_reference="1048/181"), idx)


def test_stock_decisions():
    live = {"OYSH-7593896800-XS": {}, "OYSH-7593896800-S": {}, "OYSH-7593896800-XL": {}, "OYSH-1111111111-M": {}}
    recs = {"7593896800": rec()}
    dec, counts = od.stock_decisions(live, recs, complete=True)
    assert dec["OYSH-7593896800-XS"][0] == 2
    assert dec["OYSH-7593896800-S"][0] == 0
    assert dec["OYSH-7593896800-XL"][:2] == (0, "size not shown")
    assert dec["OYSH-1111111111-M"][:2] == (0, "not in the shop")
    dec, counts = od.stock_decisions(live, recs, complete=False)
    assert "OYSH-1111111111-M" not in dec and counts["unknown"] == 1


def test_plan_urgent_first_never_left_out():
    recs = {
        "1000000001": rec(article="1000000001", display_reference="1000/000", family="Tayt"),
        "1000000002": rec(article="1000000002", display_reference="1000/001", family="Külot Paketİ", name="2'li külot"),
        "1000000003": rec(article="1000000003", display_reference="1000/002", family="Sutyen", name="spor sütyen"),
    }
    rules = {"daily_offers": 500, "priorities": dict(oc.DEFAULT_PRIORITIES)}
    ordered, skips, _ = od.candidates(recs, (set(), set()), rules, {"min_sale_usd": 0, "max_sale_usd": 0})
    assert [e[1] for e in ordered] == ["Underwear Set", "Leggings"]
    assert skips["never: Bra"] == 1
