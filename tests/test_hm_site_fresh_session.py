"""Task #341: the new-products H&M browser starts one fresh session when the home page is blocked.

2026-12-08 04:04: run_new_products.py's H&M part got 403 on all 12 listing sections (same
hm_chrome_profile as the 02:00 job, whose home page answered 403 "Access Denied"). Now
hm_site.open_home() looks at the warm-up's home page; blocked -> one fresh session (cookies cleared,
home page again), logged. No wait, no further retry, never raises because of a block.

Offline only: playwright is blocked (a fake sync_api stands in for __enter__), Chrome is never started
(subprocess.Popen is faked), time.sleep fails; every wait goes through the fake page and is recorded.
"""
import inspect
import sys
import time
import types

import pytest

import hm_site
import refresh_hm_stock as rh

DENIED = (403, "Access Denied")
HOME_OK = (200, "H&M | Online Moda, Ev Ürünleri ve Fazlası | H&M TR")
FRESH_LINE = "H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared"
STILL_LINE = "H&M: still blocked after a fresh session"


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


class FakePage:
    """home_fn(k) -> (status, title) for the k-th home load (0-based); status None = no response
    object, title an Exception = title() raises; or an Exception to raise from goto."""

    def __init__(self, home_fn, clear_error=None):
        self.home_fn, self.clear_error = home_fn, clear_error
        self.context = FakeContext(self)
        self.calls = []
        self.home_loads = 0
        self._title = ""

    def goto(self, url, wait_until=None, timeout=None):
        assert (url, wait_until, timeout) == (rh.HM_HOME, "domcontentloaded", 60000)
        k = self.home_loads
        self.home_loads += 1
        self.calls.append(("goto", k))
        r = self.home_fn(k)
        if isinstance(r, Exception):
            raise r
        status, self._title = r
        return None if status is None else Resp(status)

    def title(self):
        if isinstance(self._title, Exception):
            raise self._title
        return self._title

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    def evaluate(self, *_a, **_k):
        raise AssertionError("open_home must not read any H&M page but the home page")

    @property
    def waits(self):
        return [c[1] for c in self.calls if c[0] == "wait"]

    @property
    def clears(self):
        return sum(1 for c in self.calls if c[0] == "clear")


def seq(*results):
    """home_fn giving results[k] for the k-th load (the last one repeats)."""
    return lambda k: results[min(k, len(results) - 1)]


def run_open_home(page):
    logs = []
    state = hm_site.open_home(page, log=logs.append)
    return state, logs


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)

    def no_sleep(*_a, **_k):
        raise AssertionError("real sleep in an offline test")
    monkeypatch.setattr(time, "sleep", no_sleep)

    def no_chrome(*_a, **_k):
        raise AssertionError("Chrome started in an offline test")
    monkeypatch.setattr(hm_site.subprocess, "Popen", no_chrome)


# --- open_home: blocked home page ------------------------------------------------------------

def test_blocked_then_fine_one_fresh_session_and_one_log_line():
    page = FakePage(seq(DENIED, HOME_OK))
    state, logs = run_open_home(page)
    assert page.clears == 1
    assert page.home_loads == 2
    assert logs == [FRESH_LINE]
    assert state["blocked"] is False and state["status"] == 200
    # order: load, wait, clear cookies, load again, wait (fresh_session's REWARM_WAIT_MS)
    assert page.calls == [("goto", 0), ("wait", hm_site.HOME_WAIT_MS), ("clear",), ("goto", 1),
                          ("wait", rh.REWARM_WAIT_MS)]


def test_still_blocked_after_fresh_session_logs_it_and_does_not_raise():
    page = FakePage(seq(DENIED, DENIED))
    state, logs = run_open_home(page)
    assert page.clears == 1
    assert page.home_loads == 2
    assert logs == [FRESH_LINE, STILL_LINE]
    assert state == {"status": 403, "title": "Access Denied", "blocked": True}


