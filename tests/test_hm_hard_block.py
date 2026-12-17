"""Task #339: the H&M stock job recovers from product pages answering HTTP 403.

2026-12-08 02:00: H&M (Akamai) answered every one of 946 product pages with HTTP 403 from the
first read on. The task #326/#328 recovery only re-opened the home page with the same cookies, so
6 re-warms and a 20-product retry pass all got 403 too -> ABORT (exit 2, no 'Done.') -> H&M cost 0%
-> the 05:00 price job skipped H&M. Task #340 (on main first) handles a blocked HOME page
(BlockGuard); this task handles a streak of product reads that are all "page 403": it clears the
H&M session (cookies + www2.hm.com storage) before each re-warm, then pauses for up to 4 cool-downs
of 15 min (new session each time, inside the guard's 60 min wait budget) and finally stops the
first pass instead of sending ~900 more requests into the block. The 200 no-__NEXT_DATA__
challenge keeps today's behaviour exactly.

Offline only: a scripted FakePage (with a fake CDP session) stands in for the Playwright page;
playwright is never imported, Ozon is never called, sleep and the cool-down waits are recorded.
"""
import json
import sys
import types
from collections import Counter

import pytest

import refresh_hm_stock as rh

FORBIDDEN = {"status": 403}
CHALLENGE = {"status": 200, "error": "no __NEXT_DATA__"}
RW, CD = rh.REWARM_WAIT_MS, rh.HARD_BLOCK_COOLDOWN_MS


def noop(*_a, **_k):
    return None


def ok_page(art):
    return {"status": 200, "variations": {art: [[art + "002", "S"], [art + "003", "M"]]},
            "prices": {art: 499.99}}


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002"], "fewPieceLeft": []}}


class Resp:
    """Stand-in for a Playwright Response: only .status."""

    def __init__(self, status):
        self.status = status


class FakeCDP:
    def __init__(self, page):
        self.page = page

    def send(self, method, params=None):
        self.page.calls.append(("cdp", method, params))
        err = self.page.cdp_errors.get(method)
        if err is not None:
            raise err
        if method == "Network.clearBrowserCookies" and self.page.on_clear is not None:
            self.page.on_clear()

    def detach(self):
        self.page.calls.append(("detach",))
        if self.page.detach_error is not None:
            raise self.page.detach_error


class FakeContext:
    def __init__(self, page):
        self.page = page

    def clear_cookies(self):            # task #340's fresh_session() for a blocked home page
        self.page.calls.append(("clear",))

    def new_cdp_session(self, pg):
        assert pg is self.page
        self.page.calls.append(("new_cdp_session",))
        if self.page.new_cdp_error is not None:
            raise self.page.new_cdp_error
        return FakeCDP(self.page)


class FakePage:
    """Scripted stand-in for a Playwright page; records every call in order.

    page_fn(article, n) / avail_fn(pn, n): n = earlier reads of that article / pn; an Exception
    instance is raised. home_status: int / None / callable() -> int|None, the status of the
    Response page.goto returns (None -> goto returns None, like the older tests' fake).
    on_wait(ms) runs after each recorded wait_for_timeout, on_clear() after clearBrowserCookies."""

    def __init__(self, page_fn, avail_fn=ok_avail, home_status=None, on_wait=None, on_clear=None):
        self.page_fn, self.avail_fn, self.home_status = page_fn, avail_fn, home_status
        self.on_wait, self.on_clear = on_wait, on_clear
        self.cdp_errors, self.new_cdp_error, self.detach_error = {}, None, None
        self.calls = []
        self.page_reads, self.avail_reads = Counter(), Counter()

    @property
    def context(self):
        return FakeContext(self)

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            n = self.page_reads[arg]
            self.page_reads[arg] += 1
            self.calls.append(("page", arg))
            r = self.page_fn(arg, n)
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

    def goto(self, url, wait_until=None, timeout=None):
        self.calls.append(("goto", url, wait_until, timeout))
        status = self.home_status() if callable(self.home_status) else self.home_status
        return None if status is None else Resp(status)

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))
        if self.on_wait is not None:
            self.on_wait(ms)

    @property
    def gotos(self):
        return [c for c in self.calls if c[0] == "goto"]

    @property
    def waits(self):
        return [c[1] for c in self.calls if c[0] == "wait"]

    def page_reads_before(self, nth_goto):
        seen = reads = 0
        for c in self.calls:
            if c[0] == "goto":
                seen += 1
                if seen == nth_goto:
                    return reads
            elif c[0] == "page":
                reads += 1
        raise AssertionError(f"only {seen} goto(s)")


def recording_reset(page, effect=None, result=None):
    """A reset_session that records ("reset",) in the page's call list."""
    def reset(pg):
        assert pg is page
        page.calls.append(("reset",))
        if effect is not None:
            effect()
        return result
    return reset


