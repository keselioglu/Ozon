"""Offline tests for planner_ui.pyw's Overview tab data shaping (snapshot v2) -- no Tk window, no network."""
import ast
import importlib.machinery
import importlib.util
import json
import os
import re
from datetime import datetime, timedelta

import pytest

import account_snapshot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(ROOT, "planner_ui.pyw")
NOW = datetime(2026, 11, 24, 14, 20, 0)


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui_overview", APP_PATH)
    spec = importlib.util.spec_from_loader("planner_ui_overview", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()

CATALOG = {"built": "2026-11-24T14:20:19", "fresh_hours": 26,
           "brands": {"M&S": {"live": 12838, "for_sale": 6243},
                      "H&M": {"live": 1273, "for_sale": 310},
                      "Oysho": {"live": 0, "for_sale": 0},
                      "Other": {"live": 0, "for_sale": 0}},
           "total": {"live": 14111, "for_sale": 6553}}

LIVE_IDS = {"built": "2026-11-24T14:20:19", "offer_ids": [
    "MS-T611234-Black-M", "MS-T611234-Black-L", "MS-T611234-Navy-M",
    "MS-T619999-Red-XL", "MS-T619999-Red-M", "MS-123456",
    "HM-1234567001-S", "HM-1234567001-M"]}

PRICES = {"built": "2026-11-24T14:20:19", "prices": {
    "MS-T611234-Black-M": 20.0, "MS-T611234-Black-L": 30.5, "MS-T611234-Navy-M": 75.0,
    "MS-T619999-Red-XL": 61.0, "HM-1234567001-S": 10.0}}

MS_LOW = {"offer_id": "MS-T611234-Black-M", "ratio_pct": 47.98, "cost_usd": 25.56, "price_usd": 53.27}
HM_LOW = {"offer_id": "HM-1234567001-S", "ratio_pct": 92.3, "cost_usd": 9.23, "price_usd": 10.0}
CAMP_MS_LOW = {"offer_id": "MS-T619999-Red-XL", "ratio_pct": 46.0, "cost_usd": 23.0, "price_usd": 50.0}

METRICS = {"version": 1, "built_at": "2026-11-24T10:00:05+03:00",
           "campaigns": {"live_skus": 812, "ratio_count": 640, "avg_ratio_pct": 38.24,
                         "min_ratio_pct": 21.0, "max_ratio_pct": 46.0,
                         "lowest_margin": {"M&S": CAMP_MS_LOW, "H&M": None}},
           "lowest_margin": {"live_prices_built": "2026-11-24T04:10:00",
                             "ratio_count": {"M&S": 12974, "H&M": 5000},
                             "brands": {"M&S": MS_LOW, "H&M": HM_LOW}},
           "sales": {"window_from": "2026-11-23T00:00:00+03:00", "window_to": "2026-11-24T10:00:00+03:00",
                     "revenue_usd": 1234.5, "orders": 17, "units": 21, "skus": 19,
                     "avg_ms_cost_pct": 41.3,
                     "warehouse_pct": {"small": 66.7, "regular": 33.3, "unknown": 0.0},
                     "brand_pct": {"M&S": 90.5, "H&M": 9.5, "Other": 0.0},
                     "top_category": {"label": "Pajama", "units": 6}, "non_usd_skipped": 0,
                     "window_hours": 48,
                     "max_cost_pct": {"pct": 58.4, "offer_id": "MS-T611234-Black-M", "brand": "M&S"},
                     "campaign_units_pct": 61.9}}

STOCK_HISTORY = [{"finished_at": "2026-11-24T05:10:00", "products_pushed_ok": 12000}]
PRICE_HISTORY = [{"finished_at": "2026-11-24T06:00:00", "pushed_ok": 6419}]


def _snapshot(metrics=METRICS):
    sm, reg = account_snapshot.SMALL_WAREHOUSE_ID, account_snapshot.REGULAR_WAREHOUSE_ID
    assignments = {"MS-T611234-Black-M": sm, "MS-T611234-Black-L": sm, "MS-T611234-Navy-M": reg,
                   "MS-T619999-Red-XL": 999, "HM-1234567001-S": sm}
    return account_snapshot.build_snapshot(CATALOG, LIVE_IDS, assignments, {}, now=NOW,
                                           prices=PRICES, overview_metrics=metrics,
                                           stock_history=STOCK_HISTORY, price_history=PRICE_HISTORY)


NULL_SNAP = {"version": 2, "built_at": "2026-11-24T10:00:00",
             "brands": {"M&S": {"offers": 5, "for_sale": None}, "H&M": {}, "Other": {"offers": 0}},
             "total": {"offers": 5, "for_sale": None, "stock_up_to_date": None, "price_up_to_date": None},
             "warehouses": None, "offers_by_warehouse": None,
             "campaigns": None, "sales": None, "metrics_built_at": None,
             "sources": {"catalog_status": {"status": "ok"}, "live_offer_ids": {"status": "missing"},
                         "warehouse_assignments": {"status": "ok"}}}

GARBAGE = (None, [], "x", 5, {"campaigns": [1], "sales": "x", "metrics_built_at": 12},
           {"metrics_built_at": "garbage", "campaigns": {}, "sales": {}},
           {"metrics_built_at": "2026-11-24T10:00:00", "campaigns": "nope", "sales": [1, 2]},
           {"metrics_built_at": "2026-11-24T10:00:00",
            "campaigns": {"live_skus": "x", "avg_ratio_pct": None, "min_ratio_pct": True, "ratio_count": 1.5},
            "sales": {"window_from": 3, "window_to": None, "revenue_usd": "1", "orders": None,
                      "units": "u", "skus": None, "warehouse_pct": [1], "brand_pct": "x",
                      "top_category": ["Pajama"], "avg_ms_cost_pct": float("nan")}})


# --- KPI cards -------------------------------------------------------------------

def test_kpi_cards_keys_and_titles():
    cards = ui.kpi_cards(_snapshot())
    assert [c["key"] for c in cards] == ["offers", "for_sale", "stock_up_to_date", "price_up_to_date"]
    assert [c["title"] for c in cards] == ["Total SKUs", "For sale", "Stock up to date (72h)",
                                           "Price up to date (24h)"]


def test_kpi_cards_values_split_and_share():
    cards = {c["key"]: c for c in ui.kpi_cards(_snapshot())}
    total = cards["offers"]
    assert total["value"] == "14,111"
    assert total["split"] == [("M&S", "12,838"), ("H&M", "1,273"), ("Oysho", "0"), ("Other", "0")]
    assert total["sub"] == "M&S 12,838 · H&M 1,273 · Oysho 0 · Other 0"
    assert total["share"] == "100.0%" and total["share_text"] == "100.0% of total SKUs"
    assert cards["for_sale"]["value"] == "6,553" and cards["for_sale"]["share"] == "46.4%"
    stock = cards["stock_up_to_date"]
    assert stock["split"][0] == ("M&S", "12,000") and stock["split"][3] == ("Other", "0")
    price = cards["price_up_to_date"]
    assert price["value"] == "6,419" and price["split"][1] == ("H&M", "0")
    assert price["share"] == "45.5%"
    assert "H&M: prices not pushed in the last 24h" in price["note"] and "Other: no price run" in price["note"]
    assert cards["offers"]["note"] is None


def test_kpi_cards_nulls_show_dash_not_zero():
    cards = ui.kpi_cards(NULL_SNAP)
    assert cards[0]["value"] == "5" and cards[0]["share"] == "100.0%"
    assert cards[1]["value"] == "—" and cards[1]["share"] == "—"
    assert cards[1]["split"] == [("M&S", "—"), ("H&M", "—"), ("Oysho", "—"), ("Other", "—")]
    assert cards[0]["split"][3] == ("Other", "0")
    for bad in (None, [], "x", {"total": [1], "brands": 3}):
        cards = ui.kpi_cards(bad)
        assert len(cards) == 4 and all(c["value"] == "—" and c["share"] == "—" for c in cards)


def test_oysho_row_and_split_from_snapshot():
    """Task #461: OYSH- / OYS- offers are their own Overview brand (Brands table + KPI split)."""
    snap = {"brands": {"M&S": {"offers": 10, "for_sale": 5}, "H&M": {"offers": 4, "for_sale": 2},
                       "Oysho": {"offers": 6, "for_sale": 3, "stock_up_to_date": 6, "price_up_to_date": 0},
                       "Other": {"offers": 1, "for_sale": 0}},
            "total": {"offers": 21, "for_sale": 10},
            "notes": {"price_up_to_date": {"Oysho": "no price run", "Other": "no price run"}}}
    rows = {r["brand"]: r for r in ui.brand_rows(snap)}
    assert rows["Oysho"] == {"brand": "Oysho", "skus": 6, "for_sale": 3, "for_sale_text": "3 (50%)"}
    cards = {c["key"]: c for c in ui.kpi_cards(snap)}
    assert ("Oysho", "6") in cards["offers"]["split"] and ("Oysho", "3") in cards["for_sale"]["split"]
    assert "Oysho: no price run" in cards["price_up_to_date"]["note"]
    assert ui.brand_tag("Oysho") == ("brand_Oysho",)


def test_old_snapshot_without_oysho_shows_dash():
    old = {"brands": {"M&S": {"offers": 10, "for_sale": 5}, "H&M": {"offers": 4, "for_sale": 2},
                      "Other": {"offers": 1, "for_sale": 0}},
           "total": {"offers": 15, "for_sale": 7}}
    rows = {r["brand"]: r for r in ui.brand_rows(old)}
    assert rows["Oysho"] == {"brand": "Oysho", "skus": None, "for_sale": None, "for_sale_text": "—"}
    cards = {c["key"]: c for c in ui.kpi_cards(old)}
    assert ("Oysho", "—") in cards["offers"]["split"]
    assert cards["offers"]["value"] == "15"


def test_share_pct_and_formatters():
    assert ui.share_pct(1, 3) == "33.3%"
    assert ui.share_pct(0, 0) == "—" and ui.share_pct(None, 5) == "—" and ui.share_pct(5, True) == "—"
    assert ui.fmt_num(12838) == "12,838" and ui.fmt_num(0) == "0"
    for v in (None, True, False, "5", 1.5):
        assert ui.fmt_num(v) == "—"
    assert ui.fmt_usd(1234.5) == "$1,234.50" and ui.fmt_usd(0) == "$0.00"
    for v in (None, True, "1", float("nan"), float("inf")):
        assert ui.fmt_usd(v) == "—" and ui.fmt_pct(v) == "—"
    assert ui.fmt_pct(38.24) == "38.2%"


# --- brands ---------------------------------------------------------------------

def test_brand_rows_only_brand_skus_for_sale():
    rows = ui.brand_rows(_snapshot())
    assert [r["brand"] for r in rows] == ["M&S", "H&M", "Oysho", "Other", "Total"]
    assert all(set(r) == {"brand", "skus", "for_sale", "for_sale_text"} for r in rows)
    assert rows[0] == {"brand": "M&S", "skus": 12838, "for_sale": 6243, "for_sale_text": "6,243 (49%)"}
    assert rows[-1] == {"brand": "Total", "skus": 14111, "for_sale": 6553, "for_sale_text": "6,553 (46%)"}
    assert ui.brand_rows(NULL_SNAP)[1] == {"brand": "H&M", "skus": None, "for_sale": None,
                                           "for_sale_text": "—"}
    assert [k for k, _, _ in ui.BRAND_TABLE_COLUMNS] == ["brand", "skus", "for_sale"]
    assert len(ui.brand_rows(None)) == 5


# --- warehouses -----------------------------------------------------------------

def test_fmt_pct0_and_for_sale_text():
    assert ui.fmt_pct0(41.6) == "42%" and ui.fmt_pct0(0) == "0%" and ui.fmt_pct0(99.5) == "100%"
    for bad in (None, "x", True, float("nan"), [], {}):
        assert ui.fmt_pct0(bad) == "—"
    assert ui.for_sale_text(12345, 14524) == "12,345 (85%)"
    assert ui.for_sale_text(0, 0) == "0 (—)" and ui.for_sale_text(5, None) == "5 (—)"
    for bad in (None, "x", -1, True):
        assert ui.for_sale_text(bad, 10) == "—"
    assert ui.for_sale_text(5, "garbage") == "5 (—)"


def test_overview_ai_spend_card():
    import ai_usage
    today = datetime(2026, 12, 18).date()
    lines = [{"date": "2026-12-17", "job": "content", "cost_usd": 0.5},
             {"date": "2026-12-17", "job": "new_products", "cost_usd": 1.0},
             {"date": "2026-12-14", "job": "new_products", "cost_usd": 5.5},
             {"date": "2026-12-18", "job": "content", "cost_usd": 0.0}]
    card = ui.overview_ai_spend_card(ai_usage.spend_summary(lines, today))
    assert card["title"] == "AI spend (Anthropic API)" and card["message"] is None
    assert card["lines"] == [("Last day", "$1.50 · 2 calls"), ("7-day average", "$1.00 / day")]
    empty = ui.overview_ai_spend_card(ai_usage.spend_summary([], today))
    assert empty["lines"] == [] and "nothing logged yet" in empty["message"]
    for bad in (None, "x", 5, [], {}, {"first_date": "2026-12-01", "yesterday": "x", "last_7": None}):
        c = ui.overview_ai_spend_card(bad)
        assert isinstance(c, dict) and c["title"] == ui.AI_SPEND_TITLE
        assert all(isinstance(v, str) for _, v in c["lines"])
        assert c["lines"] == [] or [n for n, _ in c["lines"]] == ["Last day", "7-day average"]


def test_sales_card_max_cost_without_offer_and_unknowns():
    m = json.loads(json.dumps(METRICS))
    m["sales"]["max_cost_pct"] = {"pct": 71.26, "offer_id": None, "brand": "H&M"}
    m["sales"]["campaign_units_pct"] = None
    lines = dict(ui.sales_card(_snapshot(m), NOW)["lines"])
    assert lines["Max cost/sale (sold)"] == "71%" and lines["Sold from campaigns"] == "—"
    del m["sales"]["max_cost_pct"]
    assert dict(ui.sales_card(_snapshot(m), NOW)["lines"])["Max cost/sale (sold)"] == "—"


def test_warehouse_rows_prices_formatted():
    columns, rows = ui.warehouse_rows(_snapshot())
    assert columns == ["Warehouse", "Live SKUs", "Avg price", "Min price", "Max price"]
    assert [r[0] for r in rows] == ["Small items", "Regular", "Unassigned", "Other 999"]
    by = {r[0]: r[1:] for r in rows}
    assert by["Small items"] == ["3", "$20.17", "$10.00", "$30.50"]
    assert by["Regular"] == ["1", "$75.00", "$75.00", "$75.00"]
    assert by["Unassigned"] == ["3", "—", "—", "—"]  # no prices for those SKUs
    assert by["Other 999"] == ["1", "$61.00", "$61.00", "$61.00"]
    assert ui.warehouse_note(_snapshot()) is None


def test_warehouse_rows_null_prices_and_unknown():
    snap = {"warehouses": {"Regular": {"skus": 4, "avg_price": None, "min_price": None, "max_price": None},
                           "Small items": {"skus": 2, "avg_price": 9.5, "min_price": "x", "max_price": 12}}}
    _, rows = ui.warehouse_rows(snap)
    assert rows == [["Small items", "2", "$9.50", "—", "$12.00"], ["Regular", "4", "—", "—", "—"]]
    columns, rows = ui.warehouse_rows(NULL_SNAP)
    assert rows == [] and columns[0] == "Warehouse"
    assert ui.warehouse_note(NULL_SNAP) == "Unknown: no live offer_id list"
    for bad in (None, [], {"warehouses": [1]}):
        assert ui.warehouse_rows(bad)[1] == []
    assert ui.warehouse_rows({"warehouses": {"Regular": "bad"}})[1] == [["Regular", "—", "—", "—", "—"]]


# --- campaigns / sales cards ----------------------------------------------------------

def test_campaign_card_values():
    card = ui.campaign_card(_snapshot(), NOW)
    assert card["title"] == "Campaigns" and card["message"] is None and card["stale"] is False
    assert card["lines"] == [("Live SKUs in campaigns", "812"), ("Avg cost/sale", "38.2%"),
                             ("Min cost/sale", "21.0%")]
    assert "640" in card["caption"]
    assert card["status_color"] is None


def test_sales_card_values():
    card = ui.sales_card(_snapshot(), NOW)
    assert card["title"] == "Sales last 48 hours" and card["message"] is None
    assert card["caption"].startswith("updated on Refresh · ") and " → " in card["caption"]
    assert "10:00" not in card["caption"].split(" · ")[0]
    lines = dict(card["lines"])
    assert lines["Revenue"] == "$1,234.50"
    assert lines["Orders"] == "17"
    assert lines["SKUs"] == "19 (21 units)"
    assert lines["Avg cost/sale"] == "41.3%"
    assert lines["Warehouse small / regular"] == "67% / 33%"
    assert lines["Brand sale %"] == "M&S 90% · H&M 10% · Other 0%"
    assert lines["Max cost/sale (sold)"] == "58% (MS-T611234-Black-M)"
    assert lines["Sold from campaigns"] == "62%"
    assert "Small / regular" not in lines
    assert lines["Top sold category"] == "Pajama (6 units)"
    assert card["status"] is None  # fresh: the caption already dates the window


def test_sales_card_unknown_warehouse_share_shown():
    m = json.loads(json.dumps(METRICS))
    m["sales"]["warehouse_pct"] = {"small": 50.0, "regular": 25.0, "unknown": 25.0}
    m["sales"]["top_category"] = None
    lines = dict(ui.sales_card(_snapshot(m), NOW)["lines"])
    assert lines["Warehouse small / regular"] == "50% / 25% (unknown 25%)"
    assert lines["Top sold category"] == "—"


def test_metrics_null_shows_no_data_text():
    for snap in (NULL_SNAP, _snapshot(metrics=None)):
        for card in (ui.campaign_card(snap, NOW), ui.sales_card(snap, NOW)):
            assert card["message"] == "No sales/campaign data yet: click Refresh"
            assert card["lines"] == [] and card["stale"] is False
    assert ui.sales_card(NULL_SNAP, NOW)["caption"] == "updated on Refresh · — → —"


def test_metrics_stale_flag():
    fresh = dict(_snapshot(), metrics_built_at="2026-11-23T12:20:00")  # exactly 26h
    stale = dict(_snapshot(), metrics_built_at="2026-11-23T12:19:59")
    for fn in (ui.campaign_card, ui.sales_card):
        assert fn(fresh, NOW)["stale"] is False and fn(fresh, NOW)["status_color"] is None
        card = fn(stale, NOW)
        assert card["stale"] is True and card["status_color"] == "warning"
        assert "stale" in card["status"] and "26h" in card["status"]
        assert card["lines"]  # stale data is still shown, just coloured


def test_metrics_cards_never_raise_on_garbage():
    for bad in GARBAGE:
        for fn in (ui.campaign_card, ui.sales_card):
            card = fn(bad, NOW)
            assert isinstance(card, dict) and card["title"]
            for _, value in card["lines"]:
                assert isinstance(value, str)
            card = fn(bad, None)  # no `now`
            assert isinstance(card, dict)
    card = ui.sales_card(GARBAGE[-1], NOW)
    lines = dict(card["lines"])
    assert lines["Revenue"] == "—" and lines["SKUs"] == "—" and lines["Top sold category"] == "—"
    assert lines["Avg cost/sale"] == "—"
    assert lines["Max cost/sale (sold)"] == "—" and lines["Sold from campaigns"] == "—"
    assert dict(ui.campaign_card(GARBAGE[-1], NOW)["lines"])["Live SKUs in campaigns"] == "—"
    msg = ui.campaign_card({"metrics_built_at": "2026-11-24T10:00:00", "campaigns": None}, NOW)["message"]
    assert msg and "campaign" in msg


# --- lowest margin: catalog card + campaign rows (task #238) --------------------------

MS_ROW = {"brand": "M&S", "ratio_text": "48.0%", "offer_text": "MS-T611234-Black-M",
          "offer_copy": "MS-T611234-Black-M", "amounts_text": "$25.56 / $53.27"}
HM_ROW = {"brand": "H&M", "ratio_text": "92.3%", "offer_text": "HM-1234567001-S",
          "offer_copy": "HM-1234567001-S", "amounts_text": "$9.23 / $10.00"}
DASH_ROW = {"ratio_text": "—", "offer_text": "—", "offer_copy": None, "amounts_text": "—"}
ROW_KEYS = {"brand", "ratio_text", "offer_text", "offer_copy", "amounts_text"}


def test_catalog_margin_card_values_and_caption():
    card = ui.catalog_margin_card(_snapshot(), NOW)
    assert card["title"] == ui.MARGIN_TITLE == "Lowest margin (cost / live price)"
    assert card["message"] is None and card["stale"] is False and card["status_color"] is None
    assert card["status"] is None  # like Sales: the age line only when stale
    assert card["rows"] == [MS_ROW, HM_ROW]
    assert card["caption"] == ("highest cost ÷ live Ozon price per brand · "
                               "12,974 M&S / 5,000 H&M SKUs with a cost")
    assert card["lines"] == [] and card["lowest"] == []
    assert ui.catalog_margin_card(_snapshot())["rows"] == [MS_ROW, HM_ROW]  # `now` optional


def test_catalog_margin_card_caption_without_counts():
    m = json.loads(json.dumps(METRICS))
    m["lowest_margin"]["ratio_count"] = {"M&S": 7}
    assert ui.catalog_margin_card(_snapshot(m), NOW)["caption"].endswith("7 M&S / — H&M SKUs with a cost")
    for bad in (None, "x", {"M&S": "7"}):
        m["lowest_margin"]["ratio_count"] = bad
        assert ui.catalog_margin_card(_snapshot(m), NOW)["caption"] == ui.MARGIN_CAPTION


def test_catalog_margin_card_stale_like_other_metrics_cards():
    fresh = dict(_snapshot(), metrics_built_at="2026-11-23T12:20:00")  # exactly 26h
    stale = dict(_snapshot(), metrics_built_at="2026-11-23T12:19:59")
    assert ui.catalog_margin_card(fresh, NOW)["stale"] is False
    card = ui.catalog_margin_card(stale, NOW)
    assert card["stale"] is True and card["status_color"] == "warning" and "26h" in card["status"]
    assert card["rows"] == [MS_ROW, HM_ROW]  # old data is still shown, just coloured


def test_catalog_margin_card_no_data_texts():
    assert ui.NO_MARGIN_DATA_TEXT == "No margin data in the last refresh: click Refresh"
    for snap in (NULL_SNAP, _snapshot(metrics=None)):  # no overview_metrics at all
        card = ui.catalog_margin_card(snap, NOW)
        assert card["message"] == ui.NO_METRICS_TEXT and card["rows"] == []
    m = {k: v for k, v in METRICS.items() if k != "lowest_margin"}  # older metrics file
    for snap in (_snapshot(m), dict(_snapshot(), lowest_margin=None), dict(_snapshot(), lowest_margin="x"),
                 dict(_snapshot(), lowest_margin={"brands": "x"}), dict(_snapshot(), lowest_margin={})):
        card = ui.catalog_margin_card(snap, NOW)
        assert card["message"] == ui.NO_MARGIN_DATA_TEXT and card["rows"] == [], snap.get("lowest_margin")
    # both brands without a priced cost (ratio_count 0): two dash rows, no message
    card = ui.catalog_margin_card(dict(_snapshot(), lowest_margin={
        "ratio_count": {"M&S": 0, "H&M": 0}, "brands": {"M&S": None, "H&M": None}}), NOW)
    assert card["rows"] == [dict(DASH_ROW, brand="M&S"), dict(DASH_ROW, brand="H&M")]
    assert card["message"] is None and card["caption"].endswith("0 M&S / 0 H&M SKUs with a cost")


GARBAGE_MARGIN = {"metrics_built_at": "2026-11-24T10:00:00", "lowest_margin": {
    "ratio_count": [1], "brands": {"M&S": "x", "H&M": {"offer_id": 5, "ratio_pct": "9",
                                                       "cost_usd": True, "price_usd": None}}}}


def test_catalog_margin_card_never_raises_on_garbage(monkeypatch):
    for bad in GARBAGE + (GARBAGE_MARGIN,):
        for now in (NOW, None, "x"):
            card = ui.catalog_margin_card(bad, now)
            assert isinstance(card, dict) and card["title"] == ui.MARGIN_TITLE
            assert isinstance(card["rows"], list) and card["lowest"] == []
            for row in card["rows"]:
                assert set(row) == ROW_KEYS
                assert all(isinstance(row[k], str) for k in ROW_KEYS - {"offer_copy"})
    card = ui.catalog_margin_card(GARBAGE_MARGIN, NOW)
    assert card["rows"] == [dict(DASH_ROW, brand="M&S"), dict(DASH_ROW, brand="H&M")]
    assert card["caption"] == ui.MARGIN_CAPTION

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(ui, "_metrics_card", boom)
    card = ui.catalog_margin_card(_snapshot(), NOW)  # unexpected error -> fallback card
    assert card and card["title"] == ui.MARGIN_TITLE and card["rows"] == [] and card["lowest"] == []
    assert card["message"] == ui.NO_MARGIN_DATA_TEXT
    card = ui.campaign_card(_snapshot(), NOW)
    assert card and card["lowest"] == [] and card["rows"] == [] and card["lines"] == []


def test_campaign_card_lowest_rows_lines_unchanged():
    card = ui.campaign_card(_snapshot(), NOW)
    assert card["lines"] == [("Live SKUs in campaigns", "812"), ("Avg cost/sale", "38.2%"),
                             ("Min cost/sale", "21.0%")]
    assert card["caption"] == "cost/sale over 640 SKUs with an M&S cost"
    assert card["lowest_title"] == ui.CAMPAIGN_MARGIN_TITLE == "Lowest margin (cost / campaign price)"
    assert card["lowest"] == [{"brand": "M&S", "ratio_text": "46.0%", "offer_text": "MS-T619999-Red-XL",
                               "offer_copy": "MS-T619999-Red-XL", "amounts_text": "$23.00 / $50.00"},
                              dict(DASH_ROW, brand="H&M")]
    assert card["rows"] == []
    # an older metrics file without campaigns.lowest_margin: same lines, no lowest rows
    m = json.loads(json.dumps(METRICS))
    del m["campaigns"]["lowest_margin"]
    old = ui.campaign_card(_snapshot(m), NOW)
    assert old["lines"] == card["lines"] and old["caption"] == card["caption"] and old["lowest"] == []
    for snap in (NULL_SNAP, dict(_snapshot(), campaigns=None)):
        assert ui.campaign_card(snap, NOW)["lowest"] == []


def test_every_metrics_card_has_rows_and_lowest_defaults():
    for bad in GARBAGE + (NULL_SNAP, _snapshot()):
        for fn in (ui.campaign_card, ui.sales_card, ui.catalog_margin_card):
            card = fn(bad, NOW)
            assert isinstance(card["rows"], list) and isinstance(card["lowest"], list)
    assert ui.sales_card(_snapshot(), NOW)["rows"] == [] and ui.sales_card(_snapshot(), NOW)["lowest"] == []
    assert ui._empty_card("X")["rows"] == [] and ui._empty_card("X")["lowest"] == []


def test_lowest_margin_rows_garbage():
    for bad in (None, [], "x", 5, True, ("M&S",)):
        assert ui.lowest_margin_rows(bad) == []
    assert ui.lowest_margin_rows({}) == [dict(DASH_ROW, brand="M&S"), dict(DASH_ROW, brand="H&M")]
    rows = ui.lowest_margin_rows({"M&S": {"offer_id": "  MS-1-42 ", "ratio_pct": 50, "cost_usd": 10,
                                          "price_usd": None},
                                  "H&M": {"offer_id": "—", "ratio_pct": float("nan"), "cost_usd": 1.0,
                                          "price_usd": 2.0},
                                  "Other": {"offer_id": "X-1"}})
    assert rows == [{"brand": "M&S", "ratio_text": "50.0%", "offer_text": "MS-1-42", "offer_copy": "MS-1-42",
                     "amounts_text": "—"},
                    {"brand": "H&M", "ratio_text": "—", "offer_text": "—", "offer_copy": None,
                     "amounts_text": "$1.00 / $2.00"}]  # Other has no cost source: no row
    for entry in ("x", 5, [1], {"offer_id": "   "}, {"offer_id": 12, "cost_usd": "1", "price_usd": "2"}):
        assert ui.lowest_margin_rows({"M&S": entry})[0] == dict(DASH_ROW, brand="M&S")


# --- staleness -----------------------------------------------------------------

def test_is_stale_at_26h_boundary():
    built = "2026-11-23T12:00:00"
    assert ui.is_stale(built, datetime(2026, 11, 24, 14, 0, 0)) is False  # exactly 26h: fresh
    assert ui.is_stale(built, datetime(2026, 11, 24, 14, 0, 1)) is True
    assert ui.is_stale(built, datetime(2026, 11, 24, 13, 59, 59)) is False


def test_is_stale_bad_values():
    for v in (None, "", "garbage", 12345, "2026-13-40"):
        assert ui.is_stale(v, NOW) is True


def test_parse_iso_tz_aware_becomes_naive_local():
    t = ui.parse_iso("2026-11-24T10:00:00+00:00")
    assert t is not None and t.tzinfo is None


def test_data_as_of_colour():
    assert ui.DATA_AS_OF_FRESH_HOURS == 24 and ui.ASOF_FONT_SIZE == 12
    assert ui.SNAPSHOT_STALE_HOURS == 26  # auto-refresh / metrics cards / old inputs keep 26h
    text, color = ui.data_as_of({"built_at": "2026-11-24T14:00:05"}, NOW)
    assert text == "data as of 2026-11-24 14:00" and color == "good"
    # 24h boundary: exactly 24h is still green, one second more is red
    at = (NOW - timedelta(hours=24)).isoformat(timespec="seconds")
    assert ui.data_as_of({"built_at": at}, NOW) == ("data as of 2026-11-23 14:20", "good")
    over = (NOW - timedelta(hours=24, seconds=1)).isoformat(timespec="seconds")
    assert ui.data_as_of({"built_at": over}, NOW) == ("data as of 2026-11-23 14:19 (older than 24h)",
                                                      "critical")
    # 25h is red although the 26h rule (auto-refresh, metrics cards) doesn't call it stale yet
    h25 = (NOW - timedelta(hours=25)).isoformat(timespec="seconds")
    assert ui.is_stale(h25, NOW) is False
    text, color = ui.data_as_of({"built_at": h25}, NOW)
    assert color == "critical" and text.endswith(" (older than 24h)") and "stale" not in text
    old = (NOW - timedelta(hours=26, seconds=1)).isoformat(timespec="seconds")
    text, color = ui.data_as_of({"built_at": old}, NOW)
    assert color == "critical" and "24h" in text and "26h" not in text
    assert ui.data_as_of({}, NOW) == ("data as of — (older than 24h)", "critical")
    for bad in ("garbage", None, 5):
        assert ui.data_as_of({"built_at": bad}, NOW) == ("data as of — (older than 24h)", "critical")
    # an aware `now` can't be compared with the naive stamp: still no exception
    assert ui.data_as_of({"built_at": "2026-11-24T14:00:05"},
                         NOW.astimezone())[1] in ("good", "critical")


def test_stale_hours_matches_catalog_status():
    with open(os.path.join(ROOT, "catalog_status.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    vals = [n.value.value for n in tree.body if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "FRESH_HOURS" for t in n.targets)]
    assert vals == [ui.SNAPSHOT_STALE_HOURS]


def test_sources_warnings():
    assert ui.sources_warnings(NULL_SNAP) == ["live_offer_ids missing"]
    assert ui.sources_warnings({}) == []


# --- removed sections stay removed ---------------------------------------------------

def test_sizes_and_catalog_freshness_are_gone():
    with open(APP_PATH, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    names |= {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Name)}
    for gone in ("size_rows", "freshness_rows", "SIZES_TOP_N", "on_toggle_sizes",
                 "_render_sizes", "_render_freshness", "CATALOG_MISSING_NOTE"):
        assert gone not in names, gone
    # task #400: the separate Products tab has its own 'Products' title and 'Sizes' column; the guard is
    # about the Overview, so only that tab's class and its PRODUCTS_* / TAB_PRODUCTS constants are left out
    # (2026-12-15: also New Product Adding's CATEGORY_TABLE_COLUMNS, the owner's Excel headings)
    # (task #439: also the Product DB tab's PRODUCT_DB_* constants: its Mapping worklist has a 'Products' column)
    products_tab = {id(n) for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "ProductsTab"
                    for n in ast.walk(c)}
    products_tab |= {id(n) for a in tree.body if isinstance(a, ast.Assign)
                     and any(isinstance(t, ast.Name) and (t.id.startswith(("PRODUCTS_", "PRODUCT_DB_")) or t.id in ("TAB_PRODUCTS", "CATEGORY_TABLE_COLUMNS"))
                             for t in a.targets)
                     for n in ast.walk(a)}
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
               and id(n) not in products_tab]
    assert not any("Catalog freshness" in s for s in strings)
    assert not any("Sizes" in s for s in strings)
    for word in ("Products", "Articles", "Unparsed"):
        assert not any(s == word for s in strings), word


# --- loading -------------------------------------------------------------------

def test_load_snapshot_states(tmp_path):
    p = tmp_path / "account_snapshot.json"
    assert ui.load_snapshot(p) == (None, "missing")
    assert ui.snapshot_placeholder("missing") == "No snapshot yet: click Refresh"

    p.write_text("{not json", encoding="utf-8")
    assert ui.load_snapshot(p) == (None, "corrupt")
    assert "corrupt" in ui.snapshot_placeholder("corrupt") and "Refresh" in ui.snapshot_placeholder("corrupt")

    p.write_text("[1, 2]", encoding="utf-8")
    assert ui.load_snapshot(p) == (None, "corrupt")
    p.write_text(json.dumps({"version": 2, "brands": {}}), encoding="utf-8")
    assert ui.load_snapshot(p) == (None, "corrupt")

    snap = _snapshot()
    p.write_text(json.dumps(snap), encoding="utf-8")
    data, state = ui.load_snapshot(p)
    assert state == "ok" and data["total"]["offers"] == 14111 and data["version"] == 2
    assert ui.snapshot_placeholder("ok") is None


def test_snapshot_written_by_script_loads(tmp_path):
    files = {"cs": CATALOG, "li": LIVE_IDS, "wh": {}, "pr": PRICES, "om": METRICS,
             "hm": {"date": "2026-11-20", "decisions": {}}}
    for name, data in files.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "sh.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "ph.jsonl").write_text("", encoding="utf-8")
    out = tmp_path / "account_snapshot.json"
    t = str(tmp_path)
    assert account_snapshot.main(["--out", str(out), "--catalog-status", f"{t}/cs.json",
                                  "--live-ids", f"{t}/li.json", "--warehouses", f"{t}/wh.json",
                                  "--prices", f"{t}/pr.json", "--overview-metrics", f"{t}/om.json",
                                  "--stock-history", f"{t}/sh.jsonl", "--price-history", f"{t}/ph.jsonl",
                                  "--hm-last-run", f"{t}/hm.json"]) == 0
    snap, state = ui.load_snapshot(out)
    assert state == "ok"
    assert ui.kpi_cards(snap)[0]["value"] == "14,111"
    _, rows = ui.warehouse_rows(snap)
    assert [r[0] for r in rows] == ["Unassigned"]
    assert rows[0][1] == str(len(LIVE_IDS["offer_ids"]))
    assert dict(ui.campaign_card(snap, NOW)["lines"])["Live SKUs in campaigns"] == "812"
    assert dict(ui.sales_card(snap, NOW)["lines"])["Orders"] == "17"


# --- commands stay read-only --------------------------------------------------------

READ_ONLY_SCRIPTS = {"catalog_status.py", "category_inventory.py", "account_snapshot.py",
                     "overview_refresh.py", "price_management.py"}  # price_management: owner 2026-12-15


def test_account_snapshot_command():
    assert ui.COMMANDS["account_snapshot"] == ["account_snapshot.py"]
    assert ui.TIMEOUTS["account_snapshot"] > 0
    assert set(ui.TIMEOUTS) == set(ui.COMMANDS)


def test_every_command_is_read_only():
    for action, argv in ui.COMMANDS.items():
        script = argv[0]
        if script == "upload_to_ozon.py":
            assert "--dry-run" in argv
        else:
            assert script in READ_ONLY_SCRIPTS, action
        assert not any("--apply" in a for a in argv)


def test_run_script_account_snapshot_not_found(tmp_path):
    rc, out = ui.run_script("account_snapshot", cwd=tmp_path)
    assert rc is None and "not found" in out


def test_overview_tab_registered_first():
    assert ui.tab_names()[0] == "Overview"
    assert ui.TAB_BUILDERS["Overview"] is ui.OverviewTab
    assert ui.DEFAULT_TAB == "New Product Adding"


# --- optional real-Tk smoke test (skipped without a display) ---------------------

def test_overview_renders_in_real_tk(tmp_path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0
                self.posted = []

            def post(self, fn, *args):
                self.posted.append((fn, args))

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        monkeypatch.setattr(ui, "HERE", tmp_path)
        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.OverviewTab(App(), frame)  # no snapshot yet: placeholder only
        texts = [w.cget("text") for w in walk(frame) if isinstance(w, tkinter.Label)]
        assert ui.NO_SNAPSHOT_TEXT in texts

        for snap in (_snapshot(), NULL_SNAP):
            (tmp_path / ui.ACCOUNT_SNAPSHOT_FILE).write_text(json.dumps(snap), encoding="utf-8")
            tab.load_local()
            texts = [w.cget("text") for w in walk(frame) if isinstance(w, tkinter.Label)]
            for title in ("Total SKUs", "Brands", "Sales last 48 hours", "AI spend (Anthropic API)"):
                assert title in texts
            assert "Campaigns" not in texts  # task #427: the Campaigns card is gone
            assert not any("Sizes" in t or "Catalog freshness" in t for t in texts)
        assert ui.NO_METRICS_TEXT in texts
        buttons = [w for w in walk(frame) if isinstance(w, tkinter.Button)]
        assert [b.cget("text") for b in buttons] == ["Refresh"]
    finally:
        root.destroy()


# --- auto-rebuild when stale (task #229) ----------------------------------------------

def _write_snap(path, built):
    snap = _snapshot()
    snap["built_at"] = built.isoformat(timespec="seconds")
    path.write_text(json.dumps(snap), encoding="utf-8")


def _touch(path, when):
    path.write_text("{}", encoding="utf-8")
    ts = when.timestamp()
    os.utime(path, (ts, ts))


def test_snapshot_needs_rebuild_missing_and_corrupt(tmp_path):
    p = tmp_path / "account_snapshot.json"
    assert ui.snapshot_needs_rebuild(p, [], NOW) is True
    p.write_text("{not json", encoding="utf-8")
    assert ui.snapshot_needs_rebuild(p, [], NOW) is True
    snap = _snapshot()
    snap["built_at"] = "garbage"
    p.write_text(json.dumps(snap), encoding="utf-8")
    assert ui.snapshot_needs_rebuild(p, [], NOW) is True


def test_snapshot_needs_rebuild_fresh_with_older_inputs(tmp_path):
    p = tmp_path / "account_snapshot.json"
    built = NOW - timedelta(minutes=10)
    _write_snap(p, built)
    inp = tmp_path / "price_update_history.jsonl"
    _touch(inp, built - timedelta(hours=3))
    assert ui.snapshot_needs_rebuild(p, [inp, tmp_path / "missing.json"], NOW) is False


def test_snapshot_needs_rebuild_input_newer(tmp_path):
    p = tmp_path / "account_snapshot.json"
    built = NOW - timedelta(minutes=10)
    _write_snap(p, built)
    old = tmp_path / "stock_update_history.jsonl"
    new = tmp_path / "price_update_history.jsonl"
    _touch(old, built - timedelta(hours=3))
    _touch(new, built + timedelta(minutes=5))
    assert ui.snapshot_needs_rebuild(p, [old, new], NOW) is True


def test_snapshot_needs_rebuild_too_old(tmp_path):
    p = tmp_path / "account_snapshot.json"
    _write_snap(p, NOW - timedelta(hours=2))
    assert ui.snapshot_needs_rebuild(p, [], NOW) is True
    assert ui.snapshot_needs_rebuild(p, [], NOW, max_age_hours=3) is False
    # the real 2026-11-25 snapshot opened on 2026-12-02
    _write_snap(p, datetime(2026, 11, 25, 11, 39))
    assert ui.snapshot_needs_rebuild(p, [], datetime(2026, 12, 2, 9, 0)) is True


def test_snapshot_needs_rebuild_bad_inputs_never_raise(tmp_path):
    p = tmp_path / "account_snapshot.json"
    _write_snap(p, NOW - timedelta(minutes=10))
    for args in ((None, None, None), (p, [None, 5, object(), "\0bad"], NOW), (p, 42, NOW),
                 (p, [], "not a date"), (p, [], NOW, "x"), (p, [], NOW, None), (12, [], NOW)):
        assert ui.snapshot_needs_rebuild(*args) in (True, False)
    assert ui.snapshot_needs_rebuild(p, [None, 5, "\0bad"], NOW) is False


def test_snapshot_input_files_match_account_snapshot():
    expected = {account_snapshot.CATALOG_STATUS_FILE, account_snapshot.WAREHOUSE_FILE,
                account_snapshot.LIVE_IDS_FILE, account_snapshot.LIVE_PRICES_FILE,
                account_snapshot.OVERVIEW_METRICS_FILE, account_snapshot.STOCK_HISTORY_FILE,
                account_snapshot.PRICE_HISTORY_FILE, account_snapshot.HM_LAST_RUN_FILE,
                account_snapshot.OYSHO_HISTORY_FILE}
    assert set(ui.SNAPSHOT_INPUT_FILES) == expected


class _FakeRoot:
    def __init__(self):
        self.after_calls = []

    def after(self, ms, fn):
        self.after_calls.append((ms, fn))


class _FakeVar:
    def __init__(self):
        self.value = ""

    def set(self, v):
        self.value = v


class _FakeBtn:
    def configure(self, **kw):
        pass


def _fake_tab(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "HERE", tmp_path)
    tab = object.__new__(ui.OverviewTab)
    tab.app = type("A", (), {})()
    tab.app.root = _FakeRoot()
    tab.app.posted = []
    tab.app.post = lambda fn, *a: tab.app.posted.append((fn, a))
    tab.busy = False
    tab.status_var = _FakeVar()
    tab.refresh_btn = _FakeBtn()
    tab.load_local = lambda: None
    return tab


def _fake_threads(monkeypatch):
    threads = []

    class T:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            threads.append(self.target)

    monkeypatch.setattr(ui.threading, "Thread", T)
    return threads


def test_auto_check_rebuilds_when_stale_and_reschedules(tmp_path, monkeypatch):
    tab = _fake_tab(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(ui, "run_script", lambda action: calls.append(action) or (0, "ok"))
    threads = _fake_threads(monkeypatch)
    tab._auto_check()  # no snapshot on open -> the full refresh (task #232)
    assert tab.busy is True and len(threads) == 1
    assert tab.app.root.after_calls[-1] == (ui.OVERVIEW_AUTO_EVERY_MS, tab._auto_check)

    tab._auto_check()  # busy -> no second run
    assert len(threads) == 1
    tab.on_refresh()  # the button too
    assert len(threads) == 1

    threads[0]()  # worker: result handed back through app.post only
    assert calls == ["overview_refresh"]
    fn, args = tab.app.posted[0]
    fn(*args)
    assert tab.busy is False
    assert tab.status_var.value.startswith("Auto-refreshed ") and tab.status_var.value.endswith(
        "overview_refresh.py ok")

    # later ticks never start the full refresh again; the offline rebuild still runs
    tab._auto_check()
    assert len(threads) == 2
    threads[1]()
    assert calls == ["overview_refresh", "account_snapshot"]
    fn, args = tab.app.posted[1]
    fn(*args)
    assert tab.status_var.value.endswith("account_snapshot.py ok")


def test_auto_check_skips_fresh_snapshot(tmp_path, monkeypatch):
    tab = _fake_tab(tmp_path, monkeypatch)
    _write_snap(tmp_path / ui.ACCOUNT_SNAPSHOT_FILE, datetime.now() - timedelta(minutes=5))
    monkeypatch.setattr(ui, "run_script", lambda action: pytest.fail("must not run"))
    started = []
    monkeypatch.setattr(ui.threading, "Thread", lambda **kw: started.append(kw))
    tab._auto_check()
    assert started == [] and tab.busy is False
    assert len(tab.app.root.after_calls) == 1


# --- full refresh, old inputs, auto-refresh on open (task #232) ---------------------

def _sourced_snap(built_at, stamps, statuses=None):
    """A snapshot whose sources carry the given stamps (built / date) with status ok."""
    snap = _snapshot()
    snap["built_at"] = built_at.isoformat(timespec="seconds")
    statuses = statuses or {}
    sources = {}
    for name, field in ui.INPUT_STAMP_FIELDS:
        sources[name] = {"path": name, "status": statuses.get(name, "ok"), "mtime": None,
                         field: stamps.get(name)}
    snap["sources"] = sources
    return snap


def _fresh_stamps(now):
    t = (now - timedelta(hours=1)).isoformat(timespec="seconds")
    return {"catalog_status": t, "live_offer_ids": t, "live_prices": t,
            "overview_metrics": (now - timedelta(hours=2)).astimezone().isoformat(timespec="seconds"),
            "hm_last_run": now.strftime("%Y-%m-%d")}


def test_stale_inputs_old_catalog_status_with_fresh_built_at():
    stamps = _fresh_stamps(NOW)
    stamps["catalog_status"] = (NOW - timedelta(days=6)).isoformat(timespec="seconds")
    snap = _sourced_snap(NOW, stamps)
    assert ui.stale_inputs(snap, NOW) == ["catalog_status (2026-11-18 14:20)"]
    text, color = ui.data_as_of(snap, NOW)
    assert color == "critical" and text == "data as of 2026-11-24 14:20"
    assert ui.old_inputs_text(snap, NOW) == "Old inputs (over 26h): catalog_status (2026-11-18 14:20)"


def test_stale_inputs_all_fresh():
    snap = _sourced_snap(NOW, _fresh_stamps(NOW))
    assert ui.stale_inputs(snap, NOW) == []
    assert ui.data_as_of(snap, NOW) == ("data as of 2026-11-24 14:20", "good")
    assert ui.old_inputs_text(snap, NOW) is None


def test_stale_inputs_missing_unparsable_and_not_ok():
    stamps = _fresh_stamps(NOW)
    stamps["live_prices"] = None
    stamps["overview_metrics"] = "garbage"
    stamps["live_offer_ids"] = "2026-11-01T00:00:00"
    snap = _sourced_snap(NOW, stamps, statuses={"live_offer_ids": "corrupt"})
    # live_offer_ids isn't ok: that's sources_warnings' job, not an old input
    assert ui.stale_inputs(snap, NOW) == ["live_prices (no date)", "overview_metrics (no date)"]
    assert ui.sources_warnings(snap) == ["live_offer_ids corrupt"]


def test_stale_inputs_hm_date_only_counts_to_end_of_day():
    stamps = _fresh_stamps(NOW)
    stamps["hm_last_run"] = "2026-11-23"  # end of 23 Nov is 14h20m before NOW: fresh
    assert ui.stale_inputs(_sourced_snap(NOW, stamps), NOW) == []
    stamps["hm_last_run"] = "2026-11-22"  # end of 22 Nov is 38h before NOW
    assert ui.stale_inputs(_sourced_snap(NOW, stamps), NOW) == ["hm_last_run (2026-11-22)"]


def test_stale_inputs_26h_boundary_and_names_filter():
    stamps = _fresh_stamps(NOW)
    stamps["catalog_status"] = (NOW - timedelta(hours=26)).isoformat(timespec="seconds")
    assert ui.stale_inputs(_sourced_snap(NOW, stamps), NOW) == []  # exactly 26h: fresh
    stamps["catalog_status"] = (NOW - timedelta(hours=26, seconds=1)).isoformat(timespec="seconds")
    stamps["hm_last_run"] = "2026-11-01"
    snap = _sourced_snap(NOW, stamps)
    assert [s.split(" ")[0] for s in ui.stale_inputs(snap, NOW)] == ["catalog_status", "hm_last_run"]
    assert ui.stale_inputs(snap, NOW, ("hm_last_run",)) == ["hm_last_run (2026-11-01)"]


def test_stale_inputs_never_raises():
    for bad in (None, [], "x", 5, {"sources": "x"}, {"sources": {"catalog_status": "ok"}},
                {"sources": {"catalog_status": {"status": "ok", "built": 5}}}):
        for now in (NOW, None, "x"):
            out = ui.stale_inputs(bad, now)
            assert isinstance(out, list)
            assert ui.data_as_of(bad, NOW)[1] == "critical"  # no built_at: red
    assert ui.stale_inputs({"sources": {"catalog_status": {"status": "ok", "built": 5}}}, NOW) == [
        "catalog_status (no date)"]
    assert ui.stale_inputs(NULL_SNAP, NOW) == ["catalog_status (no date)"]


def test_needs_auto_refresh():
    fresh = _fresh_stamps(NOW)
    assert ui.needs_auto_refresh("missing", None, NOW) is True
    assert ui.needs_auto_refresh("corrupt", None, NOW) is True
    assert ui.needs_auto_refresh("ok", None, NOW) is True
    assert ui.needs_auto_refresh("ok", _sourced_snap(NOW - timedelta(hours=27), fresh), NOW) is True
    assert ui.needs_auto_refresh("ok", _sourced_snap(NOW - timedelta(hours=1), fresh), NOW) is False
    snap = dict(_snapshot(), built_at=(NOW - timedelta(hours=1)).isoformat())  # no ok sources
    assert ui.needs_auto_refresh("ok", snap, NOW) is False
    assert ui.needs_auto_refresh("ok", dict(snap, built_at="garbage"), NOW) is True
    # a fresh built_at on old Ozon inputs still refreshes ...
    old = dict(fresh, catalog_status=(NOW - timedelta(days=6)).isoformat(timespec="seconds"))
    assert ui.needs_auto_refresh("ok", _sourced_snap(NOW - timedelta(hours=1), old), NOW) is True
    # ... but an old H&M stock run can't be fixed by a refresh, so it doesn't trigger one
    hm_old = dict(fresh, hm_last_run="2026-11-01")
    assert ui.needs_auto_refresh("ok", _sourced_snap(NOW - timedelta(hours=1), hm_old), NOW) is False
    for bad in (None, [], "x", 5):
        assert ui.needs_auto_refresh("ok", bad, NOW) is True
        assert ui.needs_auto_refresh("ok", _sourced_snap(NOW, fresh), bad) in (True, False)


def test_overview_refresh_command_and_timeout():
    assert ui.COMMANDS["overview_refresh"] == ["overview_refresh.py"]
    assert ui.TIMEOUTS["overview_refresh"] == 40 * 60
    assert ui.OVERVIEW_REFRESH_ACTION == "overview_refresh"
    assert ui.OVERVIEW_FOOTNOTE == "Refresh reads Ozon (read-only) and rebuilds the snapshot."


def test_sales_and_campaign_texts_point_at_refresh():
    snap = dict(_snapshot(), sales=None, campaigns=None)
    assert ui.sales_card(snap, NOW)["message"] == "No sales data in the last refresh: click Refresh"
    assert ui.sales_card(snap, NOW)["caption"] == "updated on Refresh · — → —"
    assert ui.campaign_card(snap, NOW)["message"] == "No campaign data in the last refresh: click Refresh"
    with open(APP_PATH, encoding="utf-8") as f:
        src = f.read()
    assert "updated daily 10:00" not in src and "in the last daily report" not in src


def test_refresh_status_texts():
    when = datetime(2026, 12, 2, 9, 5)
    assert ui.refresh_running_text("overview_refresh", False, when) == (
        "Refreshing from Ozon (catalog, campaigns, sales) since 09:05… (takes several minutes)")
    assert ui.refresh_running_text("overview_refresh", True, when).startswith(
        "Auto-refresh: refreshing from Ozon (catalog, campaigns, sales) since 09:05…")
    assert ui.refresh_running_text("account_snapshot", True, when) == (
        "Auto-refresh: running account_snapshot.py since 09:05…")
    out = ("catalog_status: exit 1, 3.0s | boom\noverview_metrics: exit timeout/not started, 900.0s\n"
           "account_snapshot: exit 0, 1.2s\n")
    assert ui.refresh_failed_steps(out) == ["catalog_status", "overview_metrics"]
    assert ui.refresh_failed_steps(None) == []
    assert ui.refresh_done_text("overview_refresh", 0, out, False, when) == (
        "Refreshed 09:05: overview_refresh.py ok (failed: catalog_status, overview_metrics)")
    assert ui.refresh_done_text("overview_refresh", 0, "account_snapshot: exit 0, 1.0s", True, when) == (
        "Auto-refreshed 09:05: overview_refresh.py ok")
    assert ui.refresh_done_text("overview_refresh", 1, "account_snapshot: exit 1, 1.0s | bad", False,
                                when) == ("Refreshed 09:05: overview_refresh.py failed "
                                          "(account_snapshot: exit 1, 1.0s | bad)")
    assert ui.refresh_done_text("overview_refresh", None, "Timed out after 2400s.", False, when).endswith(
        "overview_refresh.py not run (Timed out after 2400s.)")


def test_refresh_button_runs_overview_refresh(tmp_path, monkeypatch):
    tab = _fake_tab(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(ui, "run_script", lambda action: calls.append(action) or (0, "ok"))
    threads = _fake_threads(monkeypatch)
    assert tab.on_refresh() is True
    assert tab.status_var.value.startswith("Refreshing from Ozon (catalog, campaigns, sales) since ")
    assert tab.on_refresh() is False  # busy guard
    threads[0]()
    assert calls == ["overview_refresh"]
    # the worker touched nothing but run_script and app.post
    assert tab.busy is True and tab.status_var.value.startswith("Refreshing")
    loaded = []
    tab.load_local = lambda: loaded.append(1)
    fn, args = tab.app.posted[0]
    fn(*args)
    assert tab.busy is False and loaded == [1]
    assert tab.status_var.value.startswith("Refreshed ") and tab.status_var.value.endswith(
        "overview_refresh.py ok")


def test_auto_check_full_refresh_once_per_session_when_old(tmp_path, monkeypatch):
    tab = _fake_tab(tmp_path, monkeypatch)
    _write_snap(tmp_path / ui.ACCOUNT_SNAPSHOT_FILE, datetime.now() - timedelta(hours=27))
    calls = []
    monkeypatch.setattr(ui, "run_script", lambda action: calls.append(action) or (0, "ok"))
    threads = _fake_threads(monkeypatch)
    tab._auto_check()
    assert tab.status_var.value.startswith("Auto-refresh: refreshing from Ozon")
    threads[0]()
    assert calls == ["overview_refresh"]
    fn, args = tab.app.posted[0]
    fn(*args)
    tab._auto_check()  # still 27h old (fake run): only the offline rebuild, never a second full one
    threads[1]()
    assert calls == ["overview_refresh", "account_snapshot"]


def test_auto_check_fresh_snapshot_with_old_inputs_full_refresh(tmp_path, monkeypatch):
    tab = _fake_tab(tmp_path, monkeypatch)
    now = datetime.now()
    stamps = dict(_fresh_stamps(now), catalog_status=(now - timedelta(days=6)).isoformat(timespec="seconds"))
    (tmp_path / ui.ACCOUNT_SNAPSHOT_FILE).write_text(
        json.dumps(_sourced_snap(now - timedelta(minutes=5), stamps)), encoding="utf-8")
    calls = []
    monkeypatch.setattr(ui, "run_script", lambda action: calls.append(action) or (0, "ok"))
    threads = _fake_threads(monkeypatch)
    tab._auto_check()
    threads[0]()
    assert calls == ["overview_refresh"]


def test_auto_check_skips_full_refresh_when_button_already_running(tmp_path, monkeypatch):
    tab = _fake_tab(tmp_path, monkeypatch)  # no snapshot at all
    monkeypatch.setattr(ui, "run_script", lambda action: (0, "ok"))
    threads = _fake_threads(monkeypatch)
    tab.on_refresh()  # clicked before the first auto check
    tab._auto_check()
    assert len(threads) == 1 and tab.auto_full_pending is False


def test_overview_refresh_path_in_source():
    """AST: the Refresh button's command is on_refresh, which starts OVERVIEW_REFRESH_ACTION;
    the worker only calls run_script and app.post (never Tk)."""
    with open(APP_PATH, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "OverviewTab")
    methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
    button_cmds = [c.args[2].attr for c in ast.walk(methods["__init__"]) if isinstance(c, ast.Call)
                   and isinstance(c.func, ast.Attribute) and c.func.attr == "button"]
    assert button_cmds == ["on_refresh"]
    names = {n.id for n in ast.walk(methods["on_refresh"]) if isinstance(n, ast.Name)}
    assert "OVERVIEW_REFRESH_ACTION" in names
    work = next(n for n in ast.walk(methods["_start"]) if isinstance(n, ast.FunctionDef) and n.name == "work")
    called = {c.func.attr if isinstance(c.func, ast.Attribute) else c.func.id
              for c in ast.walk(work) if isinstance(c, ast.Call)}
    assert called == {"run_script", "post"}


def test_overview_shows_old_inputs_line_in_real_tk(tmp_path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0

            def post(self, fn, *args):
                pass

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        monkeypatch.setattr(ui, "HERE", tmp_path)
        now = datetime.now()
        old_cs = (now - timedelta(days=6)).replace(second=0, microsecond=0)
        stamps = dict(_fresh_stamps(now), catalog_status=old_cs.isoformat(timespec="seconds"))
        snap = _sourced_snap(now, stamps, statuses={"live_offer_ids": "missing"})
        (tmp_path / ui.ACCOUNT_SNAPSHOT_FILE).write_text(json.dumps(snap), encoding="utf-8")
        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.OverviewTab(App(), frame)
        texts = [w.cget("text") for w in walk(frame) if isinstance(w, tkinter.Label)]
        assert "Sources not ok: live_offer_ids missing" in texts
        assert f"Old inputs (over 26h): catalog_status ({old_cs:%Y-%m-%d %H:%M})" in texts
        assert ui.OVERVIEW_FOOTNOTE in texts
        assert tab.asof_label.cget("fg") == ui.STATUS["critical"]
    finally:
        root.destroy()


def _click(widget):
    """Runs widget's <Button-1> binding without mapping the window (event_generate needs a
    viewable widget): the %-fields get harmless values, %W the widget itself."""
    script = widget.bind("<Button-1>")
    assert script
    widget.tk.eval(re.sub(r"%[A-Za-z#]", lambda m: widget._w if m.group() == "%W" else "0", script))


def test_overview_margin_cards_and_click_to_copy_in_real_tk(tmp_path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    calls = []
    # never touch the owner's real clipboard from a test
    monkeypatch.setattr(ui, "copy_to_clipboard", lambda w, t: calls.append((w, t)) or True)
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0

            def post(self, fn, *args):
                pass

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        monkeypatch.setattr(ui, "HERE", tmp_path)
        now = datetime.now()
        snap = _sourced_snap(now, _fresh_stamps(now))
        snap["metrics_built_at"] = (now - timedelta(hours=1)).isoformat(timespec="seconds")
        (tmp_path / ui.ACCOUNT_SNAPSHOT_FILE).write_text(json.dumps(snap), encoding="utf-8")
        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.OverviewTab(App(), frame)

        # 'data as of': 12pt bold, green while fresh
        family, size, *style = root.tk.splitlist(tab.asof_label.cget("font"))
        assert int(size) == ui.ASOF_FONT_SIZE == 12 and "bold" in style
        assert tab.asof_label.cget("fg") == ui.STATUS["good"]
        assert tab.asof_label.cget("text") == f"data as of {now:%Y-%m-%d %H:%M}"

        labels = [w for w in walk(frame) if isinstance(w, tkinter.Label)]
        texts = [w.cget("text") for w in labels]
        assert "Lowest margin (cost / live price)" in texts
        # task #427: the Campaigns card (and its campaign-price rows) is gone
        assert "Lowest margin (cost / campaign price)" not in texts
        assert texts.count(ui.STOCK_EXAMPLES_COPY_HINT) == 1  # the catalog rows grid
        for head in ui.MARGIN_COLUMNS:
            assert head in texts
        assert "$25.56 / $53.27" in texts and "48.0%" in texts and "92.3%" in texts

        # layout: two column stacks under the KPI cards, so the tab fits the default window:
        # left Brands, Warehouses, Lowest margin (under Warehouses); right Sales, AI spend
        def section_of(title):
            return next(w for w in labels if w.cget("text") == title).master

        def place(title):
            sec = section_of(title)
            return int(sec.master.grid_info()["column"]), int(sec.grid_info()["row"])

        assert [place(t) for t in ("Brands", "Warehouses (prices in USD)", ui.MARGIN_TITLE)] == [
            (0, 0), (0, 1), (0, 2)]
        assert [place(t) for t in (ui.SALES_TITLE, ui.AI_SPEND_TITLE)] == [(1, 0), (1, 1)]
        assert ui.CAMPAIGNS_TITLE not in texts
        assert section_of(ui.MARGIN_TITLE).master is section_of("Brands").master

        offers = {w.cget("text"): w for w in labels if str(w.cget("cursor")) == "hand2"}
        assert set(offers) == {"MS-T611234-Black-M", "HM-1234567001-S"}
        for o in offers.values():
            assert o.bind("<Button-1>")
        buttons = [w for w in walk(frame) if isinstance(w, tkinter.Button)]
        assert [b.cget("text") for b in buttons] == ["Refresh"]

        def hint_of(offer):
            return next(w for w in offer.master.winfo_children() if isinstance(w, tkinter.Label)
                        and w.cget("text").startswith(("copied ", ui.STOCK_EXAMPLES_COPY_HINT)))

        def run_pending_restore():
            aid = tab._copy_after_id
            script = root.tk.splitlist(root.tk.call("after", "info", aid))[0]
            root.tk.call("after", "cancel", aid)
            root.tk.eval(script)

        ms = offers["MS-T611234-Black-M"]
        hint = hint_of(ms)
        _click(ms)
        assert calls == [(root, "MS-T611234-Black-M")]
        assert hint.cget("text") == "copied MS-T611234-Black-M" and hint.cget("fg") == ui.STATUS["good"]
        run_pending_restore()
        assert hint.cget("text") == ui.STOCK_EXAMPLES_COPY_HINT and tab._copy_after_id is None

        camp = offers["HM-1234567001-S"]
        camp_hint = hint_of(camp)
        _click(camp)
        assert calls[-1] == (root, "HM-1234567001-S")
        assert camp_hint.cget("text") == "copied HM-1234567001-S"
        tab.load_local()  # a reload destroys the cards before the restore runs: ignored
        assert not camp_hint.winfo_exists()
        run_pending_restore()
        assert errors == []

        # an old snapshot turns 'data as of' red
        snap["built_at"] = (now - timedelta(hours=25)).isoformat(timespec="seconds")
        (tmp_path / ui.ACCOUNT_SNAPSHOT_FILE).write_text(json.dumps(snap), encoding="utf-8")
        tab.load_local()
        assert tab.asof_label.cget("fg") == ui.STATUS["critical"]
        assert tab.asof_label.cget("text").endswith(" (older than 24h)")
    finally:
        root.destroy()


def test_overview_scrolls_only_when_the_cards_do_not_fit_in_real_tk(tmp_path, monkeypatch):
    """The Overview body doesn't fit a short window (e.g. the 980x640 minimum) since the
    margin cards: it scrolls then, and only then shows a scrollbar. Heights are faked (a
    withdrawn window lays nothing out)."""
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0

            def post(self, fn, *args):
                pass

        class Wheel:
            delta = -120  # one notch down

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        monkeypatch.setattr(ui, "HERE", tmp_path)
        (tmp_path / ui.ACCOUNT_SNAPSHOT_FILE).write_text(json.dumps(_snapshot()), encoding="utf-8")
        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.OverviewTab(App(), frame)
        assert tab.body.master is tab.body_canvas  # the cards live in the scrolling canvas
        assert tab.body_scroll.winfo_manager() == ""  # nothing measured yet: no scrollbar

        heights = {"cards": 900, "visible": 500}
        tab.body.winfo_reqheight = lambda: heights["cards"]
        tab.body_canvas.winfo_height = lambda: heights["visible"]
        scrolled = []
        tab.body_canvas.yview_scroll = lambda n, what: scrolled.append((n, what))

        tab._update_body_scroll()  # too tall: scrollbar shown, the region covers every card
        assert tab.body_scroll.winfo_manager() == "pack"
        assert float(root.tk.splitlist(tab.body_canvas.cget("scrollregion"))[3]) == 900
        tab._on_wheel(Wheel())
        assert scrolled == [(1, "units")]

        heights["cards"] = 400  # fits again: no scrollbar, no wheel scrolling
        tab._update_body_scroll()
        assert tab.body_scroll.winfo_manager() == ""
        tab._on_wheel(Wheel())
        assert scrolled == [(1, "units")]
        buttons = [w for w in walk(frame) if isinstance(w, tkinter.Button)]
        assert [b.cget("text") for b in buttons] == ["Refresh"]
    finally:
        root.destroy()
