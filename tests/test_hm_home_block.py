"""Task #340 (incident task #338): the H&M stock job notices a blocked H&M home page.

2026-12-08 02:00: H&M answered every request with 403 "Access Denied", the home page included:
946/946 "page 403" -> ABORT -> 0% H&M cost -> 05:00 skipped H&M -> H&M stock/price 0 on the
Overview. The re-warm reloaded the home page without looking at what came back. Now home_check()
sees the block, a fresh session clears the cookies, a short block is waited out (10 min probes,
60 min per run) and after a hard block a blocked site no longer gets 900+ product requests.

Offline only: playwright is blocked, Ozon calls fail, time.sleep fails; every wait goes through the
fake page's wait_for_timeout and is only recorded.
"""
import inspect
import json
import sys
import time
from collections import Counter

import pytest

import refresh_hm_stock as rh

DENIED = (403, "Access Denied")
HOME_OK = (200, "H&M | Online Moda, Ev Ürünleri ve Fazlası | H&M TR")
NOT_READ = "not read: H&M blocked (home page 403, title: Access Denied)"


def noop(*_a, **_k):
    return None


def ok_page(art):
    return {"status": 200, "variations": {art: [[art + "002", "S"], [art + "003", "M"]]},
            "prices": {art: 499.99}}


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002"], "fewPieceLeft": []}}


class Resp:
    def __init__(self, status):
        self.status = status


class FakeContext:
    def __init__(self, page):
        self._page = page

    def clear_cookies(self):
        self._page.calls.append(("clear",))
        if self._page.clear_error is not None:
            raise self._page.clear_error
        self._page.on_clear(self._page)


class FakePage:
    """Stand-in for the Playwright page; records every call in order.

    home_fn(k, fp) -> (status, title) for the k-th home load (0-based), or an Exception to raise.
    page_fn(art, n, fp) / avail_fn(pn, n): n = earlier reads of that article / pn.
    on_clear(fp) runs on context.clear_cookies() (e.g. lifts the block)."""

    def __init__(self, home_fn, page_fn, avail_fn=ok_avail, on_clear=noop, clear_error=None):
        self.home_fn, self.page_fn, self.avail_fn = home_fn, page_fn, avail_fn
        self.on_clear, self.clear_error = on_clear, clear_error
        self.context = FakeContext(self)
        self.calls = []
        self.page_reads, self.avail_reads = Counter(), Counter()
        self.home_loads = 0
        self.total_page_reads = 0
        self.blocked = False
        self._title = ""

    def goto(self, url, wait_until=None, timeout=None):
        assert (url, wait_until, timeout) == (rh.HM_HOME, "domcontentloaded", 60000)
        k = self.home_loads
        self.home_loads += 1
        self.calls.append(("goto", k))
        r = self.home_fn(k, self)
        if isinstance(r, Exception):
            raise r
        status, self._title = r
        return Resp(status)

    def title(self):
        return self._title

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            n = self.page_reads[arg]
            self.page_reads[arg] += 1
            self.total_page_reads += 1
            self.calls.append(("page", arg))
            r = self.page_fn(arg, n, self)
        elif js == rh.JS_AVAIL:
            n = self.avail_reads[arg]
            self.avail_reads[arg] += 1
            self.calls.append(("avail", arg))
            r = self.avail_fn(arg, n)
        else:
            raise AssertionError("unexpected script")
        if isinstance(r, Exception):
            raise r
        return r

    @property
    def waits(self):
        return [c[1] for c in self.calls if c[0] == "wait"]

    @property
    def clears(self):
        return sum(1 for c in self.calls if c[0] == "clear")


def make_products(n):
    return {f"{1000000 + i:07d}": [f"{1000000 + i:07d}001"] for i in range(n)}


def run_all(page, products):
    logs = []
    out, stats = rh.read_all(page, products, sleep=noop, log=logs.append)
    return out, stats, logs


def failed(out):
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

    def no_sleep(*_a, **_k):
        raise AssertionError("real sleep in an offline test")
    monkeypatch.setattr(time, "sleep", no_sleep)
    rh.READ_STATS.clear()
    rh.BLOCK_STATS.clear()
    yield
    rh.READ_STATS.clear()
    rh.BLOCK_STATS.clear()