def tokens(page):
    """The page's calls as short tokens: P page read, A availability read, R reset, G goto, W<ms> wait,
    C context.clear_cookies() (task #340's fresh session)."""
    out = []
    for c in page.calls:
        out.append({"page": "P", "avail": "A", "reset": "R", "goto": "G", "clear": "C"}.get(c[0])
                   or (f"W{c[1]}" if c[0] == "wait" else c[0]))
    return out


def make_products(n):
    return {f"{1000000 + i:07d}": [f"{1000000 + i:07d}001"] for i in range(n)}


def run(page, products, **kw):
    logs, sleeps = [], []
    out, stats = rh.read_products(page, products, sleep=sleeps.append, log=logs.append, **kw)
    return out, stats, logs, sleeps


def errors(out):
    return [pn for pn, r in out.items() if "error" in r]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # playwright must never be imported here; Ozon must never be called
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
    for stats in (rh.READ_STATS, rh.BLOCK_STATS, rh.HARD_BLOCK_STATS):
        stats.clear()
    yield
    for stats in (rh.READ_STATS, rh.BLOCK_STATS, rh.HARD_BLOCK_STATS):
        stats.clear()


RESET_LINE = "  H&M: all 10 answered 403 - clearing the H&M session (cookies, site data) before the re-warm"


# (k) the new constants; the old ones are unchanged --------------------------------------------

def test_k_constants():
    assert rh.HARD_BLOCK_ERROR_PREFIX == "page 403"
    assert rh.HARD_BLOCK_COOLDOWN_MS == 15 * 60 * 1000 == 900000
    assert rh.MAX_HARD_BLOCK_COOLDOWNS == 4
    assert rh.NOT_READ_BLOCKED_ERROR == "not read: H&M kept answering 403 (blocked)"
    assert (rh.MAX_READ_FAIL_SHARE, rh.REWARM_AFTER_FAILS, rh.REWARM_WAIT_MS, rh.MAX_REWARMS,
            rh.RETRY_STOP_AFTER_FAILS, rh.PAUSE) == (0.20, 10, 30000, 5, 20, 0.8)


def test_is_hard_block():
    assert rh.is_hard_block({"error": "page 403"}) is True
    assert rh.is_hard_block({"error": "page 403 (title: Access Denied, 300 bytes)"}) is True
    assert rh.is_hard_block({"error": "page 200 no __NEXT_DATA__"}) is False
    assert rh.is_hard_block({"error": "page 429"}) is False
    assert rh.is_hard_block({"error": "availability 403"}) is False
    assert rh.is_hard_block({"error": "TimeoutError: page 403"}) is False
    assert rh.is_hard_block({"sizes": {}}) is False
    assert rh.is_hard_block({}) is False
    assert rh.is_hard_block(None) is False          # never raises


# (a) the 2026-12-08 case: 946 products, every read 'page 403' ----------------------------------

def test_a_permanent_403_block_is_bounded_with_resets_cooldowns_and_an_early_stop():
    products = make_products(946)
    page = FakePage(lambda art, n: FORBIDDEN)
    block = {}
    out, stats, logs, sleeps = run(page, products, reset_session=recording_reset(page), block_stats=block)

    # exact order: 5 re-warms (reset first), 4 cool-downs (wait, reset, re-warm), stop, retry pass
    expected = []
    for _ in range(5):
        expected += ["P"] * 10 + ["R", "G", f"W{RW}"]
    for _ in range(4):
        expected += ["P"] * 10 + [f"W{CD}", "R", "G", f"W{RW}"]
    expected += ["P"] * 10                            # reads 91-100, then the first pass stops
    expected += ["G", f"W{RW}"] + ["P"] * 20          # retry pass: plain re-warm, stops after 20
    assert tokens(page) == expected

    first_pass_reads = page.page_reads_before(10)     # the 10th goto is the retry pass's warm-up
    assert first_pass_reads == 100
    assert sum(page.page_reads.values()) - first_pass_reads <= rh.RETRY_STOP_AFTER_FAILS
    assert [page.page_reads_before(k) for k in range(1, 6)] == [10, 20, 30, 40, 50]
    assert [page.page_reads_before(k) for k in range(6, 10)] == [60, 70, 80, 90]
    for g in page.gotos:
        assert g[1:] == (rh.HM_HOME, "domcontentloaded", 60000)
    assert page.avail_reads == Counter()               # JS_AVAIL never called

    order = sorted(products)
    assert all(out[pn] == {"error": "page 403"} for pn in order[:100])
    assert all(out[pn] == {"error": rh.NOT_READ_BLOCKED_ERROR} for pn in order[100:])
    assert sum(r.get("error") == rh.NOT_READ_BLOCKED_ERROR for r in out.values()) == 846
    assert all(page.page_reads[pn + "001"] == 0 for pn in order[120:])   # never requested

    assert {k: block[k] for k in ("session_resets", "block_cooldowns", "not_read_blocked")} == {
        "session_resets": 9, "block_cooldowns": 4, "not_read_blocked": 846}
    assert block["hard_block"] is True and block["home_status"] is None
    assert stats == {"rewarms": 6, "retried": 20, "recovered": 0}
    assert rh.block_retry_counts(stats)["block_pauses"] == 5
    assert sum(page.waits) <= 6 * RW + 4 * (CD + RW)
    assert len(sleeps) == 120 and all(s == rh.PAUSE for s in sleeps)   # one PAUSE per real read

    # today's re-warm line stays, each followed by the session reset line
    for k in range(1, 6):
        line = f"  H&M: 10 reads failed in a row - re-warming on the home page ({k}/5)"
        assert line in logs and logs[logs.index(line) + 1] == RESET_LINE
    assert logs.count(RESET_LINE) == 5
    assert "  H&M: still answering 403 after 5 re-warm(s) - pausing 15 min, then a new H&M session (cool-down 1/4)" in logs
    assert "  H&M: still answering 403 after 5 re-warm(s) - pausing 15 min, then a new H&M session (cool-down 4/4)" in logs
    assert "  H&M: still answering 403 after 4 cool-down(s) - stopping the first pass, 846 product(s) not read" in logs
    assert len([m for m in logs if m.startswith("  [")]) == 100          # not-read products aren't logged
    assert "Retry pass: re-reading 946 failed H&M product(s)..." in logs
    assert any("retry pass stopped: H&M still not readable (20 failed in a row; 926 product(s) not retried)" in m
               for m in logs)
    assert "Retry pass: 0 of 946 read on the second try." in logs
    assert len(errors(out)) / len(out) > rh.MAX_READ_FAIL_SHARE         # main() still aborts


