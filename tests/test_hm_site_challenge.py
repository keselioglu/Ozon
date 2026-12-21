"""Task #449: hm_site's challenge-page diagnosis (title / size), retry_challenge=False for the product details
reader and HMBrowser.rewarm(). Other HMBrowser users keep their retries and never re-warm implicitly."""
import pytest

import hm_site
from hm_site import HMBlocked, HMError

CHALLENGE = {"status": 200, "error": "no __NEXT_DATA__", "title": "Bir dakika", "size": 2345}


class EvalPage:
    def __init__(self, *results, title="H&M"):
        self.results, self.evaluates, self.gotos, self.waits, self._title = results, 0, 0, [], title

    def evaluate(self, _js, _url):
        r = self.results[min(self.evaluates, len(self.results) - 1)]
        self.evaluates += 1
        if isinstance(r, Exception):
            raise r
        return dict(r)

    def goto(self, *_a, **_k):
        self.gotos += 1
        return type("R", (), {"status": 200})()

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def title(self):
        return self._title


@pytest.fixture
def sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(hm_site.time, "sleep", slept.append)
    return slept


def browser(page, **kw):
    b = hm_site.HMBrowser(pause=0, **kw)
    b.page = page
    return b


def test_js_returns_title_and_size_when_a_200_page_has_no_next_data():
    js = hm_site.JS_FETCH_NEXT
    assert "error: 'no __NEXT_DATA__'" in js and "title:" in js and "size: h.length" in js
    assert "slice(0, 80)" in js


def test_challenge_error_text_names_title_and_size(sleeps):
    page = EvalPage(CHALLENGE)
    with pytest.raises(HMError) as ei:
        browser(page, renew=False, retry_challenge=False).product("1300000001")
    assert not isinstance(ei.value, HMBlocked)
    assert "no __NEXT_DATA__" in str(ei.value) and "Bir dakika" in str(ei.value) and "2345" in str(ei.value)
    assert page.evaluates == 1 and page.gotos == 0                # one request, no re-warm by itself


def test_default_browser_still_retries_a_challenge_and_never_rewarms(sleeps):
    page = EvalPage(CHALLENGE)
    b = browser(page)
    assert b.retry_challenge is True
    with pytest.raises(HMError):
        b.product("1300000001")
    assert page.evaluates == 3 and page.gotos == 0 and b.home_state is None


def test_retry_challenge_false_keeps_status_0_retries_and_403(sleeps):
    page = EvalPage(RuntimeError("AbortError"))
    with pytest.raises(HMError):
        browser(page, renew=False, retry_challenge=False).product("1300000001")
    assert page.evaluates == 3 and page.gotos == 2                # an aborted fetch is retried as before
    page = EvalPage({"status": 403})
    with pytest.raises(HMBlocked):
        browser(page, renew=False, retry_challenge=False).product("1300000001")
    assert page.evaluates == 1
    page = EvalPage({"status": 404})
    assert browser(page, renew=False, retry_challenge=False).product("1300000001") is None


def test_listing_keeps_its_retries_with_retry_challenge_false(sleeps):
    page = EvalPage(CHALLENGE)
    with pytest.raises(HMError):
        browser(page, retry_challenge=False).listing("/tr_tr/x.html")
    assert page.evaluates == 3


def test_rewarm_loads_the_home_page_waits_and_keeps_the_state():
    page = EvalPage(CHALLENGE)
    b = browser(page)
    state = b.rewarm(wait_ms=30000)
    assert page.gotos == 1 and page.waits == [30000]
    assert state == {"status": 200, "title": "H&M", "blocked": False} and b.home_state == state


def test_rewarm_never_raises(monkeypatch):
    class Broken(EvalPage):
        def goto(self, *_a, **_k):
            raise RuntimeError("boom")
    lines = []
    b = browser(Broken())
    b.log = lines.append
    assert b.rewarm(wait_ms=1) == {"status": None, "title": "", "blocked": False}
    assert lines and "re-warm failed" in lines[0]


def test_rewarm_blocked_home_page_gets_one_fresh_session(monkeypatch):
    calls = []
    monkeypatch.setattr(hm_site, "fresh_session",
                        lambda page, log=print: calls.append(1) or {"status": 403, "title": "", "blocked": True})
    page = EvalPage(CHALLENGE, title="Access Denied")
    b = browser(page)
    b.log = lambda *_: None
    assert b.rewarm(wait_ms=1)["blocked"] is True and calls == [1]
