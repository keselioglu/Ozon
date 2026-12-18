"""run_new_products.pick_and_build: the reserve (owner instruction 2026-11-26: 15%; 2026-12-18: 100%)."""
import pytest

import daily_plan
import hm_catalog
import run_new_products as rnp
import upload_to_ozon


def test_reserve_for():
    # owner 2026-12-18: "if the limit is 2000 plan for 2000+2000 spare"
    assert daily_plan.RESERVE_PCT == 1.0 and daily_plan.RESERVE_TEXT == "100%"
    assert daily_plan.reserve_for(2000) == 2000
    assert daily_plan.reserve_for(100) == 100
    assert daily_plan.reserve_for(10) == 10
    assert daily_plan.reserve_for(0) == 0
    assert daily_plan.reserve_for(None) == 0
    assert daily_plan.reserve_for("x") == 0


def _product(article, n_sizes):
    return {"rec": {"article": article, "title": "t"}, "detail": {"sizes": n_sizes}}


@pytest.fixture
def fake_build(monkeypatch):
    monkeypatch.setattr(rnp, "translate", lambda *a, **k: ({"name": "x"}, None))
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")
    monkeypatch.setattr(hm_catalog, "build_items",
                        lambda rec, det, tr, rate, dims: [{"offer_id": f"HM-{rec['article']}-{i}", "price": "1",
                                                           "name": "x", "_stock": 5} for i in range(det["sizes"])])
    monkeypatch.setattr(upload_to_ozon, "find_existing_offer_ids", lambda ids: set())
    monkeypatch.setattr(upload_to_ozon, "package_dimensions", lambda title: {})


def _remaining(total):
    return {"total": total, "plan_total": total, "per_category": {}, "fill_remainder": False}


def test_spares_built_past_allocation_and_kept_separate(fake_build):
    hm_found = {"Dress": [_product(str(i), 4) for i in range(10)]}
    report = {}
    chosen, spares = rnp.pick_and_build({}, hm_found, {("H&M", "Dress"): 20}, set(), _remaining(20), False, report)
    assert sum(len(e[2]) for e in chosen) == 20          # target, never more
    assert sum(len(e[2]) for e in spares) == 20          # reserve 100% of 20 -> the other 5 products
    assert report["reserve"] == {"planned": 20, "built": 20, "used_for_shortfall": 0, "used_for_failed_imports": 0}


def test_reserve_stops_at_its_size(fake_build):
    hm_found = {"Dress": [_product(str(i), 4) for i in range(20)]}
    report = {}
    chosen, spares = rnp.pick_and_build({}, hm_found, {("H&M", "Dress"): 8}, set(), _remaining(8), False, report)
    assert sum(len(e[2]) for e in chosen) == 8
    assert sum(len(e[2]) for e in spares) == 8           # 8 + 8 spare, the other 12 products are not built
    assert report["reserve"]["planned"] == 8


def test_spares_complete_a_short_category(fake_build):
    # Dress 10 + Top 10 = 20 planned; Top has only one 4-size product -> 6 short.
    hm_found = {"Dress": [_product(f"d{i}", 2) for i in range(10)], "Top": [_product("t0", 4)]}
    want = {("H&M", "Dress"): 10, ("H&M", "Top"): 10}
    report = {}
    chosen, spares = rnp.pick_and_build({}, hm_found, want, set(), _remaining(20), False, report)
    total = sum(len(e[2]) for e in chosen)
    # 10 Dress + 4 Top + 3 more Dress products (6) = the day's 20; the last 2 Dress products are spares
    assert total == 20
    assert report["reserve"]["used_for_shortfall"] == 6
    assert sum(len(e[2]) for e in spares) == 4   # reserve kept for failed imports, never above the target


def test_every_share_is_built_before_any_spare(fake_build, monkeypatch):
    # owner 2026-12-18: with a reserve as big as the day, a category whose share is full must not build its
    # spares before the next category gets its share (the build can stop at its deadline)
    order = []
    real = hm_catalog.build_items
    monkeypatch.setattr(hm_catalog, "build_items",
                        lambda rec, det, tr, rate, dims: order.append(rec["article"]) or real(rec, det, tr, rate, dims))
    hm_found = {"Dress": [_product(f"d{i}", 2) for i in range(5)], "Top": [_product(f"t{i}", 2) for i in range(5)]}
    want = {("H&M", "Dress"): 4, ("H&M", "Top"): 4}
    report = {}
    chosen, spares = rnp.pick_and_build({}, hm_found, want, set(), _remaining(8), False, report)
    assert order[:4] == ["d0", "d1", "t0", "t1"]          # both shares first
    assert order[4:] == ["d2", "d3", "d4", "t2"]          # then the 8 spare offers (reserve 100% of 8)
    assert [e[3] for e in chosen] == ["d0", "d1", "t0", "t1"]
    assert sum(len(e[2]) for e in spares) == 8


def test_build_deadline_keeps_the_shares_not_the_spares(fake_build, monkeypatch):
    # the clock is the number of products built; the deadline comes after 4: both shares, no spare
    built = []
    real = hm_catalog.build_items
    monkeypatch.setattr(hm_catalog, "build_items",
                        lambda rec, det, tr, rate, dims: built.append(1) or real(rec, det, tr, rate, dims))
    hm_found = {"Dress": [_product(f"d{i}", 2) for i in range(5)], "Top": [_product(f"t{i}", 2) for i in range(5)]}
    want = {("H&M", "Dress"): 4, ("H&M", "Top"): 4}
    report = {}
    chosen, spares = rnp.pick_and_build({}, hm_found, want, set(), _remaining(8), False, report,
                                        deadline=4, clock=lambda: len(built))
    assert sorted(e[3] for e in chosen) == ["d0", "d1", "t0", "t1"]
    assert spares == []
    assert "build_stopped" in report


def test_same_offer_ids_from_two_pages_are_built_once(fake_build):
    # real run 2026-11-27: one M&S article/colour on two page URLs -> MS-T74000123V-BLUEMIX-34 sent twice
    hm_found = {"Dress": [_product("same", 2), _product("same", 2), _product("other", 2)]}
    report = {}
    chosen, spares = rnp.pick_and_build({}, hm_found, {("H&M", "Dress"): 10}, set(), _remaining(10), False, report)
    ids = [it["offer_id"] for e in chosen + spares for it in e[2]]
    assert len(ids) == len(set(ids)) == 4
    assert report["skipped_at_build"]["same offer_id already built in this run (product on another page)"] == 1


def test_take_spares_whole_products_only():
    spares = [("H&M", "Dress", [1, 2, 3], "a"), ("H&M", "Dress", [1], "b"), ("H&M", "Top", [1, 2], "c")]
    got = rnp.take_spares(spares, 3)
    assert [e[3] for e in got] == ["a"]
    assert [e[3] for e in spares] == ["b", "c"]
