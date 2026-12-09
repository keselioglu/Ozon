"""2026-11-30 hardening of the four daily Ozon jobs: sku-0 offers skipped, H&M Chrome lock,
new-products preload."""
import json
import os

import pytest

import hm_chrome_lock as lock
import ozon_offers
import refresh_hm_stock
import refresh_live_stock
import run_new_products


# --- ozon_offers ---------------------------------------------------------------------------

def test_is_created_only_false_for_explicit_sku_zero():
    assert ozon_offers.is_created({"offer_id": "A", "sku": 123})
    assert not ozon_offers.is_created({"offer_id": "A", "sku": 0})
    assert not ozon_offers.is_created({"offer_id": "A", "sku": None})
    assert ozon_offers.is_created({"offer_id": "A"})  # no key -> never skipped by accident


def test_split_created():
    items = [{"offer_id": "A", "sku": 1}, {"offer_id": "B", "sku": 0}, {"offer_id": "C"}, {"sku": 5}]
    created, not_created = ozon_offers.split_created(items)
    assert created == {"A", "C"} and not_created == {"B"}


def test_list_live_items_pages_and_drops_archived(monkeypatch):
    pages = [{"result": {"items": [{"offer_id": "A", "sku": 1}, {"offer_id": "X", "archived": True}],
                         "last_id": "n"}},
             {"result": {"items": [{"offer_id": "B", "sku": 0}], "last_id": ""}}]
    monkeypatch.setattr(ozon_offers, "call", lambda path, params: pages.pop(0))
    assert [i["offer_id"] for i in ozon_offers.list_live_items()] == ["A", "B"]


# --- stock jobs skip sku-0 offers ------------------------------------------------------------

def test_ms_stock_skips_not_created(monkeypatch):
    page = {"result": {"items": [{"offer_id": "MS-1", "sku": 11}, {"offer_id": "MS-2", "sku": 0},
                                 {"offer_id": "HM-9", "sku": 7}], "last_id": ""}}
    monkeypatch.setattr(refresh_live_stock, "call", lambda path, params: page)
    live, total = refresh_live_stock.fetch_live_offer_ids_matching(["MS-1", "MS-2"])
    assert live == {"MS-1"} and total == 3
    assert refresh_live_stock.NOT_CREATED_SKIPPED == {"MS-2"}


def test_hm_stock_skips_not_created(monkeypatch):
    page = {"result": {"items": [{"offer_id": "HM-1234567890-S", "sku": 5},
                                 {"offer_id": "HM-1234567891-M", "sku": 0},
                                 {"offer_id": "HM-1234567892-L", "sku": 6, "archived": True},
                                 {"offer_id": "MS-ABC", "sku": 1}], "last_id": ""}}
    monkeypatch.setattr(refresh_hm_stock, "call", lambda path, params: page)
    assert refresh_hm_stock.live_hm_offer_ids() == ["HM-1234567890-S"]
    assert refresh_hm_stock.NOT_CREATED_SKIPPED == {"HM-1234567891-M"}


# --- H&M Chrome lock -------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_lock_free_then_released(tmp_path):
    p = str(tmp_path / "l.lock")
    lock.acquire("a", path=p, log=lambda m: None)
    assert json.load(open(p))["pid"] == os.getpid()
    lock.release(p)
    assert not os.path.exists(p)


def test_lock_waits_for_live_holder_then_times_out(tmp_path):
    p = str(tmp_path / "l.lock")
    clk = Clock()
    with open(p, "w") as f:
        json.dump({"pid": 99999, "name": "other", "started": "x", "started_ts": clk.t}, f)
    msgs = []
    with pytest.raises(lock.ChromeBusy):
        lock.acquire("me", wait_s=600, path=p, sleep=clk.sleep, clock=clk, alive=lambda pid: True,
                     log=msgs.append)
    assert any("waits" in m for m in msgs)
    assert json.load(open(p))["name"] == "other"  # never stolen from a live holder


def test_lock_takes_over_dead_holder(tmp_path):
    p = str(tmp_path / "l.lock")
    with open(p, "w") as f:
        json.dump({"pid": 99999, "name": "dead", "started": "x", "started_ts": 1000.0}, f)
    lock.acquire("me", path=p, alive=lambda pid: False, log=lambda m: None)
    assert json.load(open(p))["name"] == "me"


def test_lock_takes_over_too_old_holder(tmp_path):
    p = str(tmp_path / "l.lock")
    with open(p, "w") as f:
        json.dump({"pid": 1, "name": "old", "started": "x", "started_ts": 0}, f)
    lock.acquire("me", path=p, alive=lambda pid: True, log=lambda m: None)
    assert json.load(open(p))["name"] == "me"