def test_a2_hard_block_without_reset_session_still_cools_down_and_stops():
    products = make_products(150)
    page = FakePage(lambda art, n: FORBIDDEN)
    block = {}
    out, stats, logs, _sleeps = run(page, products, block_stats=block)
    assert page.page_reads_before(10) == 100
    assert "R" not in tokens(page)
    assert page.waits.count(CD) == 4
    # today's re-warm line, no reset to announce
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs
    assert not any("clearing the H&M session" in m for m in logs)
    assert block["session_resets"] == 0 and block["block_cooldowns"] == 4
    assert block["not_read_blocked"] == 50
    assert stats == {"rewarms": 6, "retried": 20, "recovered": 0}


# (b) a 403 block the first session reset lifts ----------------------------------------------

def test_b_block_lifted_by_the_first_session_reset():
    state = {"blocked": True}
    page = FakePage(lambda art, n: FORBIDDEN if state["blocked"] else ok_page(art))
    page.home_status = lambda: 403 if state["blocked"] else 200
    block = {}
    out, stats, logs, _sleeps = run(page, make_products(40),
                                    reset_session=recording_reset(page, lambda: state.update(blocked=False)),
                                    block_stats=block)
    assert errors(out) == []
    assert tokens(page)[:13] == ["P"] * 10 + ["R", "G", f"W{RW}"]
    assert CD not in page.waits
    assert stats == {"rewarms": 2, "retried": 10, "recovered": 10}
    assert block == {"session_resets": 1, "block_cooldowns": 0, "not_read_blocked": 0,
                     "home_status": 200, "hard_block": True}
    assert "Retry pass: 10 of 10 read on the second try." in logs
    assert not any("home page answered" in m for m in logs)              # 200 isn't logged


# (c) a 403 block that lifts during cool-down 2 ------------------------------------------------

def test_c_block_lifting_during_cooldown_2_reads_every_product():
    state = {"blocked": True, "cooldowns": 0}

    def on_wait(ms):
        if ms == CD:
            state["cooldowns"] += 1
            if state["cooldowns"] == 2:
                state["blocked"] = False

    products = make_products(300)
    page = FakePage(lambda art, n: FORBIDDEN if state["blocked"] else ok_page(art), on_wait=on_wait)
    block = {}
    out, stats, logs, _sleeps = run(page, products, reset_session=recording_reset(page), block_stats=block)
    assert errors(out) == []
    assert block["block_cooldowns"] == 2 and block["not_read_blocked"] == 0
    assert block["session_resets"] == 7                  # 5 re-warms + 2 cool-downs
    assert all(page.page_reads[arts[0]] >= 1 for arts in products.values())   # every product read
    assert [page.page_reads_before(k) for k in range(6, 8)] == [60, 70]
    assert stats == {"rewarms": 6, "retried": 70, "recovered": 70}
    assert not any("stopping the first pass" in m for m in logs)
    assert page.waits.count(CD) == 2


# (d) the 200 no-__NEXT_DATA__ challenge keeps today's behaviour exactly ----------------------

