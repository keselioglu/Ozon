"""Task #372 (Dev Manager #368): the new-products H&M browser renews its H&M session instead of spending
hours on blocked product pages.

Since the afternoon of 2026-12-09 H&M answers 403 once a browser session has read about 42-44 product pages.
The new-products job then requested blocked product pages for 7-9 hours (2026-12-09 14:54-00:15: 1,817
products; 2026-12-10 from 04:08: 1,400+), each tried 3 times in the same flagged session. Now
hm_site.HMBrowser.product():
  - starts a new H&M session (cookies + site storage cleared, home page) every RENEW_EVERY (30) product pages,
    at most MAX_RENEWALS (20) per browser;
  - on a 403: learns a shorter interval when the session had read 10+ pages, starts one new session and
    retries that product once; PRODUCT_403_STOP (3) products in a row still 403 -> product_pages_blocked,
    and every later product() raises HMBlocked without a request.
listing(), open_home() and __enter__ are unchanged.

Offline only: a fake page models H&M's per-session allowance (a session ends when the cookies are cleared),
time.sleep is recorded, no playwright, no Chrome, no H&M request.
"""
import json
import re
import sys
import types

import pytest

import hm_catalog
import hm_site
import refresh_hm_stock as rh
import run_new_products as rnp
from hm_site import HMBlocked, HMError
from ozon_mapping import TYPE_ID_PANTIES

HOME_OK = (200, "H&M | Online Moda, Ev Ürünleri ve Fazlası | H&M TR")
DENIED = (403, "Access Denied")
PRODUCT_RE = re.compile(r"productpage\.(\d+)\.html")


class Resp:
    def __init__(self, status):
        self.status = status


class CDP:
    def __init__(self, page):
        self.page = page

    def send(self, method, params=None):
        self.page.calls.append(("cdp", method))
        if method == "Network.clearBrowserCookies":
            self.page.new_session()

    def detach(self):
        self.page.calls.append(("detach",))


class Context:
    def __init__(self, page):
        self.page = page

    def new_cdp_session(self, page):
        assert page is self.page
        if self.page.cdp_error is not None:
            raise self.page.cdp_error
        return CDP(self.page)

    def clear_cookies(self):
        self.page.calls.append(("clear_cookies",))
        self.page.new_session()


class SessionPage:
    """H&M stand-in. Each session (cookies cleared = a new one) allows `allowed` product pages, then every
    product page answers 403 until the next session; allowed=None: no limit, 0: every product page 403.
    used_at_start: product pages the profile's current session already used (a stale flagged cookie).
    product_status: {article: status} answered instead (e.g. 404, 429). Listing pages answer
    listing_status (200 -> `hits` hits, `pages` pages). home(k) -> (status, title) for the k-th home load."""

    def __init__(self, allowed=43, used_at_start=0, listing_status=200, hits=36, pages=3, home=None,
                 product_status=None, goto_error=None, cdp_error=None):
        self.allowed, self.used = allowed, used_at_start
        self.listing_status, self.hits, self.pages = listing_status, hits, pages
        self.home = home or (lambda k: HOME_OK)
        self.product_status = product_status or {}
        self.goto_error, self.cdp_error = goto_error, cdp_error
        self.context = Context(self)
        self.calls = []
        self.sessions = 1
        self.home_loads = 0
        self._title = ""

    def new_session(self):
        self.sessions += 1
        self.used = 0

    # --- what HMBrowser calls ---
    def evaluate(self, js, url):
        assert js is hm_site.JS_FETCH_NEXT
        m = PRODUCT_RE.search(url)
        if not m:
            self.calls.append(("listing", url))
            if self.listing_status != 200:
                return {"status": self.listing_status}
            n = int(url.split("?page=")[1]) if "?page=" in url else 1
            hits = [{"article": f"13{n:03d}{i:05d}"} for i in range(self.hits)]
            data = {"props": {"pageProps": {"plpProps": {"productListingSectionProps": {"productListingData": {
                "hits": hits, "pagination": {"totalPages": self.pages}}}}}}}
            return {"status": 200, "next": json.dumps(data)}
        article = m.group(1)
        if article in self.product_status:
            self.calls.append(("product", article, self.product_status[article]))
            return {"status": self.product_status[article]}
        if self.allowed is not None and self.used >= self.allowed:
            self.calls.append(("product", article, 403))
            return {"status": 403}
        self.used += 1
        self.calls.append(("product", article, 200))
        details = {"variations": {article: {"articleCode": article}}}
        data = {"props": {"pageProps": {"productPageProps": {"aemData": {"productArticleDetails": details}}}}}
        return {"status": 200, "next": json.dumps(data)}

    def goto(self, url, wait_until=None, timeout=None):
        assert (url, wait_until, timeout) == (rh.HM_HOME, "domcontentloaded", 60000)
        k = self.home_loads
        self.home_loads += 1
        self.calls.append(("goto", k))
        if self.goto_error is not None:
            raise self.goto_error
        status, self._title = self.home(k)
        return Resp(status)

    def title(self):
        return self._title

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    # --- what the tests look at ---
    def product_requests(self, status=None):
        return [c for c in self.calls if c[0] == "product" and (status is None or c[2] == status)]

    @property
    def renewal_clears(self):
        return sum(1 for c in self.calls if c == ("cdp", "Network.clearBrowserCookies"))

    @property
    def waits(self):
        return [c[1] for c in self.calls if c[0] == "wait"]


