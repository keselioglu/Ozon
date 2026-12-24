"""Task #471: the 01:00 M&S stock job stops reading at its time budget, pushes what it read, and carries the
pages not read over to the next run (their offers keep their Ozon stock)."""
import json
import os
from datetime import datetime, timedelta

import pytest

import health_ms_stock_coverage_check as cov
import product_register as pr
import refresh_live_stock as rls

PAGES = [f"https://www.marksandspencer.com.tr/p-{n}/" for n in range(1, 6)]
OFFERS = {url: [f"MS-T6100410{n}-SIYAH-36"] for n, url in enumerate(PAGES, 1)}
OFFER_URL = {o: u for u, ids in OFFERS.items() for o in ids}


def _boom(*a, **k):
    raise AssertionError("no Ozon call in tests")


class Clock:
    """Each page read moves the clock on by `per_page` seconds."""
    def __init__(self, per_page):
        self.t = 1000.0
        self.per_page = per_page

    def __call__(self):
        return self.t


def _run(monkeypatch, tmp_path, *, minutes_per_page, limit=None, move=None, history="hist.jsonl", order=None):
    monkeypatch.setattr(rls, "STOCK_SUMMARY_HISTORY", str(tmp_path / history))
    for name in ("REFETCH_LOG", "WRONG_URL_LOG", "UNMATCHED_SUMMARY_FILE", "WRONG_URL_SUMMARY_FILE"):
        monkeypatch.setattr(rls, name, str(tmp_path / os.path.basename(getattr(rls, name))))
    monkeypatch.setattr(rls, "call", _boom)
    monkeypatch.setattr(rls, "fetch_live_ms_identifiers", lambda: set(OFFER_URL))
    monkeypatch.setattr(rls, "load_legacy_url_map", lambda: dict(OFFER_URL))
    monkeypatch.setattr(rls, "load_pipeline_url_map", lambda live: {})

    def fake_live(oids):
        rls.NOT_CREATED_SKIPPED.clear()
        rls.SKU_BY_OFFER_ID.clear()
        ids = list(OFFER_URL)
        if order:
            ids = [o for u in order for o in OFFERS[u]]
        return ids, len(ids)
    monkeypatch.setattr(rls, "fetch_live_offer_ids_matching", fake_live)
    clock = Clock(minutes_per_page * 60)
    monkeypatch.setattr(rls, "_now_s", clock)
    read = []

    def fake_build(url, offer_ids, move_to=None):
        read.append(url)
        clock.t += clock.per_page
        if move and url in move and move_to is not None:
            target, oid = move[url]
            move_to.setdefault(target, []).append(oid)
            offer_ids = [o for o in offer_ids if o != oid]
        return [{"offer_id": o, "stock": 3} for o in offer_ids], [], [], None
    monkeypatch.setattr(rls, "build_stock_updates_for_url", fake_build)
    monkeypatch.setattr(rls.time, "sleep", lambda s: None)
    monkeypatch.setattr(rls, "build_routed_stock_updates",
                        lambda m: ([{"offer_id": o, "stock": s, "warehouse_id": 1} for o, s in m.items()], []))
    monkeypatch.setattr(rls, "snapshot_ozon_stock", lambda oids: {o: 5 for o in oids})
    monkeypatch.setattr(rls, "FAILED_OFFER_IDS", set())
    pushed = []

    def fake_push(updates):
        pushed.extend(updates)
        return len(updates), 0
    monkeypatch.setattr(rls, "push_stock_updates", fake_push)
    rls.main(max_read_minutes=limit)
    hist = json.loads((tmp_path / history).read_text(encoding="utf-8").strip().splitlines()[-1])
    return read, pushed, hist


def _carry(tmp_path):
    return json.loads((tmp_path / "ms_stock_unread_pages.json").read_text(encoding="utf-8"))


def test_default_budget_fits_the_task_limit():
    assert rls.MAX_READ_MINUTES == 255 and rls.MAX_READ_MINUTES < 300 - 30


def test_under_the_limit_every_page_is_read_and_nothing_is_carried(tmp_path, monkeypatch, capsys):
    read, pushed, hist = _run(monkeypatch, tmp_path, minutes_per_page=10)
    assert read == PAGES and len(pushed) == 5
    assert _carry(tmp_path)["pages"] == []
    assert hist["pages_not_read_time_limit"] == 0 and hist["pages_checked"] == 5
    assert hist["read_limit_minutes"] == 255 and hist["read_minutes"] == 50.0
    assert hist["pages_read_carried_over"] == 0
    assert "Time limit:" not in capsys.readouterr().out


def test_at_the_limit_reading_stops_and_unread_offers_are_left_out(tmp_path, monkeypatch, capsys):
    read, pushed, hist = _run(monkeypatch, tmp_path, minutes_per_page=100)   # 0, 100, 200 < 255; 300 stops
    assert read == PAGES[:3]
    assert {u["offer_id"] for u in pushed} == {o for u in PAGES[:3] for o in OFFERS[u]}   # never zeroed
    assert _carry(tmp_path)["pages"] == PAGES[3:]
    assert hist["pages_not_read_time_limit"] == 2 and hist["pages_checked"] == 3
    assert hist["read_limit_minutes"] == 255 and hist["read_minutes"] == 300.0
    out = capsys.readouterr().out.splitlines()
    assert ("Time limit: stopped reading after 255 min (MAX_READ_MINUTES), 2 page(s) not read (2 offer(s) keep "
            "their Ozon stock) - read first next run.") in out
    assert [x for x in out if x.startswith("Done.")] == ["Done. 3 updated, 0 failed, 0 skipped (no known URL)."]
    last = json.loads((tmp_path / "ms_stock_last_run.json").read_text(encoding="utf-8"))
    assert last["pages"][PAGES[4]] == {"offers": OFFERS[PAGES[4]], "warning": "not read: time limit",
                                       "read_failed": False, "not_read": True}
    assert not set(OFFERS[PAGES[4]]) & set(last["stock"])