def test_d_permanent_challenge_is_unchanged_with_reset_session_given():
    products = make_products(862)
    plain = FakePage(lambda art, n: CHALLENGE)
    out0, stats0, logs0, sleeps0 = run(plain, products)              # task #326/#328 behaviour
    page = FakePage(lambda art, n: CHALLENGE)
    block = {}
    out, stats, logs, sleeps = run(page, products, reset_session=recording_reset(page), block_stats=block)

    assert sum(page.page_reads.values()) == 862 + 20
    assert len(page.gotos) == 6
    assert "R" not in tokens(page)                      # reset_session never called
    assert page.waits == [RW] * 6 and CD not in page.waits
    assert (out, stats, logs, sleeps, page.calls) == (out0, stats0, logs0, sleeps0, plain.calls)
    assert stats == {"rewarms": 6, "retried": 20, "recovered": 0}
    assert block == {"session_resets": 0, "block_cooldowns": 0, "not_read_blocked": 0,
                     "home_status": None, "hard_block": False}
    assert not any(r.get("error") == rh.NOT_READ_BLOCKED_ERROR for r in out.values())


# (e) a mixed 403 / other-error streak: plain re-warm, no reset ---------------------------------

def test_e_mixed_streak_gets_todays_rewarm_and_no_reset():
    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        if count["n"] <= 10:
            return FORBIDDEN if count["n"] % 2 else {"status": 429}
        return ok_page(art)

    page = FakePage(page_fn)
    block = {}
    out, stats, logs, _sleeps = run(page, make_products(30), reset_session=recording_reset(page),
                                    block_stats=block)
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs
    assert not any("answered 403" in m for m in logs)
    assert "R" not in tokens(page)
    assert block["session_resets"] == 0 and block["hard_block"] is False
    assert errors(out) == []


def test_e2_403s_ending_in_a_challenge_is_not_a_hard_block():
    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        if count["n"] <= 10:
            return FORBIDDEN if count["n"] < 10 else CHALLENGE
        return ok_page(art)

    page = FakePage(page_fn)
    _out, _stats, logs, _sleeps = run(page, make_products(30), reset_session=recording_reset(page))
    assert "R" not in tokens(page)
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs


def test_e3_permanent_mixed_block_never_cools_down_or_stops():
    page = FakePage(lambda art, n: FORBIDDEN if int(art[:7]) % 2 else {"status": 429})
    block = {}
    out, stats, logs, _sleeps = run(page, make_products(200), reset_session=recording_reset(page),
                                    block_stats=block)
    assert sum(page.page_reads.values()) == 200 + 20
    assert CD not in page.waits and "R" not in tokens(page)
    assert block["block_cooldowns"] == 0 and block["not_read_blocked"] == 0
    assert stats["rewarms"] == 6


# (f) a failing session reset never stops the run ----------------------------------------------

def test_f_reset_session_raising_is_logged_on_one_line_and_the_run_continues():
    state = {"resets": 0}

    def reset(_pg):
        state["resets"] += 1
        raise RuntimeError("Target closed\n    at CDPSession.send (stack)")

    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        return FORBIDDEN if count["n"] <= 10 else ok_page(art)

    page = FakePage(page_fn)
    block = {}
    out, stats, logs, _sleeps = run(page, make_products(30), reset_session=reset, block_stats=block)
    assert state["resets"] == 1
    assert [m for m in logs if "clearing the H&M session failed" in m] == [
        "  H&M: clearing the H&M session failed: RuntimeError: Target closed"]
    assert block["session_resets"] == 0                  # a failed reset isn't counted
    assert len(page.gotos) == 2                           # re-warm still ran, then the retry pass
    assert errors(out) == [] and stats == {"rewarms": 2, "retried": 10, "recovered": 10}


def test_f_reset_hm_session_cdp_errors_are_caught():
    logs = []
    page = FakePage(lambda art, n: ok_page(art))
    page.cdp_errors["Network.clearBrowserCookies"] = RuntimeError("Protocol error\nmore")
    assert rh.reset_hm_session(page, log=logs.append) is False
    assert logs == ["  H&M: clearing the H&M session failed: RuntimeError: Protocol error"]
    assert page.calls[-1] == ("detach",)                  # still detached

    logs = []
    page = FakePage(lambda art, n: ok_page(art))
    page.new_cdp_error = ValueError("no CDP")
    assert rh.reset_hm_session(page, log=logs.append) is False
    assert logs == ["  H&M: clearing the H&M session failed: ValueError: no CDP"]
    assert ("detach",) not in page.calls

    logs = []
    page = FakePage(lambda art, n: ok_page(art))
    page.detach_error = RuntimeError("already detached")
    assert rh.reset_hm_session(page, log=logs.append) is True    # a failed detach is harmless
    assert logs == []

    class NoContext:
        pass
    logs = []
    assert rh.reset_hm_session(NoContext(), log=logs.append) is False
    assert len(logs) == 1 and logs[0].startswith("  H&M: clearing the H&M session failed: AttributeError")


