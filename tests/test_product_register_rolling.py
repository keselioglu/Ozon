"""Task #401: the products list's H&M side for the every-30-min H&M stock check (hm_rolling_stock.py): the
rolling settings, the job's own live list (sync_hm_offers, kept by a rebuild while it is the newest), its
read-modify-write under the lock (update), and the import of its hm_stock_last_run.json. No Ozon, H&M or
M&S call; every file lives in tmp_path."""
import json
from datetime import datetime, timedelta

import pytest

import product_register as pr

NOW = datetime(2026, 12, 15, 10, 5)


@pytest.fixture(autouse=True)
def _stub_category(monkeypatch):
    monkeypatch.setattr(pr, "category_for_name", lambda name: None)


def test_h_and_m_defaults_are_rolling_72_h_and_m_and_s_stays_nightly():
    hm = pr.DEFAULT_SETTINGS["H&M"]["stock"]
    assert hm == {"mode": "rolling", "cycle_hours": 72, "overdue_grace_hours": 2, "nightly_at": "02:00",
                  "run_interval_minutes": 30, "listing_pass_hours": 24, "max_product_pages_per_run": 20,
                  "run_max_minutes": 20, "chrome_window": "hidden",
                  "quiet_hours": {"from": "00:05", "until": "05:00"}}
    assert pr.DEFAULT_SETTINGS["M&S"]["stock"] == {"mode": "nightly", "cycle_hours": 24, "overdue_grace_hours": 6,
                                                   "nightly_at": "01:00"}
    assert pr.settings_problems(pr.DEFAULT_SETTINGS) == []
    assert pr.cycle_hours("H&M", pr.DEFAULT_SETTINGS) == 72
    assert pr.stock_setting("H&M", "chrome_window", pr.DEFAULT_SETTINGS) == "hidden"   # task #422
    assert pr.stock_setting("M&S", "run_interval_minutes", pr.DEFAULT_SETTINGS, 30) == 30


def test_rolling_settings_are_validated(tmp_path):
    f = tmp_path / pr.SETTINGS_FILE
    f.write_text(json.dumps({"H&M": {"stock": {"chrome_window": "offscreen", "max_product_pages_per_run": 0}}}),
                 encoding="utf-8")
    cfg = pr.settings(str(tmp_path))
    assert cfg["H&M"]["stock"]["chrome_window"] == "offscreen" and cfg["H&M"]["stock"]["max_product_pages_per_run"] == 0
    for good in ("hidden", "minimized", "offscreen"):                     # task #422: "hidden" validates
        f.write_text(json.dumps({"H&M": {"stock": {"chrome_window": good}}}), encoding="utf-8")
        assert pr.settings(str(tmp_path))["H&M"]["stock"]["chrome_window"] == good
    for bad in ({"chrome_window": "maximized"}, {"run_interval_minutes": 0}, {"listing_pass_hours": "x"},
                {"max_product_pages_per_run": 2.5}, {"max_product_pages_per_run": -1}, {"run_max_minutes": True}):
        f.write_text(json.dumps({"H&M": {"stock": bad}}), encoding="utf-8")
        assert pr.settings(str(tmp_path)) == pr.DEFAULT_SETTINGS, bad


def test_sync_hm_offers_joins_and_leaves():
    reg = pr.empty_register(NOW)
    reg["products"]["M&S:u"] = {"brand": "M&S", "code": "T1", "group": "T1", "offers": ["MS-T1-S"], "checks": {}}
    assert pr.sync_hm_offers(reg, ["HM-1234567001-S", "HM-1234567001-M", "1-HM-7654321001-L", "MS-T1-S"],
                             NOW) == (2, 0)
    row = reg["products"]["H&M:1234567001"]
    assert row == {"brand": "H&M", "code": "1234567001", "group": "1234567", "name": None, "category": None,
                   "url": "https://www2.hm.com/tr_tr/productpage.1234567001.html",
                   "offers": ["HM-1234567001-M", "HM-1234567001-S"], "first_seen": "2026-12-15T10:05:00",
                   "cost": None, "checks": {}}
    assert reg["live_sources"]["H&M"] == {"source": "hm_rolling_stock.py", "built": "2026-12-15T10:05:00"}
    row["checks"]["stock"] = {"last_good_at": "x"}
    later = NOW + timedelta(minutes=30)
    assert pr.sync_hm_offers(reg, ["HM-1234567001-S"], later) == (0, 1)
    assert reg["products"]["H&M:1234567001"]["offers"] == ["HM-1234567001-S"]
    assert reg["products"]["H&M:1234567001"]["checks"] == {"stock": {"last_good_at": "x"}}   # kept
    assert reg["products"]["H&M:1234567001"]["first_seen"] == "2026-12-15T10:05:00"
    assert "M&S:u" in reg["products"] and "H&M:7654321001" not in reg["products"]
    assert pr.sync_hm_offers(None, ["HM-1"], NOW) == (0, 0)                 # never raises


