"""Task #200: each stock run records up to 3 random stock-updated examples in its history line."""
import json
import random
import re

import refresh_live_stock as rls
import refresh_hm_stock as rh

BEFORE = {"A": 0, "B": 5, "C": 3, "D": 7, "E": 1, "F": 2}
AFTER = {"A": 4, "B": 0, "C": 3, "D": 9, "E": 6, "F": 0, "G": 5}  # C unchanged, G no prior value
URLS = {"A": "https://ms/a", "B": "https://ms/b", "D": "https://ms/d", "E": "https://ms/e", "F": "https://ms/f"}
SKUS = {"A": 111, "B": "222", "D": 444, "E": 0}


def test_picks_at_most_three_changed_not_excluded():
    ex = rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, exclude={"F"}, rng=random.Random(1))
    assert len(ex) == 3
    oids = {e["offer_id"] for e in ex}
    assert oids <= {"A", "B", "D", "E"}
    for e in ex:
        assert set(e) == {"offer_id", "sku", "url", "stock_before", "stock_after", "size"}
        assert e["size"] is None  # no size_for given
        oid = e["offer_id"]
        assert e["stock_before"] == BEFORE[oid] and e["stock_after"] == AFTER[oid]
        assert e["stock_before"] != e["stock_after"]
        assert e["url"] == URLS[oid]
        assert e["sku"] == {"A": 111, "B": 222, "D": 444, "E": None}[oid]


def test_all_when_fewer_than_three_and_empty_cases():
    ex = rls.pick_stock_examples({"A": 1, "B": 2}, {"A": 2, "B": 2, "X": 3}, {}, {})
    assert [e["offer_id"] for e in ex] == ["A"]
    assert ex[0]["url"] is None and ex[0]["sku"] is None
    assert rls.pick_stock_examples(None, AFTER, URLS, SKUS) == []
    assert rls.pick_stock_examples({"A": 1}, {"A": 1}, URLS, SKUS) == []
    assert rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, exclude=set(AFTER)) == []


def test_never_raises_on_garbage():
    for args in [("x", 5, None, None), (BEFORE, "garbage", 3, 4), ([1, 2], {"A": 1}, None, None),
                 (BEFORE, AFTER, URLS, SKUS, 42), (BEFORE, AFTER, URLS, SKUS, (), "k")]:
        assert rls.pick_stock_examples(*args) == []


def test_seeded_rng_is_deterministic():
    a = rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, rng=random.Random(42))
    b = rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, rng=random.Random(42))
    assert a == b and len(a) == 3


def test_write_stock_summary_adds_examples_key(tmp_path, monkeypatch):
    path = tmp_path / "hist.jsonl"
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(path))
    examples = rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, rng=random.Random(3))
    stats = {"date": "2026-12-01", "pages_checked": 2, "pages_failed": 0, "products_checked": 7,
             "products_untouched_no_url": 0, "skipped_not_created": 0, "sizes_gone_set_to_zero": 0,
             "wrong_url_set_to_zero": 0, "routing_skipped": 0, "push_rows_ok": 7, "push_rows_failed": 0,
             "products_pushed_ok": 7, "products_push_failed": 0, "examples": examples}
    expected = dict(stats)
    rls.write_stock_summary(stats, BEFORE, AFTER, set())
    line = json.loads(path.read_text(encoding="utf-8").strip())
    for k, v in expected.items():
        assert line[k] == v
    assert line["examples"] == examples and len(examples) == 3
    assert line["comparison"]["increased"] == 3 and line["comparison"]["decreased"] == 2
    assert line["comparison"]["unchanged"] == 1 and line["comparison"]["no_prior_value"] == 1
    assert "finished_at" in line


def test_ms_live_list_fills_sku_map(monkeypatch):
    items = [{"offer_id": "MS-1", "sku": 901}, {"offer_id": "MS-2", "sku": 0}, {"offer_id": "MS-3", "sku": 903}]
    monkeypatch.setattr(rls, "call", lambda path, params: {"result": {"items": items, "last_id": ""}})
    live, total = rls.fetch_live_offer_ids_matching({"MS-1", "MS-2"})
    assert live == {"MS-1"} and total == 3
    assert rls.SKU_BY_OFFER_ID == {"MS-1": 901}


