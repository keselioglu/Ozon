import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jiter_fallback  # noqa: E402,F401  (Windows Smart App Control may block the jiter DLL, task #470)
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _ms_colour_check_off(monkeypatch):
    """The M&S colour check (owner 2026-12-22) reads each page's ?format=json view: tests of the older stock
    behaviour run with it off; tests/test_stock_colour_check.py turns it on itself."""
    import refresh_live_stock
    monkeypatch.setattr(refresh_live_stock, "COLOUR_CHECK", False)


@pytest.fixture(autouse=True)
def _ru_size_switch_off(monkeypatch):
    """The Russian-size go-live switch is on in the repo since the owner's go (2026-12-22): tests of the old sizes
    and the go-live guard run with it off; tests of the live behaviour turn it on themselves. The repo's value is
    checked in tests/test_ru_size_rules.py (test_the_switch_is_on_since_the_owners_go)."""
    import ru_size_rules
    monkeypatch.setattr(ru_size_rules, "NEW_PRODUCTS_LIVE", False)


@pytest.fixture(autouse=True)
def _no_real_colour_names(monkeypatch, tmp_path):
    """Owner 2026-12-22: colour_on_ozon keeps the M&S colour names it has seen in ms_colour_names.json; a test
    must never read or grow the live folder's file."""
    try:
        import colour_on_ozon
    except Exception:
        return
    monkeypatch.setattr(colour_on_ozon, "KNOWN_PATH", str(tmp_path / "ms_colour_names.json"))


@pytest.fixture(autouse=True)
def _no_real_windows(monkeypatch):
    """Task #422: an H&M Chrome in window "hidden" hides its windows through hidden_chrome (Win32 EnumWindows /
    ShowWindow); no test may enumerate or hide a real window on this PC. get_api() gives None (no-op); tests
    of the module pass a fake api, and the real one stays as hidden_chrome._real_get_api."""
    try:
        import hidden_chrome
    except Exception:
        return
    if not hasattr(hidden_chrome, "_real_get_api"):
        hidden_chrome._real_get_api = hidden_chrome.get_api
    monkeypatch.setattr(hidden_chrome, "get_api", lambda: None)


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
    # owner 2026-12-15: the Elastic Boosting campaign read; no campaign unless a test sets one
    monkeypatch.setattr(daily_price_update, "read_elastic_campaign", lambda: (None, {}))


@pytest.fixture(autouse=True)
def _no_real_keep_list(monkeypatch, tmp_path):
    """Owner 2026-12-17: the stock routing, the error fixer and the H&M archive steps read keep_zero_stock.json;
    tests must not see the live list (tests that need one write their own)."""
    try:
        import keep_zero_stock
    except Exception:
        return
    monkeypatch.setattr(keep_zero_stock, "FILE", tmp_path / "keep_zero_stock.json")


@pytest.fixture(autouse=True)
def _no_real_product_db(monkeypatch, tmp_path):
    """Task #436: site_products.build() / recount() sync product_db.sqlite; no test may create or change the
    live database. An absolute DB_PATH wins over the repo folder."""
    try:
        import product_db
    except Exception:
        return
    monkeypatch.setattr(product_db, "DB_PATH", str(tmp_path / "product_db.sqlite"))


@pytest.fixture(autouse=True)
def _no_real_ozon_dictionary_cache(monkeypatch, tmp_path):
    """Task #439: ozon_mapping saves the dictionaries a job loads to ozon_dictionaries.json and product_mapping
    reads them from there; a test must never write or read the live folder's file (a test that needs
    dictionaries sets the in-process caches or writes its own file).
    Task #465: the in-process caches are reset for every test too (and restored afterwards), so dictionaries one
    test loaded (e.g. the app's worker reading a saved ozon_dictionaries.json) never make sizes and colours
    mappable in a later test."""
    try:
        import ozon_mapping
    except Exception:
        return
    monkeypatch.setattr(ozon_mapping, "DICT_CACHE_FILE", str(tmp_path / "ozon_dictionaries.json"))
    monkeypatch.setattr(ozon_mapping, "_size_dict_cache", None)
    monkeypatch.setattr(ozon_mapping, "_color_dict_cache", None)
    monkeypatch.setattr(ozon_mapping, "_type_size_dict_cache", {})
    monkeypatch.setattr(ozon_mapping, "_OFFLINE", False)


