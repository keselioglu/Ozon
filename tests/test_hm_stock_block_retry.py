"""Task #327: the 02:00 H&M stock job survives a temporary H&M block (2026-12-05: the first 234
products in a row came back as a 200 page without __NEXT_DATA__, the rest read fine, 235/862
failed and the job aborted without a 'Done.' line).

The re-warm + retry pass itself landed first as task #328 (read_products(), tests in
test_hm_read_retry.py); this file holds task #327's acceptance cases (a)-(i) against that code
plus #327's own additions: page size in the no-__NEXT_DATA__ error, one-line errors, the
products_retried / products_recovered_on_retry / block_pauses history keys and the bat's
escaped 'H^&M' start line.

Offline: a scripted fake page, a recording sleep; never Chrome, playwright, Ozon or a real sleep.
"""
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

import refresh_hm_stock as rh

ROOT = Path(__file__).resolve().parents[1]
BLOCK_ERR = "page 200 no __NEXT_DATA__"
BLOCKED = {"status": 200, "error": "no __NEXT_DATA__"}


def ok_page(art):
    return {"status": 200, "variations": {art: [[art + "002", "S"]]}, "prices": {art: 499.99}}


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002"], "fewPieceLeft": []}}


class Error(Exception):
    """Same class name as playwright's error."""


class FakePage:
    """Stand-in for the Playwright page. page_fn(article, n) / avail_fn(pn, n), n = earlier reads
    of that article / pn; an Exception instance is raised. goto / wait_for_timeout are recorded."""

    def __init__(self, page_fn, avail_fn=ok_avail, goto_error=None):
        self.page_fn, self.avail_fn, self.goto_error = page_fn, avail_fn, goto_error
        self.page_reads, self.avail_reads = Counter(), Counter()
        self.gotos, self.waits = [], []

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            n = self.page_reads[arg]
            self.page_reads[arg] += 1
            r = self.page_fn(arg, n)
        elif js == rh.JS_AVAIL:
            n = self.avail_reads[arg]
            self.avail_reads[arg] += 1
            r = self.avail_fn(arg, n)
        else:
            raise AssertionError("unexpected script")
        if isinstance(r, Exception):
            raise r
        return r

    def goto(self, url, wait_until=None, timeout=None):
        self.gotos.append(url)
        if self.goto_error is not None:
            raise self.goto_error

    def wait_for_timeout(self, ms):
        self.waits.append(ms)


class Rec:
    def __init__(self):
        self.sleeps, self.logs = [], []

    def sleep(self, s):
        self.sleeps.append(s)

    def log(self, msg):
        self.logs.append(msg)


def products_of(n, start=1000000):
    return {f"{start + i:07d}": [f"{start + i:07d}001"] for i in range(n)}


def run(page, products):
    rec = Rec()
    out, stats = rh.read_products(page, products, sleep=rec.sleep, log=rec.log)
    return out, stats, rec


def errors(out):
    return [pn for pn, r in out.items() if "error" in r]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)

    def no_ozon(*_a, **_k):
        raise AssertionError("Ozon called in an offline test")
    import archive_helpers
    import ozon_client
    import refresh_live_stock
    import warehouse_routing
    for mod in (ozon_client, rh, refresh_live_stock, warehouse_routing, archive_helpers):
        monkeypatch.setattr(mod, "call", no_ozon)
    rh.READ_STATS.clear()


# (a) the 2026-12-05 case: 234 blocked in a row at the start of 862 -> 0 failed ----------------

def test_a_temporary_block_of_234_at_the_start_ends_with_no_failures():
    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        return {**BLOCKED, "title": "Access Denied", "size": 1234} if count["n"] <= 234 else ok_page(art)

    products = products_of(862)
    page = FakePage(page_fn)
    out, stats, rec = run(page, products)
    assert len(out) == 862 and errors(out) == []
    assert stats["recovered"] == 234 and stats["retried"] == 234
    counts = rh.block_retry_counts(stats)
    assert counts == {"products_retried": 234, "products_recovered_on_retry": 234,
                      "block_pauses": rh.MAX_REWARMS}
    assert counts["block_pauses"] >= 1
    assert page.gotos and set(page.gotos) == {rh.HM_HOME}     # re-warmed on the home page
    assert len(page.gotos) == rh.MAX_REWARMS + 1             # first-pass pauses + the retry pass
    # no real sleep: only recorded PAUSEs, and the home-page waits are bounded
    assert all(s == rh.PAUSE for s in rec.sleeps)
    assert sum(page.waits) <= (rh.MAX_REWARMS + 1) * rh.REWARM_WAIT_MS
    # the diagnostic names the page that came back instead
    assert "  [1/862] 1000000: page 200 no __NEXT_DATA__ (title: Access Denied, 1234 bytes)" in rec.logs
    # every product has its H&M cost again, one row per offer
    parsed = {f"HM-{a}-S": rh.parse_offer(f"HM-{a}-S") for arts in products.values() for a in arts}
    rows = rh.hm_cost_rows(parsed, out, "2026-12-05")
    assert len(rows) == 862 == len({r["offer_id"] for r in rows})