def test_f_failing_reset_hm_session_inside_read_products():
    page = FakePage(lambda art, n: FORBIDDEN)
    page.cdp_errors["Storage.clearDataForOrigin"] = RuntimeError("boom")
    logs = []
    block = {}
    out, stats = rh.read_products(page, make_products(30), sleep=noop, log=logs.append,
                                  reset_session=lambda pg: rh.reset_hm_session(pg, log=logs.append),
                                  block_stats=block)
    assert block["session_resets"] == 0
    assert sum("clearing the H&M session failed: RuntimeError: boom" in m for m in logs) == 3
    assert len(out) == 30 and stats["rewarms"] == 4


# (g) the CDP calls of reset_hm_session ---------------------------------------------------------

def test_g_reset_hm_session_clears_cookies_and_site_storage_then_detaches():
    page = FakePage(lambda art, n: ok_page(art))
    logs = []
    assert rh.reset_hm_session(page, log=logs.append) is True
    assert page.calls == [
        ("new_cdp_session",),
        ("cdp", "Network.clearBrowserCookies", None),
        ("cdp", "Storage.clearDataForOrigin", {"origin": "https://www2.hm.com", "storageTypes": "all"}),
        ("detach",),
    ]
    assert logs == []


# (h) warm_up logs the home page's status ------------------------------------------------------

def test_h_warm_up_logs_a_403_home_page_and_still_returns_true():
    logs, seen = [], {}
    page = FakePage(lambda art, n: ok_page(art), home_status=403)
    assert rh.warm_up(page, 1234, log=logs.append, seen=seen) is True
    assert logs == ["  H&M: home page answered HTTP 403"]
    assert seen == {"home_status": 403}
    assert page.calls == [("goto", rh.HM_HOME, "domcontentloaded", 60000), ("wait", 1234)]


def test_h_warm_up_none_response_keeps_todays_calls():
    logs, seen = [], {}
    page = FakePage(lambda art, n: ok_page(art), home_status=None)
    assert rh.warm_up(page, 1234, log=logs.append, seen=seen) is True
    assert page.calls == [("goto", rh.HM_HOME, "domcontentloaded", 60000), ("wait", 1234)]
    assert logs == [] and seen == {}
    assert rh.warm_up(page, 1234, log=logs.append) is True       # seen is optional


def test_h_warm_up_ok_statuses_are_not_logged():
    for status in (200, 304, 399):
        logs, seen = [], {}
        page = FakePage(lambda art, n: ok_page(art), home_status=status)
        assert rh.warm_up(page, 10, log=logs.append, seen=seen) is True
        assert logs == [] and seen == {"home_status": status}
    logs = []
    page = FakePage(lambda art, n: ok_page(art), home_status=503)
    assert rh.warm_up(page, 10, log=logs.append) is True
    assert logs == ["  H&M: home page answered HTTP 503"]


def test_response_status():
    assert rh.response_status(Resp(403)) == 403
    assert rh.response_status(None) is None
    assert rh.response_status(Resp(True)) is None
    assert rh.response_status(Resp("403")) is None

    class Broken:
        @property
        def status(self):
            raise RuntimeError("gone")
    assert rh.response_status(Broken()) is None


def test_read_products_records_the_last_home_status():
    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        return FORBIDDEN if count["n"] <= 10 else ok_page(art)

    statuses = iter([429, 200])            # the re-warm, then the retry pass's warm-up
    page = FakePage(page_fn, home_status=lambda: next(statuses))
    block = {"home_status": 403}
    _out, _stats, logs, _sleeps = run(page, make_products(20), reset_session=recording_reset(page),
                                      block_stats=block)
    assert len(page.gotos) == 2
    assert block["home_status"] == 200
    assert "  H&M: home page answered HTTP 429" in logs


def test_read_products_keeps_a_given_home_status_when_no_load_had_one():
    page = FakePage(lambda art, n: FORBIDDEN if n == 0 else ok_page(art))   # goto returns None
    block = {"home_status": 403}
    run(page, make_products(3), block_stats=block)
    assert len(page.gotos) == 1 and block["home_status"] == 403


def test_home_check_logs_an_odd_status_but_leaves_a_blocked_one_to_the_guard():
    for status, expected in ((503, ["  H&M: home page answered HTTP 503"]), (429, ["  H&M: home page answered HTTP 429"]),
                             (403, []), (200, []), (302, []), (None, [])):
        logs = []
        page = FakePage(lambda art, n: ok_page(art), home_status=status)
        res = rh.home_check(page, 10, log=logs.append)
        assert logs == expected, status
        assert res["status"] == status and res["blocked"] is (status == 403)


# read_all(): the live path (task #338's first warm-up + guard, task #339's session reset) ----------

