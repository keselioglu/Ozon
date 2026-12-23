"""Task #202: the New Product Adding 'Available' number must leave out what is on Ozon NOW.
catalog_live_offer_ids.json was only written by the retired 10:00 job (last 2026-11-26), so
offers created since kept counting as available. No network, no real repo files."""
import importlib.machinery
import importlib.util
import json
import os
from datetime import datetime, timedelta

import pytest

import product_rules as pr
import run_new_products as rnp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_SNAPSHOT = os.path.join(ROOT, "catalog_live_offer_ids.json")
NOW = datetime(2026, 12, 1, 12, 0, 0)
RULES = {"daily_offers": 100, "min_sale_usd": 0, "max_sale_usd": 0, "priorities": {}}


@pytest.fixture(scope="module", autouse=True)
def _real_snapshot_untouched():
    before = os.stat(REAL_SNAPSHOT).st_mtime if os.path.exists(REAL_SNAPSHOT) else None
    yield
    after = os.stat(REAL_SNAPSHOT).st_mtime if os.path.exists(REAL_SNAPSHOT) else None
    assert before == after


def _repo(tmp_path, built=None, ids=(), raw=None):
    inv = {"candidates": [
        {"article": "1000000001", "label": "Underwear", "offers": 3, "price_try": 900, "title": "a"},
        {"article": "1000000002", "label": "Underwear", "offers": 2, "price_try": 900, "title": "b"}]}
    (tmp_path / "hm_inventory.json").write_text(json.dumps(inv), encoding="utf-8")
    (tmp_path / "products.csv").write_text("url,name,price,stock_count\n", encoding="utf-8")
    (tmp_path / "new_items_submitted.json").write_text(
        json.dumps({"date": "2026-12-01", "new_offer_ids": []}), encoding="utf-8")
    snap = tmp_path / pr.LIVE_SNAPSHOT_FILE
    if raw is not None:
        snap.write_text(raw, encoding="utf-8")
    elif built is not None:
        snap.write_text(json.dumps({"built": built, "count": len(ids), "offer_ids": list(ids)}),
                        encoding="utf-8")
    return str(tmp_path)


def _available(repo):
    return sum(c["available"] for c in pr.build_plan(RULES, pr.load_candidates(repo))["categories"])


def test_stale_snapshot_is_refreshed_and_x_leaves_available(tmp_path):
    old = (NOW - timedelta(days=5)).isoformat(timespec="seconds")
    repo = _repo(tmp_path, built=old, ids=["MS-OTHER-1"])
    assert _available(repo) == 5
    calls = []

    def fetch():
        calls.append(1)
        return ["MS-OTHER-1", "HM-1000000001-S"]
    ids, built, err = pr.refresh_live_snapshot(repo, now=NOW, fetch=fetch)
    assert calls and err is None and "HM-1000000001-S" in ids
    data = json.loads((tmp_path / pr.LIVE_SNAPSHOT_FILE).read_text(encoding="utf-8"))
    assert data["built"] == NOW.isoformat(timespec="seconds") and data["built"] != old
    assert "HM-1000000001-S" in data["offer_ids"] and data["count"] == 2
    arts = {c["article"] for c in pr.load_candidates(repo)}
    assert arts == {"1000000002"}
    assert _available(repo) == 2
    assert pr.live_snapshot_info(repo) == (NOW.isoformat(timespec="seconds"), 2)


def test_fresh_snapshot_does_not_fetch(tmp_path):
    built = (NOW - timedelta(hours=2)).isoformat(timespec="seconds")
    repo = _repo(tmp_path, built=built, ids=["HM-1000000001-S"])

    def fetch():
        raise AssertionError("must not page Ozon for a fresh list")
    ids, b, err = pr.refresh_live_snapshot(repo, now=NOW, fetch=fetch)
    assert ids == ["HM-1000000001-S"] and b == built and err is None


def test_fetch_failure_keeps_old_file_and_uses_cache(tmp_path):
    old = (NOW - timedelta(days=5)).isoformat(timespec="seconds")
    repo = _repo(tmp_path, built=old, ids=["HM-1000000001-S"])
    path = tmp_path / pr.LIVE_SNAPSHOT_FILE
    before = path.read_bytes()

    def fetch():
        raise RuntimeError("ozon down")
    ids, built, err = pr.refresh_live_snapshot(repo, now=NOW, fetch=fetch)
    assert ids == ["HM-1000000001-S"] and built == old and "ozon down" in err
    assert path.read_bytes() == before
    assert {c["article"] for c in pr.load_candidates(repo)} == {"1000000002"}