def test_no_block_wait_and_no_extra_retry():
    page = FakePage(seq(DENIED))
    run_open_home(page)
    assert page.home_loads == 2 and page.clears == 1
    assert page.waits == [hm_site.HOME_WAIT_MS, rh.REWARM_WAIT_MS]
    assert rh.BLOCK_PROBE_WAIT_MS not in page.waits
    assert hm_site.HOME_WAIT_MS == 4000


def test_blocked_by_title_only():
    page = FakePage(seq((200, "Access Denied"), HOME_OK))
    _state, logs = run_open_home(page)
    assert page.clears == 1 and page.home_loads == 2
    assert logs == ["H&M: home page blocked (200, title: Access Denied) - fresh session, cookies cleared"]


def test_blocked_by_status_only():
    page = FakePage(seq((403, ""), HOME_OK))
    _state, logs = run_open_home(page)
    assert page.clears == 1 and page.home_loads == 2
    assert logs == ["H&M: home page blocked (403) - fresh session, cookies cleared"]


def test_title_access_denied_any_case():
    page = FakePage(seq((None, "ACCESS DENIED"), HOME_OK))
    _state, logs = run_open_home(page)
    assert page.clears == 1
    assert logs == ["H&M: home page blocked (title: ACCESS DENIED) - fresh session, cookies cleared"]


def test_cookie_clear_failure_is_logged_and_home_page_still_reloaded():
    page = FakePage(seq(DENIED, HOME_OK), clear_error=RuntimeError("CDP\nclosed"))
    state, logs = run_open_home(page)
    assert page.clears == 1 and page.home_loads == 2
    assert logs[0] == FRESH_LINE
    assert "  H&M: could not clear cookies: RuntimeError: CDP" in logs   # one line (one_line())
    assert STILL_LINE not in logs
    assert state["blocked"] is False


def test_second_load_failing_never_raises():
    page = FakePage(seq(DENIED, TimeoutError("Timeout 60000ms exceeded")))
    state, logs = run_open_home(page)
    assert page.clears == 1 and page.home_loads == 2
    assert logs[0] == FRESH_LINE
    assert any("home-page warm-up failed: TimeoutError" in m for m in logs)
    assert state["blocked"] is False   # an unknown result is not a block, as in home_check()


# --- open_home: fine or unknown home page ---------------------------------------------------

@pytest.mark.parametrize("home", [
    HOME_OK,
    (200, ""),
    (None, ""),                      # goto() gave no response object
    (None, RuntimeError("closed")),  # title() raises
    (True, "x"),                     # not a real status
])
def test_fine_or_unknown_home_page_loads_once_and_keeps_cookies(home):
    page = FakePage(seq(home))
    state, logs = run_open_home(page)
    assert page.clears == 0
    assert page.home_loads == 1
    assert page.waits == [hm_site.HOME_WAIT_MS]
    assert logs == []
    assert state["blocked"] is False


def test_response_without_status_is_unknown():
    page = FakePage(seq(HOME_OK))
    page.goto = lambda *a, **k: (page.calls.append(("goto", 0)), object())[1]
    page._title = ""
    state, logs = run_open_home(page)
    assert state == {"status": None, "title": "", "blocked": False}
    assert page.clears == 0 and logs == []


def test_failing_first_load_raises_as_before():
    page = FakePage(seq(TimeoutError("Timeout 60000ms exceeded")))
    with pytest.raises(TimeoutError):
        hm_site.open_home(page, log=lambda m: None)
    assert page.clears == 0 and page.home_loads == 1


@pytest.mark.parametrize("home", [DENIED, HOME_OK, (200, "Access Denied"), (403, ""), (None, ""),
                                  (None, RuntimeError("x")), (True, "a"), (200, "  Access\n Denied  ")])
def test_same_block_rule_as_refresh_hm_stock(home):
    a, b = FakePage(seq(home)), FakePage(seq(home))
    expected = rh.home_check(a, 0, log=lambda m: None)
    resp = b.goto(rh.HM_HOME, wait_until="domcontentloaded", timeout=60000)
    assert hm_site._home_state(resp, b) == expected