# --- constants ------------------------------------------------------------------------------

def test_constants_unchanged_and_new():
    assert rh.MAX_READ_FAIL_SHARE == 0.20
    assert rh.REWARM_AFTER_FAILS == 10
    assert rh.REWARM_WAIT_MS == 30000
    assert rh.MAX_REWARMS == 5
    assert rh.RETRY_STOP_AFTER_FAILS == 20
    assert rh.PAUSE == 0.8
    assert rh.BLOCK_PROBE_WAIT_MS == 600000
    assert rh.BLOCK_WAIT_MAX_MS == 3600000


def test_read_hm_uses_read_all_after_connecting():
    src = inspect.getsource(rh.read_hm)
    assert "read_all(page, products)" in src
    assert "connect_over_cdp" in src and src.index("connect_over_cdp") < src.index("read_all(page, products)")


def test_worst_case_stays_under_the_lock_stale_limit():
    import hm_chrome_lock
    # first warm-up + 7 fresh sessions + the whole wait budget, then a full ~65 min read with
    # 5 first-pass re-warms and the retry pass, each possibly a fresh session too
    worst_ms = 5000 + 7 * rh.REWARM_WAIT_MS + rh.BLOCK_WAIT_MAX_MS + 65 * 60 * 1000 \
        + 2 * (rh.MAX_REWARMS + 1) * rh.REWARM_WAIT_MS
    assert worst_ms / 1000 < hm_chrome_lock.STALE_S - 30 * 60


# --- the 2026-12-08 replay ------------------------------------------------------------------

def _replay_page():
    return FakePage(lambda k, fp: DENIED, lambda art, n, fp: {"status": 403})


def test_replay_2026_12_08_stops_flooding_a_blocked_site():
    products = make_products(946)
    page = _replay_page()
    out, stats, logs = run_all(page, products)

    assert page.total_page_reads <= 10 and page.total_page_reads == rh.REWARM_AFTER_FAILS
    assert sum(page.avail_reads.values()) == 0
    assert page.home_loads <= 8
    assert page.clears <= 7
    assert sum(page.waits) <= rh.BLOCK_WAIT_MAX_MS + 8 * rh.REWARM_WAIT_MS + 5000
    assert page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 6
    # no product page while waiting: every product read comes after the last home load
    last_goto = max(i for i, c in enumerate(page.calls) if c[0] == "goto")
    assert all(c[0] != "page" for c in page.calls[:last_goto])

    assert len(out) == 946 and len(failed(out)) == 946
    read = sorted(products)[:10]
    assert all(out[pn] == {"error": "page 403"} for pn in read)
    unread = [pn for pn in out if pn not in read]
    assert len(unread) == 936 and all(NOT_READ in out[pn]["error"] for pn in unread)
    assert all(out[pn] == {"error": NOT_READ} for pn in unread)

    assert not any("retry [" in m for m in logs)
    assert "retry pass skipped: H&M is blocking us (home page 403, title: Access Denied)" in logs
    assert stats == {"rewarms": 0, "retried": 0, "recovered": 0}
    assert "  H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared (1)" in logs
    assert "  H&M: still blocked - waiting 10 min (10 of 60 min used)" in logs
    assert "  H&M: still blocked - waiting 10 min (60 of 60 min used)" in logs
    assert not any("readable again" in m for m in logs)
    assert rh.BLOCK_STATS == {"hard_block": True, "blocked_loads": 8, "fresh_sessions": 7, "waited_min": 60,
                              "status": 403, "title": "Access Denied", "not_read": 936}


# --- main() ---------------------------------------------------------------------------------

OLD_HISTORY_KEYS = {"date", "offers_live", "skipped_not_created", "products_read", "products_read_failed",
                    "decisions", "routing_skipped", "push_rows_ok", "push_rows_failed",
                    "products_push_failed", "stock_changed", "archived_gone", "archive_refused",
                    "hm_cost_captured", "hm_cost_share", "examples",
                    "read_rewarms", "read_retried", "read_recovered",
                    "products_retried", "products_recovered_on_retry", "block_pauses",
                    # task #339 (product pages answering 403), also additive
                    "session_resets", "block_cooldowns", "not_read_blocked", "home_status",
                    # task #368, additive
                    "session_budget", "session_renew_every", "session_renewals",
                    # task #394 (stock on Ozon only 0, 1 or 2), additive
                    "stock_cap", "stock_levels", "max_stock_pushed"}


