import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_created_check_paging(monkeypatch):
    """daily_price_update pages /v3/product/list for sku-0 offers; tests must not call Ozon."""
    try:
        import daily_price_update
    except Exception:
        return
    monkeypatch.setattr(daily_price_update, "fetch_not_created_offer_ids", lambda: set())
    # H&M ladder start reads created_at via /v3/product/info/list; unknown dates -> fresh clock
    monkeypatch.setattr(daily_price_update, "fetch_created_dates", lambda offer_ids: {})


@pytest.fixture(autouse=True)
def _no_moderation_wait(monkeypatch, tmp_path):
    """run_new_products waits for Ozon moderation before checking refused cards; not in tests."""
    try:
        import run_new_products
    except Exception:
        return
    monkeypatch.setattr(run_new_products, "REJECT_CHECK_DELAY_S", 0)
    # run() writes its state files in the cwd; a test once overwrote the real day's status
    # (2026-11-27 19:33: the app showed a "running" job that did not exist)
    for name in ("STATUS_FILE", "HISTORY_FILE", "DRYRUN_FILE", "LOCK_FILE"):
        monkeypatch.setattr(run_new_products, name, str(tmp_path / getattr(run_new_products, name)))
    # the photo retry calls Ozon; run() tests must not (its own test uses the saved original)
    if not hasattr(run_new_products, "_real_retry_failed_images"):
        run_new_products._real_retry_failed_images = run_new_products.retry_failed_images
    monkeypatch.setattr(run_new_products, "retry_failed_images", lambda items: [])
    if not hasattr(run_new_products, "_real_live_offer_ids_now"):
        run_new_products._real_live_offer_ids_now = run_new_products.live_offer_ids_now
    monkeypatch.setattr(run_new_products, "live_offer_ids_now", lambda: None)   # no Ozon paging


@pytest.fixture(autouse=True)
def _no_real_live_ids_snapshot(monkeypatch, tmp_path):
    """Task #202: live_offer_ids_now() saves catalog_live_offer_ids.json; never the real one."""
    try:
        import catalog_status
        monkeypatch.setattr(catalog_status, "LIVE_IDS_OUT", tmp_path / "catalog_live_offer_ids.json")
    except Exception:
        pass
    try:
        import run_new_products
        monkeypatch.setattr(run_new_products, "LIVE_IDS_OUT", tmp_path / "catalog_live_offer_ids.json")
    except Exception:
        pass