@pytest.fixture
def slept(monkeypatch):
    rec = []
    monkeypatch.setattr(hm_site.time, "sleep", rec.append)
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)

    def no_chrome(*_a, **_k):
        raise AssertionError("Chrome started in an offline test")
    monkeypatch.setattr(hm_site.subprocess, "Popen", no_chrome)
    return rec


def browser(page):
    logs = []
    b = hm_site.HMBrowser(pause=0.8, log=logs.append)
    b.page = page
    b.home_state = {"status": 200, "title": "H&M", "blocked": False}
    return b, logs


def articles(n, start=0):
    return [f"{1300000001 + i:010d}" for i in range(start, start + n)]


def read_all(b, arts):
    """product() for each article -> (results, errors)."""
    results, errors = [], []
    for a in arts:
        try:
            results.append(b.product(a))
        except HMError as e:
            errors.append(e)
    return results, errors


def renewal_lines(logs):
    return [m for m in logs if "new H&M session after" in m]


# --- constants ---------------------------------------------------------------------------------------

def test_constants_and_shared_values():
    assert hm_site.RENEW_EVERY == 30
    assert hm_site.MAX_RENEWALS == 20
    assert hm_site.PRODUCT_403_STOP == 3
    assert hm_site.MIN_SESSION_READS is rh.MIN_SESSION_READS == 10
    assert hm_site.SESSION_BUDGET_SHARE is rh.SESSION_BUDGET_SHARE
    assert hm_site.SESSION_RENEW_WAIT_MS == rh.SESSION_RENEW_WAIT_MS
    assert hm_site.reset_hm_session is rh.reset_hm_session


def test_new_browser_counters():
    b = hm_site.HMBrowser()
    assert (b.session_pages, b.session_good, b.renew_every, b.renewals, b.blocked_in_row,
            b.product_pages_blocked) == (0, 0, 30, 0, 0, False)
    assert b.log is print


# --- (a) 43 pages allowed per session: a new session every 30, never a 403 ---------------------------------

def test_43_allowed_100_products_renewals_every_30_no_403(slept):
    page = SessionPage(allowed=43)
    b, logs = browser(page)
    results, errors = read_all(b, articles(100))
    assert errors == []
    assert all(r and r["variation"] for r in results) and len(results) == 100
    assert page.product_requests(403) == []
    assert len(page.product_requests()) == 100            # no retry: one request per product
    assert b.renewals == 3 and page.renewal_clears == 3
    assert renewal_lines(logs) == [f"  H&M: new H&M session after 30 product page(s) (renewal {k})"
                                   for k in (1, 2, 3)]
    # the renewal comes right before products 31, 61 and 91
    seq = [c for c in page.calls if c[0] in ("product", "cdp") and c[:2] != ("cdp", "Storage.clearDataForOrigin")]
    idx = [i for i, c in enumerate(seq) if c[0] == "cdp"]
    assert [sum(1 for c in seq[:i] if c[0] == "product") for i in idx] == [30, 60, 90]
    # each renewal: clear cookies + site storage, home page, SESSION_RENEW_WAIT_MS
    assert ("cdp", "Storage.clearDataForOrigin") in page.calls
    assert page.waits == [rh.SESSION_RENEW_WAIT_MS] * 3
    assert b.renew_every == 30 and b.session_pages == 10 and b.blocked_in_row == 0
    # no in-session 403 retries: only the normal pause, no 2 s / 5 s back-off
    assert set(slept) == {0.8} and len(slept) == 100
    assert not b.product_pages_blocked


