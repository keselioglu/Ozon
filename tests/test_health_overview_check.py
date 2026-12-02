"""Offline tests for health_overview_check.py's lowest-margin and UI-helper checks (tasks #238/#239).
No rebuild, no subprocess, no network."""
import copy
from datetime import datetime

import health_overview_check as hc

NOW = datetime(2026, 12, 2, 12, 0, 0)
ENTRY = {"offer_id": "MS-T611234-Black-M", "ratio_pct": 47.98, "cost_usd": 25.56, "price_usd": 53.27}
HM_ENTRY = {"offer_id": "HM-1234567001-S", "ratio_pct": 92.3, "cost_usd": 9.23, "price_usd": 10.0}
CAMPAIGN_ENTRY = {"offer_id": "MS-T619876-Navy-L", "ratio_pct": 45.9, "cost_usd": 20.0, "price_usd": 43.57}
LM_PROBLEMS = (hc.NO_LOWEST_MARGIN, hc.NO_MS_LOWEST_MARGIN, hc.NO_CAMPAIGN_LOWEST_MARGIN)

FULL = {"live_prices_built": "2026-12-02T11:20:00", "ratio_count": {"M&S": 12974, "H&M": 5000},
        "brands": {"M&S": ENTRY, "H&M": HM_ENTRY}}


def _snap(lowest_margin=FULL, hm_offers=5000, ms_offers=12974, metrics_status="ok", campaigns="default"):
    if campaigns == "default":
        campaigns = {"live_skus": 3, "ratio_count": 3, "avg_ratio_pct": 40.1, "min_ratio_pct": 30.2,
                     "max_ratio_pct": 45.9, "lowest_margin": {"M&S": CAMPAIGN_ENTRY, "H&M": None}}
    src = {"path": "overview_metrics.json", "status": metrics_status, "mtime": "2026-12-02T11:29:00",
           "built": "2026-12-02T11:29:00"}
    total = (ms_offers or 0) + hm_offers
    return {"version": 2, "built_at": "2026-12-02T11:30:00", "sources": {"overview_metrics": src},
            "brands": {"M&S": {"offers": ms_offers, "for_sale": 6000, "live_ids_count": ms_offers,
                               "stock_up_to_date": 1, "price_up_to_date": 1},
                       "H&M": {"offers": hm_offers, "for_sale": 300, "live_ids_count": hm_offers,
                               "stock_up_to_date": 1, "price_up_to_date": 1},
                       "Other": {"offers": 0, "for_sale": 0, "live_ids_count": 0,
                                 "stock_up_to_date": 0, "price_up_to_date": 0}},
            "total": {"offers": total, "for_sale": 6300, "live_ids_count": total,
                      "stock_up_to_date": 2, "price_up_to_date": 2},
            "up_to_date": {"hours": 24, "runs": {}}, "notes": {},
            "warehouses": {"small": {"skus": 10, "by_brand": {"M&S": 10}, "price_count": 10,
                                     "avg_price": 30.0, "min_price": 10.0, "max_price": 59.0}},
            "offers_by_warehouse": {"total": {"small": 10}, "by_brand": {"M&S": {"small": 10}}},
            "metrics_built_at": "2026-12-02T11:29:00",
            "campaigns": campaigns,
            "sales": {"window_from": "2026-12-01T00:00:00", "window_to": "2026-12-02T11:29:00",
                      "revenue_usd": 100.0, "orders": 2, "units": 3, "skus": 3},
            "lowest_margin": copy.deepcopy(lowest_margin)}


def _lm_problems(problems):
    return [p for p in problems if p in LM_PROBLEMS]


def test_complete_snapshot_has_no_lowest_margin_problems():
    assert hc.check_lowest_margin(_snap()) == []
    assert hc.check_snapshot(_snap(), NOW) == []
    assert hc.check_snapshot(_snap(), NOW, rebuilt=False) == []


def test_missing_top_level_lowest_margin_is_problem_a():
    for bad in (None, "x", [], 0):
        problems = hc.check_snapshot(_snap(bad), NOW)
        assert problems == ["lowest margin missing from the Overview data "
                            "(overview_metrics.json has no lowest_margin)"], bad
    # the key absent altogether (an overview_metrics.json from before task #237)
    snap = _snap()
    del snap["lowest_margin"]
    assert hc.check_snapshot(snap, NOW) == [hc.NO_LOWEST_MARGIN]
    # --no-rebuild looks at the same data: a stale Overview without the block is reported too
    assert hc.check_snapshot(_snap(None), NOW, rebuilt=False) == [hc.NO_LOWEST_MARGIN]


def test_missing_ms_lowest_margin_while_ms_has_offers_is_problem_b():
    msg = "lowest margin: no M&S offer with a cost and a live price"
    for brands in ({"M&S": None, "H&M": HM_ENTRY}, {"H&M": HM_ENTRY}, {"M&S": {}, "H&M": HM_ENTRY},
                   {"M&S": {"offer_id": ""}, "H&M": HM_ENTRY}, {"M&S": {"offer_id": None}}, "x", None):
        lm = dict(FULL, ratio_count={"M&S": 0, "H&M": 5000}, brands=brands)
        assert hc.check_snapshot(_snap(lm), NOW) == [msg], brands
    assert hc.check_snapshot(_snap({}), NOW) == [msg]
    # no M&S offers: nothing to report
    lm = dict(FULL, brands={"M&S": None, "H&M": HM_ENTRY})
    for ms_offers in (0, None):
        assert _lm_problems(hc.check_snapshot(_snap(lm, ms_offers=ms_offers), NOW)) == [], ms_offers


