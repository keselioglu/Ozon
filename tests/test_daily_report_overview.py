"""Offline tests for daily_report's overview_metrics.json helpers (task #92)."""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import daily_plan
import daily_report
from warehouse_routing import REGULAR_WAREHOUSE_ID, SMALL_WAREHOUSE_ID

TR = timezone(timedelta(hours=3))
RATE = 40.0

MS_A = "MS-T61008800T-BLACK-36"     # Pajama
MS_B = "MS-T81006840V-PEBBLE-38"    # Socks
MS_C = "MS-T33000001-NAVY-M"        # article not in products.csv -> Unknown
HM_1 = "HM-12345-S"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no live Ozon call allowed in tests")
    monkeypatch.setattr(daily_report, "call", boom)
    monkeypatch.setattr(daily_report, "fetch_usd_try_rate", lambda: RATE)
    monkeypatch.setattr(daily_report, "list_active_campaigns", lambda: [])
    monkeypatch.setattr(daily_report, "list_enrolled_products", lambda cid: [])


def _item(offer_id, qty, price, cur="USD"):
    return {"offer_id": offer_id, "quantity": qty, "price": str(price), "currency_code": cur}


def _posting(products, status="delivered", wid=None):
    p = {"status": status, "products": products}
    if wid is not None:
        p["delivery_method"] = {"warehouse_id": wid}
    return p


LABELS = {"T61008800T": "Pajama", "T81006840V": "Socks"}


def _sample():
    return [
        # FBS posting shipped from the small warehouse: wins over assignments.
        _posting([_item(MS_A, 2, 20.0), _item(MS_B, 1, 10.0)], wid=SMALL_WAREHOUSE_ID),
        # No posting warehouse -> assignments decide.
        _posting([_item(MS_A, 1, 20.0)]),
        _posting([_item(HM_1, 1, 30.0)]),
        # Unknown category, no warehouse anywhere.
        _posting([_item(MS_C, 1, 5.0)]),
        # Cancelled: excluded entirely.
        _posting([_item(MS_A, 5, 20.0)], status="cancelled", wid=REGULAR_WAREHOUSE_ID),
        # Only a non-USD item: skipped, not an order.
        _posting([_item(MS_B, 3, 700.0, cur="RUB")]),
    ]


def test_summarize_sales_counts_and_splits():
    assignments = {MS_A: REGULAR_WAREHOUSE_ID, MS_B: REGULAR_WAREHOUSE_ID,
                   HM_1: str(SMALL_WAREHOUSE_ID)}
    ms_prices = {MS_A: (368.0, "u"), MS_B: (200.0, "u")}  # A: 9.2$/20 = 46%, B: 5$/10 = 50%
    s = daily_report.summarize_sales(_sample(), ms_prices, RATE, assignments, LABELS)

    assert s["orders"] == 4
    assert s["units"] == 6
    assert s["skus"] == 4
    assert s["revenue_usd"] == pytest.approx(2 * 20 + 10 + 20 + 30 + 5)
    assert s["non_usd_skipped"] == 3
    # quantity-weighted M&S cost: (46*3 + 50*1) / 4 = 47.0
    assert s["avg_ms_cost_pct"] == pytest.approx(47.0)

    wh = s["warehouse_pct"]
    # small: posting 1 (3 units) + HM via assignments (1) = 4; regular: MS_A via
    # assignments (1); unknown: MS_C (1).
    assert wh == {"small": 66.7, "regular": 16.7, "unknown": 16.6}
    assert sum(wh.values()) == pytest.approx(100, abs=0.1)

    br = s["brand_pct"]
    assert br == {"M&S": 83.3, "H&M": 16.7, "Other": 0.0}
    assert sum(br.values()) == pytest.approx(100, abs=0.1)

    assert s["top_category"] == {"label": "Pajama", "units": 3}


def test_posting_warehouse_beats_assignments():
    postings = [_posting([_item(MS_A, 1, 20.0)], wid=REGULAR_WAREHOUSE_ID)]
    s = daily_report.summarize_sales(postings, {}, RATE, {MS_A: SMALL_WAREHOUSE_ID}, LABELS)
    assert s["warehouse_pct"] == {"small": 0.0, "regular": 100.0, "unknown": 0.0}