def test_hm_candidates_over_the_real_browser_43_allowed(slept, monkeypatch):
    logs = _hm_candidates_setup(monkeypatch, need=40)          # goal 60 offers -> 60 products
    page = SessionPage(allowed=43)
    b, b_logs = browser(page)
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, b)
    assert len(out["Underwear"]) == 60
    assert page.product_requests(403) == []
    assert report["hm_blocked_reads"] == 0
    assert "hm_blocked" not in report and "hm_stopped" not in report
    assert not any("unreadable" in m for m in logs)
    assert len(renewal_lines(b_logs)) == 1                    # before product 31 (60 = 2 x 30)


# --- (b) 20 allowed: the first 403 teaches a shorter interval -------------------------------------------

def test_20_allowed_first_403_renewal_and_retry_ok_then_every_14(slept):
    page = SessionPage(allowed=20)
    b, logs = browser(page)
    results, errors = read_all(b, articles(100))
    assert errors == [] and all(results)
    assert len(page.product_requests(403)) == 1               # product 21, once
    assert page.product_requests()[20][1:] == (articles(1, 20)[0], 403)
    assert page.product_requests()[21][1:] == (articles(1, 20)[0], 200)   # the same product, retried
    assert b.renew_every == 14                                # max(10, int(20 * 0.7))
    assert ("  H&M: this session read 20 product page(s) before H&M answered 403 - a new H&M session every "
            "14 product page(s) from now on") in logs
    assert renewal_lines(logs)[0] == "  H&M: new H&M session after 21 product page(s) (renewal 1)"
    # products 21-100 (80) in sessions of 14 -> 5 more renewals
    assert b.renewals == 6
    assert all(m.startswith("  H&M: new H&M session after 14 product page(s)") for m in renewal_lines(logs)[1:])
    assert 2 not in slept and 5 not in slept
    assert b.blocked_in_row == 0 and not b.product_pages_blocked


def test_a_403_before_10_good_pages_learns_nothing(slept):
    page = SessionPage(allowed=5)
    b, logs = browser(page)
    _results, errors = read_all(b, articles(12))
    assert errors == []
    assert b.renew_every == 30                                # 5 good pages < MIN_SESSION_READS
    assert not any("this session read" in m for m in logs)


def test_interval_only_shrinks(slept):
    page = SessionPage(allowed=20)
    b, _logs = browser(page)
    read_all(b, articles(25))
    assert b.renew_every == 14
    page.allowed = 43                                         # a later, longer session never widens it
    read_all(b, articles(60, 25))
    assert b.renew_every == 14


# --- (c) a permanent 403: at most 6 product-page requests, then no more ---------------------------------

def test_permanent_403_blocks_product_pages_after_3_products(slept):
    page = SessionPage(allowed=0)
    b, logs = browser(page)
    _results, errors = read_all(b, articles(3))
    assert len(errors) == 3 and all(isinstance(e, HMBlocked) and e.status == 403 for e in errors)
    assert len(page.product_requests()) == 6                  # each product: once, new session, once more
    assert b.product_pages_blocked and b.blocked_in_row == 3 and b.renewals == 3
    stop = ("  H&M: product pages answer 403 even right after a new session (3 products in a row) - no more "
            "H&M product pages this run")
    assert logs.count(stop) == 1
    # later product() calls: HMBlocked at once, no request, no renewal, no sleep
    calls, sleeps = len(page.calls), len(slept)
    for a in articles(5, 3):
        with pytest.raises(HMBlocked) as ei:
            b.product(a)
        assert str(ei.value) == "H&M product pages blocked (403) - not read"
        assert ei.value.status == 403
    assert len(page.calls) == calls and len(slept) == sleeps
    assert logs.count(stop) == 1
    assert 2 not in slept and 5 not in slept