def test_default_log_is_print(capsys):
    page = FakePage(seq(DENIED, DENIED))
    hm_site.open_home(page)
    out = capsys.readouterr().out.splitlines()
    assert out == [FRESH_LINE, STILL_LINE]


# --- HMBrowser.__enter__ uses open_home -----------------------------------------------------

class FakeProc:
    def __init__(self):
        self.terminated = False

    def terminate(self):
        self.terminated = True


def _fake_browser_env(monkeypatch, tmp_path, page):
    """Fake playwright (sys.modules), Chrome (Popen), the CDP probe and the H&M Chrome lock."""
    rec = {"procs": [], "acquired": 0, "released": 0, "closed": 0, "stopped": 0}

    class Browser:
        contexts = [types.SimpleNamespace(pages=[page])]

        def close(self):
            rec["closed"] += 1

    class PW:
        chromium = types.SimpleNamespace(connect_over_cdp=lambda url: Browser())

        def stop(self):
            rec["stopped"] += 1

    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: types.SimpleNamespace(start=lambda: PW())
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)

    def popen(*_a, **_k):
        p = FakeProc()
        rec["procs"].append(p)
        return p
    monkeypatch.setattr(hm_site.subprocess, "Popen", popen)
    monkeypatch.setattr(hm_site.urllib.request, "urlopen",
                        lambda *a, **k: types.SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(hm_site, "PROFILE", tmp_path / "hm_chrome_profile")
    import hm_chrome_lock

    def acquire(*_a, **_k):
        rec["acquired"] += 1

    def release(*_a, **_k):
        rec["released"] += 1
    monkeypatch.setattr(hm_chrome_lock, "acquire", acquire)
    monkeypatch.setattr(hm_chrome_lock, "release", release)
    return rec


def test_enter_blocked_home_page_fresh_session_and_run_goes_on(monkeypatch, tmp_path, capsys):
    page = FakePage(seq(DENIED, DENIED))
    rec = _fake_browser_env(monkeypatch, tmp_path, page)
    with hm_site.HMBrowser() as hm:
        assert hm.page is page
        assert page.clears == 1 and page.home_loads == 2
        assert rec["released"] == 0
    assert capsys.readouterr().out.splitlines() == [FRESH_LINE, STILL_LINE]
    assert rec["acquired"] == 1 and rec["released"] == 1
    assert rec["procs"][0].terminated


def test_enter_fine_home_page_loads_once(monkeypatch, tmp_path, capsys):
    page = FakePage(seq(HOME_OK))
    rec = _fake_browser_env(monkeypatch, tmp_path, page)
    with hm_site.HMBrowser():
        assert page.clears == 0 and page.home_loads == 1
        assert page.waits == [4000]
    assert capsys.readouterr().out == ""
    assert rec["released"] == 1


def test_enter_failing_goto_still_cleans_up_and_reraises(monkeypatch, tmp_path):
    page = FakePage(seq(TimeoutError("Timeout 60000ms exceeded")))
    rec = _fake_browser_env(monkeypatch, tmp_path, page)
    with pytest.raises(TimeoutError):
        hm_site.HMBrowser().__enter__()
    assert rec["released"] == 1 and rec["closed"] == 1 and rec["stopped"] == 1
    assert rec["procs"][0].terminated


def test_enter_source_calls_open_home_and_keeps_the_exception_path():
    src = inspect.getsource(hm_site.HMBrowser.__enter__)
    assert "open_home(self.page)" in src
    assert "except BaseException:" in src and "self.__exit__(None, None, None)" in src
    assert src.index("connect_over_cdp") < src.index("open_home(self.page)") < src.index("except BaseException:")


def test_next_listing_product_untouched():
    # _next keeps its own home-page reload after an aborted fetch; open_home is only the warm-up
    assert "open_home" not in inspect.getsource(hm_site.HMBrowser._next)
    assert "fresh_session" not in inspect.getsource(hm_site.HMBrowser._next)