def test_foreign_posting_warehouse_falls_back_to_assignments():
    postings = [_posting([_item(MS_A, 1, 20.0)], wid=123)]
    s = daily_report.summarize_sales(postings, {}, RATE, {MS_A: SMALL_WAREHOUSE_ID}, LABELS)
    assert s["warehouse_pct"]["small"] == 100.0


def test_unknown_category_only_top_when_nothing_else():
    postings = [_posting([_item(MS_C, 5, 5.0), _item(MS_B, 1, 10.0)])]
    s = daily_report.summarize_sales(postings, {}, RATE, {}, LABELS)
    assert s["top_category"] == {"label": "Socks", "units": 1}

    s = daily_report.summarize_sales([_posting([_item(MS_C, 2, 5.0)])], {}, RATE, {}, {})
    assert s["top_category"] == {"label": "Unknown", "units": 2}


def test_summarize_sales_empty():
    for postings in ([], None, [_posting([_item(MS_A, 1, 20.0)], status="cancelled")]):
        s = daily_report.summarize_sales(postings, {}, None, {}, {})
        assert s["orders"] == 0 and s["units"] == 0 and s["skus"] == 0
        assert s["revenue_usd"] == 0
        assert s["avg_ms_cost_pct"] is None
        assert s["top_category"] is None
        assert s["warehouse_pct"] == {"small": 0.0, "regular": 0.0, "unknown": 0.0}
        assert s["brand_pct"] == {"M&S": 0.0, "H&M": 0.0, "Other": 0.0}
        assert s["window_from"] is None and s["window_to"] is None


def test_sales_window_48h():
    now = datetime(2026, 11, 25, 10, 0, tzinfo=TR)
    frm, to = daily_report.sales_window_48h(now)
    assert frm == datetime(2026, 11, 23, 10, 0, tzinfo=TR)
    assert frm.astimezone(timezone.utc) == datetime(2026, 11, 23, 7, 0, tzinfo=timezone.utc)
    assert to == now
    assert (to - frm) == timedelta(hours=48)
    assert daily_report.sales_window_34h is daily_report.sales_window_48h  # old name kept


def test_get_sales_48h_queries_utc_window(monkeypatch):
    seen = []

    def fake_fbs(a, b):
        seen.append((a, b))
        return [_posting([_item(MS_A, 1, 20.0)], wid=SMALL_WAREHOUSE_ID)]

    monkeypatch.setattr(daily_report, "fetch_fbs_postings", fake_fbs)
    monkeypatch.setattr(daily_report, "fetch_fbo_postings", lambda a, b: [])
    monkeypatch.setattr(daily_report, "load_warehouse_assignments", lambda: {})
    monkeypatch.setattr(daily_plan, "_article_labels", lambda path: LABELS)
    now = datetime(2026, 11, 25, 10, 0, tzinfo=TR)
    s = daily_report.get_sales_48h({}, RATE, now=now, enrolled_offer_ids={MS_A})
    a, b = seen[0]
    assert a.utcoffset() == timedelta(0)
    assert a.strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-11-23T07:00:00Z"
    assert b.strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-11-25T07:00:00Z"
    assert s["window_from"] == "2026-11-23T10:00:00+03:00"
    assert s["window_hours"] == 48
    assert s["top_category"] == {"label": "Pajama", "units": 1}
    assert s["campaign_units_pct"] == 100.0
    assert daily_report.get_sales_34h is daily_report.get_sales_48h