def test_read_all_logs_the_home_status_and_resets_through_reset_hm_session():
    count = {"n": 0}

    def page_fn(art, _n):
        count["n"] += 1
        return FORBIDDEN if count["n"] <= 10 else ok_page(art)

    page = FakePage(page_fn, home_status=200)
    logs = []
    out, stats = rh.read_all(page, make_products(20), sleep=noop, log=logs.append)
    assert errors(out) == [] and stats == {"rewarms": 2, "retried": 10, "recovered": 10}
    assert logs[0] == "H&M home page: HTTP 200"
    assert RESET_LINE in logs
    # the default reset is reset_hm_session(): cookies and site storage over CDP, then detach
    assert [c for c in page.calls if c[0] in ("new_cdp_session", "cdp", "detach")] == [
        ("new_cdp_session",),
        ("cdp", "Network.clearBrowserCookies", None),
        ("cdp", "Storage.clearDataForOrigin", {"origin": rh.HM_ORIGIN, "storageTypes": "all"}),
        ("detach",)]
    assert rh.HARD_BLOCK_STATS == {"session_resets": 1, "block_cooldowns": 0, "not_read_blocked": 0,
                                   "home_status": 200, "hard_block": True}
    assert rh.BLOCK_STATS["hard_block"] is False and rh.BLOCK_STATS["fresh_sessions"] == 0


def test_read_all_reset_failure_goes_to_its_log_and_unknown_home_status():
    page = FakePage(lambda art, n: FORBIDDEN if n == 0 else ok_page(art))   # goto returns None
    page.new_cdp_error = RuntimeError("CDP gone\n  stack")
    logs = []
    out, _stats = rh.read_all(page, make_products(10), sleep=noop, log=logs.append)
    assert errors(out) == []
    assert logs[0] == "H&M home page: HTTP unknown"
    assert "  H&M: clearing the H&M session failed: RuntimeError: CDP gone" in logs
    assert rh.HARD_BLOCK_STATS["session_resets"] == 0 and rh.HARD_BLOCK_STATS["home_status"] is None


def test_cooldowns_share_the_guards_wait_budget():
    # task #340's guard waits 30 min for the home page (loads 0-3 blocked), then the product pages
    # keep answering 403: 5 re-warms with resets, only 2 cool-downs left in the 60 min, then stop
    loads = {"n": 0}

    def home():
        loads["n"] += 1
        return 403 if loads["n"] <= 4 else 200

    page = FakePage(lambda art, n: FORBIDDEN, home_status=home)
    logs = []
    out, stats = rh.read_all(page, make_products(150), sleep=noop, log=logs.append,
                             reset_session=recording_reset(page))
    assert logs[0] == "H&M home page: HTTP 403"
    assert page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 3 and page.waits.count(CD) == 2
    assert 3 * rh.BLOCK_PROBE_WAIT_MS + 2 * CD == rh.BLOCK_WAIT_MAX_MS     # never more than 60 min
    assert tokens(page).count("C") == 4 and tokens(page).count("R") == 7
    assert page.page_reads_before(5) == 0                                   # no product read while blocked
    assert sum(page.page_reads.values()) == 80 + 20
    assert rh.BLOCK_STATS["hard_block"] is False and rh.BLOCK_STATS["waited_min"] == 30
    assert rh.HARD_BLOCK_STATS == {"session_resets": 7, "block_cooldowns": 2, "not_read_blocked": 70,
                                   "home_status": 200, "hard_block": True}
    assert "  H&M: still answering 403 after 2 cool-down(s) - stopping the first pass, 70 product(s) not read" in logs
    assert stats == {"rewarms": 6, "retried": 20, "recovered": 0}
    assert sum(r.get("error") == rh.NOT_READ_BLOCKED_ERROR for r in out.values()) == 70


def test_guard_budget_spent_by_cooldowns_means_no_home_page_wait():
    guard = rh.BlockGuard()
    assert guard.wait_left_ms() == rh.BLOCK_WAIT_MAX_MS
    guard.cooldown_ms = 4 * CD
    assert guard.wait_left_ms() == 0
    page = FakePage(lambda art, n: ok_page(art), home_status=403)
    logs = []
    assert guard.warm(page, RW, log=logs.append) is False                # a hard block at once
    assert rh.BLOCK_PROBE_WAIT_MS not in page.waits and guard.hard_block is True
    assert guard.probe_left == rh.REWARM_AFTER_FAILS and guard.fresh_sessions == 1


def test_hard_block_counts_and_line():
    assert rh.hard_block_counts({}) == {"session_resets": 0, "block_cooldowns": 0, "not_read_blocked": 0,
                                        "home_status": None}
    assert rh.hard_block_counts(None)["home_status"] is None
    assert rh.hard_block_counts({"session_resets": "x", "block_cooldowns": -1, "home_status": True}) == {
        "session_resets": 0, "block_cooldowns": 0, "not_read_blocked": 0, "home_status": None}
    stats = {"session_resets": 9, "block_cooldowns": 4, "not_read_blocked": 846, "home_status": 403}
    assert rh.hard_block_line(stats) == ("H&M block: HTTP 403 on every read (home page 403); 9 session reset(s), "
                                         "4 cool-down(s) of 15 min, 846 product(s) not read.")
    assert "(home page unknown)" in rh.hard_block_line({})


