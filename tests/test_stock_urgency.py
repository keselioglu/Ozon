"""Task #394 (owner 2026-12-14, "stock urgency feel"): after every stock check a product's stock on Ozon is
only 0, 1 or 2 -- 2 or more at the source -> 2, 1 -> 1, sold out -> 0.

Offline: every Ozon / M&S / H&M call is a fake; history files go to tmp_path.
"""
import json
import math
import re
from pathlib import Path

import pytest

import health_stock_levels_check as hslc
import hm_catalog
import refresh_hm_stock as rh
import refresh_live_stock as rls
import stock_urgency as su
import update_stocks as us
import warehouse_routing as wr
# The H&M job harness of task #375 (main() offline: fake page, fake Ozon); `_offline` is its autouse
# fixture (no playwright, every module's Ozon `call` raises), active here too once imported.
from test_hm_stock_today_reads import FakePage, Job, _offline, ok_page, products_of  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
SMALL, REGULAR = wr.SMALL_WAREHOUSE_ID, wr.REGULAR_WAREHOUSE_ID


def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


# --- the rule ------------------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    (0, 0), (1, 1), (2, 2), (3, 2), (15, 2), (10 ** 400, 2), (1.5, 1), (1.0, 1), (0.99, 0), (2.0, 2),
    (-1, 0), (-0.5, 0), (None, 0), (float("nan"), 0), ("3", 2), ("1", 1), (" 2 ", 2), ("1.5", 1), ("0", 0),
    ("abc", 0), ("", 0), ("nan", 0), (True, 0), (False, 0), (float("inf"), 2), (float("-inf"), 0),
    ([], 0), ({}, 0), (object(), 0),
])
def test_urgency_stock(value, expected):
    got = su.urgency_stock(value)
    assert got == expected and type(got) is int


def test_cap_is_two():
    assert su.STOCK_CAP == 2
    assert su.LEVEL_KEYS == ("0", "1", "2")
    assert hslc.STOCK_CAP == su.STOCK_CAP    # the health check keeps its own copy of the owner's rule


def test_cap_stock_map_counts_only_values_above_the_cap():
    capped, n = su.cap_stock_map({"A": 0, "B": 1, "C": 2, "D": 7, "E": "15", "F": None, "G": 2.5, "H": -3})
    assert capped == {"A": 0, "B": 1, "C": 2, "D": 2, "E": 2, "F": 0, "G": 2, "H": 0}
    assert n == 3                                     # 7, "15" and 2.5; 2 itself is not "above"
    assert su.cap_stock_map({}) == ({}, 0)
    for bad in (None, [1, 2], "x", 5):
        assert su.cap_stock_map(bad) == ({}, 0)


def test_level_counts_always_has_the_three_keys():
    assert su.level_counts([]) == {"0": 0, "1": 0, "2": 0}
    assert su.level_counts([0, 1, 2, 7, None, "x", 1.5]) == {"0": 3, "1": 2, "2": 2}
    assert su.level_counts({"A": 9, "B": 0}) == {"0": 1, "1": 0, "2": 1}
    assert su.level_counts(None) == {"0": 0, "1": 0, "2": 0}
    assert su.level_counts(42) == {"0": 0, "1": 0, "2": 0}   # not iterable: no raise


def test_max_stock_over_routed_rows():
    rows = [{"offer_id": "A", "stock": 2, "warehouse_id": 1}, {"offer_id": "A", "stock": 0, "warehouse_id": 2},
            {"offer_id": "B", "stock": 1, "warehouse_id": 1}]
    assert su.max_stock(rows) == 2
    assert su.max_stock([]) == 0 and su.max_stock(None) == 0
    assert su.max_stock([{"offer_id": "X", "stock": 7}]) == 7          # the real number sent, not capped
    assert su.max_stock({"A": 1, "B": 2}) == 2                         # a {offer_id: stock} map
    assert su.max_stock([{"stock": None}, {"stock": "x"}, {"stock": True}, {"stock": float("nan")}, "junk"]) == 0
    assert su.max_stock(5) == 0