# (b) a permanent block: everything fails, bounded calls and waits ---------------------------

def test_b_permanent_block_fails_every_product_with_bounded_calls_and_waits():
    products = products_of(862)
    page = FakePage(lambda art, n: BLOCKED)
    out, stats, rec = run(page, products)
    assert len(out) == 862 and len(errors(out)) == 862
    reads = sum(page.page_reads.values())
    assert reads <= len(products) + rh.RETRY_STOP_AFTER_FAILS
    assert len(rec.sleeps) == reads and all(s == rh.PAUSE for s in rec.sleeps)
    assert len(page.gotos) == rh.MAX_REWARMS + 1
    assert sum(page.waits) <= (rh.MAX_REWARMS + 1) * rh.REWARM_WAIT_MS
    assert stats["recovered"] == 0
    assert rh.block_retry_counts(stats)["block_pauses"] == rh.MAX_REWARMS
    assert any("still not readable" in m for m in rec.logs)
    assert len(errors(out)) / len(out) > rh.MAX_READ_FAIL_SHARE      # main() still aborts


# (c) one isolated failure: no block pause, recovered by the retry pass ----------------------

def test_c_isolated_failure_no_pause_and_recovered_on_retry():
    products = products_of(30)
    target = sorted(products)[12] + "001"

    def page_fn(art, n):
        if art == target and n == 0:
            return Error("Page.evaluate: AbortError: signal is aborted without reason\n"
                         "    at eval (eval at evaluate (:370:30), <anonymous>:2:55)\n")
        return ok_page(art)

    page = FakePage(page_fn)
    out, stats, rec = run(page, products)
    assert errors(out) == []
    assert stats == {"rewarms": 1, "retried": 1, "recovered": 1}          # only the retry pass
    assert rh.block_retry_counts(stats) == {"products_retried": 1, "products_recovered_on_retry": 1,
                                            "block_pauses": 0}
    err_lines = [m for m in rec.logs if "AbortError" in m]
    assert err_lines == ["  [13/30] 1000012: Error: Page.evaluate: AbortError: signal is aborted without reason"]


# (d) gone (404) products are never retried and break the failure streak ---------------------

def test_d_gone_is_not_retried_and_breaks_the_streak():
    products = products_of(60)
    order = sorted(products)
    gone = {order[i] for i in range(9, 60, 10)}                 # every 10th product is gone

    def page_fn(art, n):
        if art[:7] in gone:
            return {"status": 404}
        return BLOCKED if n == 0 else ok_page(art)

    def avail_fn(pn, n):
        return {"status": 404, "body": None} if pn in gone else ok_avail(pn)

    page = FakePage(page_fn, avail_fn=avail_fn)
    out, stats, _rec = run(page, products)
    assert all(out[pn].get("gone") is True and "error" not in out[pn] for pn in gone)
    assert all(page.page_reads[pn + "001"] == 1 for pn in gone)   # never read again
    assert len(page.gotos) == 1                                   # 9 in a row max: no block pause
    assert rh.block_retry_counts(stats)["block_pauses"] == 0
    assert stats["retried"] == 54 and stats["recovered"] == 54
    assert errors(out) == []


# (e) a failing re-warm never stops the run -------------------------------------------------

def test_e_rewarm_raising_does_not_stop_the_run():
    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        return BLOCKED if count["n"] <= 12 else ok_page(art)

    page = FakePage(page_fn, goto_error=Error("Page.goto: Timeout 60000ms exceeded.\n"
                                                "=== logs ===\nnavigating to ..."))
    out, stats, rec = run(page, products_of(40))
    assert errors(out) == []
    assert stats == {"rewarms": 2, "retried": 12, "recovered": 12}
    failed = [m for m in rec.logs if "warm-up failed" in m]
    assert failed == ["  H&M: home-page warm-up failed: Error: Page.goto: Timeout 60000ms exceeded."] * 2


# (f) / (g): main() --------------------------------------------------------------------------