def _setup_main(monkeypatch, tmp_path, n_products, page, argv):
    monkeypatch.chdir(tmp_path)               # detail, history and cost files go to tmp_path
    monkeypatch.setattr(sys, "argv", ["refresh_hm_stock.py"] + argv)
    monkeypatch.setattr(rh, "NOT_CREATED_SKIPPED", set())
    products = make_products(n_products)
    offers = [f"HM-{a}-S" for arts in products.values() for a in arts]
    monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: list(offers))

    def fake_read_hm(prods):               # read_hm() without Chrome: the same read_all() after connecting
        rh.READ_STATS.clear()
        out, stats = rh.read_all(page, prods, sleep=noop, log=noop)
        rh.READ_STATS.update(stats)
        return out
    monkeypatch.setattr(rh, "read_hm", fake_read_hm)
    return offers


def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


def _fake_push(monkeypatch, pushed):
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: (pushed.append(routed), (len(routed), 0))[1])
    monkeypatch.setattr(rh, "archive_offer_ids", _boom)
    monkeypatch.setattr(rh, "archive_offer_ids_individually", _boom)
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())


def test_main_replay_aborts_with_the_block_line(monkeypatch, tmp_path, capsys):
    _setup_main(monkeypatch, tmp_path, 946, _replay_page(), ["--apply"])
    for name in ("push_stock_updates", "build_routed_stock_updates", "snapshot_ozon_stock",
                 "archive_offer_ids", "archive_offer_ids_individually"):
        monkeypatch.setattr(rh, name, _boom)
    assert rh.main() == 2
    lines = capsys.readouterr().out.splitlines()
    abort = ("ABORT: 946/946 products could not be read (> 20%) — H&M may be blocking us. Nothing pushed.")
    assert abort in lines
    i = lines.index(abort)
    assert lines[i - 1] == ("H&M blocked us: home page 403 (title: Access Denied); 7 fresh session(s), "
                            "waited 60 min; 936 product(s) not read.")
    assert lines[i - 1].startswith("H&M blocked us: home page 403 (title: Access Denied); ")
    assert "Read 0 of 946 H&M product(s); 946 failed." in lines
    assert not any(line.startswith("Done.") for line in lines)
    assert not (tmp_path / rh.HISTORY_FILE).exists()
    detail = json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))
    assert (detail["apply"], detail["pushed"]) == (True, False)
    assert len(detail["read_failed_products"]) == 946
    assert not (tmp_path / "hm_price_history.jsonl").exists()   # no cost row: nothing was read


# --- blocked at start, readable after one fresh session ------------------------------------

def _lift_on_clear(fp):
    fp.blocked = False


def _blocked_until_cleared_page():
    def home_fn(k, fp):
        return DENIED if fp.blocked else HOME_OK

    def page_fn(art, n, fp):
        return {"status": 403} if fp.blocked else ok_page(art)
    page = FakePage(home_fn, page_fn, on_clear=_lift_on_clear)
    page.blocked = True
    return page


def test_blocked_at_start_readable_after_one_fresh_session():
    products = make_products(40)
    page = _blocked_until_cleared_page()
    out, stats, logs = run_all(page, products)
    assert page.clears == 1
    assert failed(out) == [] and len(out) == 40
    assert rh.BLOCK_PROBE_WAIT_MS not in page.waits
    assert page.waits == [5000, rh.REWARM_WAIT_MS]
    assert page.home_loads == 2
    assert stats == {"rewarms": 0, "retried": 0, "recovered": 0}
    assert "  H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared (1)" in logs
    assert "  H&M: home page readable again (fresh sessions 1, waited 0 min)" in logs
    # cookies were cleared before any product page was read
    assert page.calls.index(("clear",)) < next(i for i, c in enumerate(page.calls) if c[0] == "page")
    assert rh.BLOCK_STATS["hard_block"] is False and rh.BLOCK_STATS["fresh_sessions"] == 1