def test_permanent_403_through_hm_candidates(slept, monkeypatch):
    logs = _hm_candidates_setup(monkeypatch, need=1000)
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Underwear", ["sec-a", "sec-b", "sec-c"])
    page = SessionPage(allowed=0)
    b, b_logs = browser(page)
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, b)
    assert len(page.product_requests()) == 6
    assert [c for c in page.calls if c[0] == "listing"] == [("listing", "/tr_tr/kadin/urune-gore-satin-al/sec-a.html")]
    assert report["hm_blocked"] == rnp.HM_PRODUCT_PAGES_BLOCKED
    assert report["hm_skips"]["product pages blocked (403)"] == 1
    assert report["hm_blocked_reads"] == 3 and "hm_stopped" not in report
    assert out["Underwear"] == []
    stop = "  ! H&M product pages blocked (403): H&M part stopped, 0 product(s) found before the block"
    assert logs.count(stop) == 1
    assert sum(1 for m in logs if "unreadable" in m and "{'status': 403}" in m) == 3
    assert logs[-1] == "  H&M Underwear: 0 product(s) (~0 offer(s))"


def test_a_good_product_resets_the_run_of_blocked_products(slept):
    page = SessionPage(allowed=None)
    arts = articles(6)
    for a in arts[:2] + arts[3:5]:
        page.product_status[a] = 403                          # always 403, also after a new session
    b, _logs = browser(page)
    _results, errors = read_all(b, arts)
    assert len(errors) == 4
    assert not b.product_pages_blocked and b.blocked_in_row == 0


# --- (d) listing() is unaffected ------------------------------------------------------------------------

def test_listing_non_200_retried_as_before(slept):
    page = SessionPage(listing_status=503)
    b, logs = browser(page)
    with pytest.raises(HMError) as ei:
        b.listing("/tr_tr/kadin/urune-gore-satin-al/ust.html", 2)
    assert not isinstance(ei.value, HMBlocked)
    assert len([c for c in page.calls if c[0] == "listing"]) == 3
    assert slept == [0.8, 2, 0.8, 5, 0.8, 8]
    assert b.renewals == 0 and page.renewal_clears == 0 and logs == []


def test_listing_403_is_one_request_and_no_renewal(slept):
    page = SessionPage(listing_status=403)
    b, logs = browser(page)
    b.session_pages = 29
    with pytest.raises(HMBlocked) as ei:
        b.listing("/tr_tr/kadin/urune-gore-satin-al/ust.html")
    assert ei.value.status == 403
    assert page.calls == [("listing", "/tr_tr/kadin/urune-gore-satin-al/ust.html")]
    assert slept == [0.8]
    assert (b.renewals, b.session_pages, b.blocked_in_row, b.product_pages_blocked) == (0, 29, 0, False)
    assert logs == []


def test_listing_pages_do_not_count_and_still_work_after_product_pages_are_blocked(slept):
    page = SessionPage(allowed=0)
    b, _logs = browser(page)
    hits, total = b.listing("/tr_tr/kadin/urune-gore-satin-al/ust.html")
    assert len(hits) == 36 and total == 3 and b.session_pages == 0
    read_all(b, articles(3))
    assert b.product_pages_blocked
    hits, total = b.listing("/tr_tr/kadin/urune-gore-satin-al/ust.html", 2)
    assert len(hits) == 36 and page.calls[-1] == ("listing", "/tr_tr/kadin/urune-gore-satin-al/ust.html?page=2")


# --- (e) a stale flagged cookie at the start ------------------------------------------------------------

