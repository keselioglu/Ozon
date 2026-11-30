"""
One user at a time for the shared H&M Chrome (hm_chrome_profile/ + remote-debugging PORT).

refresh_hm_stock.py (02:00 H&M stock) and run_new_products.py (03:00, H&M part via
hm_site.HMBrowser) both start Chrome on the same profile and port. They normally never overlap,
but after a power cut (2026-11-30) Task Scheduler's "start when available" started every daily job
at once. The second job would attach to, or terminate, the first one's browser.

    with hold("refresh_hm_stock"):
        ... start Chrome, use it, stop it ...

The lock is a file (hm_chrome.lock: {"pid", "name", "started"}) created atomically. If it is held,
the caller waits (log line every 5 min) up to `wait_s`, then raises ChromeBusy. A lock whose pid is
gone, or that is older than STALE_S, is taken over. Stdlib only.
"""
import json
import os
import time
from datetime import datetime

LOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hm_chrome.lock")
STALE_S = 3 * 3600
WAIT_S = 90 * 60
POLL_S = 15
LOG_EVERY_S = 300


class ChromeBusy(RuntimeError):
    """The H&M Chrome stayed in use by another job for the whole wait."""


def pid_alive(pid):
    """True if a process with this pid is running. Never signals the process."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_lock(path=LOCK_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def is_stale(info, now=None, alive=pid_alive):
    if not info:
        return True
    now = time.time() if now is None else now
    if now - float(info.get("started_ts") or 0) > STALE_S:
        return True
    return not alive(info.get("pid"))


def _try_create(path, name):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "name": name, "started": datetime.now().isoformat(timespec="seconds"),
                   "started_ts": time.time()}, f)
    return True


def acquire(name, wait_s=WAIT_S, path=LOCK_FILE, sleep=time.sleep, clock=time.time, alive=pid_alive, log=print):
    start = clock()
    last_log = None
    while True:
        if _try_create(path, name):
            return
        info = read_lock(path)
        if is_stale(info, now=clock(), alive=alive):
            log(f"H&M Chrome lock: taking over a stale lock ({info})")
            try:
                os.remove(path)
            except OSError:
                pass
            continue
        waited = clock() - start
        if waited >= wait_s:
            raise ChromeBusy(f"H&M Chrome still in use by {info.get('name')} (pid {info.get('pid')}, "
                             f"since {info.get('started')}) after waiting {int(waited // 60)} min")
        if last_log is None or clock() - last_log >= LOG_EVERY_S:
            log(f"H&M Chrome in use by {info.get('name')} (pid {info.get('pid')}, since {info.get('started')}); "
                f"{name} waits ({int(waited // 60)} min so far)")
            last_log = clock()
        sleep(POLL_S)


def release(path=LOCK_FILE):
    info = read_lock(path)
    if info and info.get("pid") == os.getpid():
        try:
            os.remove(path)
        except OSError:
            pass


class hold:
    def __init__(self, name, wait_s=WAIT_S, path=LOCK_FILE):
        self.name, self.wait_s, self.path = name, wait_s, path

    def __enter__(self):
        acquire(self.name, self.wait_s, self.path)
        return self

    def __exit__(self, *exc):
        release(self.path)
        return False