def test_main_blocked_at_start_recovers_and_writes_history(monkeypatch, tmp_path, capsys):
    _setup_main(monkeypatch, tmp_path, 30, _blocked_until_cleared_page(), ["--apply"])
    pushed = []
    _fake_push(monkeypatch, pushed)
    assert rh.main() == 0
    out = capsys.readouterr().out
    assert len(pushed) == 1 and len(pushed[0]) == 30
    assert "ABORT" not in out and "H&M blocked us" not in out
    assert ("H&M home page was blocked (home page 403, title: Access Denied): 1 fresh session(s), "
            "waited 0 min; products read again.") in out.splitlines()
    lines = (tmp_path / rh.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    h = json.loads(lines[0])
    assert set(h) == OLD_HISTORY_KEYS
    assert h["products_read"] == 30 and h["products_read_failed"] == 0
    assert (h["read_rewarms"], h["read_retried"], h["read_recovered"]) == (0, 0, 0)
    assert json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))["pushed"] is True


# --- readable after 3 probes ------------------------------------------------------------------

def test_readable_after_the_third_probe():
    # home loads 0 (first warm-up) and 1-3 (fresh sessions) are blocked, the 4th fresh session reads
    page = FakePage(lambda k, fp: DENIED if k <= 3 else HOME_OK, lambda art, n, fp: ok_page(art))
    products = make_products(50)
    out, stats, logs = run_all(page, products)
    assert page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 3
    assert page.waits == [5000, rh.REWARM_WAIT_MS, rh.BLOCK_PROBE_WAIT_MS, rh.REWARM_WAIT_MS,
                          rh.BLOCK_PROBE_WAIT_MS, rh.REWARM_WAIT_MS, rh.BLOCK_PROBE_WAIT_MS, rh.REWARM_WAIT_MS]
    assert page.clears == 4
    assert failed(out) == [] and len(out) == 50
    assert stats == {"rewarms": 0, "retried": 0, "recovered": 0}
    assert "  H&M: still blocked - waiting 10 min (30 of 60 min used)" in logs
    assert "  H&M: home page readable again (fresh sessions 4, waited 30 min)" in logs
    assert rh.BLOCK_STATS["hard_block"] is False and rh.BLOCK_STATS["waited_min"] == 30
    assert rh.block_note(rh.BLOCK_STATS, aborting=False) == (
        "H&M home page was blocked (home page 403, title: Access Denied): 4 fresh session(s), waited 30 min; "
        "products read again.")
    assert rh.block_note(rh.BLOCK_STATS, aborting=True) is None   # no hard block: ABORT line alone


# --- blocked mid-run after 300 good products --------------------------------------------------

def test_block_mid_run_is_detected_and_cleared():
    products = make_products(400)

    def page_fn(art, n, fp):
        if fp.total_page_reads == 301 and not getattr(fp, "started", False):
            fp.started = fp.blocked = True          # the block starts at the 301st product
        return {"status": 403} if fp.blocked else ok_page(art)

    def home_fn(k, fp):
        return DENIED if fp.blocked else HOME_OK
    page = FakePage(home_fn, page_fn, on_clear=_lift_on_clear)
    out, stats, logs = run_all(page, products)

    order = sorted(products)
    for pn in order[300:310]:
        assert f"  [{order.index(pn) + 1}/400] {pn}: page 403" in logs
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs
    assert "  H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared (1)" in logs
    assert page.clears == 1
    # the clear came right after the re-warm's blocked home load, after the 310th product
    reads_before_clear = sum(1 for c in page.calls[:page.calls.index(("clear",))] if c[0] == "page")
    assert reads_before_clear == 310
    assert stats == {"rewarms": 2, "retried": 10, "recovered": 10}
    assert "Retry pass: 10 of 10 read on the second try." in logs
    assert failed(out) == []
    assert rh.BLOCK_PROBE_WAIT_MS not in page.waits
    assert [page.page_reads[pn + "001"] for pn in order[300:310]] == [2] * 10


# --- hard block, but the probe reads fine ---------------------------------------------------

