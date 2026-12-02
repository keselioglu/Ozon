"""Offline tests for health_overview_check.py's lowest-margin and UI-helper checks (task #238).
No rebuild, no subprocess, no network."""
from datetime import datetime

import health_overview_check as hc

NOW = datetime(2026, 12, 2, 12, 0, 0)
ENTRY = {"offer_id": "MS-T611234-Black-M", "ratio_pct": 47.98, "cost_usd": 25.56, "price_usd": 53.27}
HM_ENTRY = {"offer_id": "HM-1234567001-S", "ratio_pct": 92.3, "cost_usd": 9.23, "price_usd": 10.0}


def _snap(lowest_margin, hm_offers=5000):
    return {"built_at": "2026-12-02T11:30:00", "sources": {},
            "brands": {"M&S": {"offers": 12974, "for_sale": 6000, "stock_up_to_date": 1, "price_up_to_date": 1},
                       "H&M": {"offers": hm_offers, "for_sale": 300, "stock_up_to_date": 1,
                               "price_up_to_date": 1},
                       "Other": {"offers": 0}},
            "total": {"offers": 12974 + hm_offers, "for_sale": 6300},
            "metrics_built_at": "2026-12-02T11:29:00",
            "campaigns": {"live_skus": 3, "lowest_margin": {"M&S": ENTRY, "H&M": None}},
            "lowest_margin": lowest_margin}


FULL = {"live_prices_built": "2026-12-02T11:20:00", "ratio_count": {"M&S": 12974, "H&M": 5000},
        "brands": {"M&S": ENTRY, "H&M": HM_ENTRY}}


def test_lowest_margin_present_is_fine():
    assert hc.check_lowest_margin(_snap(FULL)) == []
    assert hc.check_snapshot(_snap(FULL), NOW) == []


def test_lowest_margin_missing_after_rebuild_is_a_problem():
    for bad in (None, "x", [], {}, {"brands": "x"}):
        problems = hc.check_snapshot(_snap(bad), NOW)
        assert len(problems) == 1 and "lowest margin missing" in problems[0], bad
    # --no-rebuild checks only the current file: an app that wasn't refreshed yet isn't a failure
    assert hc.check_snapshot(_snap(None), NOW, rebuilt=False) == []


def test_lowest_margin_brand_with_offers_but_no_entry():
    lm = dict(FULL, ratio_count={"M&S": 12974, "H&M": 0}, brands={"M&S": ENTRY, "H&M": None})
    problems = hc.check_lowest_margin(_snap(lm))
    assert problems == ["H&M: no lowest-margin offer (0 of 5000 offers have a cost and a live price): "
                        "the Lowest margin card shows a dash"]
    # no H&M offers at all: nothing to report
    assert hc.check_lowest_margin(_snap(lm, hm_offers=0)) == []


def test_ui_helpers_include_the_margin_card_and_run_clean():
    assert "catalog_margin_card" in hc.UI_HELPERS
    ui = hc.load_ui()
    assert hc.check_ui_helpers(_snap(FULL), ui) == []
    assert hc.check_ui_helpers(_snap(None), ui) == []  # helpers never raise on missing data
    card = ui.catalog_margin_card(_snap(FULL), NOW)
    assert [r["offer_copy"] for r in card["rows"]] == ["MS-T611234-Black-M", "HM-1234567001-S"]
    assert tuple(hc.MARGIN_BRANDS) == tuple(ui.MARGIN_BRANDS)
