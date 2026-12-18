"""Task #422 (Dev Manager #419, owner 2026-12-17: "Chrome windows opens on top of everything i want it to work in
the background"): hidden_chrome hides the H&M Chrome's top-level windows (Win32 SW_HIDE), never activates one, and
never raises. Offline: the Win32 layer is a fake; conftest makes get_api() None so nothing touches a real window."""
import subprocess
import sys
import threading

import pytest

import hidden_chrome as hc


class FakeApi:
    def __init__(self, wins, fg=0, boom=None):
        self.wins = wins
        self.fg = fg
        self.boom = boom or set()
        self.hidden = []
        self.calls = []

    def _maybe(self, name):
        self.calls.append(name)
        if name in self.boom:
            raise OSError(f"{name} failed")

    def windows(self):
        self._maybe("windows")
        return list(self.wins)

    def class_name(self, h):
        self._maybe("class_name")
        return self.wins[h]["cls"]

    def owner(self, h):
        return self.wins[h].get("owner", 0)

    def pid(self, h):
        return self.wins[h]["pid"]

    def visible(self, h):
        return self.wins[h]["visible"]

    def hide(self, h):
        self._maybe("hide")
        self.hidden.append(h)
        self.wins[h]["visible"] = False

    def foreground(self):
        self._maybe("foreground")
        return self.fg

    def __getattr__(self, name):          # SetForegroundWindow / activate & co. must never be called
        raise AssertionError(f"hidden_chrome called {name}")


def wins():
    return {10: {"pid": 100, "cls": "Chrome_WidgetWin_1", "visible": True},
            11: {"pid": 100, "cls": "Chrome_WidgetWin_1", "visible": False},
            12: {"pid": 100, "cls": "Chrome_WidgetWin_0", "visible": True},
            13: {"pid": 100, "cls": "Chrome_WidgetWin_1", "visible": True, "owner": 10},
            20: {"pid": 200, "cls": "Chrome_WidgetWin_1", "visible": True},       # the owner's own Chrome
            30: {"pid": 300, "cls": "Notepad", "visible": True}}


def test_chrome_windows_lists_only_top_level_unowned_chrome_windows_of_the_pids():
    api = FakeApi(wins())
    got = hc.chrome_windows({100}, api)
    assert got == [{"hwnd": 10, "visible": True, "pid": 100}, {"hwnd": 11, "visible": False, "pid": 100}]
    assert hc.chrome_windows(set(), api) == [] and hc.chrome_windows([None, True], api) == []


def test_hide_windows_hides_only_visible_chrome_windows_of_the_pids():
    api = FakeApi(wins())
    assert hc.hide_windows({100}, api) == 1 and api.hidden == [10]
    assert hc.hide_windows({100}, api) == 0                             # already hidden
    assert api.wins[20]["visible"] and api.wins[12]["visible"] and api.wins[13]["visible"]
    assert hc.hide_windows({100, 200}, api) == 1 and api.hidden == [10, 20]


def test_nothing_raises_when_the_api_raises():
    for boom in ({"windows"}, {"class_name"}, {"hide"}, {"foreground"}):
        api = FakeApi(wins(), fg=10, boom=boom)
        hc.chrome_windows({100}, api)
        assert isinstance(hc.hide_windows({100}, api), int)
        hc.foreground_pid(api)
        w = hc.HiddenWatcher(lambda: {100}, api=api, interval_s=0.01).start()
        st = w.stop()
        assert st["mode"] == "hidden"

    def bad_pids():
        raise RuntimeError("no pids")
    st = hc.HiddenWatcher(bad_pids, api=FakeApi(wins())).start().stop()
    assert st["windows_hidden"] == 0 and st["foreground_taken"] is False


def test_foreground_pid():
    assert hc.foreground_pid(FakeApi(wins(), fg=20)) == 200
    assert hc.foreground_pid(FakeApi(wins(), fg=0)) is None


def test_watcher_hides_while_open_and_reports_the_foreground_and_what_stayed_visible():
    api = FakeApi(wins(), fg=10)
    pids = {100}
    w = hc.HiddenWatcher(lambda: pids, interval_s=0.01, api=api).start()
    assert 10 in api.hidden                                            # the first scan runs at once
    api.wins[10]["visible"] = True                                     # Chrome shows it again
    for _ in range(200):
        if not api.wins[10]["visible"]:
            break
        threading.Event().wait(0.01)
    assert not api.wins[10]["visible"]                                 # the thread hid it again
    st = w.stop()
    assert st["watched"] is True and st["foreground_taken"] is True and st["windows_hidden"] >= 2
    assert st["visible_seen"] >= 2 and st["visible_at_close"] == 0 and st["scans"] >= 2
    assert w._thread is not None and not w._thread.is_alive()