def test_levels_line():
    line = su.levels_line({"0": 7, "1": 3, "2": 5}, 4)
    assert line == ("Stock levels (at most 2, task #394): 2 -> 5 offer(s), 1 -> 3, 0 -> 7; "
                    "4 offer(s) with more than 2 at the source set to 2.")
    assert su.levels_line({"0": 1, "1": 0, "2": 2}) == "Stock levels (at most 2, task #394): 2 -> 2 offer(s), 1 -> 0, 0 -> 1."
    assert su.levels_line(None).startswith("Stock levels (at most 2, task #394)")


def test_module_is_pure():
    src = (ROOT / "stock_urgency.py").read_text(encoding="utf-8")
    for name in ("requests", "ozon_client", "crawler", "urllib", "subprocess", "socket", "playwright"):
        assert f"import {name}" not in src and f"from {name}" not in src, name


# --- warehouse routing: the last guard ----------------------------------------------------------

@pytest.fixture
def routing(tmp_path, monkeypatch):
    """The real build_routed_stock_updates with fake prices (all under $60 -> small warehouse)."""
    monkeypatch.setattr(wr, "call", _boom)
    monkeypatch.setattr(wr, "WAREHOUSE_STATE_FILE", str(tmp_path / "warehouse_assignments.json"))
    monkeypatch.setattr(wr, "fetch_final_prices", lambda ids: {o: 25.0 for o in ids})


def test_routing_caps_the_target_row(routing):
    updates, skipped = wr.build_routed_stock_updates({"X": 7})
    assert skipped == []
    assert sorted((u["warehouse_id"], u["stock"]) for u in updates if u["offer_id"] == "X") == \
        sorted([(SMALL, 2), (REGULAR, 0)])
    updates, _ = wr.build_routed_stock_updates({"A": 1, "B": 0, "C": None, "D": 2})
    target = {u["offer_id"]: u["stock"] for u in updates if u["warehouse_id"] == SMALL}
    assert target == {"A": 1, "B": 0, "C": 0, "D": 2}
    assert all(u["stock"] == 0 for u in updates if u["warehouse_id"] == REGULAR)
    # the warehouse state still records offers with stock (stock > 0)
    assert set(wr.load_warehouse_assignments()) == {"X", "A", "D"}


# --- M&S job (refresh_live_stock.main, 01:00) ----------------------------------------------------

MS_URL = "https://www.marksandspencer.com.tr/p/1"
MS_IDS = {"MS-T61004100-SIYAH-36": 0, "MS-T61004100-SIYAH-38": 1, "MS-T61004100-SIYAH-40": 2,
          "MS-T61004100-SIYAH-42": 7}
MS_ROWS = [{"ms_article_code": "T61004100", "ms_article_code_source": "unique_product_id", "parent_sku": "P1",
            "size_label": f"{size} (UK {size - 28})", "stock_count": MS_IDS[f"MS-T61004100-SIYAH-{size}"]}
           for size in (36, 38, 40, 42)]
PRE_TASK_KEYS = {"date", "pages_checked", "pages_failed", "products_checked", "products_untouched_no_url",
                 "skipped_not_created", "sizes_gone_set_to_zero", "wrong_url_set_to_zero",
                 "unverifiable_left_unchanged", "routing_skipped", "push_rows_ok", "push_rows_failed",
                 "products_pushed_ok", "products_push_failed", "examples", "comparison", "finished_at"}


def _ms_main(monkeypatch, tmp_path, rows, route=None):
    """refresh_live_stock.main() with fake Ozon / M&S; returns the rows handed to the push."""
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(tmp_path / "stock_update_history.jsonl"))
    for name in ("REFETCH_LOG", "WRONG_URL_LOG", "UNMATCHED_SUMMARY_FILE", "WRONG_URL_SUMMARY_FILE"):
        monkeypatch.setattr(rls, name, str(tmp_path / getattr(rls, name)))
    monkeypatch.setattr(rls, "call", _boom)
    monkeypatch.setattr(rls, "fetch_live_ms_identifiers", lambda: set(MS_IDS))
    monkeypatch.setattr(rls, "load_legacy_url_map", lambda: {o: MS_URL for o in MS_IDS})
    monkeypatch.setattr(rls, "load_pipeline_url_map", lambda live: {})

    def fake_live(oids):
        rls.NOT_CREATED_SKIPPED.clear()
        rls.SKU_BY_OFFER_ID.clear()
        rls.SKU_BY_OFFER_ID.update({o: i for i, o in enumerate(sorted(MS_IDS), 1)})
        return set(MS_IDS), len(MS_IDS)
    monkeypatch.setattr(rls, "fetch_live_offer_ids_matching", fake_live)
    monkeypatch.setattr(rls, "extract_product", lambda url: [dict(r) for r in rows])
    monkeypatch.setattr(rls.time, "sleep", lambda s: None)
    if route is not None:
        monkeypatch.setattr(rls, "build_routed_stock_updates", route)
    monkeypatch.setattr(rls, "snapshot_ozon_stock", lambda oids: {o: 5 for o in oids})
    pushed = []

    def fake_push(updates):
        rls.FAILED_OFFER_IDS.clear()
        pushed.extend(updates)
        return len(updates), 0
    monkeypatch.setattr(rls, "push_stock_updates", fake_push)
    rls.main()
    return pushed