def test_summarize_sales_max_cost_and_campaign_units():
    ms_prices = {MS_A: (368.0, "u"), MS_B: (200.0, "u")}   # A 46%, B 50%
    hm_costs = {HM_1: (960.0, "u")}                         # 24$ / 30 = 80%: the highest
    s = daily_report.summarize_sales(_sample(), ms_prices, RATE, {}, LABELS,
                                     hm_costs=hm_costs, enrolled_offer_ids={MS_A, "MS-NOT-SOLD"})
    assert s["window_hours"] == 48
    assert s["max_cost_pct"] == {"pct": 80.0, "offer_id": HM_1, "brand": "H&M"}
    # MS_A: 3 of 6 counted units (the cancelled posting doesn't count)
    assert s["campaign_units_pct"] == 50.0
    # avg_ms_cost_pct is unchanged (M&S only)
    assert s["avg_ms_cost_pct"] == pytest.approx(47.0)

    s = daily_report.summarize_sales(_sample(), ms_prices, RATE, {}, LABELS)
    assert s["max_cost_pct"] == {"pct": 50.0, "offer_id": MS_B, "brand": "M&S"}
    assert s["campaign_units_pct"] is None            # enrolled set unknown
    s = daily_report.summarize_sales(_sample(), {}, RATE, {}, LABELS, enrolled_offer_ids=set())
    assert s["max_cost_pct"] is None and s["campaign_units_pct"] == 0.0
    s = daily_report.summarize_sales([], {}, RATE, {}, {}, hm_costs="x", enrolled_offer_ids=5)
    assert s["max_cost_pct"] is None and s["campaign_units_pct"] is None