# (i) / (j): main() through the real read_hm() with a fake Chrome / playwright ------------------

OLD_HISTORY_KEYS = {"date", "offers_live", "skipped_not_created", "products_read", "products_read_failed",
                    "decisions", "routing_skipped", "push_rows_ok", "push_rows_failed",
                    "products_push_failed", "stock_changed", "archived_gone", "archive_refused",
                    "hm_cost_captured", "hm_cost_share", "examples",
                    "read_rewarms", "read_retried", "read_recovered",
                    "products_retried", "products_recovered_on_retry", "block_pauses"}
NEW_HISTORY_KEYS = {"session_resets", "block_cooldowns", "not_read_blocked", "home_status",
                    # task #368, additive
                    "session_budget", "session_renew_every", "session_renewals",
                    # task #394 (stock on Ozon only 0, 1 or 2), additive
                    "stock_cap", "stock_levels", "max_stock_pushed"}


class FakeBrowser:
    def __init__(self, page):
        self.contexts = [types.SimpleNamespace(pages=[page])]
        self.closed = False

    def close(self):
        self.closed = True


class FakePlaywright:
    def __init__(self, page, record):
        def connect(url):
            record["cdp_url"] = url
            record["browser"] = FakeBrowser(page)
            return record["browser"]
        self.chromium = types.SimpleNamespace(connect_over_cdp=connect)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _setup_main(monkeypatch, tmp_path, page, n_products):
    """main() --apply with read_hm() itself: Chrome, the lock, the debug-port probe and playwright
    are fakes; Ozon reads/pushes are monkeypatched per test."""
    import urllib.request
    import hm_chrome_lock
    monkeypatch.chdir(tmp_path)
    record = {"sleeps": [], "lock": []}
    products = make_products(n_products)
    offers = [f"HM-{a}-S" for arts in products.values() for a in arts]
    monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: list(offers))
    monkeypatch.setattr(rh, "NOT_CREATED_SKIPPED", set())
    monkeypatch.setattr(rh, "PROFILE", tmp_path / "hm_chrome_profile")
    monkeypatch.setattr(hm_chrome_lock, "acquire", lambda name: record["lock"].append(("acquire", name)))
    monkeypatch.setattr(hm_chrome_lock, "release", lambda: record["lock"].append(("release",)))

    class FakeProc:
        def __init__(self, args, **kwargs):   # task #422: hidden launch kwargs (startupinfo)
            record["chrome_args"] = args
            record["chrome_kwargs"] = kwargs

        def terminate(self):
            record["terminated"] = True

    monkeypatch.setattr(rh.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: types.SimpleNamespace(close=noop))
    monkeypatch.setattr(rh.time, "sleep", record["sleeps"].append)
    # read_hm() calls read_all(page, products): the real one, only its PAUSE sleep is recorded
    # (its sleep default was bound to the real time.sleep at import)
    real_read_all = rh.read_all
    monkeypatch.setattr(rh, "read_all",
                        lambda pg, prods: real_read_all(pg, prods, sleep=record["sleeps"].append))
    fake_api = types.ModuleType("playwright.sync_api")
    fake_api.sync_playwright = lambda: FakePlaywright(page, record)
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_api)
    monkeypatch.setattr(sys, "argv", ["refresh_hm_stock.py", "--apply"])
    return record, offers


def _boom(*_a, **_k):
    raise AssertionError("must not touch Ozon")