def test_stale_flagged_cookie_first_product_403_the_renewal_lifts_it(slept):
    page = SessionPage(allowed=43, used_at_start=43)          # the 02:00 job's session, used up
    b, logs = browser(page)
    first = b.product(articles(1)[0])
    assert first and first["variation"]
    assert [c[2] for c in page.product_requests()] == [403, 200]
    assert renewal_lines(logs) == ["  H&M: new H&M session after 1 product page(s) (renewal 1)"]
    assert b.renew_every == 30 and b.blocked_in_row == 0 and b.session_pages == 1 and b.session_good == 1
    results, errors = read_all(b, articles(40, 1))
    assert errors == [] and all(results)
    assert page.product_requests(403) == [page.product_requests()[0]]
    assert b.renewals == 2                                    # the second one after 30 pages of the new session


# --- other answers ----------------------------------------------------------------------------------------

def test_429_raises_at_once_without_a_renewal(slept):
    page = SessionPage()
    a = articles(1)[0]
    page.product_status[a] = 429
    b, logs = browser(page)
    with pytest.raises(HMBlocked) as ei:
        b.product(a)
    assert ei.value.status == 429
    assert len(page.product_requests()) == 1 and b.renewals == 0 and b.blocked_in_row == 0
    assert slept == [0.8] and logs == []


def test_404_gone_is_an_answered_page(slept):
    page = SessionPage()
    a = articles(1)[0]
    page.product_status[a] = 404
    b, _logs = browser(page)
    b.blocked_in_row = 2
    assert b.product(a) is None
    assert b.blocked_in_row == 0 and b.session_pages == 1 and b.session_good == 1


def test_unexpected_page_data_still_raises(slept):
    page = SessionPage()
    page.evaluate = lambda js, url: {"status": 200, "next": json.dumps({"props": {}})}
    b, _logs = browser(page)
    with pytest.raises(HMError) as ei:
        b.product("1300000001")
    assert str(ei.value) == "product 1300000001: unexpected page data"
    assert not isinstance(ei.value, HMBlocked)


def test_renewals_capped_then_403s_stop_product_pages(slept):
    page = SessionPage(allowed=43)
    b, logs = browser(page)
    results, errors = read_all(b, articles(650))
    assert b.renewals == hm_site.MAX_RENEWALS == 20
    # 20 renewals cover products 1-600; the 21st session reads 43 more, then 3 products 403 -> stop
    assert sum(1 for r in results if r) == 643
    assert len(errors) == 7 and b.product_pages_blocked
    assert len(page.product_requests(403)) == 3               # no renewal left: no retry
    assert ("  H&M: product pages answer 403 and all 20 new sessions are used (3 products in a row) - no more "
            "H&M product pages this run") in logs


# --- renew_session --------------------------------------------------------------------------------------

def test_renew_session_blocked_home_page_one_fresh_session_no_wait_loop(slept):
    page = SessionPage(home=lambda k: DENIED)
    b, logs = browser(page)
    b.session_pages, b.session_good = 30, 30
    state = b.renew_session()
    assert state == {"status": 403, "title": "Access Denied", "blocked": True} == b.home_state
    assert page.home_loads == 2
    assert page.waits == [rh.SESSION_RENEW_WAIT_MS, rh.REWARM_WAIT_MS]
    assert rh.BLOCK_PROBE_WAIT_MS not in page.waits
    assert ("clear_cookies",) in page.calls
    assert logs == ["  H&M: new H&M session after 30 product page(s) (renewal 1)",
                    "  H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared",
                    "  H&M: still blocked after a fresh session"]
    assert (b.session_pages, b.session_good, b.renewals) == (0, 0, 1)


def test_renew_session_blocked_then_fine(slept):
    page = SessionPage(home=lambda k: DENIED if k == 0 else HOME_OK)
    b, logs = browser(page)
    state = b.renew_session()
    assert state["blocked"] is False and page.home_loads == 2
    assert "  H&M: still blocked after a fresh session" not in logs


def test_renew_session_never_raises(slept):
    page = SessionPage(goto_error=TimeoutError("Timeout 60000ms exceeded\n=== logs ==="),
                       cdp_error=RuntimeError("CDP closed"))
    b, logs = browser(page)
    b.session_pages = 30
    state = b.renew_session()
    assert state == {"status": None, "title": "", "blocked": False}
    assert logs == ["  H&M: new H&M session after 30 product page(s) (renewal 1)",
                    "  H&M: clearing the H&M session failed: RuntimeError: CDP closed",
                    "  H&M: new H&M session failed: TimeoutError: Timeout 60000ms exceeded"]   # one line
    assert b.session_pages == 0 and b.renewals == 1


