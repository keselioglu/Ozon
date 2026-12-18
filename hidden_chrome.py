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

Task #425 (health check hm-rolling-stock, 2026-12-18: every run since task #422 logged "foreground taken: YES"):
Chrome still activates its first window at startup, before the watcher's first scan. Now window "hidden" starts
Chrome on a private, never-shown Win32 desktop (start_hidden(): CreateDesktopW DESKTOP_NAME in the current
window station, never SwitchDesktop; spawn() = CreateProcessW with STARTUPINFOW.lpDesktop "WinSta0\\<name>",
the same command line and show flags). A window there can never appear on the owner's screen or take the focus.
If the desktop or the process can't be made, it falls back to subprocess.Popen and the hide-watcher, with one
log line "H&M Chrome: private desktop not available (<error>) - hiding windows instead". The watcher also counts
the Chrome windows on the private desktop (EnumDesktopWindows, never hides there: messages don't cross
desktops) and adds stats `desktop` ("private" | "shared"), `desktop_windows` and `foreground_detail` ({at_s,
class, visible} of the first scan that saw a Chrome foreground, else None); foreground_pid() still reads the
owner's desktop, so foreground_taken stays an honest measure.

Stdlib + ctypes only, imports nothing from the repo (hm_site and refresh_hm_stock both use it). Off Windows
every function is a no-op. No public function ever raises. The Win32 layer is an injectable `api` object (tests
pass a fake; tests/conftest.py makes get_api() return None so no test touches a real window).
"""
import os
import subprocess
import sys
import threading
import time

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
# task #425: the private desktop the H&M Chrome runs on (never shown, never switched to)
DESKTOP_NAME = "OzonSalesHMChrome"
WINDOW_STATION = "WinSta0"
DESKTOP_ALL_ACCESS = 0x000F01FF
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF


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
        # task #425: the private desktop and a process started on it
        u.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.LPVOID]
        u.CreateDesktopW.restype = wintypes.HANDLE
        u.CloseDesktop.argtypes = [wintypes.HANDLE]
        u.CloseDesktop.restype = wintypes.BOOL
        u.EnumDesktopWindows.argtypes = [wintypes.HANDLE, self._proc, wintypes.LPARAM]
        u.EnumDesktopWindows.restype = wintypes.BOOL
        k = ctypes.WinDLL("kernel32", use_last_error=True)

        class STARTUPINFOW(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)), ("hStdInput", wintypes.HANDLE),
                        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

        class PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]
        self._si, self._pi = STARTUPINFOW, PROCESS_INFORMATION
        k.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID,
                                     wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR,
                                     ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
        k.CreateProcessW.restype = wintypes.BOOL
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.TerminateProcess.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        self._u, self._k = u, k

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

    # --- task #425: the private desktop ---------------------------------------------------------------

    def _error(self, what):
        err = self._ct.get_last_error()
        return OSError(f"{what} failed (Win32 error {err})")

    def desktop_windows(self, hdesk):
        out = []

        def cb(hwnd, _lparam):
            if hwnd:
                out.append(hwnd)
            return True
        self._u.EnumDesktopWindows(hdesk, self._proc(cb), 0)
        return out

    def create_desktop(self, name):
        """CreateDesktopW in the current window station (opens it when it exists) -> handle; raises OSError."""
        h = self._u.CreateDesktopW(name, None, None, 0, DESKTOP_ALL_ACCESS, None)
        if not h:
            raise self._error("CreateDesktopW")
        return h

    def close_desktop(self, hdesk):
        self._u.CloseDesktop(hdesk)

    def create_process(self, cmdline, desktop, show):
        """CreateProcessW(cmdline) on `desktop` ("WinSta0\\<name>") with STARTF_USESHOWWINDOW + show ->
        (process handle, pid); raises OSError."""
        si = self._si()
        si.cb = self._ct.sizeof(si)
        desk = self._ct.create_unicode_buffer(desktop)
        si.lpDesktop = self._ct.cast(desk, self._wt.LPWSTR)
        si.dwFlags = STARTF_USESHOWWINDOW
        si.wShowWindow = show
        pi = self._pi()
        buf = self._ct.create_unicode_buffer(cmdline)
        if not self._k.CreateProcessW(None, buf, None, None, False, 0, None, None, self._ct.byref(si),
                                      self._ct.byref(pi)):
            raise self._error("CreateProcessW")
        if pi.hThread:
            self._k.CloseHandle(pi.hThread)
        return pi.hProcess, int(pi.dwProcessId)

    def wait(self, hprocess, ms):
        return int(self._k.WaitForSingleObject(hprocess, ms))

    def exit_code(self, hprocess):
        code = self._wt.DWORD(0)
        self._k.GetExitCodeProcess(hprocess, self._ct.byref(code))
        return int(code.value)

    def terminate(self, hprocess, code):
        self._k.TerminateProcess(hprocess, code)

    def close_handle(self, handle):
        self._k.CloseHandle(handle)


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


def chrome_windows(pids, api=None, desktop=None):
    """The top-level, unowned Chrome_WidgetWin_1 windows of the processes in pids -> [{hwnd, visible, pid}],
    on the calling thread's desktop, or (task #425) on the desktop handle `desktop` (EnumDesktopWindows).
    [] off Windows, without pids or on any error."""
    api = _api(api)
    pids = _pid_set(pids)
    if api is None or not pids:
        return []
    out = []
    try:
        for hwnd in (api.desktop_windows(desktop) if desktop else api.windows()):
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
    return _foreground(api)[1]


def _foreground(api=None):
    """(hwnd, pid) of the foreground window on the owner's (input) desktop, (None, None) when none or on an
    error. Never raises."""
    api = _api(api)
    if api is None:
        return None, None
    try:
        hwnd = api.foreground()
        return (hwnd, api.pid(hwnd)) if hwnd else (None, None)
    except Exception:
        return None, None


class HiddenWatcher:
    """Hides the Chrome windows of pids_fn() every interval_s on a daemon thread until stop()."""

    def __init__(self, pids_fn, interval_s=WATCH_INTERVAL_S, api=None, desktop=None):
        self.pids_fn = pids_fn
        self.interval_s = interval_s
        self.api = _api(api)
        self.desktop = desktop or None   # task #425: the private desktop's handle (its windows are counted)
        self._t0 = time.monotonic()
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._stats = {"mode": "hidden", "watched": self.api is not None, "scans": 0, "windows_hidden": 0,
                       "visible_seen": 0, "visible_at_close": 0, "foreground_taken": False,
                       "desktop": "private" if self.desktop else "shared", "desktop_windows": 0,
                       "foreground_detail": None}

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
            fg_hwnd, fg = _foreground(self.api)    # before hiding: foreground_detail shows it as Chrome had it
            detail = None
            if fg is not None and fg in pids and self._stats["foreground_detail"] is None:
                detail = {"at_s": round(time.monotonic() - self._t0, 2), "class": None, "visible": None}
                try:
                    detail["class"] = self.api.class_name(fg_hwnd)
                    detail["visible"] = bool(self.api.visible(fg_hwnd))
                except Exception:
                    pass
            visible = [w for w in chrome_windows(pids, self.api) if w["visible"]]
            hidden = 0
            for w in visible:
                try:
                    self.api.hide(w["hwnd"])
                    hidden += 1
                except Exception:
                    pass
            on_desktop = len(chrome_windows(pids, self.api, desktop=self.desktop)) if self.desktop else 0
            with self._lock:
                self._stats["scans"] += 1
                self._stats["windows_hidden"] += hidden
                self._stats["visible_seen"] += len(visible)
                self._stats["desktop_windows"] = max(self._stats["desktop_windows"], on_desktop)
                if fg is not None and fg in pids:
                    self._stats["foreground_taken"] = True
                    if detail is not None and self._stats["foreground_detail"] is None:
                        self._stats["foreground_detail"] = detail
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
            out = dict(self._stats)
        if isinstance(out.get("foreground_detail"), dict):
            out["foreground_detail"] = dict(out["foreground_detail"])
        return out


# --- task #425: Chrome on a private, never-shown desktop ---------------------------------------------------

class HiddenDesktop:
    """The private desktop DESKTOP_NAME (CreateDesktopW; an existing one is opened). Never switched to.
    close() closes the handle (Windows keeps the desktop while a process still runs on it)."""

    def __init__(self, api, name=DESKTOP_NAME):
        self.api = api
        self.name = name
        self.path = f"{WINDOW_STATION}\\{name}"
        self.handle = None

    def open(self):
        """-> self; raises when the desktop can't be made."""
        if self.api is None:
            raise OSError("no Win32")
        h = self.api.create_desktop(self.name)
        if not h:
            raise OSError("CreateDesktopW gave no handle")
        self.handle = h
        return self

    def close(self):
        """Never raises."""
        h, self.handle = self.handle, None
        if h and self.api is not None:
            try:
                self.api.close_desktop(h)
            except Exception:
                pass