@pytest.mark.parametrize("raw", [None, "{not json", json.dumps(["a list"])])
def test_missing_or_corrupt_snapshot_fetches_and_writes(tmp_path, raw):
    repo = _repo(tmp_path, raw=raw)
    ids, built, err = pr.refresh_live_snapshot(repo, now=NOW, fetch=lambda: ["HM-1000000002-M"])
    assert err is None and ids == ["HM-1000000002-M"]
    data = json.loads((tmp_path / pr.LIVE_SNAPSHOT_FILE).read_text(encoding="utf-8"))
    assert data == {"built": NOW.isoformat(timespec="seconds"), "count": 1, "offer_ids": ["HM-1000000002-M"]}


# --- the 03:00 job saves the list it reads ---------------------------------------------------

def _real():
    real = rnp.__dict__.get("_real_live_offer_ids_now")
    assert real is not None
    return real


def test_live_offer_ids_now_saves_snapshot(monkeypatch, tmp_path):
    import catalog_status
    out = tmp_path / "snap.json"
    monkeypatch.setattr(rnp, "LIVE_IDS_OUT", out)
    monkeypatch.setattr(catalog_status, "live_offer_ids", lambda: ["MS-B-1", "MS-A-1"])
    assert _real()() == ["MS-B-1", "MS-A-1"]
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["count"] == 2 and data["offer_ids"] == ["MS-A-1", "MS-B-1"]
    datetime.fromisoformat(data["built"])


def test_live_offer_ids_now_write_error_still_returns_ids(monkeypatch, tmp_path, capsys):
    import catalog_status
    bad = tmp_path / "a_dir"
    bad.mkdir()
    monkeypatch.setattr(rnp, "LIVE_IDS_OUT", bad)
    monkeypatch.setattr(catalog_status, "live_offer_ids", lambda: ["MS-A-1"])
    assert _real()() == ["MS-A-1"]
    assert "live id snapshot not saved" in capsys.readouterr().out
    assert bad.is_dir()


def test_live_offer_ids_now_failure_writes_nothing(monkeypatch, tmp_path):
    import catalog_status
    out = tmp_path / "snap.json"
    monkeypatch.setattr(rnp, "LIVE_IDS_OUT", out)

    def boom():
        raise RuntimeError("ozon down")
    monkeypatch.setattr(catalog_status, "live_offer_ids", boom)
    assert _real()() is None
    assert not out.exists()


# --- the app's data label ---------------------------------------------------------------------

def _ui():
    loader = importlib.machinery.SourceFileLoader("planner_ui", os.path.join(ROOT, "planner_ui.pyw"))
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_data_label_shows_on_ozon_count_and_time():
    ui = _ui()
    text, fg = ui.live_list_text("2026-12-01T09:30:00", 12345, None, now=NOW)
    assert "on Ozon: 12,345 offers (list 2026-12-01 09:30)" in text and fg == ui.MUTED
    text, fg = ui.live_list_text("2026-11-26T11:51:00", 10, "RuntimeError: down", now=NOW)
    assert "not refreshed: RuntimeError: down" in text and fg == ui.STATUS["warning"]
    text, fg = ui.live_list_text(None, None, None, now=NOW)
    assert "on Ozon: ? offers" in text


def test_refresh_runs_only_on_the_worker_thread(monkeypatch):
    ui = _ui()
    calls, threads, posted = [], [], []
    monkeypatch.setattr(ui.product_rules, "refresh_live_snapshot",
                        lambda repo: calls.append(repo) or (["X"], "2026-12-01T10:00:00", None))
    monkeypatch.setattr(ui.product_rules, "load_candidates", lambda *a, **k: [])
    monkeypatch.setattr(ui, "read_quota", lambda: None)
    # task #465: the worker's Oysho rows read the live folder's files (its saved Ozon dictionaries included)
    monkeypatch.setattr(ui.oysho_rules, "tab_data", lambda *a, **k: {"rows": [], "error": None})

    class FakeThread:
        def __init__(self, target, daemon=None):
            threads.append(target)

        def start(self):
            pass
    monkeypatch.setattr(ui.threading, "Thread", FakeThread)

    class App:
        def post(self, fn, *args):
            posted.append(args)
    tab = ui.NewProductRulesTab.__new__(ui.NewProductRulesTab)
    tab.app = App()
    tab._load_data()
    assert calls == [] and len(threads) == 1      # nothing on the calling (Tk) thread
    threads[0]()
    assert len(calls) == 1 and posted[0][-1] == ("2026-12-01T10:00:00", 1, None)
