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

The H&M rolling stock job (task #401, hm_rolling_stock.py, every 30 min around the clock) must never pop up
over the owner's work: HMBrowser(hidden=True) starts Chrome minimized without taking focus (STARTUPINFO
STARTF_USESHOWWINDOW + SW_SHOWMINNOACTIVE, plus --disable-backgrounding-occluded-windows
--disable-renderer-backgrounding --disable-background-timer-throttling so a minimized window still reads at
full speed) and, after the CDP connect, minimizes the window once more (Browser.getWindowForTarget +
Browser.setWindowBounds windowState "minimized", minimize_window(), never raises). window="offscreen" puts
it at -32000,-32000 instead (SW_SHOWNOACTIVATE). Nothing here ever calls bring_to_front. hidden=False (the
03:00 new-products job, improve_content_hm, hm_inventory) keeps its exact Chrome command line
(chrome_launch()). HMBrowser(fresh_start=True) clears the H&M session (refresh_hm_stock.reset_hm_session:
cookies and www2.hm.com storage) before the warm-up home page, so every rolling run starts a new H&M
session. read_stock(pn, arts) reads one product's stock with refresh_hm_stock.read_product() in the current
session under product()'s rules (renewal every renew_every pages, a "page 403" -> _learn_allowance, one new
session and one retry, PRODUCT_403_STOP -> product_pages_blocked) and never raises: a blocked browser
answers {"error": PRODUCT_PAGES_BLOCKED_ERROR} without a request.