class DesktopProcess:
    """A Popen-like process started by spawn(): pid, returncode, poll(), wait(timeout), terminate(), kill()."""

    def __init__(self, api, hprocess, pid, args):
        self.api = api
        self._h = hprocess
        self.pid = pid
        self.args = args
        self.returncode = None

    def _done(self):
        try:
            self.returncode = self.api.exit_code(self._h)
        except Exception:
            self.returncode = 1
        self._close()

    def _close(self):
        h, self._h = self._h, None
        if h:
            try:
                self.api.close_handle(h)
            except Exception:
                pass

    def poll(self):
        if self.returncode is None and self._h:
            try:
                if self.api.wait(self._h, 0) == WAIT_OBJECT_0:
                    self._done()
            except Exception:
                pass
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None or not self._h:
            return self.returncode
        ms = INFINITE if timeout is None else max(0, int(timeout * 1000))
        if self.api.wait(self._h, ms) == WAIT_OBJECT_0:
            self._done()
            return self.returncode
        raise subprocess.TimeoutExpired(self.args, timeout)

    def terminate(self):
        """TerminateProcess (like Popen.terminate on Windows). Never raises."""
        if self.returncode is None and self._h:
            try:
                self.api.terminate(self._h, 1)
            except Exception:
                pass

    kill = terminate

    def __del__(self):
        try:
            self._close()
        except Exception:
            pass