OLD_HISTORY_KEYS = ("date", "offers_live", "skipped_not_created", "products_read", "products_read_failed",
                    "decisions", "routing_skipped", "push_rows_ok", "push_rows_failed",
                    "products_push_failed", "stock_changed", "archived_gone", "archive_refused",
                    "hm_cost_captured", "hm_cost_share", "examples",
                    "read_rewarms", "read_retried", "read_recovered")


def _main_setup(monkeypatch, tmp_path, page, n, argv):
    monkeypatch.chdir(tmp_path)                 # history, detail and cost files go to tmp_path
    monkeypatch.setattr(sys, "argv", ["refresh_hm_stock.py"] + argv)
    monkeypatch.setattr(rh, "NOT_CREATED_SKIPPED", set())
    products = products_of(n)
    offers = [f"HM-{a}-S" for arts in products.values() for a in arts]
    monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: list(offers))

    def fake_read_hm(prods):                    # read_hm() without Chrome, same READ_STATS handling
        rh.READ_STATS.clear()
        out, stats = rh.read_products(page, prods, sleep=lambda s: None, log=lambda m: None)
        rh.READ_STATS.update(stats)
        return out

    monkeypatch.setattr(rh, "read_hm", fake_read_hm)


def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


def test_f_main_aborts_above_20_percent_and_pushes_nothing(monkeypatch, tmp_path, capsys):
    _main_setup(monkeypatch, tmp_path, FakePage(lambda art, n: BLOCKED), 50, ["--apply"])
    for name in ("push_stock_updates", "build_routed_stock_updates", "snapshot_ozon_stock",
                 "archive_offer_ids", "archive_offer_ids_individually"):
        monkeypatch.setattr(rh, name, _boom)
    assert rh.main() == 2
    out = capsys.readouterr().out
    assert ("ABORT: 50/50 products could not be read (> 20%) — H&M may be blocking us. Nothing pushed."
            in out)
    assert not (tmp_path / rh.HISTORY_FILE).exists()
    assert not any(line.startswith("Done.") for line in out.splitlines())