Window "hidden" (task #422, Dev Manager #419, owner 2026-12-17: "Chrome windows opens on top of everything i
want it to work in the background"): the minimized start was not enough, Chrome still showed its window and
took the focus before the CDP minimize. "hidden" is now the default of chrome_launch(True) and
HMBrowser(hidden=True): Chrome starts off the screen (OFFSCREEN_POSITION) without activation
(SW_SHOWMINNOACTIVE), with HIDDEN_FLAGS and --hide-crash-restore-bubble (hidden_chrome.launch_args), and a
hidden_chrome.HiddenWatcher hides its top-level windows (Win32 SW_HIDE, every 0.25 s) from right after the
start until __exit__: no window, no taskbar button, no focus. The browser process pid from CDP
SystemInfo.getProcessInfo is added after the connect (an existing H&M Chrome that took the launch over).
minimize_window() is NOT called in this mode (a CDP minimize shows the window again). __exit__ keeps the
watcher's stats as `window_stats` ({mode, watched, scans, windows_hidden, visible_seen, visible_at_close,
foreground_taken, desktop, desktop_windows, foreground_detail}; None in the other modes) and logs "H&M Chrome: hidden (N window(s) hidden, foreground
taken: no, desktop: private)"). Task #425: Chrome now starts on a private, never-shown Win32 desktop
(hidden_chrome.start_hidden; it still activated its window at startup before the first hide), falling back to
Popen + the watcher with one log line. Headless Chrome is not used: H&M (Akamai) blocks readily, a headless fingerprint is a risk.
"minimized" / "offscreen" and hidden=False keep their exact command lines.
"""
import json
import subprocess
import time
import urllib.request

import hidden_chrome
from hidden_chrome import (HIDDEN_FLAGS, OFFSCREEN_POSITION, STARTF_USESHOWWINDOW, SW_SHOWMINNOACTIVE,
                           SW_SHOWNOACTIVATE)

from refresh_hm_stock import (CHROME, HM_HOME, MIN_SESSION_READS, PORT, PROFILE, SESSION_BUDGET_SHARE,
                              SESSION_RENEW_WAIT_MS, fresh_session, is_hard_block, one_line, read_product,
                              reset_hm_session)

PAUSE = 0.8
HOME_WAIT_MS = 4000   # wait on the home page after the warm-up load
# Task #372: H&M allowed one session 42-44 product pages on 2026-12-09/10
RENEW_EVERY = 30        # product pages per H&M session, then a new session (shrinks once a 403 shows less)
MAX_RENEWALS = 20       # new sessions per browser (one run)
PRODUCT_403_STOP = 3    # products in a row still 403 right after a new session -> no more product pages
PRODUCT_PAGES_BLOCKED_ERROR = "not read: H&M product pages blocked (403)"   # read_stock() once blocked

# Task #401: a hidden Chrome for the every-30-min rolling stock job; task #422: window "hidden" (the default)
# hides Chrome's windows (hidden_chrome). The constants above come from hidden_chrome.
WINDOWS = ("hidden", "minimized", "offscreen")
DEFAULT_WINDOW = "hidden"
PORT_POLL_S = 0.5            # the debug-port poll (0.1 s in window "hidden", so the first hide comes quickly)
PORT_WAIT_S = 30


def chrome_launch(hidden=False, window=DEFAULT_WINDOW):
    """(args, Popen kwargs) of the H&M Chrome. hidden=False: exactly the command line the H&M jobs always
    used (no kwargs). hidden=True: the same profile and port, HIDDEN_FLAGS, and a STARTUPINFO that never
    activates the window: window "hidden" (the default, task #422; an unknown value too) = off the screen,
    SW_SHOWMINNOACTIVE, --hide-crash-restore-bubble (hidden_chrome.launch_args; HMBrowser then hides the
    windows); "minimized" = SW_SHOWMINNOACTIVE at 40,40; "offscreen" = SW_SHOWNOACTIVATE + OFFSCREEN_POSITION."""
    base = [CHROME, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
            "--no-first-run", "--no-default-browser-check"]
    if not hidden:
        return base + ["--window-size=1100,800", "--window-position=40,40", "about:blank"], {}
    if window not in ("minimized", "offscreen"):
        return hidden_chrome.launch_args(base)
    offscreen = window == "offscreen"
    args = base + HIDDEN_FLAGS + ["--window-size=1100,800",
                                  OFFSCREEN_POSITION if offscreen else "--window-position=40,40", "about:blank"]
    kwargs = {}
    info_cls = getattr(subprocess, "STARTUPINFO", None)
    if info_cls is not None:
        info = info_cls()
        info.dwFlags |= STARTF_USESHOWWINDOW
        info.wShowWindow = SW_SHOWNOACTIVATE if offscreen else SW_SHOWMINNOACTIVE
        kwargs["startupinfo"] = info
    return args, kwargs


def minimize_window(page, log=print):
    """Minimizes the Chrome window of `page` over CDP (Browser.getWindowForTarget, then
    Browser.setWindowBounds windowState "minimized"). -> True when done. Never raises (a failure is one
    log line)."""
    cdp = None
    try:
        cdp = page.context.new_cdp_session(page)
        win = cdp.send("Browser.getWindowForTarget")
        cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "minimized"}})
        return True
    except Exception as e:
        log(f"  H&M: could not minimize the Chrome window: {type(e).__name__}: {one_line(e)}")
        return False
    finally:
        if cdp is not None:
            try:
                cdp.detach()
            except Exception:
                pass

# Task #473: 2026-12-24 three H&M listing pages hung about 14 min each inside page.evaluate (Playwright's
# evaluate has no timeout of its own). The whole read (fetch, body, parse) now races a timer: after
# FETCH_GUARD_MS the evaluate answers {status: 0, error: 'timeout'} (no extra request), and _next gives a
# page at most PAGE_LIMIT_S in all (its retries and the tab reload included).
FETCH_GUARD_MS = 35000
PAGE_LIMIT_S = 90
JS_FETCH_NEXT = """async (u) => {
  const work = (async () => {
  const c = new AbortController(); setTimeout(() => c.abort(), 30000);
  const r = await fetch(u, {credentials: 'include', signal: c.signal});
  if (r.status !== 200) return {status: r.status};
  if (r.redirected && !r.url.includes(u.split('?')[0])) return {status: 404, redirect: r.url};
  const h = await r.text();
  const m = h.match(/<script id="__NEXT_DATA__"[^>]*>([\\s\\S]*?)<\\/script>/);
  if (m) return {status: 200, next: m[1]};
  const t = h.match(/<title[^>]*>([\\s\\S]*?)<\\/title>/i);
  return {status: 200, error: 'no __NEXT_DATA__',
          title: t ? t[1].replace(/\\s+/g, ' ').trim().slice(0, 80) : '', size: h.length};
  })();
  const guard = new Promise((res) => setTimeout(() => res({status: 0, error: 'timeout'}), 35000));
  return await Promise.race([work, guard]);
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
    def __init__(self, pause=PAUSE, lock_wait_s=None, log=print, hidden=False, window=DEFAULT_WINDOW,
                 fresh_start=False, renew=True, retry_challenge=True):
        self.pause = pause
        # renew=False (owner 2026-12-16, the slow new-products read): product() never starts a new session
        # itself and never retries a 403; the caller closes the browser and rests instead
        self.renew = bool(renew)
        # retry_challenge=False (task #449, the product details reader): a product page answering 200 without
        # __NEXT_DATA__ (H&M's challenge page) raises at once instead of 2 more requests; the caller re-warms
        # (rewarm()) and retries itself. Status 0, 404 and 403/429 are unchanged.
        self.retry_challenge = bool(retry_challenge)
        self.lock_wait_s = lock_wait_s   # None = hm_chrome_lock.WAIT_S (task #369: run_new_products bounds it)
        self.log = log                   # product()'s session lines (task #372)
        self.hidden = bool(hidden)       # task #401: Chrome minimized / off screen, never activated
        self.window = window if window in WINDOWS else DEFAULT_WINDOW   # task #422: "hidden" by default
        self.fresh_start = bool(fresh_start)   # task #401: a new H&M session before the warm-up
        self._proc = self._pw = self._browser = self.page = None
        self._watcher = None             # task #422: hidden_chrome.HiddenWatcher in window "hidden"
        self._desktop = None             # task #425: hidden_chrome.HiddenDesktop Chrome runs on (or None)
        self._pids = set()               # the Chrome processes whose windows it hides
        self.window_stats = None         # the watcher's stats after __exit__ (None in the other modes)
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
        self._start_chrome()
        poll = 0.1 if self._hiding() else PORT_POLL_S
        for _ in range(int(PORT_WAIT_S / poll)):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2).close()
                break
            except OSError:
                time.sleep(poll)
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
            self.page = self._browser.contexts[0].pages[0]
            if self._hiding():
                self._add_browser_pid()   # task #422: an existing H&M Chrome may have taken the launch over
            elif self.hidden and self.window == "minimized":
                minimize_window(self.page, log=self.log)   # task #401: in case Chrome ignored the show state
            if self.fresh_start:
                reset_hm_session(self.page, log=self.log)  # task #401: every rolling run a new H&M session
            # one fresh session if the home page is blocked (task #341); kept for the caller (task #367)
            self.home_state = open_home(self.page)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _hiding(self):
        return self.hidden and self.window == "hidden"

    def _start_chrome(self, popen=None):
        """Starts the H&M Chrome (chrome_launch(): hidden=False keeps the jobs' exact command line). In window
        "hidden" (task #422) the HiddenWatcher starts on its pid right away."""
        args, kwargs = chrome_launch(self.hidden, self.window)
        if not self._hiding():
            self._proc = (popen or subprocess.Popen)(args, **kwargs)
            return self._proc
        # task #425: on a private, never-shown desktop (fallback: Popen + the hide-watcher, one log line)
        self._proc, self._desktop = hidden_chrome.start_hidden(args, kwargs, popen=popen or subprocess.Popen,
                                                               log=self.log)
        pid = getattr(self._proc, "pid", None)
        if isinstance(pid, int) and not isinstance(pid, bool):
            self._pids.add(pid)
        desk = self._desktop.handle if self._desktop is not None else None
        self._watcher = hidden_chrome.HiddenWatcher(lambda: set(self._pids), desktop=desk).start()
        return self._proc

    def _add_browser_pid(self):
        """Adds the browser process pid from CDP SystemInfo.getProcessInfo (type "browser") to the hidden
        windows' pids. Never raises (a failure is one log line)."""
        cdp = None
        try:
            cdp = self._browser.new_browser_cdp_session()
            info = cdp.send("SystemInfo.getProcessInfo") or {}
            for p in info.get("processInfo") or []:
                if isinstance(p, dict) and p.get("type") == "browser" and isinstance(p.get("id"), int):
                    self._pids.add(p["id"])
        except Exception as e:
            self.log(f"  H&M: could not read the Chrome browser pid: {type(e).__name__}: {one_line(e)}")
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:
                    pass

    def __exit__(self, *exc):
        for step in (lambda: self._browser and self._browser.close(), lambda: self._pw and self._pw.stop()):
            try:
                step()
            except Exception:
                pass
        if self._watcher is not None:
            watcher, self._watcher = self._watcher, None
            self.window_stats = watcher.stop()   # before Chrome ends: its last scan counts what is still shown
            line = hidden_chrome.stats_line(self.window_stats)
            if line:
                self.log(line)
        if self._proc:
            self._proc.terminate()
        if self._desktop is not None:
            desk, self._desktop = self._desktop, None
            desk.close()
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

    def rewarm(self, wait_ms=30000, log=None):
        """Task #449: load the H&M home page again in the same session and wait wait_ms there (H&M's challenge
        page wants the session warmed again). A blocked home page gets open_home()'s single fresh_session().
        -> the home-page state (also kept as home_state). Only called on request; never raises."""
        log = log or self.log
        state = None
        try:
            resp = self.page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000)
            self.page.wait_for_timeout(wait_ms)
            state = _home_state(resp, self.page)
            if state["blocked"]:
                head = ", ".join(([str(state["status"])] if state["status"] is not None else [])
                                 + ([f"title: {state['title']}"] if state["title"] else [])) or "?"
                log(f"  H&M: home page blocked ({head}) - fresh session, cookies cleared")
                state = fresh_session(self.page, log=log)
        except Exception as e:
            log(f"  H&M: re-warm failed: {type(e).__name__}: {one_line(e)}")
        if not isinstance(state, dict):
            state = {"status": None, "title": "", "blocked": False}
        self.home_state = state
        return state

    def _next(self, url, retries=2, retry_challenge=True, limit_s=None):
        """limit_s (task #473, None = PAGE_LIMIT_S): no further try of this page once another evaluate
        (FETCH_GUARD_MS) would end past it; the tab reload is bounded by what is left too."""
        last = None
        limit = PAGE_LIMIT_S if limit_s is None else limit_s
        t0 = time.monotonic()
        for attempt in range(retries + 1):
            if attempt and time.monotonic() - t0 + FETCH_GUARD_MS / 1000 > limit:
                raise HMError(f"{url}: {last} (page given up after {int(time.monotonic() - t0)} s, "
                              f"limit {int(limit)} s)")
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
            if r.get("status") == 200 and not retry_challenge:
                raise HMError(f"{url}: {r}")   # task #449: the caller re-warms and retries itself
            last = r
            time.sleep(2 + 3 * attempt)
            if r.get("status") == 0 and attempt < retries:
                # an aborted in-page fetch (2026-11-27 03:10) leaves the tab stuck: reload it first
                left_ms = int((limit - (time.monotonic() - t0)) * 1000) - FETCH_GUARD_MS
                try:
                    if left_ms <= 1000:
                        raise HMError("no time left for the tab reload")
                    self.page.goto("https://www2.hm.com/tr_tr/index.html", wait_until="domcontentloaded",
                                   timeout=min(60000, left_ms))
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
        if self.renew and self.session_pages >= self.renew_every and self.renewals < MAX_RENEWALS:
            self.renew_session()
        url = f"/tr_tr/productpage.{article}.html"
        try:
            j = self._product_page(url)
        except HMBlocked as e:
            if e.status != 403 or not self.renew:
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
        if getattr(self, "retry_challenge", True):
            return self._next(url)
        return self._next(url, retry_challenge=False)

    def read_stock(self, pn, arts, sleep=time.sleep):
        """One H&M product's stock (task #401: the rolling stock job): refresh_hm_stock.read_product(pn, arts)
        in the current session -> its result ({"sizes", "prices", "avail", "few"} (+ "gone"), or {"error"}).
        product()'s rules (task #372): a new H&M session every renew_every product pages (at most
        MAX_RENEWALS); a "page 403" -> _learn_allowance(), one new session and one retry (no renewal left: no
        retry); still 403 counts toward PRODUCT_403_STOP, which sets product_pages_blocked; from then on it
        answers {"error": PRODUCT_PAGES_BLOCKED_ERROR} without a request. A good read (gone included) resets
        the 403 run. Pauses self.pause after each read. Never raises."""
        if self.product_pages_blocked:
            return {"error": PRODUCT_PAGES_BLOCKED_ERROR}
        try:
            if self.session_pages >= self.renew_every and self.renewals < MAX_RENEWALS:
                self.renew_session()
            res = self._stock_page(pn, arts, sleep)
            if is_hard_block(res):
                self._learn_allowance()
                if self.renewals >= MAX_RENEWALS:      # no new session left: this product counts as blocked
                    self._product_blocked(renewed=False)
                    return res
                self.renew_session()
                res = self._stock_page(pn, arts, sleep)
                if is_hard_block(res):
                    self._product_blocked(renewed=True)
                    return res
            if "error" not in res:
                self.blocked_in_row = 0
                self.session_good += 1
            return res
        except Exception as e:  # read_product never raises; this guards the session steps
            return {"error": f"{type(e).__name__}: {one_line(e)}"}

    def _stock_page(self, pn, arts, sleep):
        """One read_product() in the current session (counted in session_pages), then the pause."""
        self.session_pages += 1
        res = read_product(self.page, pn, list(arts), sleep=sleep)
        sleep(self.pause)
        return res if isinstance(res, dict) else {"error": "no result"}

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