def test_a_rebuild_keeps_the_jobs_newer_live_list_and_takes_a_newer_file(tmp_path):
    repo = tmp_path
    (repo / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": "2026-12-15T03:10:00", "offer_ids": [
        "HM-1234567001-S", "HM-1111111001-S", "MS-T1-S"]}), encoding="utf-8")
    assert pr.refresh_from_local(now=NOW - timedelta(hours=6), repo=str(repo))["ok"]

    def sync(reg):
        return pr.sync_hm_offers(reg, ["HM-1234567001-S", "HM-2222222001-S"], NOW, repo=str(repo))
    assert pr.update(sync, repo=str(repo)) == ((1, 1), None)
    res = pr.refresh_from_local(now=NOW + timedelta(minutes=5), repo=str(repo))
    keys = {k for k, r in res["register"]["products"].items() if r["brand"] == "H&M"}
    assert keys == {"H&M:1234567001", "H&M:2222222001"}                    # the older file didn't win
    assert res["brands"]["H&M"]["live_source"] == "hm_rolling_stock.py" and res["brands"]["H&M"]["left"] == 0
    assert res["brands"]["M&S"]["products"] == 1                           # M&S still from the file
    # a newer file wins again
    (repo / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": "2026-12-15T12:00:00", "offer_ids": [
        "HM-1234567001-S", "MS-T1-S"]}), encoding="utf-8")
    res = pr.refresh_from_local(now=NOW + timedelta(hours=3), repo=str(repo))
    assert {k for k, r in res["register"]["products"].items() if r["brand"] == "H&M"} == {"H&M:1234567001"}
    assert res["brands"]["H&M"]["live_source"] == pr.LIVE_IDS_FILE


def test_update_builds_a_missing_list_and_reports_a_held_lock(tmp_path):
    out, err = pr.update(lambda reg: len(reg["products"]), repo=str(tmp_path))
    assert (out, err) == (0, None) and pr.load(str(tmp_path)) is not None
    import hm_chrome_lock
    import os
    import time
    (tmp_path / pr.LOCK_FILE).write_text(json.dumps({"pid": os.getpid(), "name": "x", "started": "x",
                                                     "started_ts": time.time()}), encoding="utf-8")
    out, err = pr.update(lambda reg: 1, repo=str(tmp_path), wait_s=0)
    assert out is None and err == "product_register.lock is held by another job (waited 0 s)"
    hm_chrome_lock.release(str(tmp_path / pr.LOCK_FILE))
    out, err = pr.update(lambda reg: 1 / 0, repo=str(tmp_path))
    assert out is None and err.startswith("ZeroDivisionError")


def test_import_of_the_rolling_jobs_detail_file(tmp_path):
    repo = tmp_path
    (repo / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": "2026-12-15T03:10:00", "offer_ids": [
        "HM-1234567001-S", "HM-1234567001-M", "HM-7654321001-L", "HM-5555555001-S"]}), encoding="utf-8")
    (repo / pr.HM_LAST_RUN_FILE).write_text(json.dumps({
        "date": "2026-12-15T10:20:00", "apply": True, "pushed": True, "job": "hm_rolling",
        "read_failed_products": ["5555555"],
        "decisions": {"HM-1234567001-S": {"stock": 2, "why": "in_stock", "at": "2026-12-15T10:07:00",
                                          "via": "category_page"},
                      "HM-1234567001-M": {"stock": 1, "why": "few_left", "at": "2026-12-15T10:07:00",
                                          "via": "category_page"},
                      "HM-7654321001-L": {"stock": 0, "why": "colour_gone", "at": "2026-12-14T22:00:00",
                                          "via": "product_page"}}}), encoding="utf-8")
    reg = pr.refresh_from_local(now=NOW + timedelta(hours=1), repo=str(repo))["register"]["products"]
    a = reg["H&M:1234567001"]["checks"]["stock"]
    assert (a["last_at"], a["via"], a["result"], a["job"], a["scheduled_by"]) == (
        "2026-12-15T10:07:00", "category_page", "in_stock", "hm_rolling", "hm_rolling")
    assert a["ozon_stock"] == {"HM-1234567001-M": 1, "HM-1234567001-S": 2}
    assert a["next_due"] == "2026-12-18T10:07:00"
    assert reg["H&M:7654321001"]["checks"]["stock"]["result"] == "gone"
    # a product the last run didn't read is never marked not_readable from read_failed_products: it stays due
    assert reg["H&M:5555555001"]["checks"] == {}
    assert pr.is_rolling_detail({"decisions": {"x": {"stock": 1, "at": "2026-12-15T10:00:00"}}})
    assert not pr.is_rolling_detail({"decisions": {"x": {"stock": 1}}})