def _one_line(path):
    lines = Path(path).read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def test_ms_main_caps_before_routing(monkeypatch, tmp_path, capsys):
    """A pass-through routing: the cap comes from main() itself, so the history shows the pushed values."""
    passthrough = lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], [])  # noqa: E731
    pushed = _ms_main(monkeypatch, tmp_path, MS_ROWS, route=passthrough)
    assert {u["offer_id"]: u["stock"] for u in pushed} == {
        "MS-T61004100-SIYAH-36": 0, "MS-T61004100-SIYAH-38": 1, "MS-T61004100-SIYAH-40": 2,
        "MS-T61004100-SIYAH-42": 2}
    line = _one_line(tmp_path / "stock_update_history.jsonl")
    assert PRE_TASK_KEYS <= set(line)                       # every old key is still there
    assert line["stock_cap"] == 2
    assert line["stock_levels"] == {"0": 1, "1": 1, "2": 2}
    assert line["stock_capped"] == 1                        # only the 7
    assert line["max_stock_pushed"] == 2
    # the comparison and the examples use the pushed (capped) values: Ozon had 5 everywhere
    assert line["comparison"]["decreased"] == 4 and line["comparison"]["units_after"] == 5
    assert line["examples"] and all(e["stock_after"] in (0, 1, 2) for e in line["examples"])
    out = capsys.readouterr().out
    assert ("Stock levels (at most 2, task #394): 2 -> 2 offer(s), 1 -> 1, 0 -> 1; "
            "1 offer(s) with more than 2 at the source set to 2.") in out.splitlines()
    done = [x for x in out.splitlines() if x.startswith("Done.")]
    assert done == ["Done. 4 updated, 0 failed, 0 skipped (no known URL)."]
    assert re.match(r"^Done\. \d+ updated", done[0])        # the log-ms-stock check's pattern
    # the stock-levels health check passes on this line
    assert hslc.check_record("M&S", line, "stock_update_history.jsonl") == ([], [])


def test_ms_main_with_the_real_routing_pushes_only_0_1_2(monkeypatch, tmp_path, routing, capsys):
    pushed = _ms_main(monkeypatch, tmp_path, MS_ROWS)
    assert len(pushed) == 8                                  # target + other warehouse per offer
    assert {u["stock"] for u in pushed} <= {0, 1, 2}
    target = {u["offer_id"]: u["stock"] for u in pushed if u["warehouse_id"] == SMALL}
    assert target == {"MS-T61004100-SIYAH-36": 0, "MS-T61004100-SIYAH-38": 1, "MS-T61004100-SIYAH-40": 2,
                      "MS-T61004100-SIYAH-42": 2}
    line = _one_line(tmp_path / "stock_update_history.jsonl")
    assert (line["stock_cap"], line["stock_capped"], line["max_stock_pushed"]) == (2, 1, 2)
    assert set(line["stock_levels"]) == {"0", "1", "2"}
    done = [x for x in capsys.readouterr().out.splitlines() if x.startswith("Done.")]
    assert done == ["Done. 8 updated, 0 failed, 0 skipped (no known URL)."]