@pytest.fixture(autouse=True)
def _no_real_product_details_files(monkeypatch, tmp_path):
    """Task #438: product_details_reader writes its history, state and run lock, and reads the owner's rules and
    the saved H&M listing pages; a test must never touch the live folder's files, and never waits between
    pages (its own tests pass a fake sleep)."""
    try:
        import product_details_reader
    except Exception:
        return
    for name in ("HISTORY_FILE", "STATE_FILE", "LOCK_FILE", "HM_PAGES_FILE", "RULES_FILE"):
        monkeypatch.setattr(product_details_reader, name,
                            str(tmp_path / os.path.basename(getattr(product_details_reader, name))))
    monkeypatch.setattr(product_details_reader, "DB_PATH", None)
    monkeypatch.setattr(product_details_reader, "MS_PAUSE_S", (0, 0))
    monkeypatch.setattr(product_details_reader, "HM_PAGE_GAP_S", (0, 0))
    monkeypatch.setattr(product_details_reader, "MS_REFETCH_WAIT_S", 0)


@pytest.fixture(autouse=True)
def _no_real_schtasks_in_product_details_check(monkeypatch):
    """Task #469: health_product_details_check asks Task Scheduler whether the reader's task is disabled; a test
    must never call the real schtasks (its own tests pass a fake runner)."""
    try:
        import health_product_details_check
    except Exception:
        return

    def _fake(args, timeout=None, cwd=None):
        raise FileNotFoundError("schtasks not available in tests")
    monkeypatch.setattr(health_product_details_check, "TASK_RUN", _fake)


@pytest.fixture(autouse=True)
def _no_real_weekly_check_files(monkeypatch, tmp_path):
    """Task #442: product_weekly_check writes its report and history and sends one Telegram message; a test must
    never touch the live files or send (tests pass their own fake sender)."""
    try:
        import product_weekly_check
    except Exception:
        return
    for name in ("REPORT_FILE", "HISTORY_FILE"):
        monkeypatch.setattr(product_weekly_check, name,
                            str(tmp_path / os.path.basename(getattr(product_weekly_check, name))))
    monkeypatch.setattr(product_weekly_check, "DB_PATH", None)
    monkeypatch.setattr(product_weekly_check, "_default_send", lambda text: False)


@pytest.fixture(autouse=True)
def _no_real_price_push_lock(monkeypatch, tmp_path):
    """Task #432: the price job and the content jobs share price_push.lock; tests must not touch the live one."""
    try:
        import price_push_lock
    except Exception:
        return
    monkeypatch.setattr(price_push_lock, "LOCK_FILE", str(tmp_path / "price_push.lock"))


@pytest.fixture(autouse=True)
def _no_real_ai_usage_log(monkeypatch, tmp_path):
    """ai_usage.record() appends to ai_usage.jsonl after every Claude call; tests must not write the live log."""
    try:
        import ai_usage
    except Exception:
        return
    monkeypatch.setattr(ai_usage, "LOG_FILE", str(tmp_path / "ai_usage.jsonl"))


@pytest.fixture(autouse=True)
def _no_hm_sale_status_read(monkeypatch):
    """The Daily tasks worker re-reads Ozon's H&M sale status (hm_sale_status.refresh_if_old); tests must
    not call Ozon or write the live hm_sale_status.json. Tests of the module itself pass their own fake."""
    try:
        import hm_sale_status
    except Exception:
        return
    monkeypatch.setattr(hm_sale_status, "refresh_if_old", lambda *a, **k: (None, None))