def test_hm_examples_url_format_and_sku(monkeypatch):
    items = [{"offer_id": "HM-1185566013-S", "sku": 7001}, {"offer_id": "HM-1185566013-M", "sku": 7002},
             {"offer_id": "HM-0999999001-L", "sku": 0}]
    monkeypatch.setattr(rh, "call", lambda path, params: {"result": {"items": items, "last_id": ""}})
    offers = rh.live_hm_offer_ids()
    assert offers == ["HM-1185566013-S", "HM-1185566013-M"]
    parsed = {o: rh.parse_offer(o) for o in offers}
    stock_map = {"HM-1185566013-S": 0, "HM-1185566013-M": 5}
    before = {"HM-1185566013-S": 5, "HM-1185566013-M": 5}
    ex = rh.build_hm_examples(before, stock_map, parsed, [], rng=random.Random(0))
    assert ex == [{"offer_id": "HM-1185566013-S", "sku": 7001,
                   "url": "https://www2.hm.com/tr_tr/productpage.1185566013.html",
                   "stock_before": 5, "stock_after": 0, "size": "S"}]
    assert re.fullmatch(r"https://www2\.hm\.com/tr_tr/productpage\.\d{10}\.html", ex[0]["url"])
    assert rh.hm_product_url("1185566013") == "https://www2.hm.com/tr_tr/productpage.1185566013.html"
    # routing-skipped (dict form) and before=None are handled without raising
    assert rh.build_hm_examples(before, stock_map, parsed, [{"offer_id": "HM-1185566013-S"}]) == []
    assert rh.build_hm_examples(None, stock_map, parsed, []) == []
    assert rh.build_hm_examples(before, stock_map, None, []) == []


def test_ms_main_writes_history_line_with_examples(tmp_path, monkeypatch):
    """Runs refresh_live_stock.main() end to end with every Ozon/M&S call mocked,
    so an undefined name in the summary path can't regress (task #200 retry)."""
    path = tmp_path / "hist.jsonl"
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(path))
    monkeypatch.setattr(rls, "fetch_live_ms_identifiers", lambda: {"MS-A", "MS-B", "MS-C", "MS-D"})
    monkeypatch.setattr(rls, "load_legacy_url_map", lambda: {"MS-A": "https://ms/1", "MS-B": "https://ms/1"})
    monkeypatch.setattr(rls, "load_pipeline_url_map",
                        lambda live: {"MS-C": "https://ms/2", "MS-D": "https://ms/2"})

    def fake_live(oids):
        rls.NOT_CREATED_SKIPPED.clear()
        rls.SKU_BY_OFFER_ID.clear()
        rls.SKU_BY_OFFER_ID.update({"MS-A": 1, "MS-B": 2, "MS-C": 3, "MS-D": 4})
        return {"MS-A", "MS-B", "MS-C", "MS-D"}, 4
    monkeypatch.setattr(rls, "fetch_live_offer_ids_matching", fake_live)
    after = {"MS-A": 3, "MS-B": 0, "MS-C": 5, "MS-D": 2}
    rls.SIZE_BY_OFFER_ID["MS-STALE"] = "left over from an earlier run"

    def fake_build(url, oids):
        assert "MS-STALE" not in rls.SIZE_BY_OFFER_ID  # main() starts clean
        for o in oids:
            rls.SIZE_BY_OFFER_ID[o] = "42 (UK 14REG)"
        return [{"offer_id": o, "stock": after[o]} for o in oids], [], [], None
    monkeypatch.setattr(rls, "build_stock_updates_for_url", fake_build)
    monkeypatch.setattr(rls.time, "sleep", lambda s: None)
    monkeypatch.setattr(rls, "build_routed_stock_updates",
                        lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1}
                                    for o, s in m.items() if o != "MS-D"], ["MS-D"]))
    monkeypatch.setattr(rls, "snapshot_ozon_stock", lambda oids: {"MS-A": 1, "MS-B": 4, "MS-C": 5, "MS-D": 9})

    def fake_push(updates):
        rls.FAILED_OFFER_IDS.clear()
        rls.FAILED_OFFER_IDS.add("MS-B")
        return len(updates) - 1, 1
    monkeypatch.setattr(rls, "push_stock_updates", fake_push)
    monkeypatch.setattr(rls, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("live call")))

    rls.main()
    line = json.loads(path.read_text(encoding="utf-8").strip())
    # MS-B failed, MS-D routing-skipped -> MS-A (page 3) and MS-C (page 5, Ozon 5) qualify; task #394
    # caps the pushed stock at 2, so MS-A goes 1 -> 2 and MS-C 5 -> 2 (random order)
    assert sorted(line["examples"], key=lambda e: e["offer_id"]) == [
        {"offer_id": "MS-A", "sku": 1, "url": "https://ms/1",
         "stock_before": 1, "stock_after": 2, "size": "42 (UK 14REG)"},
        {"offer_id": "MS-C", "sku": 3, "url": "https://ms/2",
         "stock_before": 5, "stock_after": 2, "size": "42 (UK 14REG)"}]
    assert line["products_pushed_ok"] == 2 and line["products_push_failed"] == 1
    assert line["routing_skipped"] == 1 and "comparison" in line