def test_release_leaves_someone_elses_lock(tmp_path):
    p = str(tmp_path / "l.lock")
    with open(p, "w") as f:
        json.dump({"pid": os.getpid() + 1, "name": "x", "started_ts": 0}, f)
    lock.release(p)
    assert os.path.exists(p)


def test_pid_alive_self_and_garbage():
    assert lock.pid_alive(os.getpid())
    assert not lock.pid_alive("nope")
    assert not lock.pid_alive(0)


# --- task #350: a lock taken before the last boot is stale (a reused pid must not keep it) -----

def test_lock_started_before_boot_is_stale_even_when_alive():
    now = 1_800_000_000.0
    info = {"pid": 4321, "name": "refresh_hm_stock", "started_ts": now - 3600}
    assert lock.is_stale(info, now=now, alive=lambda pid: True, boot_ts=now - 600)
    # taken after the boot, pid alive, young -> still held
    assert not lock.is_stale(info, now=now, alive=lambda pid: True, boot_ts=now - 7200)


def test_unknown_or_future_boot_time_is_ignored():
    now = 1_800_000_000.0
    info = {"pid": 4321, "name": "x", "started_ts": now - 3600}
    assert not lock.is_stale(info, now=now, alive=lambda pid: True, boot_ts=now + 60)   # other clock
    assert lock.is_stale(info, now=now, alive=lambda pid: False, boot_ts=now + 60)      # pid rule kept


def test_is_stale_reads_last_boot_ts_by_default(monkeypatch):
    now = 1_800_000_000.0
    info = {"pid": 4321, "name": "x", "started_ts": now - 3600}
    monkeypatch.setattr(lock, "last_boot_ts", lambda: now - 60)
    assert lock.is_stale(info, now=now, alive=lambda pid: True)
    monkeypatch.setattr(lock, "last_boot_ts", lambda: None)
    assert not lock.is_stale(info, now=now, alive=lambda pid: True)


def test_acquire_takes_over_a_lock_from_before_the_boot(tmp_path, monkeypatch):
    p = str(tmp_path / "l.lock")
    t = lock.time.time()
    with open(p, "w") as f:
        json.dump({"pid": 4321, "name": "before-reboot", "started": "x", "started_ts": t - 1800}, f)
    monkeypatch.setattr(lock, "last_boot_ts", lambda: t - 600)
    lock.acquire("me", path=p, alive=lambda pid: True, log=lambda m: None)
    assert json.load(open(p))["name"] == "me"


def test_last_boot_ts_is_a_past_time_or_none():
    b = lock.last_boot_ts()
    if os.name == "nt":
        assert isinstance(b, float) and 0 < b <= lock.time.time()
    else:
        assert b is None


def test_last_boot_ts_never_raises(monkeypatch):
    import ctypes
    monkeypatch.setattr(ctypes, "windll", None, raising=False)   # any error -> None
    assert lock.last_boot_ts() is None


# --- new products: one code version per run --------------------------------------------------

def test_preload_imports_every_lazy_module(monkeypatch):
    seen = []
    monkeypatch.setattr("importlib.import_module", lambda n: seen.append(n))
    run_new_products.preload_modules()
    for name in ("refresh_hm_stock", "hm_site", "margin_pricing", "upload_to_ozon"):
        assert name in seen


def test_preload_survives_a_broken_module(monkeypatch):
    def boom(n):
        raise ImportError("x")
    monkeypatch.setattr("importlib.import_module", boom)
    run_new_products.preload_modules(("a",))  # logs, does not raise


# --- hashtags: prohibited-goods words (FB_hashtag_prohibited, 2026-11-30) ---------------------

def test_prohibited_goods_hashtag_dropped():
    import ozon_mapping
    out = ozon_mapping.clean_hashtags("#брюки #брюкисигареты #женскиебрюки #зауженныебрюки #хлопок")
    assert "#брюкисигареты" not in out.split()
    assert out.split() == ["#брюки", "#женскиебрюки", "#зауженныебрюки", "#хлопок"]


def test_clothing_hashtags_kept():
    import ozon_mapping
    tags = "#кружевнаявставка #платье #пижама #носки #свитер"
    assert ozon_mapping.clean_hashtags(tags) == tags


def test_every_hashtag_error_code_counts():
    for code in ("BR_hashtag_brand", "BR_hashtags_symbols_validation", "FB_hashtag_prohibited"):
        assert run_new_products.is_hashtag_error(code)
    assert not run_new_products.is_hashtag_error("SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT")
