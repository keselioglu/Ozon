"""
Read-only access to H&M Turkey (www2.hm.com/tr_tr) for the new-products pipeline.

H&M (Akamai) blocks plain HTTP clients and Playwright-launched browsers, so -- like
refresh_hm_stock.py -- this starts a normal Chrome with its own profile and remote
debugging, attaches over CDP, warms up on the home page and fetches pages from inside it.

    with HMBrowser() as hm:
        hits, total_pages = hm.listing("/tr_tr/kadin/urune-gore-satin-al/elbise.html", page=1)
        detail = hm.product("1375249001")

listing() hits (from the category page's __NEXT_DATA__) carry, per colour article:
articleCode, title (Turkish), category (e.g. ladies_dresses_knitted), productColor.colorName,
prices[0].price (TRY), sizes [{name, sizeCode, stock}] -- stock 2 = in stock, 1 = few left,
0 = sold out (H&M's own codes, checked against the availability feed 2026-11-25).

Uses the same Chrome port/profile as refresh_hm_stock.py (02:00), so don't run both at once.
When the warm-up's home page is blocked (HTTP 403 or "Access Denied" title, 2026-12-08), open_home()
starts one fresh session (cookies cleared, refresh_hm_stock.fresh_session()) and logs it; no wait and
no raise, so a still-blocked site only means unreadable sections are skipped and reported (task #341).
HMBrowser keeps that state as `home_state`; `fresh_session()` starts one more fresh session on request.

A page answered with HTTP 403 or 429 (BLOCK_STATUSES) raises HMBlocked (an HMError, with `.status`) after
one request and the normal pause: no retry and no back-off (task #367). 2026-12-09/10 the new-products
job tried each blocked product page 3 times (~18 s) for hours (~5,000 blocked requests), which kept our
IP flagged and got the 02:00 H&M stock job blocked. An aborted fetch (status 0), a page without
__NEXT_DATA__ and other statuses keep their retries; 404 still means "gone" (None).

HMBrowser(lock_wait_s=...) bounds the wait for the H&M Chrome lock (None = hm_chrome_lock.WAIT_S, 90 min).
run_new_products passes the time left before its 2h30m H&M read limit (task #369: on 2026-12-09/10 the
03:00 job ran into its 4 h Task Scheduler limit).

Product pages and H&M's per-session allowance (task #372, Dev Manager #368). Since the afternoon of
2026-12-09 H&M answers 403 once one browser session has read about 42-44 product pages; the new-products
job then sent product 403s for 7-9 hours (1,817 products on 12-09, 1,400+ on 12-10). product() now starts a
new H&M session (renew_session(): refresh_hm_stock.reset_hm_session() clears the cookies and the
www2.hm.com storage, then the home page and SESSION_RENEW_WAIT_MS; a blocked home page gets open_home()'s
single fresh session, no wait loop) every RENEW_EVERY (30) product pages, at most MAX_RENEWALS (20) per
browser. A product page answering 403: when the session had read MIN_SESSION_READS (10)+ pages fine, the
interval shrinks to max(10, int(good x SESSION_BUDGET_SHARE)); then one new session and one retry of that
product. Still 403 -> HMBlocked; PRODUCT_403_STOP (3) such products in a row set product_pages_blocked and
every later product() raises HMBlocked without a request. listing(), open_home() and __enter__ are as before.
"""
import json
import subprocess
import time
import urllib.request

from refresh_hm_stock import (CHROME, HM_HOME, MIN_SESSION_READS, PORT, PROFILE, SESSION_BUDGET_SHARE,
                              SESSION_RENEW_WAIT_MS, fresh_session, one_line, reset_hm_session)

PAUSE = 0.8
HOME_WAIT_MS = 4000   # wait on the home page after the warm-up load
# Task #372: H&M allowed one session 42-44 product pages on 2026-12-09/10
RENEW_EVERY = 30        # product pages per H&M session, then a new session (shrinks once a 403 shows less)
MAX_RENEWALS = 20       # new sessions per browser (one run)
PRODUCT_403_STOP = 3    # products in a row still 403 right after a new session -> no more product pages