def test_hm_gaps_are_not_flagged():
    lm = dict(FULL, ratio_count={"M&S": 12974, "H&M": 0}, brands={"M&S": ENTRY, "H&M": None})
    assert hc.check_lowest_margin(_snap(lm)) == []
    lm = dict(FULL, brands={"M&S": ENTRY})
    assert hc.check_snapshot(_snap(lm), NOW) == []
    campaigns = {"live_skus": 3, "ratio_count": 3, "lowest_margin": {"M&S": CAMPAIGN_ENTRY, "H&M": None}}
    assert hc.check_snapshot(_snap(campaigns=campaigns), NOW) == []


def test_missing_campaign_lowest_margin_while_ratio_count_is_problem_c():
    for c_lm in (None, {}, {"M&S": None, "H&M": HM_ENTRY}, {"M&S": {"offer_id": " "}}, "x"):
        campaigns = {"live_skus": 3, "ratio_count": 3, "lowest_margin": c_lm}
        assert hc.check_snapshot(_snap(campaigns=campaigns), NOW) == ["campaign lowest margin missing"], c_lm
    campaigns = {"live_skus": 3, "ratio_count": 3}  # key absent (pre-#237 metrics)
    assert hc.check_snapshot(_snap(campaigns=campaigns), NOW) == [hc.NO_CAMPAIGN_LOWEST_MARGIN]
    # no ratios (nothing enrolled with a cost), or no campaign data at all: nothing to report
    for campaigns in ({"live_skus": 0, "ratio_count": 0, "lowest_margin": None},
                      {"live_skus": 4, "ratio_count": None, "lowest_margin": None},
                      {"live_skus": 4, "ratio_count": True, "lowest_margin": None}, None, "x"):
        assert hc.check_snapshot(_snap(campaigns=campaigns), NOW) == [], campaigns


def test_all_three_reported_together():
    campaigns = {"live_skus": 3, "ratio_count": 3, "lowest_margin": None}
    assert hc.check_snapshot(_snap(None, campaigns=campaigns), NOW) == [hc.NO_LOWEST_MARGIN,
                                                                     hc.NO_CAMPAIGN_LOWEST_MARGIN]
    lm = dict(FULL, brands={"M&S": None, "H&M": None})
    assert hc.check_snapshot(_snap(lm, campaigns=campaigns), NOW) == [hc.NO_MS_LOWEST_MARGIN,
                                                                   hc.NO_CAMPAIGN_LOWEST_MARGIN]


def test_lowest_margin_only_checked_when_overview_metrics_source_is_ok():
    campaigns = {"live_skus": 3, "ratio_count": 3, "lowest_margin": None}
    for status in ("missing", "corrupt", None):
        problems = hc.check_snapshot(_snap(None, metrics_status=status, campaigns=campaigns), NOW)
        assert _lm_problems(problems) == [], status
        assert len(problems) == 1 and problems[0].startswith("source overview_metrics: "), problems
    snap = _snap(None, campaigns=campaigns)
    snap["sources"] = {}
    assert hc.check_snapshot(snap, NOW) == []


def test_ui_helpers_include_the_margin_card_and_run_clean():
    assert "catalog_margin_card" in hc.UI_HELPERS
    ui = hc.load_ui()
    assert hc.check_ui_helpers(_snap(), ui) == []
    assert hc.check_ui_helpers(_snap(None, campaigns=None), ui) == []  # helpers never raise on missing data
    # called as fn(snap): the margin card works without `now`
    card = ui.catalog_margin_card(_snap())
    assert [r["offer_copy"] for r in card["rows"]] == ["MS-T611234-Black-M", "HM-1234567001-S"]
    lowest = ui.campaign_card(_snap())["lowest"]
    assert lowest[0]["offer_copy"] == "MS-T619876-Navy-L"
    assert hc.MARGIN_BRAND in ui.MARGIN_BRANDS


def test_ui_helpers_load_the_real_planner_ui_by_default():
    assert hc.check_ui_helpers(_snap()) == []


def test_ui_helper_missing_or_failing_is_reported():
    class FakeUI:
        @staticmethod
        def kpi_cards(snap):
            return [1]

        brand_rows = warehouse_rows = campaign_card = sales_card = kpi_cards

        @staticmethod
        def catalog_margin_card(snap, now):  # needs `now`: fails when called as fn(snap)
            return {"rows": []}

    problems = hc.check_ui_helpers(_snap(), FakeUI)
    assert len(problems) == 1 and problems[0].startswith("planner_ui.catalog_margin_card failed: TypeError")
    del FakeUI.catalog_margin_card
    assert hc.check_ui_helpers(_snap(), FakeUI) == [
        "planner_ui.catalog_margin_card is missing (update this check if it was renamed)"]
