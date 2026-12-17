"""
Keeps the H&M Chrome out of sight (task #422, Dev Manager #419, owner 2026-12-17: "Chrome windows opens on top
of everything i want it to work in the background").

Task #401 started the H&M Chrome minimized (SW_SHOWMINNOACTIVE) and minimized it again over CDP after the
connect, but Chrome still opened its window and took the focus before that, every 30 minutes (the rolling stock
job) and every 20 minutes during the 00:10 new-products slow read. Window mode "hidden" (hm_site.chrome_launch,
refresh_hm_stock.read_hm) starts the same headful Chrome off the screen without activating it, and this module
hides its top-level windows with Win32 ShowWindow(SW_HIDE): no window, no taskbar button, no focus. Headless
Chrome is NOT used on purpose: H&M (Akamai) has blocked us readily since 2026-12-08, and a headless fingerprint
is a real block risk; a hidden window, like a minimized one, is just document.hidden to the page.

- launch_args(base): the hidden command line (base + HIDDEN_FLAGS + --hide-crash-restore-bubble + size +
  OFFSCREEN_POSITION + about:blank) and the Popen kwargs (STARTUPINFO STARTF_USESHOWWINDOW +
  SW_SHOWMINNOACTIVE).
- chrome_windows(pids): EnumWindows -> the visible-or-not top-level, unowned windows of class
  Chrome_WidgetWin_1 whose process is in pids: [{hwnd, visible, pid}].
- hide_windows(pids): ShowWindow(SW_HIDE) on each visible one -> how many. Never activates a window, never
  SetForegroundWindow.
- foreground_pid(): the process of the foreground window.
- HiddenWatcher(pids_fn): a daemon thread that hides them every interval_s (0.25 s) while the browser is open;
  stats() = {mode, watched, scans, windows_hidden, visible_seen, visible_at_close, foreground_taken}.
  foreground_taken: a Chrome pid owned the foreground window at a scan; visible_at_close: the Chrome windows
  still visible right after stop()'s last hide pass (> 0 = hiding does not work).

Stdlib + ctypes only, imports nothing from the repo (hm_site and refresh_hm_stock both use it). Off Windows
every function is a no-op. No public function ever raises. The Win32 layer is an injectable `api` object (tests
pass a fake; tests/conftest.py makes get_api() return None so no test touches a real window).
"""
import os
import subprocess
import sys
import threading

CHROME_CLASS = "Chrome_WidgetWin_1"
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4      # shown, not activated (offscreen)
SW_SHOWMINNOACTIVE = 7     # minimized, not activated
STARTF_USESHOWWINDOW = 0x00000001
GW_OWNER = 4
HIDDEN_FLAGS = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling"]
HIDE_CRASH_BUBBLE = "--hide-crash-restore-bubble"
OFFSCREEN_POSITION = "--window-position=-32000,-32000"
WINDOW_SIZE = "--window-size=1100,800"
WATCH_INTERVAL_S = 0.25


def launch_args(base):
    """(args, Popen kwargs) of a hidden H&M Chrome: base (exe, port, profile, first-run flags) + HIDDEN_FLAGS +
    --hide-crash-restore-bubble + the window size + OFFSCREEN_POSITION + about:blank; STARTUPINFO
    STARTF_USESHOWWINDOW + SW_SHOWMINNOACTIVE (no STARTUPINFO off Windows). Never raises."""
    args = list(base or []) + HIDDEN_FLAGS + [HIDE_CRASH_BUBBLE, WINDOW_SIZE, OFFSCREEN_POSITION, "about:blank"]
    kwargs = {}
    try:
        info_cls = getattr(subprocess, "STARTUPINFO", None)
        if info_cls is not None:
            info = info_cls()
            info.dwFlags |= STARTF_USESHOWWINDOW
            info.wShowWindow = SW_SHOWMINNOACTIVE
            kwargs["startupinfo"] = info
    except Exception:
        kwargs = {}
    return args, kwargs