def test_g_main_apply_writes_history_with_new_keys(monkeypatch, tmp_path, capsys):
    # product 5 fails for good, products 0-3 only on the first read -> 1 of 10 failed (<= 20%)
    def page_fn(art, n):
        idx = int(art[:7]) - 1000000
        if idx == 5 or (idx < 4 and n == 0):
            return BLOCKED
        return ok_page(art)

    _main_setup(monkeypatch, tmp_path, FakePage(page_fn), 10, ["--apply"])
    pushed = []
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: (pushed.append(routed), (len(routed), 0))[1])
    monkeypatch.setattr(rh, "archive_offer_ids", _boom)
    monkeypatch.setattr(rh, "archive_offer_ids_individually", _boom)
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
    assert rh.main() == 0
    out = capsys.readouterr().out
    assert len(pushed) == 1 and len(pushed[0]) == 9
    assert "Read 9 of 10 H&M product(s); 1 failed." in out
    assert any(line.startswith("Done. {") for line in out.splitlines())
    lines = (tmp_path / rh.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    h = json.loads(lines[0])
    for key in OLD_HISTORY_KEYS:
        assert key in h, key
    assert h["products_read"] == 9 and h["products_read_failed"] == 1
    assert (h["products_retried"], h["products_recovered_on_retry"], h["block_pauses"]) == (5, 4, 0)
    assert (h["read_retried"], h["read_recovered"], h["read_rewarms"]) == (5, 4, 1)
    # one cost row per readable offer, never duplicated by the retry pass
    cost = [json.loads(c) for c in (tmp_path / "hm_price_history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(cost) == 9 == len({c["offer_id"] for c in cost})


def test_abort_threshold_and_health_checks_unchanged():
    assert rh.MAX_READ_FAIL_SHARE == 0.20
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    checks = checks.get("checks", checks) if isinstance(checks, dict) else checks
    by_id = {c["id"]: c for c in checks}
    assert by_id["log-hm-stock"]["must_match"] == ["^Done\\.", "Finished with exit code 0\\s*$"]
    # task #401: the 02:00 job is retired (disabled at go-live); its two checks are disabled with a reason,
    # replaced by job-hm-rolling and hm-rolling-stock (the every-30-min rolling job)
    for cid in ("log-hm-stock", "job-hm-stock"):
        assert by_id[cid].get("enabled") is False and "OzonSales_HMRollingStock" in by_id[cid]["disabled_reason"]
    assert by_id["job-hm-rolling"]["task"] == "OzonSales_HMRollingStock"


# (h) the bat's start line reaches the log --------------------------------------------------

def test_h_bat_start_line_escapes_the_ampersand():
    lines = [line.strip() for line in (ROOT / "run_hm_stock_update.bat").read_text(encoding="utf-8").splitlines()]
    commands = [line for line in lines if line and not line.upper().startswith("REM")]
    assert commands == [
        "@echo off",
        'cd /d "%~dp0"',
        "set PYTHONUTF8=1",
        'set PY="C:\\Users\\Tugberk\\AppData\\Local\\Programs\\Python\\Python314\\python.exe"',
        "for /f %%d in ('powershell -NoProfile -Command \"Get-Date -Format yyyy-MM-dd\"') do set D=%%d",
        "set LOG=hm_stock_daily_%D%.log",
        "echo [%date% %time%] Starting H^&M stock refresh >> %LOG%",
        "%PY% -u refresh_hm_stock.py --apply >> %LOG% 2>&1",
        # task #400: the products list is rebuilt after the job; the end line keeps the job's exit code
        "set RC=%errorlevel%",
        "%PY% -u product_register.py >> %LOG% 2>&1",
        "echo [%date% %time%] Finished with exit code %RC% >> %LOG%",
    ]


# (i) a multi-line exception becomes a one-line error ----------------------------------------

def test_i_multi_line_exception_becomes_a_single_line_error():
    page = FakePage(lambda art, n: Error("Page.evaluate: AbortError: signal is aborted without reason\n"
                                         "    at eval (eval at evaluate (:370:30), <anonymous>:2:55)\n"))
    res = rh.read_product(page, "1372840", ["1372840001"], sleep=lambda s: None)
    assert res == {"error": "Error: Page.evaluate: AbortError: signal is aborted without reason"}
    # a multi-line page error string stays on one line too
    page = FakePage(lambda art, n: {"status": 200, "error": "parse: SyntaxError: bad\n  at JSON.parse"})
    assert rh.read_product(page, "1", ["1001"], sleep=lambda s: None) == {"error": "page 200 parse: SyntaxError: bad"}


def test_one_line():
    assert rh.one_line("\n\n  first  \nsecond") == "first"
    assert rh.one_line(None) == "" and rh.one_line("") == ""
    assert rh.one_line("x" * 300) == "x" * 120 and rh.one_line("abc", 2) == "ab"
    assert rh.one_line(ValueError("a\nb")) == "a"


# diagnostics for a block page ---------------------------------------------------------------

def test_no_next_data_error_names_title_and_size():
    page = FakePage(lambda art, n: {**BLOCKED, "title": "Access Denied", "size": 1234})
    res = rh.read_product(page, "1301977", ["1301977001"], sleep=lambda s: None)
    assert res["error"].startswith("page 200 no __NEXT_DATA__")
    assert res == {"error": "page 200 no __NEXT_DATA__ (title: Access Denied, 1234 bytes)"}
    assert page.avail_reads == Counter()                 # no availability read after a page error


def test_page_error_text_variants():
    assert rh.page_error_text({**BLOCKED, "title": "", "size": 10}) == "page 200 no __NEXT_DATA__ (10 bytes)"
    assert rh.page_error_text({**BLOCKED, "title": " Bot \n check ", "size": 0}) == \
        "page 200 no __NEXT_DATA__ (title: Bot check, 0 bytes)"
    assert rh.page_error_text(BLOCKED) == BLOCK_ERR
    assert rh.page_error_text({**BLOCKED, "size": True}) == BLOCK_ERR       # not a size
    assert rh.page_error_text({**BLOCKED, "size": "12"}) == BLOCK_ERR
    assert rh.page_error_text({"status": 403}) == "page 403"


def test_js_page_keeps_fields_and_returns_size():
    js = rh.JS_PAGE
    for s in ("no __NEXT_DATA__", "whitePriceValue", "redPriceValue", "prices"):
        assert s in js
    # the regexes as JS sees them (the Python string escapes the backslashes)
    assert r'/<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/' in js
    assert r"/<title[^>]*>([\s\S]*?)<\/title>/i" in js
    assert "size: html.length" in js


def test_block_retry_counts():
    assert rh.block_retry_counts({}) == {"products_retried": 0, "products_recovered_on_retry": 0,
                                         "block_pauses": 0}
    assert rh.block_retry_counts(None)["block_pauses"] == 0
    assert rh.block_retry_counts({"rewarms": 6, "retried": 20, "recovered": 0}) == {
        "products_retried": 20, "products_recovered_on_retry": 0, "block_pauses": 5}
    assert rh.block_retry_counts({"rewarms": 3, "retried": 0, "recovered": 0})["block_pauses"] == 3
    assert rh.block_retry_counts({"rewarms": "x", "retried": -2})["products_retried"] == 0