def test_renew_session_uses_the_given_log(slept):
    page = SessionPage()
    b, logs = browser(page)
    other = []
    b.renew_session(log=other.append)
    assert logs == [] and other == ["  H&M: new H&M session after 0 product page(s) (renewal 1)"]


def test_browser_fresh_session_starts_a_new_session_count(monkeypatch):
    monkeypatch.setattr(hm_site, "fresh_session", lambda page, log=print: {"status": 200, "title": "H&M",
                                                                            "blocked": False})
    b, _logs = browser(object())
    b.session_pages, b.session_good = 25, 25
    b.fresh_session(log=lambda m: None)
    assert (b.session_pages, b.session_good, b.renewals) == (0, 0, 0)


def test_next_unchanged_by_this_task():
    import inspect
    src = inspect.getsource(hm_site.HMBrowser._next)
    assert "renew" not in src and "session_pages" not in src
    assert "self._next(url)" in inspect.getsource(hm_site.HMBrowser.listing)


# --- helpers ----------------------------------------------------------------------------------------------

def _hm_candidates_setup(monkeypatch, need):
    monkeypatch.setitem(sys.modules, "hm_inventory", types.SimpleNamespace(live_hm_articles=lambda: set()))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"],
                                                                 "type_id": TYPE_ID_PANTIES, "price_try": 100})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: None)
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1])
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: need * 1.5)
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    logs = []
    monkeypatch.setattr(rnp, "log", lambda msg="": logs.append(msg))
    return logs


# --- task #370: hm_reads and the Done line over the real browser -------------------------------------------

def test_370_permanent_403_hm_reads_and_the_done_line(slept, monkeypatch):
    """Task #372's stop over the real HMBrowser: 3 products, 6 product-page requests, 3 new sessions."""
    _hm_candidates_setup(monkeypatch, need=1000)
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Underwear", ["sec-a", "sec-b", "sec-c"])
    page = SessionPage(allowed=0)
    b, _b_logs = browser(page)
    report = {"hm_found": {}}
    rnp.hm_candidates(["Underwear"], {}, {}, report, b)
    assert len(page.product_requests()) == 6
    assert report["hm_blocked"] == rnp.HM_PRODUCT_PAGES_BLOCKED and "hm_stopped" not in report
    assert report["hm_reads"] == {"product_reads": 3, "failed": 3, "failed_403": 3, "session_resets": 3}
    line = rnp.done_line(dict(report, date="2026-12-11", state="completed", created={}, failed={}))
    assert "; H&M stopped early (blocked: H&M answered 403)" in line
    assert line == ("Done. New products 2026-12-11: completed, created 0 offer(s), not imported 0; "
                    "H&M stopped early (blocked: H&M answered 403).")


def test_370_renewals_before_the_reads_are_not_counted(slept, monkeypatch):
    _hm_candidates_setup(monkeypatch, need=1000)
    page = SessionPage(allowed=0)
    b, _b_logs = browser(page)
    b.renewals = 2                                            # e.g. used before hm_candidates started
    report = {"hm_found": {}}
    rnp.hm_candidates(["Underwear"], {}, {}, report, b)
    assert b.renewals == 5
    assert report["hm_reads"]["session_resets"] == 3


def test_370_43_allowed_one_renewal_no_stop_in_the_done_line(slept, monkeypatch):
    _hm_candidates_setup(monkeypatch, need=40)                # goal 60 offers -> 60 products
    page = SessionPage(allowed=43)
    b, _b_logs = browser(page)
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, b)
    assert len(out["Underwear"]) == 60
    assert report["hm_reads"] == {"product_reads": 60, "failed": 0, "failed_403": 0, "session_resets": 1}
    line = rnp.done_line(dict(report, date="2026-12-11", state="completed", created={"H&M/Underwear": 60},
                              failed={}))
    assert "H&M stopped early" not in line
    assert line == "Done. New products 2026-12-11: completed, created 60 offer(s), not imported 0."