class Win32:
    """The real Win32 calls (user32 through ctypes, own WinDLL instance with 64-bit safe signatures)."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self._ct, self._wt = ctypes, wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        self._proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = [self._proc, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wintypes.HWND
        self._u = u

    def windows(self):
        out = []

        def cb(hwnd, _lparam):
            if hwnd:
                out.append(hwnd)
            return True
        self._u.EnumWindows(self._proc(cb), 0)
        return out

    def class_name(self, hwnd):
        buf = self._ct.create_unicode_buffer(256)
        self._u.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def owner(self, hwnd):
        return self._u.GetWindow(hwnd, GW_OWNER) or 0

    def pid(self, hwnd):
        pid = self._wt.DWORD(0)
        self._u.GetWindowThreadProcessId(hwnd, self._ct.byref(pid))
        return int(pid.value)

    def visible(self, hwnd):
        return bool(self._u.IsWindowVisible(hwnd))

    def hide(self, hwnd):
        self._u.ShowWindow(hwnd, SW_HIDE)

    def foreground(self):
        return self._u.GetForegroundWindow() or 0


_REAL = []


def get_api():
    """The Win32 api on Windows (made once), else None. Never raises (a failure gives None)."""
    if sys.platform != "win32" or os.name != "nt":
        return None
    if not _REAL:
        try:
            _REAL.append(Win32())
        except Exception:
            _REAL.append(None)
    return _REAL[0]


def _api(api):
    return api if api is not None else get_api()


def _pid_set(pids):
    try:
        return {int(p) for p in (pids or ()) if p is not None and not isinstance(p, bool)}
    except Exception:
        return set()


def chrome_windows(pids, api=None):
    """The top-level, unowned Chrome_WidgetWin_1 windows of the processes in pids -> [{hwnd, visible, pid}].
    [] off Windows, without pids or on any error."""
    api = _api(api)
    pids = _pid_set(pids)
    if api is None or not pids:
        return []
    out = []
    try:
        for hwnd in api.windows():
            try:
                pid = api.pid(hwnd)
                if pid not in pids or api.owner(hwnd) or api.class_name(hwnd) != CHROME_CLASS:
                    continue
                out.append({"hwnd": hwnd, "visible": bool(api.visible(hwnd)), "pid": pid})
            except Exception:
                continue
    except Exception:
        return out
    return out


def hide_windows(pids, api=None):
    """ShowWindow(SW_HIDE) on every visible Chrome window of pids -> the number hidden. Never activates a
    window. Never raises (0 off Windows)."""
    api = _api(api)
    n = 0
    for w in chrome_windows(pids, api):
        if not w["visible"]:
            continue
        try:
            api.hide(w["hwnd"])
            n += 1
        except Exception:
            continue
    return n


def foreground_pid(api=None):
    """The process id of the foreground window, or None. Never raises."""
    api = _api(api)
    if api is None:
        return None
    try:
        hwnd = api.foreground()
        return api.pid(hwnd) if hwnd else None
    except Exception:
        return None


class HiddenWatcher:
    """Hides the Chrome windows of pids_fn() every interval_s on a daemon thread until stop()."""

    def __init__(self, pids_fn, interval_s=WATCH_INTERVAL_S, api=None):
        self.pids_fn = pids_fn
        self.interval_s = interval_s
        self.api = _api(api)
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._stats = {"mode": "hidden", "watched": self.api is not None, "scans": 0, "windows_hidden": 0,
                       "visible_seen": 0, "visible_at_close": 0, "foreground_taken": False}

    def _pids(self):
        try:
            return _pid_set(self.pids_fn())
        except Exception:
            return set()

    def scan(self):
        """One pass: count the visible Chrome windows, hide them, note a Chrome foreground -> visible count.
        Never raises."""
        if self.api is None:
            return 0
        try:
            pids = self._pids()
            visible = [w for w in chrome_windows(pids, self.api) if w["visible"]]
            hidden = 0
            for w in visible:
                try:
                    self.api.hide(w["hwnd"])
                    hidden += 1
                except Exception:
                    pass
            fg = foreground_pid(self.api)
            with self._lock:
                self._stats["scans"] += 1
                self._stats["windows_hidden"] += hidden
                self._stats["visible_seen"] += len(visible)
                if fg is not None and fg in pids:
                    self._stats["foreground_taken"] = True
            return len(visible)
        except Exception:
            return 0

    def _loop(self):
        while not self._stop.is_set():
            self.scan()
            self._stop.wait(self.interval_s)

    def start(self):
        """One scan at once, then the thread (none off Windows). Never raises. -> self."""
        try:
            self.scan()
            if self.api is not None and self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="hidden-chrome", daemon=True)
                self._thread.start()
        except Exception:
            pass
        return self

    def stop(self):
        """Stops the thread, then one last hide pass; visible_at_close = the Chrome windows still visible
        after it. -> stats(). Never raises."""
        try:
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=2)
            self.scan()
            left = 0
            if self.api is not None:
                left = sum(1 for w in chrome_windows(self._pids(), self.api) if w["visible"])
            with self._lock:
                self._stats["visible_at_close"] = left
        except Exception:
            pass
        return self.stats()

    def stats(self):
        with self._lock:
            return dict(self._stats)


def stats_line(stats):
    """'H&M Chrome: hidden (N window(s) hidden, foreground taken: no)' (+ ', visible at close: K'), or None
    when stats isn't a dict. Never raises."""
    try:
        if not isinstance(stats, dict):
            return None
        fg = "YES" if stats.get("foreground_taken") else "no"
        text = f"H&M Chrome: hidden ({int(stats.get('windows_hidden') or 0)} window(s) hidden, foreground taken: {fg}"
        if stats.get("visible_at_close"):
            text += f", visible at close: {int(stats['visible_at_close'])}"
        if stats.get("watched") is False:
            text += ", not watched: no Win32"
        return text + ")"
    except Exception:
        return None
