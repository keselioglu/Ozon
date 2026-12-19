"""
Price-push lock (task #432): a content group never reads a price just before the price job changes it.

The 07:30 content job re-imports each product it improves (/v3/product/import), which carries the price
(and since task #432 the crossed-out price) it read from Ozon just before. On 2026-12-19 the 05:00 price
job ran late (its push 07:24-07:41) and overlapped the content job; an import built from a price read
taken before the price push would put the old price back. So:

- daily_price_update.py (--apply only) holds price_push.lock from its first push until price_plan.json is
  written. It waits at most PRICE_JOB_LOCK_WAIT_S (10 min) for a content group in flight, then pushes
  anyway (one line): prices never wait longer.
- improve_content.py / improve_content_hm.py (not in a dry run) hold it per group, from the group's price
  read to its last push, waiting at most CONTENT_PRICE_LOCK_WAIT_S (45 min); on a timeout they push nothing
  more that run.
- size_chart_push.py --apply (the size edit, owner 2026-12-19) holds it per Ozon page, from the page's price
  read to its last edit, with the same wait; on a timeout it pushes nothing more that run.

The file is {"pid", "name", "started", "started_ts"} (hm_chrome_lock's format and stale rules: dead pid,
taken before the last boot, older than 3 h -> taken over). Helpers never raise. Stdlib only.
"""
import os
import time

import hm_chrome_lock as _hcl

LOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "price_push.lock")
PRICE_JOB_LOCK_WAIT_S = 600
CONTENT_PRICE_LOCK_WAIT_S = 2700
POLL_S = 15
LOG_EVERY_S = 300


def _since(info):
    s = str((info or {}).get("started") or "")
    return s[11:16] if len(s) >= 16 else (s or "?")


def describe(info):
    info = info or {}
    return f"{info.get('name')} (pid {info.get('pid')}, since {_since(info)})"


def hold_for_prices(name, wait_s, path=None, sleep=time.sleep, clock=time.time, alive=_hcl.pid_alive,
                    log=print, waiting_text=None):
    """Takes the lock, waiting at most wait_s. -> (True, None) when taken, (False, holder info) when it is
    still held after wait_s (or the lock can't be written). Never raises.
    waiting_text(info) -> the line logged while waiting (at most every LOG_EVERY_S)."""
    path = path or LOCK_FILE
    start = clock()
    last_log = None
    try:
        while True:
            if _hcl._try_create(path, name):
                return True, None
            info = _hcl.read_lock(path)
            if _hcl.is_stale(info, now=clock(), alive=alive):
                log(f"Price push lock: taking over a stale lock ({info})")
                try:
                    os.remove(path)
                except OSError:
                    pass
                continue
            waited = clock() - start
            if waited >= wait_s:
                return False, info or {}
            if last_log is None or clock() - last_log >= LOG_EVERY_S:
                if waiting_text:
                    log(waiting_text(info or {}))
                else:
                    log(f"Price push lock held by {describe(info)}; {name} waits ({int(waited // 60)} min so far)")
                last_log = clock()
            sleep(min(POLL_S, wait_s - waited))
    except Exception as e:  # noqa: BLE001 - never stop a job over the lock file itself
        log(f"Price push lock: could not use {os.path.basename(path)} ({e}) - going on without it")
        return True, None


def release(path=None):
    """Removes the lock when this process holds it. Never raises."""
    try:
        _hcl.release(path or LOCK_FILE)
    except Exception:
        pass