def test_campaign_metrics_enrolled_offer_ids_not_in_json(monkeypatch, tmp_path):
    monkeypatch.setattr(daily_report, "list_active_campaigns", lambda: [{"id": 1}])
    monkeypatch.setattr(daily_report, "list_enrolled_products",
                        lambda cid: [{"id": 11, "action_price": 50.0}, {"id": 12, "action_price": 9.0}])
    monkeypatch.setattr(daily_report, "call", lambda path, params: {
        "items": [{"id": 11, "offer_id": MS_A}, {"id": 12, "offer_id": HM_1}]})
    m = daily_report.get_campaign_metrics(RATE, {})
    assert m.enrolled_offer_ids == {MS_A, HM_1}
    assert "enrolled_offer_ids" not in m
    assert daily_report.get_campaign_metrics.__module__ == "daily_report"
    assert daily_report.campaign_metrics_from_stats(
        daily_report.get_campaign_stats(RATE, {})).enrolled_offer_ids == {MS_A, HM_1}

    seen = {}

    def fake_sales(ms_prices, rate, now=None, hm_costs=None, enrolled_offer_ids=None):
        seen.update(hm_costs=hm_costs, enrolled=enrolled_offer_ids)
        return daily_report.summarize_sales([_posting([_item(MS_A, 1, 20.0)])], ms_prices, rate,
                                            {}, {}, hm_costs=hm_costs,
                                            enrolled_offer_ids=enrolled_offer_ids)

    monkeypatch.setattr(daily_report, "get_sales_48h", fake_sales)
    monkeypatch.setattr(daily_report, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    data = daily_report.write_overview_metrics_with_sales(m, {}, RATE, hm_costs={HM_1: (1.0, "u")})
    assert seen == {"hm_costs": {HM_1: (1.0, "u")}, "enrolled": {MS_A, HM_1}}
    saved = json.loads((tmp_path / "overview_metrics.json").read_text(encoding="utf-8"))
    assert "enrolled_offer_ids" not in saved["campaigns"]
    assert saved["sales"]["campaign_units_pct"] == 100.0 == data["sales"]["campaign_units_pct"]


def test_campaign_metrics(monkeypatch):
    monkeypatch.setattr(daily_report, "list_active_campaigns", lambda: [{"id": 1}, {"id": 2}])
    enrolled = {
        1: [{"id": 11, "action_price": 50.0},   # 920/40 = 23$ / 50 = 46.0% (inclusive)
            {"id": 12, "action_price": 40.0}],  # 12$ / 40 = 30%
        2: [{"id": 13, "action_price": 30.0}],  # no M&S cost -> live_skus only
    }
    monkeypatch.setattr(daily_report, "list_enrolled_products", lambda cid: enrolled[cid])

    def fake_call(path, params):
        assert path == "/v3/product/info/list"
        return {"items": [{"id": 11, "offer_id": "MS-A"}, {"id": 12, "offer_id": "MS-B"},
                          {"id": 13, "offer_id": "HM-1"}]}

    monkeypatch.setattr(daily_report, "call", fake_call)
    ms_prices = {"MS-A": (920.0, "u"), "MS-B": (480.0, "u")}
    m = daily_report.get_campaign_metrics(daily_report.fetch_usd_try_rate(), ms_prices)
    assert m["live_skus"] == 3
    assert m["ratio_count"] == 2
    assert m["avg_ratio_pct"] == 38.0
    assert m["min_ratio_pct"] == 30.0
    assert m["max_ratio_pct"] == 46.0
    stats = daily_report.get_campaign_stats(RATE, ms_prices)
    assert stats == (3, 38.0)
    count, avg = stats
    assert (count, avg) == (3, 38.0)
    assert daily_report.campaign_metrics_from_stats(stats) == m
    assert daily_report.campaign_metrics_from_stats((5, 30.0))["live_skus"] == 5


def test_campaign_metrics_empty():
    m = daily_report.get_campaign_metrics(RATE, {})
    assert m == {"live_skus": 0, "ratio_count": 0, "avg_ratio_pct": None,
                 "min_ratio_pct": None, "max_ratio_pct": None,
                 "lowest_margin": {"M&S": None, "H&M": None}}


def test_campaign_metrics_plain_tuple_fallback_has_no_lowest_margin():
    m = daily_report.campaign_metrics_from_stats((5, 30.0))
    assert m == {"live_skus": 5, "ratio_count": None, "avg_ratio_pct": 30.0,
                 "min_ratio_pct": None, "max_ratio_pct": None, "lowest_margin": None}


def test_campaign_metrics_lowest_margin_per_brand(monkeypatch):
    monkeypatch.setattr(daily_report, "list_active_campaigns", lambda: [{"id": 1}, {"id": 2}])
    enrolled = {
        1: [{"id": 11, "action_price": 50.0},    # MS-A: 23$ / 50 = 46.0%
            {"id": 12, "action_price": 40.0},    # MS-B: 12$ / 40 = 30%
            {"id": 14, "action_price": 25.0},    # MS-C: 920/40 = 23$ / 25 = 92% -> M&S lowest
            {"id": 15, "action_price": 25.0}],   # MS-0: same 92%, tie -> smaller offer_id
        2: [{"id": 13, "action_price": 30.0},    # HM-1: 600/40 = 15$ / 30 = 50%
            {"id": 16, "action_price": 20.0},    # HM-2: 15$ / 20 = 75% -> H&M lowest
            {"id": 17, "action_price": 0},       # HM-3: no price -> skipped
            {"id": 18, "action_price": 5.0}],    # OT-1: Other brand -> ignored
    }
    monkeypatch.setattr(daily_report, "list_enrolled_products", lambda cid: enrolled[cid])
    offers = {11: "MS-A", 12: "MS-B", 14: "MS-C", 15: "MS-0", 13: "HM-1111111-S",
              16: "HM-2222222-M", 17: "HM-3333333-L", 18: "OT-1"}
    calls = []

    def fake_call(path, params):
        calls.append(path)
        assert path == "/v3/product/info/list"
        return {"items": [{"id": pid, "offer_id": oid} for pid, oid in offers.items()]}

    monkeypatch.setattr(daily_report, "call", fake_call)
    ms_prices = {"MS-A": (920.0, "u"), "MS-B": (480.0, "u"), "MS-C": (920.0, "u"),
                 "MS-0": (920.0, "u")}
    hm_costs = {"HM-1111111-S": (600.0, "u"), "HM-2222222-M": (600.0, "u"),
                "HM-3333333-L": (600.0, "u"), "OT-1": (9999.0, "u")}
    without_hm = daily_report.get_campaign_metrics(RATE, ms_prices)
    m = daily_report.get_campaign_metrics(RATE, ms_prices, hm_costs)
    assert calls == ["/v3/product/info/list"] * 2   # no new Ozon call

    # avg/min/max unchanged: still M&S costs only (46, 30, 92, 92).
    for key in ("live_skus", "ratio_count", "avg_ratio_pct", "min_ratio_pct", "max_ratio_pct"):
        assert m[key] == without_hm[key], key
    assert m["live_skus"] == 8 and m["ratio_count"] == 4
    assert m["avg_ratio_pct"] == 65.0 and m["min_ratio_pct"] == 30.0 and m["max_ratio_pct"] == 92.0

    assert m["lowest_margin"] == {
        "M&S": {"offer_id": "MS-0", "ratio_pct": 92.0, "cost_usd": 23.0, "price_usd": 25.0},
        "H&M": {"offer_id": "HM-2222222-M", "ratio_pct": 75.0, "cost_usd": 15.0, "price_usd": 20.0},
    }
    assert without_hm["lowest_margin"]["H&M"] is None
    assert without_hm["lowest_margin"]["M&S"] == m["lowest_margin"]["M&S"]
    stats = daily_report.get_campaign_stats(RATE, ms_prices, hm_costs)
    assert stats == (8, 65.0)
    assert daily_report.campaign_metrics_from_stats(stats)["lowest_margin"] == m["lowest_margin"]


# --- lowest margin helpers (task #237) ---------------------------------------

def test_margin_entry_values_and_rounding():
    e = daily_report.margin_entry("MS-A", 1000.0, 33.333, 40.0)   # 25$ / 33.333 = 75.0008%
    assert e == {"offer_id": "MS-A", "ratio_pct": 75.0, "cost_usd": 25.0, "price_usd": 33.33}
    assert set(e) == {"offer_id", "ratio_pct", "cost_usd", "price_usd"}
    assert json.loads(json.dumps(e)) == e        # plain JSON, no extra keys
    assert e.ratio == pytest.approx(75.00075, rel=1e-6)
    assert daily_report.margin_entry("MS-A", 920, 50, 40)["ratio_pct"] == 46.0  # ints are fine


@pytest.mark.parametrize("args", [
    (None, 920.0, 50.0, RATE), ("", 920.0, 50.0, RATE), ("  ", 920.0, 50.0, RATE),
    (5, 920.0, 50.0, RATE),
    ("MS-A", 0, 50.0, RATE), ("MS-A", -1.0, 50.0, RATE), ("MS-A", None, 50.0, RATE),
    ("MS-A", True, 50.0, RATE), ("MS-A", float("nan"), 50.0, RATE), ("MS-A", "920", 50.0, RATE),
    ("MS-A", 920.0, 0, RATE), ("MS-A", 920.0, -5.0, RATE), ("MS-A", 920.0, None, RATE),
    ("MS-A", 920.0, False, RATE), ("MS-A", 920.0, True, RATE), ("MS-A", 920.0, float("inf"), RATE),
    ("MS-A", 920.0, float("nan"), RATE), ("MS-A", 920.0, "50", RATE),
    ("MS-A", 920.0, 50.0, 0), ("MS-A", 920.0, 50.0, -40.0), ("MS-A", 920.0, 50.0, None),
    ("MS-A", 920.0, 50.0, float("nan")), ("MS-A", 920.0, 50.0, True),
])
def test_margin_entry_invalid_is_none(args):
    assert daily_report.margin_entry(*args) is None


def test_pick_lowest_margin_highest_ratio_and_ties():
    pick = daily_report.pick_lowest_margin
    assert pick([]) is None and pick(None) is None
    a = daily_report.margin_entry("MS-B", 920.0, 40.0, RATE)    # 57.5%
    b = daily_report.margin_entry("MS-A", 920.0, 40.0, RATE)    # 57.5%, smaller offer_id
    c = daily_report.margin_entry("MS-C", 400.0, 50.0, RATE)    # 20%
    assert pick([c, a, b]) is b and pick([b, a, c]) is b
    # Unrounded ratio decides even when ratio_pct rounds to the same value.
    hi = daily_report.margin_entry("MS-Z", 1000.04, 50.0, RATE)   # 50.002%
    lo = daily_report.margin_entry("MS-A", 1000.0, 50.0, RATE)    # 50.000%
    assert hi["ratio_pct"] == lo["ratio_pct"] == 50.0
    assert pick([lo, hi]) is hi
    # Garbage entries are skipped, never raise.
    assert pick([None, 5, {"offer_id": 3}, {"ratio_pct": 99}, c]) is c
    assert pick([{"offer_id": "X", "ratio_pct": 99.0}, c])["offer_id"] == "X"   # plain dicts ok
    assert pick("bad") is None and pick(5) is None


MS_COSTS = {"MS-A-1": (920.0, "u"), "MS-A-2": (920.0, "u"), "MS-B-1": (400.0, "u"),
            "MS-ZERO": (400.0, "u"), "MS-NEG": (400.0, "u"), "MS-NONE": (400.0, "u"),
            "MS-NAN": (400.0, "u"), "MS-BOOL": (400.0, "u"), "MS-STR": (400.0, "u"),
            "MS-BADCOST": (0.0, "u"), "MS-NANCOST": (float("nan"), "u"), "MS-SHAPE": "x",
            "OTHER-1": (9999.0, "u"), "HM-9999999-S": (9999.0, "u")}
HM_COSTS = {"HM-1111111-S": (600.0, "u"), "HM-2222222-M": (600.0, "u"),
            "HM-3333333-L": (None, "u"), "MS-B-1": (99999.0, "u")}
LIVE_PRICES = {"built": "2026-12-02T10:00:00", "count": 0, "prices": {
    "MS-A-2": 40.0,         # 23$ / 40 = 57.5%
    "MS-A-1": 40.0,         # same 57.5%: tie -> MS-A-1
    "MS-B-1": 50.0,         # 10$ / 50 = 20% (its H&M cost is ignored: brand M&S)
    "MS-ZERO": 0, "MS-NEG": -5.0, "MS-NONE": None, "MS-NAN": float("nan"),
    "MS-BOOL": True, "MS-STR": "12.5",
    "MS-NOCOST": 10.0, "MS-BADCOST": 10.0, "MS-NANCOST": 10.0, "MS-SHAPE": 10.0,
    "HM-1111111-S": 20.0,   # 15$ / 20 = 75%
    "HM-2222222-M": 30.0,   # 15$ / 30 = 50%
    "HM-3333333-L": 30.0,   # cost None -> skipped
    "HM-9999999-S": 1.0,    # no H&M cost (its M&S cost is ignored)
    "OTHER-1": 1.0,         # Other brand -> ignored
}}


def test_catalog_lowest_margin_per_brand():
    r = daily_report.catalog_lowest_margin(LIVE_PRICES, MS_COSTS, HM_COSTS, RATE)
    assert r == {
        "live_prices_built": "2026-12-02T10:00:00",
        "ratio_count": {"M&S": 3, "H&M": 2},
        "brands": {
            "M&S": {"offer_id": "MS-A-1", "ratio_pct": 57.5, "cost_usd": 23.0, "price_usd": 40.0},
            "H&M": {"offer_id": "HM-1111111-S", "ratio_pct": 75.0, "cost_usd": 15.0,
                    "price_usd": 20.0},
        },
    }
    json.dumps(r)


def test_catalog_lowest_margin_empty_and_missing_costs():
    doc = {"built": 5, "prices": {"MS-A-1": 40.0, "HM-1111111-S": 20.0}}
    r = daily_report.catalog_lowest_margin(doc, {}, None, RATE)
    assert r == {"live_prices_built": None, "ratio_count": {"M&S": 0, "H&M": 0},
                 "brands": {"M&S": None, "H&M": None}}
    r = daily_report.catalog_lowest_margin({"prices": {}}, MS_COSTS, HM_COSTS, RATE)
    assert r["ratio_count"] == {"M&S": 0, "H&M": 0} and r["brands"] == {"M&S": None, "H&M": None}
    # A bad rate: nothing can be computed, still no exception.
    r = daily_report.catalog_lowest_margin(LIVE_PRICES, MS_COSTS, HM_COSTS, None)
    assert r["brands"] == {"M&S": None, "H&M": None}
    r = daily_report.catalog_lowest_margin(LIVE_PRICES, "garbage", 5, RATE)
    assert r["brands"] == {"M&S": None, "H&M": None}


@pytest.mark.parametrize("doc", [None, "x", 5, [], ["prices"], {}, {"prices": None},
                                 {"prices": ["MS-A-1", 40.0]}, {"built": "x"}])
def test_catalog_lowest_margin_garbage_doc_is_none(doc):
    assert daily_report.catalog_lowest_margin(doc, MS_COSTS, HM_COSTS, RATE) is None


def test_catalog_lowest_margin_bad_keys_skipped():
    doc = {"prices": {5: 40.0, "": 40.0, None: 40.0, "MS-A-1": 40.0}}
    r = daily_report.catalog_lowest_margin(doc, MS_COSTS, HM_COSTS, RATE)
    assert r["ratio_count"] == {"M&S": 1, "H&M": 0}
    assert r["brands"]["M&S"]["offer_id"] == "MS-A-1"


def test_write_overview_metrics_atomic(tmp_path, monkeypatch):
    path = tmp_path / "overview_metrics.json"
    path.write_text("old", encoding="utf-8")
    campaigns = daily_report.get_campaign_metrics(RATE, {})
    sales = daily_report.summarize_sales([], {}, RATE, {}, {})
    replaced = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replaced.append((src, dst))
        assert os.path.exists(src)
        real_replace(src, dst)

    monkeypatch.setattr(daily_report.os, "replace", spy_replace)
    daily_report.write_overview_metrics(campaigns, sales, path=str(path),
                                        now=datetime(2026, 11, 25, 10, 0, tzinfo=TR))
    assert len(replaced) == 1 and replaced[0][1] == str(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"version", "built_at", "campaigns", "sales", "lowest_margin"}
    assert data["version"] == 1
    assert data["built_at"].startswith("2026-11-25T")
    assert set(data["campaigns"]) == {"live_skus", "ratio_count", "avg_ratio_pct",
                                      "min_ratio_pct", "max_ratio_pct", "lowest_margin"}
    assert data["campaigns"]["lowest_margin"] == {"M&S": None, "H&M": None}
    assert set(data["sales"]) == {"window_from", "window_to", "revenue_usd", "orders", "units",
                                  "skus", "avg_ms_cost_pct", "warehouse_pct", "brand_pct",
                                  "top_category", "non_usd_skipped", "window_hours",
                                  "max_cost_pct", "campaign_units_pct"}
    assert data["lowest_margin"] is None
    assert list(tmp_path.iterdir()) == [path]


def test_write_overview_metrics_carries_lowest_margin(tmp_path):
    path = tmp_path / "overview_metrics.json"
    lm = daily_report.catalog_lowest_margin(LIVE_PRICES, MS_COSTS, HM_COSTS, RATE)
    daily_report.write_overview_metrics({"live_skus": 0}, None, path=str(path), lowest_margin=lm)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["lowest_margin"] == lm
    assert data["lowest_margin"]["brands"]["M&S"]["offer_id"] == "MS-A-1"
    assert data["version"] == 1


def test_write_overview_metrics_failure_keeps_old_file(tmp_path, monkeypatch):
    path = tmp_path / "overview_metrics.json"
    path.write_text('{"version": 1}', encoding="utf-8")

    def bad_replace(src, dst):
        raise OSError("locked")

    monkeypatch.setattr(daily_report.os, "replace", bad_replace)
    with pytest.raises(OSError):
        daily_report.write_overview_metrics({}, None, path=str(path))
    assert path.read_text(encoding="utf-8") == '{"version": 1}'
    assert list(tmp_path.iterdir()) == [path]


def _patch_gather(monkeypatch, tmp_path):
    monkeypatch.setattr(daily_report, "load_ms_prices", lambda: {})
    monkeypatch.setattr(daily_report, "get_products_added_today", lambda: 1)
    monkeypatch.setattr(daily_report, "get_stock_freshness", lambda: (1, 0, 1))
    monkeypatch.setattr(daily_report, "check_quota", lambda: None)
    monkeypatch.setattr(daily_report, "get_catalog_margin_flagged_count", lambda: 0)
    monkeypatch.setattr(daily_report, "get_warehouse_counts", lambda: (0, 0))
    monkeypatch.setattr(daily_report, "get_sales_window", lambda a, b: {
        "units_sold": 0, "revenue_usd": 0.0, "avg_ms_cost_pct": None,
        "ms_sold_over_46_count": 0, "non_ms_excluded_count": 0, "non_usd_skipped_count": 0})
    monkeypatch.setattr(daily_report, "fetch_fbo_postings", lambda a, b: [])
    monkeypatch.setattr(daily_report, "load_warehouse_assignments", lambda: {})
    monkeypatch.setattr(daily_plan, "_article_labels", lambda path: {})
    monkeypatch.setattr(daily_report, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(daily_report, "RUN_STATUS_FILE", tmp_path / "daily_run_status.json")
    monkeypatch.setattr(daily_report.telegram_notify, "send_telegram", lambda text, **k: True)


def test_main_writes_metrics_before_github_post(monkeypatch, tmp_path):
    _patch_gather(monkeypatch, tmp_path)
    monkeypatch.setattr(daily_report, "fetch_fbs_postings",
                        lambda a, b: [_posting([_item(MS_A, 1, 20.0)])])

    def gh_fails(body):
        raise RuntimeError("gh down")

    monkeypatch.setattr(daily_report, "post_github_report", gh_fails)
    with pytest.raises(RuntimeError):
        daily_report.main()
    data = json.loads((tmp_path / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["campaigns"]["live_skus"] == 0
    assert data["sales"]["units"] == 1


def test_main_writes_lowest_margin_from_local_files(monkeypatch, tmp_path):
    """gather_report(): costs and live prices come from the files next to
    HISTORY_FILE (tmp here), never the real state files; report is unchanged."""
    _patch_gather(monkeypatch, tmp_path)
    monkeypatch.setattr(daily_report, "load_ms_prices", lambda: dict(MS_COSTS))
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", lambda a, b: [])
    (tmp_path / "hm_price_history.jsonl").write_text(
        json.dumps({"date": "2026-12-02", "offer_id": "HM-1111111-S", "price": 600.0, "url": "u"})
        + "\n", encoding="utf-8")
    (tmp_path / "catalog_live_prices.json").write_text(json.dumps(
        {"built": "2026-12-02T10:00:00", "count": 3,
         "prices": {"MS-A-1": 40.0, "MS-B-1": 50.0, "HM-1111111-S": 20.0}}), encoding="utf-8")
    posted = []
    monkeypatch.setattr(daily_report, "post_github_report", lambda body: posted.append(body))
    daily_report.main()
    data = json.loads((tmp_path / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["lowest_margin"]["brands"]["M&S"]["offer_id"] == "MS-A-1"
    assert data["lowest_margin"]["brands"]["H&M"] == {
        "offer_id": "HM-1111111-S", "ratio_pct": 75.0, "cost_usd": 15.0, "price_usd": 20.0}
    assert data["lowest_margin"]["ratio_count"] == {"M&S": 2, "H&M": 1}
    assert data["campaigns"]["lowest_margin"] == {"M&S": None, "H&M": None}
    assert "lowest" not in posted[0].lower() and "MS-A-1" not in posted[0]
    hist = [json.loads(l) for l in (tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "lowest_margin" not in hist[-1]


def test_sales_fetch_failure_still_reports(monkeypatch, tmp_path):
    _patch_gather(monkeypatch, tmp_path)
    posted = []

    def fbs_fails(a, b):
        raise RuntimeError("posting list down")

    monkeypatch.setattr(daily_report, "fetch_fbs_postings", fbs_fails)
    monkeypatch.setattr(daily_report, "post_github_report", lambda body: posted.append(body))
    daily_report.main()
    assert len(posted) == 1
    data = json.loads((tmp_path / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["sales"] is None