def test_ms_main_nothing_to_push_still_carries_the_keys(monkeypatch, tmp_path, capsys):
    """Only code-less pages (task #344 'unverifiable'): the history line is written without a push."""
    rows = [dict(r, ms_article_code=None, ms_article_code_source=None) for r in MS_ROWS]
    pushed = _ms_main(monkeypatch, tmp_path, rows, route=_boom)
    assert pushed == []
    line = _one_line(tmp_path / "stock_update_history.jsonl")
    assert PRE_TASK_KEYS <= set(line)
    assert line["stock_cap"] == 2 and line["stock_levels"] == {"0": 0, "1": 0, "2": 0}
    assert line["stock_capped"] == 0 and line["max_stock_pushed"] == 0
    assert "Nothing to push." in capsys.readouterr().out


def test_ms_page_counts_stay_raw_in_the_page_builder(monkeypatch):
    """build_stock_updates_for_url keeps returning the page counts; main() caps them."""
    monkeypatch.setattr(rls, "extract_product", lambda url: MS_ROWS)
    updates, unmatched, wrong, _w = rls.build_stock_updates_for_url(MS_URL, list(MS_IDS))
    assert {u["offer_id"]: u["stock"] for u in updates} == MS_IDS


# --- H&M job (refresh_hm_stock.main, 02:00) ------------------------------------------------------

def test_hm_stock_in_is_two_and_decide_gives_2_1_0():
    assert (rh.STOCK_IN, rh.STOCK_FEW, rh.STOCK_OUT) == (2, 1, 0)
    info = {"sizes": {"1185566013": {"S": "c1", "M": "c2", "L": "c3"}}, "avail": {"c1", "c2"}, "few": {"c2"}}
    assert rh.decide("HM-1185566013-S", "1185566013", "S", info) == (2, "in_stock")
    assert rh.decide("HM-1185566013-M", "1185566013", "M", info) == (1, "few_left")
    assert rh.decide("HM-1185566013-L", "1185566013", "L", info) == (0, "sold_out")
    assert rh.decide("HM-1185566099-S", "1185566099", "S", info) == (0, "colour_gone")
    assert rh.decide("HM-1185566013-S", "1185566013", "S", dict(info, gone=True)) == (0, "product_gone")
    assert rh.decide("HM-1185566013", "1185566013", None, info) == (2, "in_stock")   # one-size offer


def _hm_avail(kinds):
    """avail_fn: product index % 3 -> in stock / few left / sold out (the offers' size S = pn + "001002")."""
    def avail_fn(pn, _n=0):
        code = pn + "001002"
        kind = kinds[(int(pn) - 1000000) % 3]
        if kind == "in":
            return {"status": 200, "body": {"availability": [code], "fewPieceLeft": []}}
        if kind == "few":
            return {"status": 200, "body": {"availability": [code], "fewPieceLeft": [code]}}
        return {"status": 200, "body": {"availability": [], "fewPieceLeft": []}}
    return avail_fn


def test_hm_main_pushes_only_0_1_2(monkeypatch, tmp_path, capsys):
    job = Job(monkeypatch, tmp_path, products_of(9))
    monkeypatch.setattr(wr, "WAREHOUSE_STATE_FILE", str(tmp_path / "warehouse_assignments.json"))
    monkeypatch.setattr(wr, "fetch_final_prices", lambda ids: {o: 25.0 for o in ids})
    monkeypatch.setattr(rh, "build_routed_stock_updates", wr.build_routed_stock_updates)   # the real routing
    pushed = []
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: (pushed.extend(routed), (len(routed), 0))[1])
    assert job.run(FakePage(lambda art, n: ok_page(art), _hm_avail(("in", "few", "out")))) == 0

    assert len(pushed) == 18 and {u["stock"] for u in pushed} == {0, 1, 2}
    target = sorted(u["stock"] for u in pushed if u["warehouse_id"] == SMALL)
    assert target == [0, 0, 0, 1, 1, 1, 2, 2, 2]
    h = job.history()[-1]
    assert h["stock_cap"] == 2
    assert h["stock_levels"] == {"0": 3, "1": 3, "2": 3}
    assert h["max_stock_pushed"] == 2
    assert h["decisions"] == {"in_stock": 3, "few_left": 3, "sold_out": 3}
    # hm_stock_last_run.json keeps its exact shape (account_snapshot / catalog_status / task_status read it)
    detail = job.detail()
    assert set(detail) == {"date", "decisions", "read_failed_products", "apply", "pushed"}
    assert {d["stock"] for d in detail["decisions"].values()} == {0, 1, 2}
    out = capsys.readouterr().out.splitlines()
    assert "Stock levels (at most 2, task #394): 2 -> 3 offer(s), 1 -> 3, 0 -> 3." in out
    assert any(line.startswith("Done. {") for line in out)
    assert hslc.check_record("H&M", h, "hm_stock_update_history.jsonl") == ([], [])