def spawn(args, desktop_path, api=None, show=SW_SHOWMINNOACTIVE):
    """CreateProcessW(args) with STARTUPINFOW.lpDesktop = desktop_path ("WinSta0\\<name>") and
    STARTF_USESHOWWINDOW + show -> DesktopProcess. Raises when the process can't be started."""
    api = _api(api)
    if api is None:
        raise OSError("no Win32")
    hprocess, pid = api.create_process(subprocess.list2cmdline(list(args)), desktop_path, show)
    return DesktopProcess(api, hprocess, pid, list(args))


def start_hidden(args, kwargs, popen=None, api=None, log=print, name=DESKTOP_NAME):
    """Starts the hidden H&M Chrome -> (process, HiddenDesktop or None). On Windows: on the private desktop
    (spawn()); if the desktop or the process can't be made, one log line "H&M Chrome: private desktop not
    available (<error>) - hiding windows instead" and (popen or subprocess.Popen)(args, **kwargs), the hide-
    watcher's launch. Without Win32 (off Windows, tests): Popen without a line. Only the fallback Popen's own
    error propagates (as before task #425)."""
    api = _api(api)
    if api is not None:
        desk = HiddenDesktop(api, name)
        try:
            desk.open()
            return spawn(args, desk.path, api), desk
        except Exception as e:
            desk.close()
            try:
                msg = " ".join(str(e).split()) or type(e).__name__
                log(f"H&M Chrome: private desktop not available ({type(e).__name__}: {msg[:160]}) "
                    f"- hiding windows instead")
            except Exception:
                pass
    return (popen or subprocess.Popen)(args, **(kwargs or {})), None


def stats_line(stats):
    """'H&M Chrome: hidden (N window(s) hidden, foreground taken: no, desktop: private)' (desktop only when the
    stats have it; + ', visible at close: K'), or None
    when stats isn't a dict. Never raises."""
    try:
        if not isinstance(stats, dict):
            return None
        fg = "YES" if stats.get("foreground_taken") else "no"
        text = f"H&M Chrome: hidden ({int(stats.get('windows_hidden') or 0)} window(s) hidden, foreground taken: {fg}"
        if stats.get("desktop") in ("private", "shared"):
            text += f", desktop: {stats['desktop']}"
        if stats.get("visible_at_close"):
            text += f", visible at close: {int(stats['visible_at_close'])}"
        if stats.get("watched") is False:
            text += ", not watched: no Win32"
        return text + ")"
    except Exception:
        return None