def test_hard_block_with_a_good_probe_keeps_reading(monkeypatch, tmp_path, capsys):
    page = FakePage(lambda k, fp: DENIED, lambda art, n, fp: ok_page(art))   # home-page signal wrong
    products = make_products(60)
    out, stats, logs = run_all(page, products)
    assert failed(out) == [] and len(out) == 60
    assert page.total_page_reads == 60
    assert page.clears == 7 and page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 6
    assert not any("not read" in r.get("error", "") for r in out.values())
    assert rh.BLOCK_STATS["hard_block"] is True and rh.BLOCK_STATS["not_read"] == 0

    rh.BLOCK_STATS.clear()
    _setup_main(monkeypatch, tmp_path, 60, FakePage(lambda k, fp: DENIED, lambda art, n, fp: ok_page(art)),
                [])
    monkeypatch.setattr(rh, "push_stock_updates", _boom)
    assert rh.main() == 0
    text = capsys.readouterr().out
    assert "ABORT" not in text and "H&M blocked us" not in text and "DRY RUN" in text
    assert ("H&M home page was blocked (home page 403, title: Access Denied): 7 fresh session(s), "
            "waited 60 min; products read again.") in text


def test_hard_block_probe_with_a_late_good_read_keeps_reading():
    # home page always 403; the first 5 product reads fail, then everything reads fine
    def page_fn(art, n, fp):
        return {"status": 403} if fp.total_page_reads <= 5 else ok_page(art)
    page = FakePage(lambda k, fp: DENIED, page_fn)
    products = make_products(30)
    out, stats, logs = run_all(page, products)
    assert failed(out) == [] and len(out) == 30
    assert stats["retried"] == 5 and stats["recovered"] == 5
    assert not any("stopping" in m for m in logs) and not any("skipped" in m for m in logs)
    # budget spent at the start: the retry pass's blocked home page gets one fresh session, no wait
    assert page.clears == 8 and page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 6


def test_retry_pass_stops_after_a_failed_probe():
    # isolated first-pass failures (every 5th product), home page blocked from the retry warm-up on
    def page_fn(art, n, fp):
        idx = int(art[:7]) - 1000000
        return {"status": 403} if (idx % 5 == 4 or n > 0) else ok_page(art)
    page = FakePage(lambda k, fp: HOME_OK if k == 0 else DENIED, page_fn)
    products = make_products(100)
    out, stats, logs = run_all(page, products)
    assert len(failed(out)) == 20
    assert stats["retried"] == 10 and stats["recovered"] == 0
    assert any(m.startswith("  retry pass stopped: H&M is blocking us (home page 403, title: Access Denied; "
                            "10 product(s) not retried)") for m in logs)
    assert not any(NOT_READ in r.get("error", "") for r in out.values())   # all were read once


def test_a_readable_home_page_ends_a_probe_left_from_the_first_pass():
    # hard block at the start (home loads 0-7 blocked); the list ends during the probe (8 fails);
    # the retry warm-up finds the home page readable, so 2 more failures don't stop the retry pass
    def page_fn(art, n, fp):
        idx = int(art[:7]) - 1000000
        return {"status": 403} if n == 0 or idx < 2 else ok_page(art)
    page = FakePage(lambda k, fp: DENIED if k <= 7 else HOME_OK, page_fn)
    out, stats, logs = run_all(page, make_products(8))
    assert stats == {"rewarms": 1, "retried": 8, "recovered": 6}
    assert not any("retry pass stopped" in m for m in logs) and not any("skipped" in m for m in logs)
    assert failed(out) == ["1000000", "1000001"]
    assert all(r == {"error": "page 403"} for r in (out["1000000"], out["1000001"]))


def test_fresh_session_load_failure_is_not_called_readable():
    def home_fn(k, fp):
        return DENIED if k == 0 else RuntimeError("net::ERR_CONNECTION_RESET")
    page = FakePage(home_fn, lambda art, n, fp: ok_page(art))
    out, stats, logs = run_all(page, make_products(5))
    assert failed(out) == [] and page.clears == 1
    assert "  H&M: home-page warm-up failed: RuntimeError: net::ERR_CONNECTION_RESET" in logs
    assert "  H&M: home page not confirmed readable (no status/title) - reading goes on" in logs
    assert not any("readable again" in m for m in logs)


# --- home_check / fresh_session never raise ---------------------------------------------------