JS_FETCH_NEXT = """async (u) => {
  const c = new AbortController(); setTimeout(() => c.abort(), 30000);
  const r = await fetch(u, {credentials: 'include', signal: c.signal});
  if (r.status !== 200) return {status: r.status};
  if (r.redirected && !r.url.includes(u.split('?')[0])) return {status: 404, redirect: r.url};
  const h = await r.text();
  const m = h.match(/<script id="__NEXT_DATA__"[^>]*>([\\s\\S]*?)<\\/script>/);
  return m ? {status: 200, next: m[1]} : {status: 200, error: 'no __NEXT_DATA__'};
}"""


BLOCK_STATUSES = (403, 429)   # H&M is blocking / rate-limiting us: never retried (task #367)


class HMError(RuntimeError):
    pass


class HMBlocked(HMError):
    """H&M answered a page read with a status in BLOCK_STATUSES (task #367). Raised at once (no retry);
    an HMError, so every `except HMError` keeps working. `.status` = the HTTP status."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _home_state(resp, page):
    """What the home-page load gave -> {"status": int|None, "title": str, "blocked": bool}, by the same
    rule as refresh_hm_stock.home_check(): blocked = HTTP 403 or "access denied" in the title; an unknown
    status/title is not blocked. Never raises."""
    status = getattr(resp, "status", None)
    if isinstance(status, bool) or not isinstance(status, int):
        status = None
    try:
        title = " ".join(str(page.title() or "").split())[:80]
    except Exception:
        title = ""
    return {"status": status, "title": title,
            "blocked": status == 403 or "access denied" in title.lower()}


def open_home(page, log=print):
    """Warm up on the H&M home page (task #341; 2026-12-08 04:04: 403 on all 12 listing sections).
    Load the home page and wait HOME_WAIT_MS; if it is blocked, start ONE fresh session
    (refresh_hm_stock.fresh_session(): cookies cleared, home page again). No block wait, no further
    retry, so the 03:00 job never holds the H&M Chrome longer. -> the last load's state (_home_state()).
    A failing first load raises as before (HMBrowser.__enter__ cleans up and re-raises); a block never
    raises: unreadable sections are then skipped and reported as today."""
    resp = page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(HOME_WAIT_MS)
    state = _home_state(resp, page)
    if not state["blocked"]:
        return state
    head = ", ".join(([str(state["status"])] if state["status"] is not None else [])
                     + ([f"title: {state['title']}"] if state["title"] else [])) or "?"
    log(f"H&M: home page blocked ({head}) - fresh session, cookies cleared")
    state = fresh_session(page, log=log)
    if state.get("blocked"):
        log("H&M: still blocked after a fresh session")
    return state


class HMBrowser:
    def __init__(self, pause=PAUSE, lock_wait_s=None, log=print):
        self.pause = pause
        self.lock_wait_s = lock_wait_s   # None = hm_chrome_lock.WAIT_S (task #369: run_new_products bounds it)
        self.log = log                   # product()'s session lines (task #372)
        self._proc = self._pw = self._browser = self.page = None
        self.home_state = None   # open_home()'s / fresh_session()'s / renew_session()'s last home-page state
        # task #372: the current H&M session's product pages (requested / read fine) and its allowance
        self.session_pages = 0
        self.session_good = 0
        self.renew_every = RENEW_EVERY
        self.renewals = 0
        self.blocked_in_row = 0              # products in a row still 403 right after a new session
        self.product_pages_blocked = False   # set at PRODUCT_403_STOP: product() sends no more requests

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        import hm_chrome_lock
        PROFILE.mkdir(exist_ok=True)
        # The 02:00 H&M stock job uses the same Chrome profile/port: wait for it instead of clashing.
        # ChromeBusy (waited too long) propagates; run_new_products reports it like any H&M failure.
        hm_chrome_lock.acquire("hm_site.HMBrowser", wait_s=self.lock_wait_s or hm_chrome_lock.WAIT_S)
        self._locked = True
        self._proc = subprocess.Popen([CHROME, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                                       "--no-first-run", "--no-default-browser-check", "--window-size=1100,800",
                                       "--window-position=40,40", "about:blank"])
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2).close()
                break
            except OSError:
                time.sleep(0.5)
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
            self.page = self._browser.contexts[0].pages[0]
            # one fresh session if the home page is blocked (task #341); kept for the caller (task #367)
            self.home_state = open_home(self.page)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        for step in (lambda: self._browser and self._browser.close(), lambda: self._pw and self._pw.stop()):
            try:
                step()
            except Exception:
                pass
        if self._proc:
            self._proc.terminate()
        if getattr(self, "_locked", False):
            import hm_chrome_lock
            hm_chrome_lock.release()
            self._locked = False
        return False

    def fresh_session(self, log=print):
        """Start a new H&M session (task #367): refresh_hm_stock.fresh_session() clears the cookies and
        loads the home page again. -> its state {"status", "title", "blocked"} (also kept as home_state).
        Never raises (an unexpected error gives an unknown, not-blocked state, as home_check() does)."""
        try:
            state = fresh_session(self.page, log=log)
        except Exception as e:
            log(f"  H&M: fresh session failed: {type(e).__name__}: {one_line(e)}")
            state = None
        if not isinstance(state, dict):
            state = {"status": None, "title": "", "blocked": False}
        self.home_state = state
        self.session_pages = self.session_good = 0   # cookies cleared: a new H&M session (task #372)
        return state

    def renew_session(self, log=None):
        """A new H&M session for product pages (task #372): refresh_hm_stock.reset_hm_session() (cookies
        and www2.hm.com storage cleared over CDP), then the home page and SESSION_RENEW_WAIT_MS there. A
        blocked home page gets the same single fresh_session() as open_home() (no wait loop). Counts a
        renewal and resets the session counters. -> the home-page state (also kept as home_state).
        Never raises: an error is logged on one line and gives an unknown, not-blocked state."""
        log = log or self.log
        self.renewals += 1
        log(f"  H&M: new H&M session after {self.session_pages} product page(s) (renewal {self.renewals})")
        state = None
        try:
            reset_hm_session(self.page, log=log)
            resp = self.page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000)
            self.page.wait_for_timeout(SESSION_RENEW_WAIT_MS)
            state = _home_state(resp, self.page)
            if state["blocked"]:
                head = ", ".join(([str(state["status"])] if state["status"] is not None else [])
                                 + ([f"title: {state['title']}"] if state["title"] else [])) or "?"
                log(f"  H&M: home page blocked ({head}) - fresh session, cookies cleared")
                state = fresh_session(self.page, log=log)
                if isinstance(state, dict) and state.get("blocked"):
                    log("  H&M: still blocked after a fresh session")
        except Exception as e:
            log(f"  H&M: new H&M session failed: {type(e).__name__}: {one_line(e)}")
        if not isinstance(state, dict):
            state = {"status": None, "title": "", "blocked": False}
        self.home_state = state
        self.session_pages = self.session_good = 0
        return state

    def _next(self, url, retries=2):
        last = None
        for attempt in range(retries + 1):
            try:
                r = self.page.evaluate(JS_FETCH_NEXT, url)
            except Exception as e:
                r = {"status": 0, "error": f"{type(e).__name__}: {str(e)[:120]}"}
            time.sleep(self.pause)
            if r.get("status") == 200 and r.get("next"):
                return json.loads(r["next"])
            if r.get("status") == 404:
                return None
            if r.get("status") in BLOCK_STATUSES:
                # task #367: H&M is blocking us -- a retry 2-8 s later only adds blocked requests
                raise HMBlocked(f"{url}: {r}", r.get("status"))
            last = r
            time.sleep(2 + 3 * attempt)
            if r.get("status") == 0 and attempt < retries:
                # an aborted in-page fetch (2026-11-27 03:10) leaves the tab stuck: reload it first
                try:
                    self.page.goto("https://www2.hm.com/tr_tr/index.html", wait_until="domcontentloaded",
                                   timeout=60000)
                    self.page.wait_for_timeout(3000)
                except Exception:
                    pass
        raise HMError(f"{url}: {last}")

    def listing(self, path, page=1):
        """-> (hits, total_pages). Raises HMError if the page can't be read."""
        url = path if page == 1 else f"{path}?page={page}"
        j = self._next(url)
        if j is None:
            return [], 0
        try:
            data = j["props"]["pageProps"]["plpProps"]["productListingSectionProps"]["productListingData"]
        except (KeyError, TypeError):
            raise HMError(f"{url}: no product listing on the page")
        return data.get("hits") or [], int((data.get("pagination") or {}).get("totalPages") or 0)

    def product(self, article):
        """-> {"details": productArticleDetails, "variation": this article's variation} or None if gone.
        Task #372: a new H&M session every renew_every product pages (RENEW_EVERY, at most MAX_RENEWALS);
        a 403 gets one new session and one retry of this product; PRODUCT_403_STOP products in a row still
        403 set product_pages_blocked, after which this raises HMBlocked without a request. A 429 raises
        HMBlocked at once as before (task #367); 404/gone and other errors are unchanged."""
        if self.product_pages_blocked:
            raise HMBlocked("H&M product pages blocked (403) - not read", 403)
        if self.session_pages >= self.renew_every and self.renewals < MAX_RENEWALS:
            self.renew_session()
        url = f"/tr_tr/productpage.{article}.html"
        try:
            j = self._product_page(url)
        except HMBlocked as e:
            if e.status != 403:
                raise
            self._learn_allowance()
            if self.renewals >= MAX_RENEWALS:      # no new session left: this product counts as blocked
                self._product_blocked(renewed=False)
                raise
            self.renew_session()
            try:
                j = self._product_page(url)
            except HMBlocked as e2:
                if e2.status == 403:
                    self._product_blocked(renewed=True)
                raise
        self.blocked_in_row = 0
        self.session_good += 1
        if j is None:
            return None
        try:
            d = j["props"]["pageProps"]["productPageProps"]["aemData"]["productArticleDetails"]
        except (KeyError, TypeError):
            raise HMError(f"product {article}: unexpected page data")
        v = (d.get("variations") or {}).get(article)
        return {"details": d, "variation": v} if v else None

    def _product_page(self, url):
        """One product-page read in the current session (counted in session_pages)."""
        self.session_pages += 1
        return self._next(url)

    def _learn_allowance(self):
        """A 403 after MIN_SESSION_READS+ good product pages in this session: H&M's allowance is about
        session_good, so renew at SESSION_BUDGET_SHARE of it from now on (only ever shrinks)."""
        if self.session_good < MIN_SESSION_READS:
            return
        every = min(self.renew_every, max(MIN_SESSION_READS, int(self.session_good * SESSION_BUDGET_SHARE)))
        if every < self.renew_every:
            self.log(f"  H&M: this session read {self.session_good} product page(s) before H&M answered 403 - "
                     f"a new H&M session every {every} product page(s) from now on")
        self.renew_every = every

    def _product_blocked(self, renewed=True):
        """A product still answering 403 (right after a new session, or with no renewal left)."""
        self.blocked_in_row += 1
        if self.blocked_in_row < PRODUCT_403_STOP or self.product_pages_blocked:
            return
        self.product_pages_blocked = True
        if renewed:
            self.log(f"  H&M: product pages answer 403 even right after a new session ({PRODUCT_403_STOP} "
                     f"products in a row) - no more H&M product pages this run")
        else:
            self.log(f"  H&M: product pages answer 403 and all {MAX_RENEWALS} new sessions are used "
                     f"({PRODUCT_403_STOP} products in a row) - no more H&M product pages this run")