def test_hm_main_all_in_stock_pushes_2_not_5(monkeypatch, tmp_path):
    job = Job(monkeypatch, tmp_path, products_of(4))
    assert job.run(FakePage(lambda art, n: ok_page(art))) == 0
    assert job.pushed == [{o: 2 for o in job.offers()}]
    h = job.history()[-1]
    assert h["stock_levels"] == {"0": 0, "1": 0, "2": 4} and h["max_stock_pushed"] == 2


# --- new H&M offers (hm_catalog, 03:00) and the new-products / legacy push (update_stocks) ------

def test_hm_catalog_stock_by_code():
    assert hm_catalog.STOCK_BY_CODE == {2: 2, 1: 1, 0: 0}


def _fake_stock_call(sent):
    def call(path, params):
        assert path == "/v2/products/stocks"
        sent.extend(params["stocks"])
        return {"result": [{"offer_id": s["offer_id"], "warehouse_id": s["warehouse_id"], "updated": True}
                           for s in params["stocks"]]}
    return call


def test_update_stocks_caps_before_routing(monkeypatch, capsys):
    sent, seen = [], []

    def passthrough(m):
        seen.append(dict(m))
        return [{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], []
    monkeypatch.setattr(us, "build_routed_stock_updates", passthrough)
    monkeypatch.setattr(us, "call", _fake_stock_call(sent))
    assert us.push_stock_updates_for([{"offer_id": "MS-T1-A-36", "stock": 9}, {"offer_id": "MS-T1-A-38", "stock": 1},
                                      {"offer_id": "MS-T1-A-40", "stock": 0}]) == (3, 0)
    assert seen == [{"MS-T1-A-36": 2, "MS-T1-A-38": 1, "MS-T1-A-40": 0}]
    assert {s["offer_id"]: s["stock"] for s in sent} == {"MS-T1-A-36": 2, "MS-T1-A-38": 1, "MS-T1-A-40": 0}
    out = capsys.readouterr().out
    assert ("Stock levels (at most 2, task #394): 2 -> 1 offer(s), 1 -> 1, 0 -> 1; "
            "1 offer(s) with more than 2 at the source set to 2.") in out.splitlines()
    assert "Done. 3 updated, 0 failed." in out


def test_update_stocks_with_the_real_routing_sends_2(monkeypatch, routing):
    sent = []
    monkeypatch.setattr(us, "call", _fake_stock_call(sent))
    us.push_stock_updates_for([{"offer_id": "MS-T1-A-36", "stock": 9}])
    assert sorted((s["warehouse_id"], s["stock"]) for s in sent) == sorted([(SMALL, 2), (REGULAR, 0)])


def test_update_stocks_fallback_stock_becomes_2(monkeypatch):
    """The legacy update_stocks.main() falls back to FALLBACK_STOCK (20) for a missing count: pushed as 2."""
    sent = []
    monkeypatch.setattr(us, "build_routed_stock_updates",
                        lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], []))
    monkeypatch.setattr(us, "call", _fake_stock_call(sent))
    us.push_stock_updates_for([{"offer_id": "MS-T1-A-36", "stock": us.FALLBACK_STOCK}])
    assert [s["stock"] for s in sent] == [2]


def test_nothing_to_update_is_unchanged(capsys):
    assert us.push_stock_updates_for([]) is None
    assert capsys.readouterr().out.strip() == "Nothing to update."


def test_no_float_nan_slips_through_routing(routing):
    updates, _ = wr.build_routed_stock_updates({"A": float("nan"), "B": math.inf})
    assert {u["offer_id"]: u["stock"] for u in updates if u["warehouse_id"] == SMALL} == {"A": 0, "B": 2}