def test_home_check_goto_raises_is_logged_without_wait():
    logs = []
    page = FakePage(lambda k, fp: TimeoutError("Timeout 60000ms exceeded.\n=== logs ==="),
                    lambda art, n, fp: ok_page(art))
    res = rh.home_check(page, 5000, log=logs.append)
    assert res == {"status": None, "title": "", "blocked": False}
    assert logs == ["  H&M: home-page warm-up failed: TimeoutError: Timeout 60000ms exceeded."]
    assert page.waits == []


class BarePage:
    """Like the older test fakes: goto returns None, no title(), no context."""

    def __init__(self):
        self.calls = []

    def goto(self, url, wait_until=None, timeout=None):
        self.calls.append(("goto", url))

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))


def test_home_check_unknown_status_and_title_is_not_blocked():
    page = BarePage()
    assert rh.home_check(page, 1234, log=noop) == {"status": None, "title": "", "blocked": False}
    assert page.calls == [("goto", rh.HM_HOME), ("wait", 1234)]


def test_home_check_title_raising_gives_empty_title():
    page = FakePage(lambda k, fp: (200, "x"), lambda art, n, fp: ok_page(art))

    def bad_title():
        raise RuntimeError("Target closed")
    page.title = bad_title
    assert rh.home_check(page, 10, log=noop) == {"status": 200, "title": "", "blocked": False}


@pytest.mark.parametrize("status,title,blocked", [
    (403, "", True), (403, "H&M", True), (200, "Access Denied", True), (None, "  ACCESS   denied ", True),
    (200, "H&M TR", False), (429, "", False), (None, "", False),
])
def test_home_check_blocked_rule(status, title, blocked):
    page = FakePage(lambda k, fp: (status, title), lambda art, n, fp: ok_page(art))
    res = rh.home_check(page, 10, log=noop)
    assert res["blocked"] is blocked and res["status"] == status


def test_fresh_session_clear_failure_is_logged_and_goes_on():
    logs = []
    page = FakePage(lambda k, fp: HOME_OK, lambda art, n, fp: ok_page(art),
                    clear_error=RuntimeError("Browser.clearCookies failed\n  at line 2"))
    res = rh.fresh_session(page, log=logs.append)
    assert res == {"status": 200, "title": HOME_OK[1], "blocked": False}
    assert logs == ["  H&M: could not clear cookies: RuntimeError: Browser.clearCookies failed"]
    assert page.waits == [rh.REWARM_WAIT_MS]


def test_read_all_survives_a_failing_home_page():
    logs = []
    page = FakePage(lambda k, fp: RuntimeError("net::ERR_ABORTED"), lambda art, n, fp: ok_page(art))
    out, stats = rh.read_all(page, make_products(20), sleep=noop, log=logs.append)
    assert failed(out) == [] and stats == {"rewarms": 0, "retried": 0, "recovered": 0}
    assert logs[0] == "  H&M: home-page warm-up failed: RuntimeError: net::ERR_ABORTED"
    assert page.clears == 0 and rh.BLOCK_STATS["blocked_loads"] == 0


def test_read_products_without_a_guard_still_works():
    page = FakePage(lambda k, fp: DENIED, lambda art, n, fp: ok_page(art))
    out, stats = rh.read_products(page, make_products(5), sleep=noop, log=noop)
    assert failed(out) == [] and page.home_loads == 0


# --- block_note -------------------------------------------------------------------------------

def test_block_note():
    assert rh.block_note({}, aborting=True) is None and rh.block_note(None, aborting=False) is None
    hard = {"hard_block": True, "blocked_loads": 8, "fresh_sessions": 7, "waited_min": 60,
            "status": 403, "title": "Access Denied", "not_read": 936}
    assert rh.block_note(hard, aborting=True) == (
        "H&M blocked us: home page 403 (title: Access Denied); 7 fresh session(s), waited 60 min; "
        "936 product(s) not read.")
    assert rh.block_note({**hard, "title": ""}, aborting=True) == (
        "H&M blocked us: home page 403; 7 fresh session(s), waited 60 min; 936 product(s) not read.")
    assert rh.block_note({"fresh_sessions": "x"}, aborting=False) is None    # never raises