def test_i_main_permanent_403_block_aborts_with_the_block_line(monkeypatch, tmp_path, capsys):
    # the home page answers 200 (task #340's guard sees nothing), every product page 403
    page = FakePage(lambda art, n: FORBIDDEN, home_status=200)
    record, _offers = _setup_main(monkeypatch, tmp_path, page, 150)
    for name in ("push_stock_updates", "build_routed_stock_updates", "snapshot_ozon_stock",
                 "archive_offer_ids", "archive_offer_ids_individually"):
        monkeypatch.setattr(rh, name, _boom)
    assert rh.main() == 2
    out = capsys.readouterr().out
    lines = out.splitlines()
    abort = "ABORT: 150/150 products could not be read (> 20%) — H&M may be blocking us. Nothing pushed."
    assert abort in lines
    block_line = ("H&M block: HTTP 403 on every read (home page 200); 9 session reset(s), "
                  "4 cool-down(s) of 15 min, 50 product(s) not read.")
    assert lines[lines.index(abort) + 1] == block_line
    assert lines[lines.index(abort) - 1].startswith("Decision per offer:")   # no task #340 line before
    assert not any(line.startswith("H&M blocked us") for line in lines)
    assert "H&M home page: HTTP 200" in lines
    assert "Read 0 of 150 H&M product(s); 150 failed. (after 6 re-warm(s) and a retry pass: 0 of 20 re-read ok)" in lines
    assert not any(line.startswith("Done.") for line in lines)
    assert not (tmp_path / rh.HISTORY_FILE).exists()
    detail = json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))
    assert (detail["apply"], detail["pushed"]) == (True, False)
    assert len(detail["read_failed_products"]) == 150
    # the CDP session reset really went through read_hm's reset_hm_session
    assert sum(1 for c in page.calls if c == ("cdp", "Network.clearBrowserCookies", None)) == 9
    assert sum(page.page_reads.values()) == 120
    assert record["lock"] == [("acquire", "refresh_hm_stock"), ("release",)] and record["terminated"]
    assert record["browser"].closed
    assert rh.HARD_BLOCK_STATS["hard_block"] is True
    # task #422: read_hm starts Chrome hidden (off the screen, never activated, windows hidden)
    assert record["chrome_args"][-4:] == ["--hide-crash-restore-bubble", "--window-size=1100,800",
                                          "--window-position=-32000,-32000", "about:blank"]
    assert "--disable-background-timer-throttling" in record["chrome_args"]
    if hasattr(rh.subprocess, "STARTUPINFO"):
        assert record["chrome_kwargs"]["startupinfo"].wShowWindow == 7
    assert len(record["sleeps"]) == 120 and all(s == rh.PAUSE for s in record["sleeps"])


def test_i2_main_blocked_home_page_keeps_task_340s_line_only(monkeypatch, tmp_path, capsys):
    # home page and product pages 403 (the 2026-12-08 replay through the real read_hm): task #340's
    # guard handles it and stops after its 10-product probe, so no 403 streak line, no reset
    page = FakePage(lambda art, n: FORBIDDEN, home_status=403)
    _setup_main(monkeypatch, tmp_path, page, 150)
    for name in ("push_stock_updates", "build_routed_stock_updates", "snapshot_ozon_stock",
                 "archive_offer_ids", "archive_offer_ids_individually"):
        monkeypatch.setattr(rh, name, _boom)
    assert rh.main() == 2
    lines = capsys.readouterr().out.splitlines()
    abort = "ABORT: 150/150 products could not be read (> 20%) — H&M may be blocking us. Nothing pushed."
    assert lines[lines.index(abort) - 1].startswith("H&M blocked us: home page 403; 7 fresh session(s), waited 60 min")
    assert lines[-1] == abort                                     # no "H&M block:" line after it
    assert "H&M home page: HTTP 403" in lines
    assert sum(page.page_reads.values()) == 10 and CD not in page.waits
    assert not any(c[0] == "cdp" for c in page.calls)
    assert rh.HARD_BLOCK_STATS["hard_block"] is False and rh.HARD_BLOCK_STATS["home_status"] == 403
    assert not (tmp_path / rh.HISTORY_FILE).exists()


def test_j_main_after_a_lifted_403_block_finishes_with_done(monkeypatch, tmp_path, capsys):
    # product pages answer 403 until the session reset clears the cookies; the home page answers 200
    state = {"blocked": True}
    page = FakePage(lambda art, n: FORBIDDEN if state["blocked"] else ok_page(art),
                    home_status=200, on_clear=lambda: state.update(blocked=False))
    record, offers = _setup_main(monkeypatch, tmp_path, page, 30)
    pushed = []
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: (pushed.append(routed), (len(routed), 0))[1])
    monkeypatch.setattr(rh, "archive_offer_ids", _boom)
    monkeypatch.setattr(rh, "archive_offer_ids_individually", _boom)
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
    assert rh.main() == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "H&M home page: HTTP 200" in lines
    assert "Read 30 of 30 H&M product(s); 0 failed. (after 2 re-warm(s) and a retry pass: 10 of 10 re-read ok)" in lines
    assert any(line.startswith("Done. {") for line in lines)
    assert not any(line.startswith("H&M block:") for line in lines)
    assert len(pushed) == 1 and len(pushed[0]) == len(offers) == 30
    hist = (tmp_path / rh.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert len(hist) == 1
    h = json.loads(hist[0])
    assert set(h) == OLD_HISTORY_KEYS | NEW_HISTORY_KEYS
    assert (h["session_resets"], h["block_cooldowns"], h["not_read_blocked"], h["home_status"]) == (1, 0, 0, 200)
    assert (h["read_rewarms"], h["read_retried"], h["read_recovered"], h["block_pauses"]) == (2, 10, 10, 1)
    assert h["products_read"] == 30 and h["products_read_failed"] == 0
    detail = json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))
    assert detail["pushed"] is True
    assert all(s == rh.PAUSE for s in record["sleeps"])       # no real sleep: recorded PAUSEs only