def test_visible_at_close_counts_windows_hiding_could_not_hide():
    api = FakeApi(wins(), boom={"hide"})
    st = hc.HiddenWatcher(lambda: {100}, api=api).start().stop()
    assert st["visible_at_close"] == 1 and st["windows_hidden"] == 0 and st["foreground_taken"] is False


def test_no_op_without_win32(monkeypatch):
    # conftest: get_api() is None in tests (no real window is touched)
    assert hc.get_api() is None
    assert hc.chrome_windows({1}) == [] and hc.hide_windows({1}) == 0 and hc.foreground_pid() is None
    w = hc.HiddenWatcher(lambda: {1}).start()
    assert w._thread is None
    assert w.stop() == {"mode": "hidden", "watched": False, "scans": 0, "windows_hidden": 0, "visible_seen": 0,
                        "visible_at_close": 0, "foreground_taken": False, "desktop": "shared",
                        "desktop_windows": 0, "foreground_detail": None}
    # off Windows the real get_api gives None too
    monkeypatch.setattr(hc.sys, "platform", "linux")
    assert hc._real_get_api() is None


def test_launch_args_and_stats_line():
    base = ["chrome.exe", "--remote-debugging-port=9333"]
    args, kwargs = hc.launch_args(base)
    assert args == base + hc.HIDDEN_FLAGS + ["--hide-crash-restore-bubble", "--window-size=1100,800",
                                             "--window-position=-32000,-32000", "about:blank"]
    if hasattr(subprocess, "STARTUPINFO"):
        info = kwargs["startupinfo"]
        assert info.dwFlags & hc.STARTF_USESHOWWINDOW and info.wShowWindow == hc.SW_SHOWMINNOACTIVE == 7
    assert hc.stats_line({"windows_hidden": 2, "foreground_taken": False, "watched": True}) == \
        "H&M Chrome: hidden (2 window(s) hidden, foreground taken: no)"
    assert hc.stats_line({"windows_hidden": 1, "foreground_taken": True, "visible_at_close": 1}) == \
        "H&M Chrome: hidden (1 window(s) hidden, foreground taken: YES, visible at close: 1)"
    assert hc.stats_line(None) is None and hc.stats_line({"windows_hidden": "x"}) is None


def test_module_imports_nothing_from_the_repo():
    src = open(hc.__file__, encoding="utf-8").read()
    for mod in ("hm_site", "refresh_hm_stock", "product_register", "playwright"):
        assert f"import {mod}" not in src and f"from {mod}" not in src
    assert "SetForegroundWindow(" not in src and "bring_to_front(" not in src


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_real_win32_class_loads_without_touching_windows():
    api = hc.Win32()                       # only loads user32 and sets signatures: no enumeration, no hide
    assert callable(api.windows) and callable(api.hide)


# --- task #425: Chrome on a private, never-shown desktop ---------------------------------------------------

class DeskApi(FakeApi):
    """FakeApi + the private desktop: create_desktop / create_process / process handles."""

    def __init__(self, wins, desk_wins=None, fg=0, fail=None):
        super().__init__(wins, fg=fg)
        self.desk_wins = desk_wins or {}
        self.fail = fail
        self.created = []
        self.closed = []
        self.terminated = []
        self.handles_closed = []
        self.exited = False

    def create_desktop(self, name):
        self.calls.append("create_desktop")
        if self.fail == "desktop":
            raise OSError(5, "CreateDesktopW failed (Win32 error 5)")
        return 77

    def close_desktop(self, h):
        self.closed.append(h)

    def create_process(self, cmdline, desktop, show):
        if self.fail == "process":
            raise OSError("CreateProcessW failed (Win32 error 2)")
        self.created.append((cmdline, desktop, show))
        return 555, 100

    def desktop_windows(self, h):
        assert h == 77
        return list(self.desk_wins)

    def class_name(self, h):
        return (self.wins.get(h) or self.desk_wins[h])["cls"]

    def owner(self, h):
        return (self.wins.get(h) or self.desk_wins[h]).get("owner", 0)

    def pid(self, h):
        return (self.wins.get(h) or self.desk_wins[h])["pid"]

    def visible(self, h):
        return (self.wins.get(h) or self.desk_wins[h])["visible"]

    def wait(self, h, ms):
        return hc.WAIT_OBJECT_0 if self.exited else hc.WAIT_TIMEOUT

    def exit_code(self, h):
        return 1

    def terminate(self, h, code):
        self.terminated.append(h)
        self.exited = True

    def close_handle(self, h):
        self.handles_closed.append(h)


