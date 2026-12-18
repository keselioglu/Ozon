"""Task #401: the H&M stock check every 30 min must never pop up over the owner's work.

hm_site.HMBrowser(hidden=True) starts Chrome minimized without activation (STARTUPINFO STARTF_USESHOWWINDOW +
SW_SHOWMINNOACTIVE, the anti-throttling flags), minimizes the window again over CDP after the connect, and with
fresh_start=True clears the H&M session before the warm-up. hidden=False (the 03:00 new products,
improve_content_hm, hm_inventory) keeps its exact command line. HMBrowser.read_stock() reads one product's
stock with refresh_hm_stock.read_product() under product()'s #372 session rules.

Task #422 (Dev Manager #419, owner 2026-12-17: "Chrome windows opens on top of everything"): window "hidden" is
now the default of chrome_launch(True) and HMBrowser(hidden=True): off the screen, SW_SHOWMINNOACTIVE,
--hide-crash-restore-bubble, and hidden_chrome.HiddenWatcher hides the Chrome windows (a fake Win32 api here);
no CDP minimize. "minimized" / "offscreen" and hidden=False keep their exact command lines.

Offline only: Chrome is never started (subprocess.Popen is faked), playwright is a fake module, the H&M
page is a stand-in, sleeps are recorded."""
import subprocess
import sys
import types

import pytest

import hidden_chrome
import hm_site
import refresh_hm_stock as rh

OLD_ARGS = [rh.CHROME, f"--remote-debugging-port={rh.PORT}", f"--user-data-dir={rh.PROFILE}", "--no-first-run",
            "--no-default-browser-check", "--window-size=1100,800", "--window-position=40,40", "about:blank"]


# --- the Chrome command line ------------------------------------------------------------------------------

def test_hidden_false_keeps_the_exact_command_line():
    args, kwargs = hm_site.chrome_launch(False)
    assert args == OLD_ARGS and kwargs == {}


FLAGS = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
         "--disable-background-timer-throttling"]
MINIMIZED_ARGS = OLD_ARGS[:5] + FLAGS + ["--window-size=1100,800", "--window-position=40,40", "about:blank"]
OFFSCREEN_ARGS = OLD_ARGS[:5] + FLAGS + ["--window-size=1100,800", "--window-position=-32000,-32000", "about:blank"]
HIDDEN_ARGS = OLD_ARGS[:5] + FLAGS + ["--hide-crash-restore-bubble", "--window-size=1100,800",
                                      "--window-position=-32000,-32000", "about:blank"]


@pytest.mark.skipif(not hasattr(subprocess, "STARTUPINFO"), reason="Windows only")
def test_minimized_and_offscreen_keep_their_exact_command_lines():
    args, kwargs = hm_site.chrome_launch(True, "minimized")
    assert args == MINIMIZED_ARGS
    info = kwargs["startupinfo"]
    assert info.dwFlags & hm_site.STARTF_USESHOWWINDOW and info.wShowWindow == hm_site.SW_SHOWMINNOACTIVE == 7
    args, kwargs = hm_site.chrome_launch(True, "offscreen")
    assert args == OFFSCREEN_ARGS
    assert kwargs["startupinfo"].wShowWindow == hm_site.SW_SHOWNOACTIVATE == 4


@pytest.mark.skipif(not hasattr(subprocess, "STARTUPINFO"), reason="Windows only")
def test_hidden_is_the_default_off_screen_without_activation():
    for args, kwargs in (hm_site.chrome_launch(True), hm_site.chrome_launch(True, "hidden"),
                         hm_site.chrome_launch(True, "maximized")):       # an unknown value -> "hidden"
        assert args == HIDDEN_ARGS
        info = kwargs["startupinfo"]
        assert info.dwFlags & hm_site.STARTF_USESHOWWINDOW and info.wShowWindow == hm_site.SW_SHOWMINNOACTIVE
    assert hm_site.HMBrowser(hidden=True).window == "hidden" == hm_site.HMBrowser().window
    assert hm_site.HMBrowser(hidden=True, window="bogus").window == "hidden"
    assert hm_site.chrome_launch(False) == (OLD_ARGS, {})