@pytest.fixture(autouse=True)
def _no_moderation_wait(monkeypatch, tmp_path):
    """run_new_products waits for Ozon moderation before checking refused cards; not in tests."""
    try:
        import run_new_products
    except Exception:
        return
    monkeypatch.setattr(run_new_products, "REJECT_CHECK_DELAY_S", 0)
    # task #473: the run end of an earlier test's run() never leaks into the next test
    monkeypatch.setitem(run_new_products._RUN_END, "at", None)
    # owner 2026-12-16: the slow H&M read rests 20-30 s between pages and 20-30 min between groups, and a
    # run started before the Ozon day waits for it; never in tests (their own tests set these again)
    monkeypatch.setattr(run_new_products, "HM_PAGE_GAP_S", (0, 0))
    monkeypatch.setattr(run_new_products, "HM_GROUP_EVERY_S", 0)
    monkeypatch.setattr(run_new_products, "HM_BLOCK_REST_S", 0)
    monkeypatch.setattr(run_new_products, "OZON_DAY_LOOKAHEAD_H", 0)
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
    # task #475: the build reads the account's offer_ids once (Ozon paging); never in tests
    if not hasattr(run_new_products, "_real_account_offer_ids_for_build"):
        run_new_products._real_account_offer_ids_for_build = run_new_products.account_offer_ids_for_build
    monkeypatch.setattr(run_new_products, "account_offer_ids_for_build", lambda: set())
    # ... and run() makes one batched /v3/product/list check before the upload: never a real Ozon call in tests
    # (each one retried for ~20 s without credentials); a test that passes its own find= still gets it
    if not hasattr(run_new_products, "_real_drop_existing_before_upload"):
        run_new_products._real_drop_existing_before_upload = run_new_products.drop_existing_before_upload
    _real_drop = run_new_products._real_drop_existing_before_upload
    monkeypatch.setattr(run_new_products, "drop_existing_before_upload",
                        lambda chosen, spares, report, find=None: _real_drop(
                            chosen, spares, report, find=find or (lambda ids: set())))
    # 2026-12-14: step 0 reads the M&S and H&M all-products pages; never in tests (its own tests use the
    # saved original)
    if not hasattr(run_new_products, "_real_scan_listings"):
        run_new_products._real_scan_listings = run_new_products.scan_listings
    monkeypatch.setattr(run_new_products, "scan_listings", lambda *a, **k: [])


@pytest.fixture(autouse=True)
def _no_real_listing_file(monkeypatch, tmp_path):
    """2026-12-14: product_rules.load_candidates prefers new_products_listing.json (the job's last read of
    the all-products pages); a test must never read or write the live folder's file. An absolute path
    wins over the repo argument, so every test sees an empty listing unless it writes one there."""
    try:
        import product_rules
    except Exception:
        return
    monkeypatch.setattr(product_rules, "LISTING_FILE", str(tmp_path / "new_products_listing.json"))


@pytest.fixture(autouse=True)
def _no_real_site_products(monkeypatch, request):
    """2026-12-15: scan_listings skips the site read when the live site_products.json is fresh; tests must
    not depend on that file, so the local product list is 'not fresh' (test_site_products.py tests the real one)."""
    if request.node.fspath.basename == "test_site_products.py":
        return
    try:
        import site_products
    except Exception:
        return
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda *a, **k: False)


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


@pytest.fixture(autouse=True)
def _no_real_unverifiable_files(monkeypatch, tmp_path):
    """Task #344: refresh_live_stock.main() rewrites unverifiable_offer_ids.txt every run (and appends
    stock_refresh_unverifiable.jsonl); tests must never touch the live folder's files. Also starts
    every test with an empty UNVERIFIABLE_PAGES list and a zero re-fetch counter."""
    try:
        import refresh_live_stock
    except Exception:
        return
    for name in ("UNVERIFIABLE_LOG", "UNVERIFIABLE_SUMMARY_FILE"):
        monkeypatch.setattr(refresh_live_stock, name, str(tmp_path / getattr(refresh_live_stock, name)))
    monkeypatch.setattr(refresh_live_stock, "UNVERIFIABLE_PAGES", [])
    monkeypatch.setattr(refresh_live_stock, "UNVERIFIABLE_REFETCHES", 0)
    # Task #400: main() writes ms_stock_last_run.json and rebuilds the products list in that file's folder;
    # both must land in tmp_path, never in the live folder (Dev Manager runs these tests there).
    monkeypatch.setattr(refresh_live_stock, "MS_LAST_RUN_FILE", str(tmp_path / "ms_stock_last_run.json"))
    # Task #466: the page prices the stock job saves for the 05:00 price refresh (and the refresh reads).
    monkeypatch.setattr(refresh_live_stock, "PAGE_PRICES_FILE", str(tmp_path / "ms_page_prices_today.json"))
    monkeypatch.setattr(refresh_live_stock, "PAGE_PRICES", {})
    # Task #471: the pages a time-limited run did not read (read first next run).
    monkeypatch.setattr(refresh_live_stock, "UNREAD_PAGES_FILE", str(tmp_path / "ms_stock_unread_pages.json"))
    try:
        import refresh_prices as rp
    except Exception:
        rp = None
    if rp is not None and hasattr(rp, "PAGE_PRICES_FILE"):
        monkeypatch.setattr(rp, "PAGE_PRICES_FILE", str(tmp_path / "ms_page_prices_today.json"))