def test_start_hidden_spawns_on_the_private_desktop_with_lpdesktop():
    api = DeskApi({})
    popen_calls = []
    lines = []
    args = ["C:/Program Files/chrome.exe", "--remote-debugging-port=9333", "about:blank"]
    proc, desk = hc.start_hidden(args, {"startupinfo": object()}, popen=lambda *a, **k: popen_calls.append(a),
                                 api=api, log=lines.append)
    assert popen_calls == [] and lines == []
    assert desk.handle == 77 and desk.path == "WinSta0\\OzonSalesHMChrome"
    (cmdline, desktop, show), = api.created
    assert desktop == "WinSta0\\OzonSalesHMChrome" and show == hc.SW_SHOWMINNOACTIVE == 7
    assert cmdline == subprocess.list2cmdline(args) and cmdline.startswith('"C:/Program Files/chrome.exe"')
    # Popen-like: pid, poll, wait, terminate, kill
    assert proc.pid == 100 and proc.poll() is None and proc.returncode is None
    with pytest.raises(subprocess.TimeoutExpired):
        proc.wait(timeout=0.01)
    proc.terminate()
    assert api.terminated == [555] and proc.wait(timeout=1) == 1 and proc.poll() == 1
    assert api.handles_closed == [555]
    proc.kill()                                                         # already ended: nothing more
    assert api.terminated == [555]
    desk.close()
    desk.close()
    assert api.closed == [77]


@pytest.mark.parametrize("fail, closed", [("desktop", []), ("process", [77])])
def test_start_hidden_falls_back_to_popen_with_one_line(fail, closed):
    api = DeskApi({}, fail=fail)
    lines = []
    popen_calls = []

    def popen(args, **kwargs):
        popen_calls.append((args, kwargs))
        return "proc"
    got = hc.start_hidden(["chrome.exe"], {"startupinfo": 1}, popen=popen, api=api, log=lines.append)
    assert got == ("proc", None) and popen_calls == [(["chrome.exe"], {"startupinfo": 1})]
    assert len(lines) == 1 and lines[0].startswith("H&M Chrome: private desktop not available (OSError: ")
    assert lines[0].endswith(") - hiding windows instead") and api.closed == closed


def test_start_hidden_without_win32_uses_popen_silently():
    lines = []
    got = hc.start_hidden(["chrome.exe"], {}, popen=lambda a, **k: "proc", log=lines.append)
    assert got == ("proc", None) and lines == []


def test_watcher_counts_private_desktop_windows_and_records_the_foreground_detail():
    shared = {20: {"pid": 200, "cls": "Chrome_WidgetWin_1", "visible": True}}            # the owner's Chrome
    private = {40: {"pid": 100, "cls": "Chrome_WidgetWin_1", "visible": True},
               41: {"pid": 100, "cls": "Chrome_WidgetWin_1", "visible": True, "owner": 40}}
    api = DeskApi(shared, desk_wins=private)
    st = hc.HiddenWatcher(lambda: {100}, api=api, desktop=77).start().stop()
    assert st["desktop"] == "private" and st["desktop_windows"] == 1
    assert st["windows_hidden"] == 0 and st["visible_at_close"] == 0 and api.hidden == []   # never hides there
    assert st["foreground_taken"] is False and st["foreground_detail"] is None
    assert hc.stats_line(st) == "H&M Chrome: hidden (0 window(s) hidden, foreground taken: no, desktop: private)"

    api = FakeApi(wins(), fg=10)                                        # shared desktop, Chrome took the focus
    st = hc.HiddenWatcher(lambda: {100}, api=api).start().stop()
    assert st["desktop"] == "shared" and st["foreground_taken"] is True
    d = st["foreground_detail"]
    assert d["class"] == "Chrome_WidgetWin_1" and d["visible"] is True and d["at_s"] >= 0
    assert hc.stats_line(st) == "H&M Chrome: hidden (1 window(s) hidden, foreground taken: YES, desktop: shared)"