def test_carried_over_02_00_decisions_never_replace_the_planned_run_windows(tmp_path):
    """Review fix: the rolling job carries the 02:00 job's decisions over in hm_stock_last_run.json with the old
    file's date as "at" (merge_detail). A rebuild must not import those as rolling checks: the row keeps the
    run window plan_slots() gave it and its 02:00 check's last_at; only the rolling job's own decisions (with a
    "via") are imported."""
    import hm_rolling_schedule as sched
    import hm_rolling_stock as hrs
    repo = tmp_path
    offers = ["HM-1234567001-S", "HM-1234567001-M", "HM-7654321001-L"]
    (repo / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": "2026-12-14T03:10:00", "offer_ids": offers}),
                                         encoding="utf-8")
    nightly = {"date": "2026-12-14T02:40:00", "apply": True, "pushed": True, "read_failed_products": [],
               "decisions": {"HM-1234567001-S": {"stock": 2, "why": "in_stock"},
                             "HM-1234567001-M": {"stock": 1, "why": "few_left"},
                             "HM-7654321001-L": {"stock": 2, "why": "in_stock"}}}
    (repo / pr.HM_LAST_RUN_FILE).write_text(json.dumps(nightly), encoding="utf-8")
    (repo / pr.HM_READS_FILE).write_text(json.dumps({"version": 1, "date": "2026-12-14", "products": {
        "1234567": {"arts": ["1234567001"], "read_at": "2026-12-14T02:05:00"},
        "7654321": {"arts": ["7654321001"], "read_at": "2026-12-14T02:10:00"}}}), encoding="utf-8")
    reg = pr.refresh_from_local(now=datetime(2026, 12, 14, 8, 0), repo=str(repo))["register"]["products"]
    assert reg["H&M:1234567001"]["checks"]["stock"]["last_at"] == "2026-12-14T02:05:00"

    # go-live: the rolling job's first run plans the run windows (as hm_rolling_stock.run's plan() does)
    started = NOW
    key = sched.check_key(True)

    def plan(reg):
        pr.sync_hm_offers(reg, offers, started, repo=str(repo))
        groups = sched.group_view(reg, key)
        slots = sched.plan_slots(groups, started, 72, 30)
        for pn, slot in slots.items():
            for art, st in groups[pn].items():
                if st["next_due"] == slot:
                    pr.record_check(reg, st["key"], key, next_due=slot, scheduled_by=sched.SCHEDULER)
        return slots

    slots, err = pr.update(plan, repo=str(repo))
    assert err is None and slots["1234567"] == datetime(2026, 12, 15, 10, 30)
    slot_iso = "2026-12-15T10:30:00"
    # ... it reads 7654321001 on a category page and merges its decision into the 02:00 file
    mine = {"HM-7654321001-L": {"stock": 1, "why": "few_left", "at": "2026-12-15T10:07:00", "via": "category_page"}}
    merged = hrs.merge_detail(nightly, mine, offers, [], datetime(2026, 12, 15, 10, 20))
    assert merged["decisions"]["HM-1234567001-S"]["at"] == "2026-12-14T02:40:00"     # carried over, stamped
    assert "via" not in merged["decisions"]["HM-1234567001-S"]
    (repo / pr.HM_LAST_RUN_FILE).write_text(json.dumps(merged), encoding="utf-8")

    # direct import: the carried-over decisions are left alone, the rolling job's own one is imported
    products = json.loads(json.dumps(pr.load(str(repo))["products"]))
    assert pr.import_hm_checks(products, merged, pr.DEFAULT_SETTINGS, repo=str(repo)) == (1, None)
    a = products["H&M:1234567001"]["checks"]["stock"]
    assert (a["next_due"], a["last_at"], a["scheduled_by"]) == (slot_iso, "2026-12-14T02:05:00", "hm_rolling")

    # and through a full rebuild (the app's 15 min check, the 01:00 job)
    reg = pr.refresh_from_local(now=datetime(2026, 12, 15, 10, 25), repo=str(repo))["register"]["products"]
    a = reg["H&M:1234567001"]["checks"]["stock"]
    assert (a["next_due"], a["last_at"], a["job"], a["ozon_stock"]) == (
        slot_iso, "2026-12-14T02:05:00", "hm_nightly", {"HM-1234567001-M": 1, "HM-1234567001-S": 2})
    b = reg["H&M:7654321001"]["checks"]["stock"]
    assert (b["last_at"], b["via"], b["job"], b["result"]) == (
        "2026-12-15T10:07:00", "category_page", "hm_rolling", "few_left")
    # the slot is still the schedule's rolling next_due, so the group isn't planned again or due early
    groups = sched.group_view({"products": reg}, key)
    assert groups["1234567"]["1234567001"]["next_due"] == datetime(2026, 12, 15, 10, 30)
    assert sched.plan_slots(groups, datetime(2026, 12, 15, 10, 25), 72, 30) == {}
    # a decision without a "via" (an older file's) is never a rolling check
    assert pr.import_hm_rolling_checks(
        {"H&M:1234567001": {"brand": "H&M", "code": "1234567001", "offers": ["HM-1234567001-S"], "checks": {}}},
        {"job": "hm_rolling", "decisions": {"HM-1234567001-S": {"stock": 2, "why": "in_stock",
                                                                "at": "2026-12-15T10:00:00"}}},
        pr.DEFAULT_SETTINGS) == 0