def test_next_run_reads_the_carried_over_pages_first(tmp_path, monkeypatch):
    rls.write_unread_pages([PAGES[3], PAGES[4], "https://gone.example/"])
    read, _pushed, hist = _run(monkeypatch, tmp_path, minutes_per_page=1)
    assert read == [PAGES[3], PAGES[4], PAGES[0], PAGES[1], PAGES[2]]
    assert hist["pages_read_carried_over"] == 2
    assert _carry(tmp_path)["pages"] == []


@pytest.mark.parametrize("content", ["{not json", json.dumps({"pages": "x", "date": "2026-12-24"}),
                                     "OLD"])
def test_corrupt_or_old_carry_over_is_ignored(tmp_path, monkeypatch, content):
    if content == "OLD":
        old = (datetime.now() - timedelta(days=4)).strftime("%Y-%m-%d")
        content = json.dumps({"version": 1, "date": old, "pages": [PAGES[4]]})
    (tmp_path / "ms_stock_unread_pages.json").write_text(content, encoding="utf-8")
    assert rls.load_unread_pages() == ([], None)
    read, _p, hist = _run(monkeypatch, tmp_path, minutes_per_page=1)
    assert read == PAGES and hist["pages_read_carried_over"] == 0


def test_colour_moves_appended_to_the_queue_are_carried_over(tmp_path, monkeypatch):
    monkeypatch.setattr(rls, "COLOUR_CHECK", True)
    extra = "https://www.marksandspencer.com.tr/other-colour/"
    moved = OFFERS[PAGES[0]][0]
    # pages start at 0, 50, 100, 150, 200 min; the moved entry (appended at the end) would start at 250 = limit
    read, pushed, hist = _run(monkeypatch, tmp_path, minutes_per_page=50, limit=250,
                              move={PAGES[0]: (extra, moved)})
    assert read == PAGES
    assert json.loads((tmp_path / "ms_stock_unread_pages.json").read_text(encoding="utf-8"))["pages"] == [extra]
    assert moved not in {u["offer_id"] for u in pushed}
    assert hist["pages_not_read_time_limit"] == 1 and hist["pages_checked"] == 5


def test_zero_means_no_limit(tmp_path, monkeypatch):
    read, _p, hist = _run(monkeypatch, tmp_path, minutes_per_page=1000, limit=0)
    assert read == PAGES and hist["read_limit_minutes"] is None and hist["pages_not_read_time_limit"] == 0


def test_products_list_keeps_the_last_check_of_unread_pages():
    old_check = {"last_at": "2026-12-23T05:00:00", "result": "in_stock", "job": "ms_nightly"}
    products = {"M&S:" + PAGES[0]: {"brand": "M&S", "offers": OFFERS[PAGES[0]], "checks": {"stock": dict(old_check)}},
                "M&S:" + PAGES[1]: {"brand": "M&S", "offers": OFFERS[PAGES[1]], "checks": {"stock": dict(old_check)}}}
    ms = {"finished_at": "2026-12-24T05:30:00", "pushed": True,
          "pages": {PAGES[0]: {"offers": OFFERS[PAGES[0]], "warning": None, "read_failed": False},
                    PAGES[1]: {"offers": OFFERS[PAGES[1]], "warning": "not read: time limit",
                               "read_failed": False, "not_read": True}},
          "stock": {OFFERS[PAGES[0]][0]: 2}}
    n = pr.import_ms_checks(products, ms, pr.settings())
    assert n == 1
    assert products["M&S:" + PAGES[0]]["checks"]["stock"]["result"] == "in_stock"
    assert products["M&S:" + PAGES[0]]["checks"]["stock"]["last_at"] != old_check["last_at"]
    assert products["M&S:" + PAGES[1]]["checks"]["stock"] == old_check


def test_coverage_check_pass_note_fail(tmp_path):
    assert cov.check_record({"pages_checked": 5000}) == ([], [])                       # key missing = 0
    problems, notes = cov.check_record({"pages_checked": 4500, "pages_not_read_time_limit": 500,
                                        "read_limit_minutes": 255, "date": "2026-12-25"})
    assert problems == [] and len(notes) == 1 and "500 of 5,000" in notes[0]
    problems, notes = cov.check_record({"pages_checked": 3000, "pages_not_read_time_limit": 2000,
                                        "read_limit_minutes": 255, "date": "2026-12-25"})
    assert len(problems) == 1 and "2,000 of 5,000" in problems[0] and notes == []
    assert cov.check_record(None)[0] == ["no line in stock_update_history.jsonl"]
    hist = tmp_path / "h.jsonl"
    hist.write_text(json.dumps({"pages_checked": 10, "pages_not_read_time_limit": 9}) + "\n", encoding="utf-8")
    assert cov.main(["--stock-history", str(hist)]) == 1
    hist.write_text(json.dumps({"pages_checked": 10, "pages_not_read_time_limit": 0}) + "\n", encoding="utf-8")
    assert cov.main(["--stock-history", str(hist)]) == 0