# --- __enter__ with a fake Chrome / playwright -------------------------------------------------------------

class Resp:
    def __init__(self, status):
        self.status = status


class CDP:
    def __init__(self, page):
        self.page = page

    def send(self, method, params=None):
        self.page.calls.append(("cdp", method, params))
        if self.page.cdp_error:
            raise self.page.cdp_error
        if method == "Browser.getWindowForTarget":
            return {"windowId": 7, "bounds": {}}
        if method == "Network.clearBrowserCookies":
            self.page.session += 1
            self.page.used = 0
        return {}

    def detach(self):
        self.page.calls.append(("detach",))


class Context:
    def __init__(self, page):
        self.page = page

    def new_cdp_session(self, page):
        return CDP(self.page)

    def clear_cookies(self):
        self.page.calls.append(("clear_cookies",))
        self.page.session += 1
        self.page.used = 0


class Page:
    """H&M stand-in for read_product(): each session allows `allowed` product pages, then 403."""

    def __init__(self, allowed=None, cdp_error=None, gone=()):
        self.calls = []
        self.allowed = allowed
        self.used = 0
        self.session = 0
        self.cdp_error = cdp_error
        self.gone = set(gone)
        self.context = Context(self)

    def goto(self, url, **k):
        self.calls.append(("goto", url))
        return Resp(200)

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    def title(self):
        return "H&M"

    def bring_to_front(self):
        raise AssertionError("never bring the H&M Chrome to the front")

    def evaluate(self, script, arg):
        if script == rh.JS_PAGE:
            self.calls.append(("page", arg))
            if self.allowed is not None and self.used >= self.allowed:
                return {"status": 403}
            self.used += 1
            if arg[:7] in self.gone:
                return {"status": 404}
            return {"status": 200, "variations": {arg: [["c1", "S"], ["c2", "M"]]}, "prices": {arg: 99.9}}
        if script == rh.JS_AVAIL:
            self.calls.append(("avail", arg))
            if arg in self.gone:
                return {"status": 404, "body": None}
            return {"status": 200, "body": {"availability": ["c1"], "fewPieceLeft": []}}
        raise AssertionError(script[:40])