# --- task #226: size on each example ---------------------------------------------------

def test_size_for_is_cleaned_and_optional():
    sizes = {"A": "  42 (UK 14REG) ", "B": "", "D": "x" * 60, "E": None}
    ex = rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, exclude={"F"}, k=10, size_for=sizes)
    got = {e["offer_id"]: e["size"] for e in ex}
    assert got == {"A": "42 (UK 14REG)", "B": None, "D": "x" * rls.STOCK_EXAMPLE_SIZE_MAX, "E": None}
    # garbage size_for never raises and never drops the example
    ex = rls.pick_stock_examples(BEFORE, AFTER, URLS, SKUS, exclude={"F"}, k=10, size_for="bad")
    assert len(ex) == 4 and all(e["size"] is None for e in ex)


def test_hm_size_is_offer_id_token():
    parsed = {o: rh.parse_offer(o) for o in ("HM-1185566013-XS/S", "HM-1185566013-36", "HM-1185566013")}
    stock_map = {o: 0 for o in parsed}
    before = {o: 5 for o in parsed}
    ex = rh.build_hm_examples(before, stock_map, parsed, [], rng=random.Random(0))
    assert {e["offer_id"]: e["size"] for e in ex} == {
        "HM-1185566013-XS/S": "XS/S", "HM-1185566013-36": "36", "HM-1185566013": None}


PAGE_ROWS = [
    {"ms_article_code": "T61004100", "parent_sku": "P1", "size_label": "42 (UK 14REG)", "stock_count": 4},
    {"ms_article_code": "T61004100", "parent_sku": "P1", "size_label": "M (UK M)", "stock_count": 2},
    {"ms_article_code": "T61004100", "parent_sku": "P1", "size_label": "35.5-38 (UK 3-5)", "stock_count": 7},
]


def test_build_updates_records_matched_page_size_label(monkeypatch):
    monkeypatch.setattr(rls, "extract_product", lambda url: PAGE_ROWS)
    monkeypatch.setattr(rls, "verify_url_matches_offer_id", lambda oid, a, p: not oid.startswith("MS-X"))
    rls.SIZE_BY_OFFER_ID.clear()
    ids = ["MS-T61004100-KAHVE-42", "MS-T61004100-KAHVE-M", "MS-T61004100-KAHVE-355-38",
           "MS-T61004100-KAHVE-50", "MS-X-WRONG-42"]
    updates, unmatched, wrong, _w = rls.build_stock_updates_for_url("u", ids)
    # stock values and matching are unchanged
    assert {u["offer_id"]: u["stock"] for u in updates} == {ids[0]: 4, ids[1]: 2, ids[2]: 7, ids[3]: 0,
                                                           ids[4]: 0}
    assert unmatched == [ids[3]] and wrong == [ids[4]]
    # sizes only for matched offers
    assert rls.SIZE_BY_OFFER_ID == {ids[0]: "42 (UK 14REG)", ids[1]: "M (UK M)",
                                    ids[2]: "35.5-38 (UK 3-5)"}
    rls.SIZE_BY_OFFER_ID.clear()
