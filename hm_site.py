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
"""
import json
import subprocess
import time
import urllib.request

from refresh_hm_stock import CHROME, HM_HOME, PORT, PROFILE, fresh_session

PAUSE = 0.8
HOME_WAIT_MS = 4000   # wait on the home page after the warm-up load

JS_FETCH_NEXT = """async (u) => {
  const c = new AbortController(); setTimeout(() => c.abort(), 30000);
  const r = await fetch(u, {credentials: 'include', signal: c.signal});
  if (r.status !== 200) return {status: r.status};
  if (r.redirected && !r.url.includes(u.split('?')[0])) return {status: 404, redirect: r.url};
  const h = await r.text();
  const m = h.match(/<script id="__NEXT_DATA__"[^>]*>([\\s\\S]*?)<\\/script>/);
  return m ? {status: 200, next: m[1]} : {status: 200, error: 'no __NEXT_DATA__'};
}"""


class HMError(RuntimeError):
    pass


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
    def __init__(self, pause=PAUSE):
        self.pause = pause
        self._proc = self._pw = self._browser = self.page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        import hm_chrome_lock
        PROFILE.mkdir(exist_ok=True)
        # The 02:00 H&M stock job uses the same Chrome profile/port: wait for it instead of clashing.
        # ChromeBusy (waited too long) propagates; run_new_products reports it like any H&M failure.
        hm_chrome_lock.acquire("hm_site.HMBrowser")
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
            open_home(self.page)   # one fresh session if the home page is blocked (task #341)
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
        """-> {"details": productArticleDetails, "variation": this article's variation} or None if gone."""
        j = self._next(f"/tr_tr/productpage.{article}.html")
        if j is None:
            return None
        try:
            d = j["props"]["pageProps"]["productPageProps"]["aemData"]["productArticleDetails"]
        except (KeyError, TypeError):
            raise HMError(f"product {article}: unexpected page data")
        v = (d.get("variations") or {}).get(article)
        return {"details": d, "variation": v} if v else None