def _fake_env(monkeypatch, tmp_path, page):
    rec = {"popen": [], "acquired": [], "released": 0}

    class Browser:
        contexts = [types.SimpleNamespace(pages=[page])]

        def close(self):
            pass

    class PW:
        chromium = types.SimpleNamespace(connect_over_cdp=lambda url: Browser())

        def stop(self):
            pass

    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = lambda: types.SimpleNamespace(start=lambda: PW())
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)

    class Proc:
        def terminate(self):
            pass

    def popen(args, **kwargs):
        rec["popen"].append((list(args), kwargs))
        return Proc()
    monkeypatch.setattr(hm_site.subprocess, "Popen", popen)
    monkeypatch.setattr(hm_site.urllib.request, "urlopen", lambda *a, **k: types.SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(hm_site, "PROFILE", tmp_path / "hm_chrome_profile")
    import hm_chrome_lock
    monkeypatch.setattr(hm_chrome_lock, "acquire", lambda *a, **k: rec["acquired"].append(k.get("wait_s")))
    monkeypatch.setattr(hm_chrome_lock, "release", lambda *a, **k: rec.__setitem__("released", rec["released"] + 1))
    return rec


def test_minimized_browser_minimizes_and_starts_a_new_session(monkeypatch, tmp_path):
    page = Page()
    rec = _fake_env(monkeypatch, tmp_path, page)
    lines = []
    with hm_site.HMBrowser(hidden=True, window="minimized", lock_wait_s=60, fresh_start=True,
                           log=lines.append) as hm:
        assert hm.page is page
    (args, kwargs), = rec["popen"]
    assert "--disable-background-timer-throttling" in args
    if hasattr(subprocess, "STARTUPINFO"):
        assert kwargs["startupinfo"].wShowWindow == hm_site.SW_SHOWMINNOACTIVE
    assert rec["acquired"] == [60] and rec["released"] == 1
    cdp = [c[1] for c in page.calls if c[0] == "cdp"]
    assert cdp[:2] == ["Browser.getWindowForTarget", "Browser.setWindowBounds"]
    bounds = next(c[2] for c in page.calls if c[0] == "cdp" and c[1] == "Browser.setWindowBounds")
    assert bounds == {"windowId": 7, "bounds": {"windowState": "minimized"}}
    # the new H&M session comes before the warm-up home page
    first_goto = next(i for i, c in enumerate(page.calls) if c[0] == "goto")
    clear = next(i for i, c in enumerate(page.calls) if c[0] == "cdp" and c[1] == "Network.clearBrowserCookies")
    assert clear < first_goto
    assert lines == [] and hm.window_stats is None                       # no watcher in this mode


def test_visible_browser_keeps_its_command_line_and_no_cdp(monkeypatch, tmp_path):
    page = Page()
    rec = _fake_env(monkeypatch, tmp_path, page)
    monkeypatch.setattr(hm_site, "PROFILE", rh.PROFILE)   # the same profile path as the old command line
    with hm_site.HMBrowser():
        pass
    assert rec["popen"] == [(OLD_ARGS, {})]
    assert not any(c[0] == "cdp" for c in page.calls)


def test_offscreen_browser_is_not_minimized(monkeypatch, tmp_path):
    page = Page()
    rec = _fake_env(monkeypatch, tmp_path, page)
    with hm_site.HMBrowser(hidden=True, window="offscreen"):
        pass
    assert "--window-position=-32000,-32000" in rec["popen"][0][0]
    assert not any(c[0] == "cdp" and c[1] == "Browser.setWindowBounds" for c in page.calls)


def test_minimize_window_never_raises():
    lines = []
    page = Page(cdp_error=RuntimeError("Browser.getWindowForTarget\nwasn't found"))
    assert hm_site.minimize_window(page, log=lines.append) is False
    assert lines == ["  H&M: could not minimize the Chrome window: RuntimeError: Browser.getWindowForTarget"]
    assert ("detach",) in page.calls


# --- read_stock: refresh_hm_stock.read_product() under the #372 session rules ------------------------------

def _browser(page, **kw):
    hm = hm_site.HMBrowser(log=kw.pop("log", lambda *_: None), **kw)
    hm.page = page
    return hm


def test_read_stock_reads_and_renews_every_renew_every_pages():
    page = Page()
    sleeps = []
    hm = _browser(page)
    hm.renew_every = 3
    results = [hm.read_stock(f"{1000000 + i}", [f"{1000000 + i}001"], sleep=sleeps.append) for i in range(7)]
    assert all("error" not in r for r in results)
    assert results[0]["sizes"] == {"1000000001": {"S": "c1", "M": "c2"}} and results[0]["avail"] == {"c1"}
    assert hm.renewals == 2 and hm.session_pages == 1                  # renewed before reads 4 and 7
    assert sleeps.count(hm_site.PAUSE) == 7


def test_read_stock_403_learns_renews_and_retries_once():
    page = Page(allowed=12)
    lines = []
    hm = _browser(page, log=lines.append)
    for i in range(12):
        assert "error" not in hm.read_stock(f"{2000000 + i}", [f"{2000000 + i}001"], sleep=lambda s: None)
    res = hm.read_stock("2999999", ["2999999001"], sleep=lambda s: None)  # 403 -> new session -> retry ok
    assert "error" not in res and hm.renewals == 1
    assert hm.renew_every == 10                                          # max(10, int(12 * 0.7)) = 10
    assert any("before H&M answered 403" in x for x in lines)
    assert [c[1] for c in page.calls if c[0] == "page"][-2:] == ["2999999001", "2999999001"]


def test_read_stock_stops_after_three_blocked_products_without_a_request():
    page = Page(allowed=0)                                              # every product page 403
    lines = []
    hm = _browser(page, log=lines.append)
    for i in range(3):
        res = hm.read_stock(f"{3000000 + i}", [f"{3000000 + i}001"], sleep=lambda s: None)
        assert rh.is_hard_block(res)
    assert hm.product_pages_blocked is True
    n = len(page.calls)
    assert hm.read_stock("3999999", ["3999999001"], sleep=lambda s: None) == {
        "error": "not read: H&M product pages blocked (403)"} == {"error": hm_site.PRODUCT_PAGES_BLOCKED_ERROR}
    assert len(page.calls) == n                                         # no request
    assert any("no more H&M product pages this run" in x for x in lines)


def test_read_stock_gone_is_a_good_read_and_never_raises():
    page = Page(gone={"4000000"})
    hm = _browser(page)
    res = hm.read_stock("4000000", ["4000000001"], sleep=lambda s: None)
    assert res.get("gone") is True and "error" not in res and hm.session_good == 1

    class Boom(Page):
        def evaluate(self, script, arg):
            raise RuntimeError("Target closed\nstack")
    res = _browser(Boom()).read_stock("1", ["1"], sleep=lambda s: None)
    assert res == {"error": "RuntimeError: Target closed"}


def test_listing_product_and_open_home_untouched():
    import inspect
    for fn in (hm_site.HMBrowser.listing, hm_site.HMBrowser.product, hm_site.open_home):
        src = inspect.getsource(fn)
        assert "read_stock" not in src and "minimize_window" not in src
    assert ".bring_to_front(" not in inspect.getsource(hm_site)       # never called (the docstring names it)


# --- task #422: window "hidden" with a fake Win32 api ------------------------------------------------------

class FakeApi:
    """Win32 stand-in: {hwnd: {pid, cls, owner, visible}}; hide() records and hides; foreground hwnd.
    Task #425: desktop=False -> CreateDesktopW fails (the hide-watcher fallback); True -> Chrome is spawned on the
    private desktop (handle 77), whose windows are desk_wins."""

    def __init__(self, wins, fg=0, desktop=False, desk_wins=None):
        self.wins = wins
        self.fg = fg
        self.hidden = []
        self.desktop = desktop
        self.desk_wins = desk_wins or {}
        self.created = []
        self.desktops_closed = []
        self.terminated = []

    def create_desktop(self, name):
        if not self.desktop:
            raise OSError(5, "CreateDesktopW failed (Win32 error 5)")
        return 77

    def close_desktop(self, h):
        self.desktops_closed.append(h)

    def create_process(self, cmdline, desktop, show):
        self.created.append((cmdline, desktop, show))
        return 555, 4242

    def desktop_windows(self, h):
        return list(self.desk_wins)

    def terminate(self, h, code):
        self.terminated.append(h)

    def wait(self, h, ms):
        return 0x102

    def close_handle(self, h):
        pass

    def windows(self):
        return list(self.wins)

    def _w(self, h):
        return self.wins.get(h) or self.desk_wins[h]

    def class_name(self, h):
        return self._w(h)["cls"]

    def owner(self, h):
        return self._w(h).get("owner", 0)

    def pid(self, h):
        return self._w(h)["pid"]

    def visible(self, h):
        return self._w(h)["visible"]

    def hide(self, h):
        self.hidden.append(h)
        self._w(h)["visible"] = False

    def foreground(self):
        return self.fg


def _hidden_env(monkeypatch, tmp_path, page, api, browser_pid=None):
    rec = _fake_env(monkeypatch, tmp_path, page)
    monkeypatch.setattr(hidden_chrome, "get_api", lambda: api)

    class Proc:
        pid = 4242

        def terminate(self):
            rec["terminated_with_visible"] = [h for h, w in api.wins.items() if w["visible"]]

    def popen(args, **kwargs):
        rec["popen"].append((list(args), kwargs))
        return Proc()
    monkeypatch.setattr(hm_site.subprocess, "Popen", popen)

    class BrowserCDP:
        def send(self, method, params=None):
            assert method == "SystemInfo.getProcessInfo"
            if browser_pid is None:
                raise RuntimeError("SystemInfo\nnot available")
            return {"processInfo": [{"type": "renderer", "id": 1}, {"type": "browser", "id": browser_pid}]}

        def detach(self):
            rec["detached"] = True

    class Browser:
        contexts = [types.SimpleNamespace(pages=[page])]

        def new_browser_cdp_session(self):
            return BrowserCDP()

        def close(self):
            pass

    class PW:
        chromium = types.SimpleNamespace(connect_over_cdp=lambda url: Browser())

        def stop(self):
            pass
    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = lambda: types.SimpleNamespace(start=lambda: PW())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    monkeypatch.setattr(hm_site, "minimize_window",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no CDP minimize in hidden mode")))
    return rec


def _wins():
    return {1: {"pid": 4242, "cls": "Chrome_WidgetWin_1", "visible": True},         # Chrome's window: hidden
            2: {"pid": 4242, "cls": "Chrome_WidgetWin_0", "visible": True},         # another class: left alone
            3: {"pid": 9999, "cls": "Chrome_WidgetWin_1", "visible": True},         # the owner's Chrome: left
            4: {"pid": 4242, "cls": "Chrome_WidgetWin_1", "visible": True, "owner": 1},   # owned popup: left
            5: {"pid": 5555, "cls": "Chrome_WidgetWin_1", "visible": True}}         # browser pid from CDP


def test_hidden_browser_hides_its_windows_and_never_minimizes(monkeypatch, tmp_path):
    page = Page()
    api = FakeApi(_wins())
    rec = _hidden_env(monkeypatch, tmp_path, page, api, browser_pid=5555)
    lines = []
    with hm_site.HMBrowser(hidden=True, lock_wait_s=60, fresh_start=True, log=lines.append) as hm:
        assert hm.window == "hidden" and 1 in api.hidden                 # hidden right after the start
    (args, kwargs), = rec["popen"]
    assert "--hide-crash-restore-bubble" in args and "--window-position=-32000,-32000" in args
    if hasattr(subprocess, "STARTUPINFO"):
        assert kwargs["startupinfo"].wShowWindow == hm_site.SW_SHOWMINNOACTIVE
    assert sorted(set(api.hidden)) == [1, 5]                             # only Chrome's own top-level windows
    assert api.wins[2]["visible"] and api.wins[3]["visible"] and api.wins[4]["visible"]
    assert rec["terminated_with_visible"] == [2, 3, 4]                  # the watcher stopped before terminate
    assert not any(c[0] == "cdp" and c[1].startswith("Browser.") for c in page.calls)
    st = hm.window_stats
    assert st["mode"] == "hidden" and st["watched"] is True and st["windows_hidden"] == 2
    assert st["foreground_taken"] is False and st["visible_at_close"] == 0
    assert lines == ["H&M Chrome: private desktop not available (OSError: [Errno 5] CreateDesktopW failed (Win32 error 5)) - hiding windows instead",
                     "H&M Chrome: hidden (2 window(s) hidden, foreground taken: no, desktop: shared)"]
    assert rec["detached"] and rec["released"] == 1


def test_hidden_browser_notes_a_taken_foreground_and_a_failed_pid_read(monkeypatch, tmp_path):
    page = Page()
    api = FakeApi(_wins(), fg=1)                                         # Chrome's window is the foreground
    _hidden_env(monkeypatch, tmp_path, page, api, browser_pid=None)
    lines = []
    with hm_site.HMBrowser(hidden=True, log=lines.append) as hm:
        pass
    assert hm.window_stats["foreground_taken"] is True and 5 not in api.hidden
    assert lines[0] == "H&M Chrome: private desktop not available (OSError: [Errno 5] CreateDesktopW failed (Win32 error 5)) - hiding windows instead"
    assert lines[1] == "  H&M: could not read the Chrome browser pid: RuntimeError: SystemInfo"
    assert lines[-1] == "H&M Chrome: hidden (1 window(s) hidden, foreground taken: YES, desktop: shared)"
    assert hm.window_stats["foreground_detail"]["class"] == "Chrome_WidgetWin_1"


def test_hidden_browser_without_win32_is_a_no_op(monkeypatch, tmp_path):
    page = Page()
    rec = _hidden_env(monkeypatch, tmp_path, page, FakeApi({}), browser_pid=1)
    monkeypatch.setattr(hidden_chrome, "get_api", lambda: None)
    lines = []
    with hm_site.HMBrowser(hidden=True, log=lines.append) as hm:
        pass
    assert hm.window_stats["watched"] is False and hm.window_stats["windows_hidden"] == 0
    assert lines == ["H&M Chrome: hidden (0 window(s) hidden, foreground taken: no, desktop: shared, "
                     "not watched: no Win32)"]
    assert rec["released"] == 1


def test_hidden_browser_starts_chrome_on_the_private_desktop(monkeypatch, tmp_path):
    """Task #425: window "hidden" spawns Chrome on the private desktop (lpDesktop WinSta0\\OzonSalesHMChrome),
    never through Popen; the watcher counts its windows there and the desktop is closed after Chrome ends."""
    page = Page()
    api = FakeApi({3: {"pid": 9999, "cls": "Chrome_WidgetWin_1", "visible": True}}, fg=3, desktop=True,
                  desk_wins={1: {"pid": 4242, "cls": "Chrome_WidgetWin_1", "visible": True}})
    rec = _hidden_env(monkeypatch, tmp_path, page, api, browser_pid=4242)
    lines = []
    with hm_site.HMBrowser(hidden=True, lock_wait_s=60, fresh_start=True, log=lines.append) as hm:
        pass
    assert rec["popen"] == []
    (cmdline, desktop, show), = api.created
    assert desktop == "WinSta0\\OzonSalesHMChrome" and show == hm_site.SW_SHOWMINNOACTIVE
    assert cmdline == subprocess.list2cmdline(HIDDEN_ARGS[:2] + [f"--user-data-dir={hm_site.PROFILE}"]
                                              + HIDDEN_ARGS[3:])                # the same command line
    assert api.terminated == [555] and api.desktops_closed == [77] and api.hidden == []
    st = hm.window_stats
    assert st["desktop"] == "private" and st["desktop_windows"] == 1 and st["foreground_taken"] is False
    assert st["foreground_detail"] is None and st["visible_at_close"] == 0
    assert lines == ["H&M Chrome: hidden (0 window(s) hidden, foreground taken: no, desktop: private)"]
    assert rec["released"] == 1


def test_every_h_and_m_chrome_start_is_hidden():
    """Task #422: the owner asked for every H&M Chrome in the background (the manual tools too)."""
    import pathlib
    import re
    repo = pathlib.Path(hm_site.__file__).resolve().parent
    for name in ("hm_inventory.py", "improve_content_hm.py", "site_products.py", "run_new_products.py"):
        calls = re.findall(r"HMBrowser\(.*$", (repo / name).read_text(encoding="utf-8"), re.M)
        assert calls and all("hidden=True" in c for c in calls), (name, calls)
    src = (repo / "hm_rolling_stock.py").read_text(encoding="utf-8")
    assert "HMBrowser(hidden=True, window=settings[\"window\"]" in src
    rh_src = (repo / "refresh_hm_stock.py").read_text(encoding="utf-8")
    assert "hidden_chrome.start_hidden(" in rh_src                    # task #425: the private desktop
    assert "hidden_chrome.launch_args(" in rh_src and "--window-position=40,40\", \"about:blank\"])" not in rh_src