@pytest.fixture(autouse=True)
def _no_real_hm_reads_file(monkeypatch, tmp_path):
    """Task #375: refresh_hm_stock.main() reuses and rewrites hm_stock_reads_today.json; a test must
    never read or write the live folder's file (the live job would reuse a test's fake reads).
    Task #397: the same for hm_product_facts.json (the content job would write from a test's fake facts)."""
    mod = sys.modules.get("refresh_hm_stock")
    if mod is not None and hasattr(mod, "TODAY_READS_FILE"):
        monkeypatch.setattr(mod, "TODAY_READS_FILE",
                            str(tmp_path / os.path.basename(str(mod.TODAY_READS_FILE))))
    if mod is not None and hasattr(mod, "HM_FACTS_FILE"):
        monkeypatch.setattr(mod, "HM_FACTS_FILE", str(tmp_path / os.path.basename(str(mod.HM_FACTS_FILE))))


@pytest.fixture(autouse=True)
def _no_real_hm_cost_times(monkeypatch):
    """Task #401: daily_price_update reads margin_pricing.hm_cost_times() (the newest "at" / "date" per offer in
    hm_price_history.jsonl); a test must never read the live folder's file. Every test gets {} (only the
    offers in todays_hm_cost_offer_ids() count as fresh, as before) unless it sets its own; the real
    function stays as margin_pricing._real_hm_cost_times."""
    try:
        import margin_pricing
    except Exception:
        return
    if not hasattr(margin_pricing, "_real_hm_cost_times"):
        margin_pricing._real_hm_cost_times = margin_pricing.hm_cost_times
    monkeypatch.setattr(margin_pricing, "hm_cost_times", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def _no_real_oysho_costs(monkeypatch):
    """Task #462: daily_price_update reads margin_pricing.load_oysho_costs() / todays_oysho_cost_offer_ids()
    (oysho_price_history.jsonl); a test must never read the live folder's file. Every test gets {} / set()
    unless it sets its own; the real functions stay as margin_pricing._real_load_oysho_costs /
    _real_todays_oysho_cost_offer_ids."""
    try:
        import margin_pricing
    except Exception:
        return
    if not hasattr(margin_pricing, "_real_load_oysho_costs"):
        margin_pricing._real_load_oysho_costs = margin_pricing.load_oysho_costs
        margin_pricing._real_todays_oysho_cost_offer_ids = margin_pricing.todays_oysho_cost_offer_ids
    monkeypatch.setattr(margin_pricing, "load_oysho_costs", lambda *a, **k: {})
    monkeypatch.setattr(margin_pricing, "todays_oysho_cost_offer_ids", lambda *a, **k: set())


@pytest.fixture(autouse=True)
def _fresh_price_refetch_counter(monkeypatch):
    """Task #345: refresh_prices keeps its own per-run re-fetch counter; every test starts at 0."""
    try:
        import refresh_prices
    except Exception:
        return
    monkeypatch.setattr(refresh_prices, "UNVERIFIABLE_REFETCHES", 0)


@pytest.fixture(autouse=True)
def _no_ms_page_reads(monkeypatch):
    """Task #396: improve_content reads M&S product pages for their facts; no network in tests. Every test
    gets a stub that answers (None, 'unreadable'); the real function stays as _real_fetch_page_facts."""
    try:
        import improve_content
    except Exception:
        return
    if not hasattr(improve_content, "_real_fetch_page_facts"):
        improve_content._real_fetch_page_facts = improve_content.fetch_page_facts
    monkeypatch.setattr(improve_content, "fetch_page_facts", lambda url, article, **k: (None, "unreadable"))
    improve_content.reset_page_fetches()
