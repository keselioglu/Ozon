"""Task #154: refresh_hm_stock.py records each live H&M offer's TRY cost in hm_price_history.jsonl."""
import json

import margin_pricing as mp
import refresh_hm_stock as rh

TODAY = "2026-11-30"


def _parsed(*oids):
    return {o: rh.parse_offer(o) for o in oids}


def _ok(sizes, prices):
    return {"sizes": sizes, "prices": prices, "avail": set(), "few": set()}


def test_ok_product_sizes_share_article_price_and_size_not_matched_gets_row():
    parsed = _parsed("HM-1089853001-S", "HM-1089853001-M", "HM-1089853001-4")
    info = {"1089853": _ok({"1089853001": {"S": "1089853001002", "M": "1089853001003"}},
                           {"1089853001": 929.99})}
    rows = rh.hm_cost_rows(parsed, info, TODAY)
    assert [r["offer_id"] for r in rows] == ["HM-1089853001-S", "HM-1089853001-M", "HM-1089853001-4"]
    for r in rows:
        assert r == {"date": TODAY, "offer_id": r["offer_id"],
                     "url": "https://www2.hm.com/tr_tr/productpage.1089853001.html",
                     "price": 929.99, "currency": "TRY"}


def test_error_and_gone_products_get_no_row():
    parsed = _parsed("HM-1111111001-S", "HM-2222222001-S")
    info = {"1111111": {"error": "page 403"},
            "2222222": {"sizes": {}, "prices": {}, "avail": set(), "few": set(), "gone": True}}
    assert rh.hm_cost_rows(parsed, info, TODAY) == []


def test_colour_gone_article_gets_no_row_even_if_sibling_has_price():
    parsed = _parsed("HM-0188589003-M", "HM-0188589001-M")
    info = {"0188589": _ok({"0188589001": {"M": "0188589001003"}},
                           {"0188589001": 8499.0, "0188589003": 8499.0})}
    rows = rh.hm_cost_rows(parsed, info, TODAY)
    assert [r["offer_id"] for r in rows] == ["HM-0188589001-M"]


def test_missing_zero_or_bad_price_is_skipped():
    parsed = _parsed("HM-3333333001-S", "HM-3333333002-S", "HM-3333333003-S", "HM-3333333004-S")
    sizes = {a: {"S": a + "002"} for a in ("3333333001", "3333333002", "3333333003", "3333333004")}
    info = {"3333333": _ok(sizes, {"3333333001": None, "3333333002": 0, "3333333003": "12.5"})}
    assert rh.hm_cost_rows(parsed, info, TODAY) == []


def test_all_three_prefixes_and_one_size_offer():
    parsed = _parsed("HM-1368606003-S", "HM1-1368606003-M", "1-HM-1368606003", "HM-BADID")
    info = {"1368606": _ok({"1368606003": {"S": "1368606003002", "M": "1368606003003"}},
                           {"1368606003": 2399.0})}
    rows = rh.hm_cost_rows(parsed, info, TODAY)
    assert sorted(r["offer_id"] for r in rows) == ["1-HM-1368606003", "HM-1368606003-S", "HM1-1368606003-M"]
    assert {r["price"] for r in rows} == {2399.0}


def test_product_not_read_gets_no_row():
    assert rh.hm_cost_rows(_parsed("HM-4444444001-S"), {}, TODAY) == []


def test_clean_price():
    assert rh.clean_price(2399) == 2399.0
    assert rh.clean_price(0) is None and rh.clean_price(-5) is None
    assert rh.clean_price(None) is None and rh.clean_price("10") is None and rh.clean_price(True) is None
    assert rh.clean_price(float("inf")) is None and rh.clean_price(float("nan")) is None


def test_js_page_reads_real_price_fields():
    # field names confirmed on real H&M TR product pages, 2026-11-30
    assert "whitePriceValue" in rh.JS_PAGE and "redPriceValue" in rh.JS_PAGE and "prices" in rh.JS_PAGE


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_load_hm_costs_latest_wins_and_corrupt_line_skipped(tmp_path):
    p = tmp_path / "hm_price_history.jsonl"
    _write(p, [
        json.dumps({"date": "2026-11-29", "offer_id": "HM-1-S", "url": "u1", "price": 100, "currency": "TRY"}),
        "{not json",
        json.dumps({"date": "2026-11-29", "offer_id": "HM-2-S"}),
        "",
        json.dumps({"date": "2026-11-30", "offer_id": "HM-1-S", "url": "u1b", "price": 80.5, "currency": "TRY"}),
    ])
    assert mp.load_hm_costs(str(p)) == {"HM-1-S": (80.5, "u1b")}


def test_load_hm_costs_missing_file(tmp_path):
    assert mp.load_hm_costs(str(tmp_path / "nope.jsonl")) == {}
    assert mp.todays_hm_cost_offer_ids(str(tmp_path / "nope.jsonl"), today=TODAY) == set()


def test_todays_hm_cost_offer_ids(tmp_path):
    p = tmp_path / "hm_price_history.jsonl"
    _write(p, [
        json.dumps({"date": "2026-11-29", "offer_id": "HM-OLD", "price": 1}),
        json.dumps({"date": TODAY, "offer_id": "HM-NEW", "price": 2}),
        "garbage",
        json.dumps([1, 2]),
        json.dumps({"date": TODAY, "offer_id": "1-HM-NEW2", "price": 3}),
    ])
    assert mp.todays_hm_cost_offer_ids(str(p), today=TODAY) == {"HM-NEW", "1-HM-NEW2"}


def test_append_cost_rows_writes_jsonl(tmp_path):
    p = tmp_path / "out.jsonl"
    rows = [{"date": TODAY, "offer_id": "HM-1368606003-S", "url": "u", "price": 2399.0, "currency": "TRY"}]
    rh.append_cost_rows(rows, str(p))
    rh.append_cost_rows([], str(p))
    assert mp.load_hm_costs(str(p)) == {"HM-1368606003-S": (2399.0, "u")}
