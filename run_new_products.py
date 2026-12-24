"""
Daily "add new products to Ozon" job, M&S and H&M (scheduled task OzonSales_DailyNewProducts,
03:00 via run_new_products.bat). Business instruction 2026-11-25.

How many and which: daily_plan.json for today's UTC date (03:00 Moscow = 00:00 UTC, so the
job's day is the new UTC day). The owner sets it in the Ozon Sales app (Prioritization tab);
allocations are per brand x category ({"M&S": {"Pajama": 30}, "H&M": {"Dress": 20}}).
total 0 -> the job does nothing. The plan and the Ozon daily_create quota are hard caps;
whole products (all their in-stock sizes) are taken or left, never half a product.

Steps (each logged; any failure stops before the upload and is reported):
  0. (2026-12-14, owner: "use this url for MS ... For HM view-all") read the two all-products pages
     whole -- M&S https://www.marksandspencer.com.tr/tum-urunler/ (ms_listing.py, ~236 pages) and H&M
     women https://www2.hm.com/tr_tr/kadin/urune-gore-satin-al/view-all.html (~277 pages, hm_site) --
     listing pages only, no product page. Products not on Ozon (archived ones count as on Ozon), with a
     category we list and a size in stock, are saved to new_products_listing.json (scan_listings):
     the plan's candidates, for this run and for the app. Skipped when nothing may be created today.
  1. plan + quota -> what is left to create today, per brand x category: urgent categories take all
     their products first, medium ones share the rest, never ones get nothing (product_rules)
  2. M&S: the planned categories' products from step 0, urgent categories first, in site order ->
     each product page crawled fresh (today's price and stock) until the category's share is covered;
     M&S product reads end MS_READ_UNTIL_S after the run started
  3. H&M: the planned categories' products from the view-all pages read in step 0 (not read again),
     urgent categories first, in H&M's own ranking order -> product page details (hm_site, same
     Chrome profile as the 02:00 H&M stock job).
     When H&M blocks us (403/429, never retried by hm_site), the H&M part stops for the day (task
     #367): HM_BLOCK_STREAK blocked reads in a row -> one fresh session; HM_BLOCK_STREAK more -> stop.
     Also stops after HM_PART_MAX_MINUTES. What was found is kept; report hm_stopped / hm_blocked_reads.
     All H&M reading also ends HM_READ_UNTIL_S (2h30m) after the run started, and the H&M Chrome port
     and lock waits are bounded by it; past it the H&M part is skipped (task #369: the 03:00 job ran
     into its 4 h Task Scheduler limit on 2026-12-09/10). hm_stopped reason "run_time_limit"
     hm_site renews the H&M session every 30 product pages and once on a product 403; 3 products in a row
     still 403 right after a new session stop the H&M part too (report hm_blocked, task #372).
     report hm_reads = {product_reads, failed, failed_403, session_resets} (task #370)
  4. pick whole products per category until the plan is covered; build a separate reserve of
     +100% (daily_plan.reserve_for, owner 2026-12-18; was 15%) from products past their category's
     allocation -- used only to complete the day's total (short categories now, failed imports after
     step 8). Every category's share is built before any spare product.
  5. translate only the picked products that have no translation yet (auto_translate; task #398: the
     description is 300-480 characters from the source page's facts, M&S specs_json / H&M
     hm_catalog.specs_for_translation; report new_descriptions = {generated, min_chars, max_chars}).
     Task #413: up to TRANSLATE_WORKERS at once, TRANSLATE_AHEAD products ahead of the build, which still
     picks one product at a time in its own order (Translations; report translations)
  6. build Ozon items (same builders/rules as the existing uploads), drop offer_ids that
     already exist on Ozon and any offer_id that appears twice (ambiguous -> skip)
  7. upload (/v3/product/import), log to new_items_submitted.json / upload_tasks.jsonl
  8. wait for Ozon's import result, then push stock for the created offers ONLY (M&S: the
     fresh crawl count, H&M: 5 / 1 / 0) with the normal warehouse routing
  9. new_products_status.json + new_products_history.jsonl + a short Telegram message

Lock (new_products.lock, plain pid): a live run makes a second one exit 3. A lock whose pid isn't
running, written before the PC last started, unreadable, or 6 h old is taken over. A status still
"running" at the start of a real run = the previous run was cut off (PC restart, killed): one
"interrupted" line goes to new_products_history.jsonl and this run starts over (task #350).

A run that ends with exit code 0 prints "Done. New products <date>: ..." as its last line ("Done (dry
run). ..." for --dry-run); the log-new-products health check needs it (task #370).

    python run_new_products.py --dry-run     everything up to the upload, nothing written to
                                             Ozon or the state files, no translation calls
                                             (a placeholder translation tests the item build)
    python run_new_products.py               the real run (what the scheduled task does)
"""
import argparse
import json
import os
import random
import subprocess
import sys
import threading
import time
from time import perf_counter as _perf_counter
import traceback
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)

import daily_plan  # noqa: E402
import hm_chrome_lock  # noqa: E402  (stdlib only: pid_alive / last_boot_ts for the job's own lock)

STATUS_FILE = "new_products_status.json"
HISTORY_FILE = "new_products_history.jsonl"
DRYRUN_FILE = "new_products_dryrun.json"
LOCK_FILE = "new_products.lock"
LOCK_STALE_S = 9 * 3600    # a lock this old is never a live run (the job's time limit, 7h50m, is shorter)
INTERRUPTED_NOTE = "cut off before it finished (PC restart or process killed); no result recorded"
OVERSHOOT = 1.5            # look at this many more offers than needed (checks drop some)
# M&S: was 3.0 while the candidates came from products.csv, where ~170 offers a night were archived on
# Ozon and failed at build; the all-products candidates leave out archived offers too (2026-12-14)
MS_OVERSHOOT = 1.5
MAX_MS_PAGES_PER_LABEL = 400  # product pages fetched per M&S category at most (was 60 with the section walk)
# Owner 2026-12-16 ("start the job at 00.10 and run till 08:00 and check HM site slowly so it doesnt block"):
# the task starts at 00:10 with a 7h50m limit. Marks from the run's start: the product list (about 45-60 min, at most 70),
# H&M product pages slowly until HM_READ_UNTIL_S (04:30), then the M&S product pages (they also make up what
# H&M did not deliver) until MS_READ_UNTIL_S (05:10), building / translating until BUILD_UNTIL_S (06:50), then
# the upload, which never starts before the new Ozon day (03:00 local = 00:00 UTC, see job_day()).
MS_READ_UNTIL_S = 18000       # M&S product reads end 5 h after the run started
BUILD_UNTIL_S = 24000         # no further product is built (translated) 6h40m after the run started
RUN_LIMIT_TEXT = "7h50m"      # the scheduled task's own limit (00:10 -> 08:00)
# Task #473 (2026-12-24: a slow night ran to 08:26, Task Scheduler stopped the task at 08:00, result 0x41306):
# a hard end inside the task limit. The build stops at min(BUILD_UNTIL_S, RUN_END_S - UPLOAD_TAIL_RESERVE_S);
# every wait after the build (import, prices, the reject delay, the reserve re-uploads, the photo re-send,
# Telegram) is cut at RUN_END_S, so the status / history line, the Done line and exit 0 always come in time.
RUN_END_S = 27000             # 7h30m after the start: 07:40 for a 00:10 start, 20 min under the task limit
UPLOAD_TAIL_RESERVE_S = 3000  # 50 min kept for the upload, the import and price waits, stock and reject check
RESERVE_UPLOAD_MIN_S = 900    # a reserve re-upload / photo re-send only starts with 15 min or more left
STOCK_PUSH_MIN_S = 120        # the stock push (price read + push) needs 2 min
REJECT_CHECK_MIN_S = 60
TELEGRAM_MIN_S = 60
SLOW_PRODUCT_S = 60           # a product whose build (or refresh) takes longer gets a "slow product" line
NO_STOCK_LATER = "the 08:30 new products stock job pushes stock for new M&S offers still at 0"
PRODUCT_LIST_MAX_AGE_H = 3    # --product-list: a list built less than this long ago is not read again
# Task #474: site_products.py stops reading H&M after PRODUCT_LIST_MAX_MINUTES and still saves; the subprocess
# timeout stays 30 min above it so the step is never killed while it saves (2026-12-24: killed at 60 min, nothing
# saved). The list step takes about 45-60 min now (H&M's listing pages are slower than in 2026-12).
PRODUCT_LIST_MAX_MINUTES = 70
PRODUCT_LIST_TIMEOUT_S = (PRODUCT_LIST_MAX_MINUTES + 30) * 60
OZON_DAY_LOOKAHEAD_H = 3      # a run started in the last 3 h of the UTC day works for the next UTC day
UPLOAD_NOT_BEFORE_S = 300     # ... and uploads only once that day is 5 minutes old (03:05 local)
MS_SCAN_MAX_S = 2700          # the M&S all-products read stops after 45 min (normally ~10 min)
# Listing pages (36 products each) read per H&M section at most; a section stops as soon as the
# categories it supplies are covered. Was 6, then 25 for the per-category sections; the one view-all
# section had 277 pages on 2026-12-14.
HM_PAGES_PER_SECTION = 400
HM_ALL_PRODUCTS_NAME = "view-all"   # /tr_tr/kadin/urune-gore-satin-al/view-all.html: every women's product
# Task #367: 2026-12-09 14:54-00:11 and 2026-12-10 from 04:07 the H&M part kept reading while H&M
# answered 403 (~1,800 / 1,400 products, 3 requests each); the 02:00 H&M stock job was then blocked.
HM_BLOCK_STREAK = 10        # blocked reads in a row -> one fresh session; again -> stop the H&M part
HM_PART_MAX_MINUTES = 240   # the slow H&M read takes up to ~3h50m (was 60 while it read at full speed)
# The slow read (SlowHM, owner 2026-12-16). 2026-12-15/16 the job read 100-140 H&M product pages in ~12 min
# (one every 7 s) and H&M answered 403 from then on; the half-hourly stock job reads up to 20 product pages
# in a new session every 30 min and read 451 on 2026-12-15 without one block. So: groups of HM_GROUP_PAGES
# pages, HM_PAGE_GAP_S apart, each group in a new browser / new H&M session, one group every HM_GROUP_EVERY_S
# (about 45 pages an hour). A 403: the browser is closed and the next group starts HM_BLOCK_REST_S later;
# HM_BLOCKED_GROUPS_STOP blocked groups in a row end the H&M part for the night.
HM_GROUP_PAGES = 15
HM_PAGE_GAP_S = (20, 30)
HM_GROUP_EVERY_S = 20 * 60
HM_BLOCK_REST_S = 30 * 60
HM_BLOCKED_GROUPS_STOP = 3
HM_OPEN_FAILS_STOP = 3      # the H&M Chrome could not be started this many times in a row -> H&M part ends
HM_OVERSHOOT = 1.15         # H&M pages are scarce: read 15% over the share (M&S builds the reserve)
# Task #369: 2026-12-09/10 the H&M part ran 7-10 h and at 07:00 Task Scheduler ended the 03:00 job at its
# 4 h limit (result 0x41306). All H&M reading (the Chrome port and lock waits too) ends this long after
# the run started, whatever the M&S part took: 1h30m of the 4 h limit stays for pick / translate /
# upload / the import and price waits / the reject check.
HM_READ_UNTIL_S = 15600     # 4h20m (was 2h30m with the 03:00 start and the 4 h task limit)
# Task #372: report["hm_blocked"] when hm_site stopped reading product pages (3 products in a row still 403
# right after a new session); the Telegram message adds "H&M stopped early: <this>" (task #370)
HM_PRODUCT_PAGES_BLOCKED = "H&M product pages answered 403 even after a new session - H&M part stopped"
IMPORT_WAIT_S = 900
# Every category is read from the one all-products section since 2026-12-14 (owner); before, each had its
# own sections (elbise, pantolon + jean, ust, ic-camasir, ...).
HM_SECTIONS_FOR = {lbl: [HM_ALL_PRODUCTS_NAME] for lbl in daily_plan.CATEGORY_LABELS.values()}
HM_ALL_PRODUCTS_PATH = f"/tr_tr/kadin/urune-gore-satin-al/{HM_ALL_PRODUCTS_NAME}.html"
# 2026-12-15 (owner set Men H&M T-Shirt to medium): a men's category is the job label with this prefix
# ("Men T-Shirt", priority key "H&M/Men T-Shirt", site_categories.MEN_PREFIX), read from the men's view-all page
HM_MEN_ALL_PRODUCTS_PATH = "/tr_tr/erkek/urune-gore-satin-al/view-all.html"
MEN_PREFIX = "Men "
# The H&M all-products pages read by scan_listings() this run: {(path, page): (hits, total_pages)}.
# hm_candidates() gets them through CachedListing, so no page is read twice.
_HM_PAGES = {}
PLACEHOLDER_TRANSLATION = {"name": "Проверка", "description": "Проверка", "material_id": None,
                           "material_text": "Проверка", "material_composition": "Состав: проверка",
                           "care_text": "Проверка", "hashtags": "#a #b #c #d #e"}
# Task #413: one translation takes about 14 s (2026-12-15: 450 in 103 min, 12-16: 299 in 72 min); a 2,000-offer
# night needs about 500 new ones, ~120 min one at a time, in a ~130 min window between the end of the M&S reads
# and BUILD_UNTIL_S. The build now translates the next TRANSLATE_AHEAD products of its own order in the
# background, TRANSLATE_WORKERS at a time (Translations); every pick decision stays in the build loop, in order.
# 1 = one at a time inside the build loop, as before.
TRANSLATE_WORKERS = 4
TRANSLATE_AHEAD = 8
_TRANSLATION_LOCK = threading.Lock()   # ozon_translations.py is read and rewritten whole by every append
_CLIENT_LOCK = threading.Lock()        # one Anthropic client per run, shared by the translation threads
# Task #475 (2026-12-24: 66 products built in 4h11m on a slow-network night): one translation call may take at most
# this long (the SDK default is 600 s with 2 retries), so one hung call costs one product, not the build window.
TRANSLATE_TIMEOUT_S = 120
TRANSLATE_MAX_RETRIES = 1
BUILD_PROGRESS_EVERY = 50              # a "  build: ..." progress line every N products tried


def log(msg=""):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# --- the Ozon day (owner 2026-12-16: the job starts at 00:10 local, before Ozon's day begins) ---

def job_day(now=None):
    """The Ozon day (UTC date, YYYY-MM-DD) this run creates its offers in. Ozon's daily_create limit and
    daily_plan's dates follow the UTC day, which starts at 03:00 local time: a run started in the last
    OZON_DAY_LOOKAHEAD_H hours of a UTC day (00:10 local = 21:10 UTC) reads and builds for the NEXT day and
    uploads once it has begun (seconds_until_day). Any other start: the current UTC day, as before."""
    now = now or datetime.now(timezone.utc)
    return (now + timedelta(hours=OZON_DAY_LOOKAHEAD_H)).strftime("%Y-%m-%d")


def seconds_until_day(day, now=None):
    """Seconds until the upload for Ozon day `day` may start (UPLOAD_NOT_BEFORE_S into that UTC day);
    0 when it already may, or when `day` can't be read. Never raises."""
    try:
        start = datetime.strptime(str(day), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 0
    now = now or datetime.now(timezone.utc)
    return max(0.0, (start + timedelta(seconds=UPLOAD_NOT_BEFORE_S) - now).total_seconds())


def trim_to_quota(chosen, quota_left):
    """(kept, dropped): whole products in their order while their offers fit in quota_left (None = no
    limit known: all kept). Used when the quota could only be read once the Ozon day had begun."""
    if quota_left is None:
        return list(chosen), []
    kept, dropped, room = [], [], max(0, int(quota_left))
    for entry in chosen:
        n = len(entry[2])
        if n <= room:
            kept.append(entry)
            room -= n
        else:
            dropped.append(entry)
    return kept, dropped


# --- the run's hard end (task #473) ------------------------------------------------------------

_RUN_END = {"at": None, "text": ""}    # time.monotonic() value of the run's RUN_END_S mark, set by run()


def set_run_end(started):
    """Sets the run's hard end (RUN_END_S after `started`) on the time.monotonic() clock. -> that value."""
    at = time.monotonic() + (started.timestamp() + RUN_END_S - time.time())
    _RUN_END.update(at=at, text=(started + timedelta(seconds=RUN_END_S)).strftime("%H:%M"))
    return at


def time_left_s():
    """Seconds left before the run's hard end; None when no end is set (not inside run())."""
    if _RUN_END.get("at") is None:
        return None
    return _RUN_END["at"] - time.monotonic()


def run_end_note(report, step, what):
    """Records (once per step) that the run end cut `step`: what = "skipped" | "shortened";
    report["run_end_reached"] = {at, end, skipped [steps], shortened [steps]} (additive)."""
    d = report.setdefault("run_end_reached", {"at": datetime.now().strftime("%H:%M:%S"),
                                              "end": _RUN_END.get("text") or "", "skipped": [], "shortened": []})
    if step in d.setdefault(what, []):
        return
    d[what].append(step)
    log(f"! run end {_RUN_END.get('text') or ''} reached: {step} {what} (task time limit {RUN_LIMIT_TEXT}; "
        f"{NO_STOCK_LATER})")


def may_run(report, step, need_s):
    """True when `step` (needing about need_s seconds) fits before the run end; else noted as skipped."""
    left = time_left_s()
    if left is None or left >= need_s:
        return True
    run_end_note(report, step, "skipped")
    return False


def wait_budget(report, step, wanted_s):
    """-> (seconds, cut): how long `step` may wait (wanted_s, or what is left before the run end, at least 0);
    cut True when that is less than wanted_s (noted as shortened, or skipped when nothing is left)."""
    left = time_left_s()
    if left is None or left >= wanted_s:
        return wanted_s, False
    if left <= 0:
        run_end_note(report, step, "skipped")
        return 0, True
    run_end_note(report, step, "shortened")
    return left, True


def note_step_time(report, name, t0):
    """Logs and records (report["step_seconds"], additive) how long a step took; t0 = its time.monotonic()."""
    sec = round(time.monotonic() - t0, 1)
    report.setdefault("step_seconds", {})[name] = sec
    log(f"  step time: {name} took {int(sec // 60)} min {int(sec % 60)} s")
    return sec


def kill_process_tree(pid):
    """Task #475: ends a process and every process it started (Windows: taskkill /PID <pid> /T /F; elsewhere
    the process itself). Only that pid's own tree: an H&M Chrome another job started is not in it. -> True when
    the kill command ran without an error. Never raises."""
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=60,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.returncode == 0
        import signal
        os.kill(int(pid), signal.SIGKILL)
        return True
    except Exception:
        return False


def refresh_product_list(now=None, run=None, popen=subprocess.Popen):
    """--product-list (the 00:10 task, owner 2026-12-16): build the local product list (site_products.py: the
    M&S and H&M listing pages, about 45-60 min, H&M cut at
    PRODUCT_LIST_MAX_MINUTES) as the job's first step, so it never reads H&M at the same time as
    a separate product-list task. A list built less than PRODUCT_LIST_MAX_AGE_H ago is kept. Output goes to
    product_list_<local date>.log with the lines the log-product-list check needs. -> "fresh" | "built" |
    "failed"; never raises (a failed list only means scan_listings() falls back to an older list or its own read).
    Task #475: on a timeout site_products.py and everything it started (its H&M Chrome) are killed
    (kill_process_tree); on 2026-12-24 a timed-out list's Chrome still ran 11 h later on an 8 GB PC.
    run: a subprocess.run-like stand-in (tests; no tree kill then, the pid is not known); popen: Popen's."""
    try:
        import site_products
        if site_products.listing_is_fresh(max_age_hours=PRODUCT_LIST_MAX_AGE_H):
            log(f"Product list: built less than {PRODUCT_LIST_MAX_AGE_H} h ago -- not read again")
            return "fresh"
    except Exception as e:
        log(f"  (product list age not known: {type(e).__name__}: {e})")
    now = now or datetime.now()
    path = os.path.join(HERE, f"product_list_{now:%Y-%m-%d}.log")
    log(f"Product list: reading the M&S and H&M listing pages (site_products.py, about 45-60 min, at most "
        f"{PRODUCT_LIST_MAX_MINUTES} min; log "
        f"{os.path.basename(path)})...")
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"[{now:%d/%m/%Y %H:%M:%S}] Starting product list (first step of the new products job)\n")
            f.flush()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            cmd = [sys.executable, "-u", os.path.join(HERE, "site_products.py"),
                   "--max-minutes", str(PRODUCT_LIST_MAX_MINUTES)]
            kw = dict(cwd=HERE, stdout=f, stderr=subprocess.STDOUT, creationflags=flags,
                      env=dict(os.environ, PYTHONUTF8="1"))
            if run is not None:
                rc = run(cmd, timeout=PRODUCT_LIST_TIMEOUT_S, **kw).returncode
            else:
                proc = popen(cmd, **kw)
                try:
                    rc = proc.wait(timeout=PRODUCT_LIST_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    killed = kill_process_tree(proc.pid)
                    try:
                        proc.kill()
                        proc.wait(timeout=30)
                    except Exception:
                        pass
                    mins = round(PRODUCT_LIST_TIMEOUT_S / 60)
                    f.write(f"[{datetime.now():%d/%m/%Y %H:%M:%S}] Timed out after {mins} min - stopped it and "
                            f"its browser\n")
                    log(f"Product list: timed out after {mins} min - stopped it and its browser"
                        + ("" if killed else " (taskkill reported an error)"))
                    log(f"! Product list not built: site_products.py did not finish within {mins} min "
                        f"-- the job goes on without a fresh list (the saved list or its own site read)")
                    return "failed"
            f.write(f"[{datetime.now():%d/%m/%Y %H:%M:%S}] Finished with exit code {rc}\n")
        log(f"Product list: finished with exit code {rc}")
        return "built" if rc == 0 else "failed"
    except subprocess.TimeoutExpired:
        log(f"! Product list not built: site_products.py did not finish within {PRODUCT_LIST_TIMEOUT_S // 60} min "
            f"-- the job goes on without a fresh list (the saved list or its own site read)")
        return "failed"
    except Exception as e:   # the log not writable, python not started
        log(f"! Product list not built: {type(e).__name__}: {str(e)[:200]}")
        return "failed"


# --- 1. what is left to create today -------------------------------------------------------

LIVE_IDS_OUT = None   # None = catalog_status.LIVE_IDS_OUT (repo-root catalog_live_offer_ids.json)


def live_offer_ids_now():
    """Every offer on Ozon now (read-only paging), so the plan does not count products uploaded
    since the cached files were built. None if Ozon can't be read (the cached files are used)."""
    try:
        from catalog_status import live_offer_ids
        ids = live_offer_ids()
        log(f"Ozon: {len(ids)} offer(s) on the account (left out of the plan)")
    except Exception as e:
        log(f"Ozon offer list not read ({e}) -- plan uses the cached list")
        return None
    # task #202: save it, so the app's 'Available' number counts today's account (the old 10:00
    # catalog_status.py job that wrote this file is retired). Never changes the result.
    try:
        import catalog_status
        catalog_status.write_live_ids(LIVE_IDS_OUT or catalog_status.LIVE_IDS_OUT, ids,
                                      datetime.now().isoformat(timespec="seconds"))
    except Exception as e:
        log(f"! live id snapshot not saved: {e}")
    return ids


def targets_for_today(today, test_products=None, test_offers=None, day_started=True, candidates=None):
    """candidates (task #441, the product-database path): the plan's candidates (product_rules.db_candidates:
    the database's ready products) instead of the site list's; needs the saved rules.
    day_started=False (the Ozon day `today` has not begun yet, a 00:10 start): the quota Ozon shows now is
    the day before's, so the plan counts on the full daily limit; run() reads the real one before the upload.
    -> (remaining dict from daily_plan.remaining_today, {(brand, label): offers wanted},
    open_brands) -- open_brands: brands that may take any category (fill_remainder with no
    allocation for them). test_products=N (owner's pre-run tests, 2026-11-26): a REAL run of
    about N whole products under the saved rules -- the day's number becomes the offers of the
    first N planned products and what was already created today is not counted."""
    from upload_to_ozon import check_quota
    import product_rules as pr
    rules, cached = None, {}
    if (test_products or test_offers) and not pr.rules_exist():
        raise RuntimeError("--test / --test-offers need the saved rules (new_product_rules.json)")
    if pr.rules_exist():
        # Owner rules (app: New Product Adding): daily number, price limits, priorities -- the
        # last saved ones decide now. The split per category comes from the cached data; the
        # site may differ a little, the reserve covers that.
        rules = pr.load_rules()
        live = live_offer_ids_now()
        if candidates is None:
            candidates = pr.load_candidates() if live is None else pr.load_candidates(live_offer_ids=live)
        if test_products:
            first = pr.build_plan(dict(rules, daily_offers=max(rules["daily_offers"], 200)), candidates)
            first = sorted(first["products"], key=lambda p: -pr.WEIGHTS[p["level"]])[:test_products]
            rules = dict(rules, daily_offers=sum(p["offers"] for p in first) or test_products)
            log(f"TEST run: ~{test_products} products -> {rules['daily_offers']} offers (today's earlier "
                "uploads not counted)")
        elif test_offers:
            # owner's extra one-off test runs (2026-11-27): N offers under the saved priorities and
            # price limits; today's earlier uploads are not counted
            rules = dict(rules, daily_offers=test_offers)
            log(f"TEST run: {test_offers} offers (today's earlier uploads not counted)")
        day, preview = pr.plan_day_from_rules(rules, candidates)
        plan = {"version": 1, "default": day, "overrides": {}}
        for c in candidates:
            if not pr.price_block(c.get("cost_try"), rules):
                cached.setdefault((c["brand"], c["label"]), []).append(c)
        log(f"Rules: daily {rules['daily_offers']}, min sale ${rules['min_sale_usd']}, max sale "
            f"${pr.max_sale_limit(rules)}, non-medium priorities {rules.get('priorities') or '-'}; "
            f"cached plan {preview['total']} offers / {len(preview['products'])} products")
    elif candidates is not None:
        raise RuntimeError("no saved rules (new_product_rules.json)")
    else:
        plan = daily_plan.load_plan()
        day = daily_plan.plan_for_date(plan, today)
    quota = check_quota()
    q_left = None
    if quota:
        dc = quota.get("daily_create", {})
        q_left = dc.get("limit", 0) - (dc.get("usage", 0) if day_started else 0)
    if not day_started:
        log(f"Ozon day {today} has not begun yet (it starts at 00:00 UTC): planning with the full daily "
            f"limit ({q_left}); the real quota is read before the upload")
    created_total, created_by_cat = daily_plan.created_today(today=today)
    if test_products or test_offers:
        created_total, created_by_cat = 0, {}
    remaining = daily_plan.remaining_today(plan, q_left, created_total, created_by_cat, today)
    log(f"Plan {today}: total {day['total']}, created so far {created_total}, quota left {q_left} "
        f"-> {remaining['total']} new offer(s) may be created; fill_remainder {remaining['fill_remainder']}")
    want = {k: n for k, n in remaining["per_category"].items() if n > 0}
    open_brands = set()
    if remaining["fill_remainder"] and remaining["total"] > sum(want.values()):
        open_brands = {"M&S", "H&M"}
    remaining["plan_total"] = day["total"]
    remaining["created_before"] = created_total
    remaining["quota_left"] = q_left
    remaining["rules"] = rules
    remaining["cached"] = cached
    return remaining, want, open_brands


def _weight(remaining, brand, label):
    import product_rules as pr
    rules = remaining.get("rules")
    return pr.WEIGHTS[pr.priority_of(rules, brand, label)] if rules else 0


def price_ok(cost_try, remaining):
    import product_rules as pr
    rules = remaining.get("rules")
    return rules is None or not pr.price_block(cost_try, rules)


def labels_for(brand, want, open_brands):
    labels = [lbl for (b, lbl) in want if b == brand]
    if brand in open_brands:
        labels += [lbl for lbl in daily_plan.CATEGORY_LABELS.values() if lbl not in labels]
    return labels


def needed(brand, label, want, remaining):
    """Offers to look for in one category: its allocation (or the day's total) plus the reserve
    share (daily_plan.reserve_for, 100% since 2026-12-18), so spare products exist to complete the target."""
    n = want.get((brand, label)) or remaining["total"]
    return n + daily_plan.reserve_for(n)


def hm_goal(label, want, remaining):
    """Offers to look for in one H&M category: its share x HM_OVERSHOOT. No reserve on top (needed() adds
    the reserve): every H&M page is read slowly, and M&S builds the day's reserve."""
    return (want.get(("H&M", label)) or remaining["total"]) * HM_OVERSHOOT


def ms_top_up(want, remaining, report):
    """Owner 2026-12-16 (2026-12-16 03:00: H&M was blocked after 100 pages and delivered 272 of its 945
    offers; the day ended at 1,323 of 1,800): what H&M did not find goes to M&S. The H&M shortfall (each H&M
    category's share minus the offers found) is shared among the M&S categories that still have products
    beyond their own share, by the owner's priorities (product_rules.allocate). `want` is changed in place;
    report["ms_top_up"] = {hm_short, added: {label: n}}. Call after the H&M read, before the M&S read.
    -> offers added. Without the owner's rules (daily_plan.json, tests) nothing changes."""
    rules = remaining.get("rules")
    if not rules:
        return 0
    import product_rules as pr
    short = sum(max(0, n - ((report.get("hm_found") or {}).get(l) or {}).get("offers_est", 0))
                for (b, l), n in want.items() if b == "H&M")
    if short <= 0:
        return 0
    room = {}
    for (b, l), cands in (remaining.get("cached") or {}).items():
        if b == "M&S":
            spare = sum(c.get("offers") or 0 for c in cands) - want.get((b, l), 0)
            if spare > 0:
                room[pr.cat_key(b, l)] = spare
    extra = pr.allocate(short, room, {k: pr.priority_of_key(rules, k) for k in room})
    added = {k.split("/", 1)[1]: n for k, n in extra.items() if n > 0}
    for l, n in added.items():
        want[("M&S", l)] = want.get(("M&S", l), 0) + n
    report["ms_top_up"] = {"hm_short": short, "added": added}
    log(f"H&M found {short} offer(s) fewer than its share -> M&S adds {sum(added.values())}: {added or '-'}")
    return sum(added.values())


# --- 2. M&S candidates -----------------------------------------------------------------------

def ms_sections(label):
    inv = {}
    try:
        with open("category_inventory.json", encoding="utf-8") as f:
            inv = json.load(f)
    except (OSError, ValueError):
        pass
    secs = ((inv.get("discovery_found") or {}).get("sections") or {}).get(label) or []
    if not secs:
        import category_priority as cp
        secs = [{"name": r.get("Category Name (TR)"), "url": r.get("Full URL"), "priority": r.get("Proprity")}
                for r in cp.load_priority_categories() if cp.is_supported_category(r.get("Category Name (TR)"), r.get("Full URL"))
                and daily_plan.category_label_for_name(r.get("Category Name (TR)")) == label]
    # Sections named after the category first (e.g. "Bluz" before a T-shirt section that happens
    # to hold a few blouses), then by priority.
    return sorted(secs, key=lambda s: (daily_plan.category_label_for_name(s.get("name") or "") != label,
                                       float(s.get("priority") or 9999)))


def _in_stock_count(rows):
    return sum(1 for r in rows if (r.get("stock_count") or 0) > 0)


def ms_offer_counter():
    """Task #424 (2026-12-18: 190 M&S products dropped at build with "no size/colour could be mapped", and the
    read had stopped early because it counted their sizes): -> rows -> the offers build_ozon_item can map
    (upload_to_ozon.mappable_offer_count). If that can't be loaded, or fails on a product, the in-stock size
    count as before, so the night never breaks."""
    try:
        import upload_to_ozon as u
        fn = u.mappable_offer_count
    except Exception as e:
        log(f"  ! M&S: mappable-size count not available ({type(e).__name__}: {e}) - counting in-stock sizes")
        return _in_stock_count

    def count(rows):
        try:
            return fn(rows)
        except Exception:
            return _in_stock_count(rows)
    return count


def ms_candidates(labels, want, remaining, report, deadline=None, clock=time.monotonic):
    """-> {label: [ {url, name, rows} ... ]} freshly crawled, not on Ozon, in site order.
    Since 2026-12-14 the products are the plan's candidates (remaining["cached"]): the M&S all-products
    page read by scan_listings(), or products.csv when it could not be read. Each product page is read
    now (today's price and stock) until the category's share + reserve x MS_OVERSHOOT is covered, at most
    MAX_MS_PAGES_PER_LABEL pages a category. Categories in priority order (urgent first). No product page
    is read once clock() reaches `deadline` (the run's MS_READ_UNTIL_S mark; None = none); report
    ms_stopped says which categories were cut short. The section walk (ms_sections) is no longer used.
    Task #424: only offers the build can map count towards the goal (ms_offer_counter); a product in stock
    with none is skipped and counted in report["ms_unmappable"] {label: products}."""
    import category_priority as cp
    import crawler
    if not labels:
        return {}
    labels = sorted(labels, key=lambda lbl: -_weight(remaining, "M&S", lbl))   # stable: urgent first
    log(f"M&S: categories {labels}; reading live M&S offers on Ozon...")
    live = cp.fetch_live_ms_identifiers()
    count = ms_offer_counter()
    out = {}
    cut = []
    for label in labels:
        goal = needed("M&S", label, want, remaining) * MS_OVERSHOOT
        got, fetched, picked, unmappable = 0, 0, [], 0
        for c in (remaining.get("cached") or {}).get(("M&S", label), []):
            if got >= goal or fetched >= MAX_MS_PAGES_PER_LABEL:
                break
            if deadline is not None and clock() >= deadline:
                cut.append(label)
                break
            fetched += 1
            try:
                rows = crawler.extract_product(c["url"]) or []
            except Exception as e:
                log(f"    ! could not re-read {c['url']}: {e}")
                continue
            if not rows or cp.product_already_live(rows[0].get("ms_article_code"), rows[0].get("parent_sku"), live):
                continue
            n = count(rows)
            if not n and any((r.get("stock_count") or 0) > 0 for r in rows):
                unmappable += 1      # in stock, but no size the build can map (task #424)
                continue
            if n and price_ok(rows[0].get("price"), remaining):
                picked.append({"url": c["url"], "name": rows[0].get("name") or c["name"], "rows": rows})
                got += n
        skipped = f", {unmappable} product(s) skipped: no size could be mapped" if unmappable else ""
        log(f"  M&S {label}: {len(picked)} product(s) found (~{got} offer(s)), {fetched} page(s) checked{skipped}")
        report["ms_found"][label] = {"products": len(picked), "offers_est": got}
        if unmappable:
            report.setdefault("ms_unmappable", {})[label] = unmappable
        out[label] = picked
    if cut:
        log(f"  M&S: product reads stopped at the {hm_limit_text(MS_READ_UNTIL_S)} mark; short: {cut}")
        report["ms_stopped"] = {"reason": "run_time_limit", "categories": cut,
                                "at": datetime.now().strftime("%H:%M:%S")}
    return out


# --- 3. H&M candidates -----------------------------------------------------------------------

def wait_for_hm_port(max_wait_s=1800):
    """The 02:00 H&M stock job uses the same Chrome port; wait if it's still running."""
    import urllib.request
    from refresh_hm_stock import PORT
    t0 = time.time()
    while time.time() - t0 < max_wait_s:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2).close()
        except OSError:
            return True
        log("  H&M Chrome port busy (H&M stock job still running?) -- waiting 60 s")
        time.sleep(60)
    return False


class HMBlockStop:
    """When the new-products H&M part stops (task #367). Every listing/product read answered with
    hm_site.HMBlocked (403/429) counts: blocked_reads (total) and streak (in a row). A successful read or a
    404/gone answer resets the streak; other errors neither count nor reset it. The first time the streak
    reaches HM_BLOCK_STREAK: one fresh session (hm.fresh_session()), streak reset -- unless open_home()
    already used its fresh session on a blocked home page (hm.home_state) or the new session's home page
    is still blocked: then stop. The second time: stop. time_up(): stop once the H&M part has run more
    than HM_PART_MAX_MINUTES (clock: seconds, injectable), or (task #369) once clock() reaches
    `deadline` (a clock() value, None = none: the run's HM_READ_UNTIL_S mark). Once stopped, `reason` is
    set and no H&M request may follow."""

    def __init__(self, hm, clock=time.monotonic, log=None, deadline=None):
        self.hm, self.clock = hm, clock
        self.log = log or globals()["log"]
        self.deadline = deadline
        self.started = clock()
        self.streak = 0
        self.blocked_reads = 0
        self.statuses = set()    # HTTP statuses of the blocked reads
        home = getattr(hm, "home_state", None)
        self.home_blocked = isinstance(home, dict) and bool(home.get("blocked"))
        self.fresh_done = False
        self.fresh_sessions = 0  # hm.fresh_session() calls (report hm_reads.session_resets, task #370)
        self.reason = None       # "blocked" | "time_limit" | "run_time_limit" (task #369) once stopped
        self.at = None

    @property
    def stopped(self):
        return self.reason is not None

    def status_text(self):
        return "/".join(str(s) for s in sorted(self.statuses, key=str)) or "403"

    def _stop(self, reason):
        if self.reason is None:
            self.reason = reason
            self.at = datetime.now().strftime("%H:%M:%S")

    def time_up(self):
        """Call before each listing page and each product read. -> True when the H&M part must stop."""
        if self.reason is None:
            now = self.clock()
            if self.deadline is not None and now >= self.deadline:
                self._stop("run_time_limit")
            elif now - self.started > HM_PART_MAX_MINUTES * 60:
                self._stop("time_limit")
        return self.stopped

    def read_ok(self):
        """A read that H&M answered (a page, or 404/gone)."""
        self.streak = 0

    def read_blocked(self, status=None):
        """A read answered with HMBlocked. -> True when the H&M part must stop now."""
        self.blocked_reads += 1
        self.streak += 1
        if isinstance(status, int) and not isinstance(status, bool):
            self.statuses.add(status)
        if self.streak < HM_BLOCK_STREAK:
            return False
        self.streak = 0
        if self.fresh_done or self.home_blocked:
            self._stop("blocked")
            return True
        self.fresh_done = True
        self.log(f"  H&M: {HM_BLOCK_STREAK} reads in a row answered {self.status_text()} - fresh session, "
                 f"cookies cleared")
        fresh = getattr(self.hm, "fresh_session", None)
        if callable(fresh):
            self.fresh_sessions += 1
            try:
                state = fresh(log=self.log)
            except Exception as e:   # HMBrowser.fresh_session never raises; a stand-in might
                self.log(f"  H&M: fresh session failed: {type(e).__name__}: {str(e)[:120]}")
                state = None
            if isinstance(state, dict) and state.get("blocked"):
                self._stop("blocked")
                return True
        return False

    def stop_line(self, sections_not_read):
        if self.reason == "run_time_limit":
            return (f"  H&M: stopping the H&M read, the run is {hm_limit_text()} old (task time limit "
                    f"{RUN_LIMIT_TEXT}); {sections_not_read} section(s) not read")
        if self.reason == "time_limit":
            return (f"  H&M: the H&M part has run {HM_PART_MAX_MINUTES} min - stopping "
                    f"({sections_not_read} section(s) not read)")
        return (f"  H&M: still answering {self.status_text()} after a fresh session - stopping the H&M part "
                f"({self.blocked_reads} read(s) answered {self.status_text()}, {sections_not_read} section(s) "
                f"not read)")


def hm_limit_text(seconds=None):
    """HM_READ_UNTIL_S (or `seconds`) as e.g. "2h30m" (task #369)."""
    s = int(HM_READ_UNTIL_S if seconds is None else seconds)
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def hm_sections(labels):
    """The H&M listing sections the labels are read from, in label order, each once."""
    sections = []
    for lbl in labels:
        if lbl.startswith(MEN_PREFIX):
            paths = [HM_MEN_ALL_PRODUCTS_PATH] if lbl[len(MEN_PREFIX):] in HM_SECTIONS_FOR else []
        else:
            paths = [f"/tr_tr/kadin/urune-gore-satin-al/{name}.html" for name in HM_SECTIONS_FOR.get(lbl, [])]
        for path in paths:
            if path not in sections:
                sections.append(path)
    return sections


def hm_skipped_for_time(report, labels):
    """Task #369: the run is already past its HM_READ_UNTIL_S mark when the H&M part would start (or
    after the Chrome port wait): no H&M read at all. Logs one line and sets report["hm_stopped"]."""
    log(f"H&M skipped: the run is already {hm_limit_text()} old (task time limit {RUN_LIMIT_TEXT})")
    report["hm_stopped"] = {"reason": "run_time_limit", "blocked_reads": 0,
                            "sections_not_read": len(hm_sections(labels)),
                            "at": datetime.now().strftime("%H:%M:%S")}


def hm_renewals(hm, default=0):
    """hm.renewals (task #372's new H&M sessions in HMBrowser.product()) when it is an int, else `default`
    (a stand-in without it). Never raises (task #370, hm_reads.session_resets)."""
    n = getattr(hm, "renewals", None)
    return n if isinstance(n, int) and not isinstance(n, bool) else default


def hm_candidates(labels, want, remaining, report, hm, clock=time.monotonic, deadline=None):
    """-> {label: [ {rec, detail} ... ]} not on Ozon, in H&M ranking order. Stops early when H&M
    blocks us or after HM_PART_MAX_MINUTES (HMBlockStop, task #367), or once clock() reaches `deadline`
    (task #369: the run's HM_READ_UNTIL_S mark, a clock() value; None = none); what was found until
    then is kept.
    Task #372: hm_site.HMBrowser.product() renews the H&M session itself (every 30 product pages, and once
    on a 403); once it sets `product_pages_blocked` (3 products in a row still 403 right after a new
    session) the H&M part stops here too: one "  ! H&M product pages blocked (403): ..." line,
    skips["product pages blocked (403)"], report["hm_blocked"], no further listing or product read. A
    stand-in without the attribute behaves as before.
    Task #370: report["hm_reads"] = {product_reads, failed, failed_403, session_resets}: product page reads
    started, those that raised, those answered 403, and the new H&M sessions (#367's HMBlockStop fresh
    sessions + #372's hm.renewals during these reads; 0 for a stand-in without `renewals`).
    2026-12-14: every category reads the one all-products section (HM_SECTIONS_FOR); `hm` is a CachedListing
    in the real run, so the pages scan_listings() already read are not read again. With the owner's rules the
    categories are read in passes by priority (urgent ones first, then medium), so a block or a time limit
    costs the medium ones first; without rules (tests, daily_plan.json) one pass as before.
    sections_not_read counts the (pass, section) reads not done."""
    import hm_catalog as hc
    import hm_inventory as hi
    from hm_site import HMBlocked
    if not labels:
        return {}
    guard = HMBlockStop(hm, clock=clock, log=log, deadline=deadline)
    reads = {"product_reads": 0, "failed": 0, "failed_403": 0}
    renew0 = hm_renewals(hm)   # task #370: #372's renewals before these reads (open_home()'s not counted)
    live = hi.live_hm_articles()
    weights = sorted({_weight(remaining, "H&M", lbl) for lbl in labels}, reverse=True)
    passes = [[lbl for lbl in labels if _weight(remaining, "H&M", lbl) == w] for w in weights]
    work = [(n, plabels, path) for n, plabels in enumerate(passes) for path in hm_sections(plabels)]
    goal = {lbl: hm_goal(lbl, want, remaining) for lbl in labels}
    got = Counter()
    out = defaultdict(list)
    seen = set()       # (pass, article): each article once per pass
    counted = set()    # articles whose skip reason is counted (once, whatever the passes)
    skips = Counter()
    # labels each section can supply: a section is read only while one of them is still short
    serves = {p: [l for l in labels if p in hm_sections([l])] for _n, _l, p in work}
    sections_not_read = 0
    pages_blocked = False    # task #372: hm.product_pages_blocked -> no further H&M read
    for i, (pass_no, plabels, path) in enumerate(work):
        if guard.time_up():
            sections_not_read = len(work) - i
            break
        short = [lbl for lbl in serves[path] if lbl in plabels] or plabels
        page, total = 1, 1
        while page <= min(total, HM_PAGES_PER_SECTION):
            if all(got[l] >= goal[l] for l in short):
                break
            if guard.time_up():
                break
            try:
                hits, total = hm.listing(path, page)
            except Exception as e:  # 2026-11-27 03:00: one aborted page fetch killed the whole run
                log(f"  ! H&M {path.rsplit('/', 1)[-1]} page {page} unreadable, skipping the rest of "
                    f"this section: {str(e)[:160]}")
                skips["listing page unreadable"] += 1
                page += 1
                if isinstance(e, HMBlocked):
                    guard.read_blocked(getattr(e, "status", None))
                break
            guard.read_ok()
            page += 1
            men = path == HM_MEN_ALL_PRODUCTS_PATH
            for h in hits:
                rec = hc.summarize_hit(h, men=True) if men else hc.summarize_hit(h)
                if (pass_no, rec["article"]) in seen:
                    continue
                seen.add((pass_no, rec["article"]))
                why = hc.skip_reason(rec, live)
                if not why and not price_ok(rec.get("price_try"), remaining):
                    why = "outside the price limits"
                label = daily_plan.category_label_for_type(rec["type_id"]) if not why else None
                if label and men:
                    label = MEN_PREFIX + label
                if why or label not in goal:
                    if rec["article"] not in counted:
                        counted.add(rec["article"])
                        skips[why or "category not planned"] += 1
                    continue
                if label not in plabels or got[label] >= goal[label]:
                    continue   # another pass's category, or this one is covered
                if guard.time_up():
                    break
                blocked = False
                reads["product_reads"] += 1
                try:
                    detail = hm.product(rec["article"])
                except Exception as e:
                    log(f"  ! H&M product {rec['article']} unreadable: {str(e)[:120]}")
                    detail = None
                    reads["failed"] += 1
                    if getattr(e, "status", None) == 403:
                        reads["failed_403"] += 1
                    if isinstance(e, HMBlocked):
                        blocked = True
                        guard.read_blocked(getattr(e, "status", None))
                    if getattr(hm, "product_pages_blocked", False) is True:
                        pages_blocked = True
                        n = sum(len(v) for v in out.values())
                        log(f"  ! H&M product pages blocked (403): H&M part stopped, {n} product(s) found "
                            f"before the block")
                        skips["product pages blocked (403)"] += 1
                        # SlowHM says why it stopped (3 blocked groups, or the H&M Chrome would not start)
                        why_stopped = getattr(hm, "stop_text", None)
                        report["hm_blocked"] = why_stopped if isinstance(why_stopped, str) and why_stopped \
                            else HM_PRODUCT_PAGES_BLOCKED
                        break
                else:
                    guard.read_ok()   # a page, or 404/gone (None)
                if not detail:
                    # task #369: a page H&M refused (403/429) is counted apart from a gone one
                    skips["product page blocked (403/429)" if blocked else "product page gone"] += 1
                    if guard.stopped:
                        break
                    continue
                out[label].append({"rec": rec, "detail": detail})
                got[label] += len(hc.sellable_sizes(rec))
            if guard.stopped or pages_blocked:
                break
        log(f"  H&M {path.rsplit('/', 1)[-1]}: read up to page {page - 1}/{total}"
            + (f" (pass {pass_no + 1}/{len(passes)}: {', '.join(plabels)})" if len(passes) > 1 else ""))
        if guard.stopped:
            sections_not_read = len(work) - i
            break
        if pages_blocked:
            break
    report["hm_blocked_reads"] = guard.blocked_reads
    renewed = max(0, hm_renewals(hm, renew0) - renew0)
    report["hm_reads"] = dict(reads, session_resets=guard.fresh_sessions + renewed)
    if guard.stopped:
        # no further H&M request: returning leaves the HMBrowser (Chrome closed, H&M Chrome lock released)
        log(guard.stop_line(sections_not_read))
        report["hm_stopped"] = {"reason": guard.reason, "blocked_reads": guard.blocked_reads,
                                "sections_not_read": sections_not_read, "at": guard.at}
    for lbl in labels:
        log(f"  H&M {lbl}: {len(out[lbl])} product(s) (~{got[lbl]} offer(s))")
        report["hm_found"][lbl] = {"products": len(out[lbl]), "offers_est": got[lbl]}
    report["hm_skips"] = dict(skips)
    return out


# --- 0. the all-products pages (2026-12-14) ---------------------------------------------------

class CachedListing:
    """An H&M browser whose listing(path, page) answers from the pages scan_listings() read this run
    (no second read of a page); everything else (product reads, sessions, flags) is the browser's own."""

    def __init__(self, hm, pages):
        self._hm, self._pages = hm, pages

    def listing(self, path, page=1):
        hit = self._pages.get((path, page))
        return hit if hit is not None else self._hm.listing(path, page)

    def __getattr__(self, name):
        return getattr(self._hm, name)


def open_hm_browser():
    """The H&M Chrome (not entered yet: SlowHM enters and exits it) for one group of the slow read, opened the
    way the half-hourly stock job opens it: hidden (task #422: window "hidden", hm_site's default: no window,
    no taskbar button, no focus), a new H&M session (cookies cleared), no session renewals or 403 retries of its own (SlowHM rests instead)."""
    from hm_site import HMBrowser
    if not wait_for_hm_port(max_wait_s=120):
        raise RuntimeError("H&M Chrome port still busy after 2 min")
    return HMBrowser(lock_wait_s=120, log=log, hidden=True, fresh_start=True, renew=False)


class SlowHM:
    """The H&M browser of the slow read (owner 2026-12-16: "check HM site slowly so it doesnt block").
    hm_candidates() uses it like an HMBrowser. listing() answers from the pages the product list read
    (`pages`, {(path, page): (hits, total)}); a page not in there is read through the browser. product():
    HM_GROUP_PAGES pages a group, HM_PAGE_GAP_S seconds apart; after a group the browser is closed (the H&M
    Chrome lock released) and the next group starts HM_GROUP_EVERY_S after this one started, in a new browser
    and H&M session. A read H&M refuses (HMBlocked) or a blocked home page ends the group: the next one starts
    HM_BLOCK_REST_S later, and after HM_BLOCKED_GROUPS_STOP such groups in a row `product_pages_blocked` is set
    (hm_candidates then ends the H&M part; `stop_text` says why). The same after HM_OPEN_FAILS_STOP failed
    browser starts in a row. A rest never runs past `deadline` (a clock() value): product() then raises
    HMError without a request and hm_candidates' own time check ends the read. close() when done.
    open_browser / clock / sleep / gap are injectable (tests)."""

    def __init__(self, pages=None, open_browser=open_hm_browser, deadline=None, clock=time.monotonic,
                 sleep=time.sleep, gap=random.uniform, log=None):
        self._pages = dict(pages or {})
        self._open_browser, self.deadline = open_browser, deadline
        self.clock, self.sleep, self.gap = clock, sleep, gap
        self.log = log or globals()["log"]
        self._hm = self._ctx = None   # the entered browser and its context manager
        self._resume_at = None        # clock() value: no group starts before it
        self._group_started = None
        self.group_pages = 0
        self.groups = 0               # browsers opened
        self.pages_read = 0
        self.blocked_groups = 0       # in a row
        self.open_fails = 0           # in a row
        self.home_state = None
        self.product_pages_blocked = False
        self.stop_text = None
        # task #422: the groups' hidden-Chrome window stats (hm_site.HMBrowser.window_stats after __exit__)
        self.window_groups = 0        # groups whose browser reported window stats
        self.foreground_taken = False # any of them took the foreground

    @property
    def renewals(self):
        """New H&M sessions after the first one (report hm_reads.session_resets)."""
        return max(0, self.groups - 1)

    def fresh_session(self, log=None):
        """HMBlockStop's fresh session: the slow read rests instead, so this is not a request."""
        return {"status": None, "title": "", "blocked": False}

    def close(self):
        ctx, self._hm, self._ctx = self._ctx, None, None
        if ctx is not None:
            try:
                ctx.__exit__(None, None, None)
            except Exception as e:
                self.log(f"  H&M: closing the browser failed: {type(e).__name__}: {str(e)[:120]}")
            stats = getattr(ctx, "window_stats", None)
            if isinstance(stats, dict):
                self.window_groups += 1
                self.foreground_taken = self.foreground_taken or bool(stats.get("foreground_taken"))

    def _stop(self, text):
        self.product_pages_blocked = True
        self.stop_text = text
        self.log(f"  H&M: {text}")

    def _group_blocked(self, what):
        from hm_site import HMBlocked
        self.close()
        self.blocked_groups += 1
        if self.blocked_groups >= HM_BLOCKED_GROUPS_STOP:
            self._stop(f"H&M answered 403 in {self.blocked_groups} groups in a row, each after a rest - "
                       "H&M part stopped")
        else:
            self._resume_at = self.clock() + HM_BLOCK_REST_S
            self.log(f"  H&M: {what} - resting {HM_BLOCK_REST_S // 60} min before the next group "
                     f"(blocked group {self.blocked_groups} of {HM_BLOCKED_GROUPS_STOP})")
        return HMBlocked(f"H&M blocked ({what})", 403)

    def _rest(self):
        """Wait for the next group's start; HMError when it lies past the deadline (no request then)."""
        from hm_site import HMError
        if self._resume_at is None:
            return
        wait = self._resume_at - self.clock()
        if wait <= 0:
            return
        if self.deadline is not None and self._resume_at >= self.deadline:
            self.sleep(max(0, self.deadline - self.clock()))
            raise HMError("the H&M reading time is over (resting until the next group)")
        self.sleep(wait)

    def _ensure_open(self):
        from hm_site import HMError
        if self._hm is not None:
            return
        self._rest()
        try:
            ctx = self._open_browser()
            self._hm = ctx.__enter__()
            self._ctx = ctx
        except Exception as e:
            self._hm = self._ctx = None
            self.open_fails += 1
            self._resume_at = self.clock() + 300
            if self.open_fails >= HM_OPEN_FAILS_STOP:
                self._stop(f"the H&M Chrome could not be started {self.open_fails} times in a row "
                           f"({type(e).__name__}: {str(e)[:100]}) - H&M part stopped")
            raise HMError(f"H&M Chrome not started: {type(e).__name__}: {str(e)[:160]}")
        self.open_fails = 0
        self.groups += 1
        self.group_pages = 0
        self._group_started = self.clock()
        self.home_state = getattr(self._hm, "home_state", None)
        if isinstance(self.home_state, dict) and self.home_state.get("blocked"):
            raise self._group_blocked("the H&M home page is blocked")

    def listing(self, path, page=1):
        hit = self._pages.get((path, page))
        if hit is not None:
            return hit
        self._ensure_open()
        self.group_pages += 1
        return self._hm.listing(path, page)

    def product(self, article):
        from hm_site import HMBlocked
        if self.product_pages_blocked:
            raise HMBlocked("H&M product pages blocked (403) - not read", 403)
        if self._hm is not None and self.group_pages >= HM_GROUP_PAGES:
            self.close()
            started = self.clock() if self._group_started is None else self._group_started
            self._resume_at = started + HM_GROUP_EVERY_S
            self.log(f"  H&M: group {self.groups} read ({self.pages_read} product page(s) so far) - next group "
                     f"in {max(0, round((self._resume_at - self.clock()) / 60))} min, in a new H&M session")
        if self._hm is None:
            self._ensure_open()
        elif self.group_pages:
            self.sleep(self.gap(*HM_PAGE_GAP_S))
        self.group_pages += 1
        self.pages_read += 1
        try:
            detail = self._hm.product(article)
        except HMBlocked as e:
            self._group_blocked(f"product page answered {getattr(e, 'status', 403)}")
            raise
        self.blocked_groups = 0
        return detail


def ozon_offer_ids_incl_archived():
    """Every offer_id on the account, archived ones too (/v3/product/list, read-only): an archived
    offer_id can't be created again ("offer_id already exists on Ozon"), ~170 M&S offers a night until
    2026-12-14 because products.csv kept offering them. visibility "ALL" leaves the archived ones out
    (2026-12-14: 20,188 in ALL, 45,358 more in ARCHIVED, none in both), so both lists are read."""
    from ozon_client import call
    ids = []
    for visibility in ("ALL", "ARCHIVED"):
        last = ""
        while True:
            params = {"filter": {"visibility": visibility}, "limit": 1000}
            if last:
                params["last_id"] = last
            res = call("/v3/product/list", params)["result"]
            ids += [i["offer_id"] for i in res["items"]]
            last = res.get("last_id")
            if not last or not res["items"]:
                break
    return ids


def day_has_room(today=None, test=False):
    """False only when nothing at all can be created today (offers per day 0, today's number already
    created, or no Ozon quota left), so the all-products pages are not read for nothing. Any error -> True
    (targets_for_today decides properly)."""
    if test:
        return True
    try:
        import product_rules as pr
        from upload_to_ozon import check_quota
        today = today or daily_plan.utc_today()
        total = (pr.load_rules()["daily_offers"] if pr.rules_exist()
                 else daily_plan.plan_for_date(daily_plan.load_plan(), today)["total"])
        if not total:
            return False
        created, _by_cat = daily_plan.created_today(today=today)
        if created >= total:
            return False
        q = check_quota()
        if q and not seconds_until_day(today):   # before the day begins the quota shown is the old day's
            dc = q.get("daily_create", {})
            if dc.get("limit", 0) - dc.get("usage", 0) <= 0:
                return False
    except Exception as e:
        log(f"  (could not check today's room before reading the sites: {type(e).__name__}: {e})")
    return True


def hm_scan(hm, deadline=None, clock=time.monotonic, also_on_ozon=()):
    """Reads every page of the H&M women all-products listing (HM_ALL_PRODUCTS_PATH), listing pages only.
    Same stop rules as hm_candidates (HMBlockStop: 403/429 streaks, HM_PART_MAX_MINUTES, `deadline`); an
    unreadable page is skipped. An article in hm_inventory.live_hm_articles() or in `also_on_ozon` (the
    archived H&M articles, which that list leaves out) is not a candidate.
    -> (pages {(path, page): (hits, total)}, candidates in H&M's order,
    stats {pages_read, pages_failed, total_pages, products_read, complete, stopped, skips})."""
    import hm_catalog as hc
    import hm_inventory as hi
    from hm_site import HMBlocked
    guard = HMBlockStop(hm, clock=clock, log=log, deadline=deadline)
    live = set(hi.live_hm_articles()) | set(also_on_ozon)
    path = HM_ALL_PRODUCTS_PATH
    pages, cands, seen, skips = {}, [], set(), Counter()
    st = {"pages_read": 0, "pages_failed": 0, "total_pages": None, "products_read": 0, "complete": False,
          "stopped": None}
    page, total = 1, 1
    while page <= min(total, HM_PAGES_PER_SECTION):
        if guard.time_up():
            break
        try:
            hits, total = hm.listing(path, page)
        except Exception as e:
            log(f"  ! H&M all products page {page} unreadable: {str(e)[:160]}")
            st["pages_failed"] += 1
            if isinstance(e, HMBlocked) and guard.read_blocked(getattr(e, "status", None)):
                break
            if st["total_pages"] is None:
                break          # page 1 unreadable: no page count
            page += 1
            continue
        guard.read_ok()
        if not hits and not total:
            log(f"  ! H&M all products page {page}: no product listing")
            st["pages_failed"] += 1
            st["stopped"] = "no product listing"
            break
        pages[(path, page)] = (hits, total)
        st["pages_read"] += 1
        st["total_pages"] = total
        for h in hits:
            rec = hc.summarize_hit(h)
            if rec["article"] in seen:
                continue
            seen.add(rec["article"])
            why = hc.skip_reason(rec, live)
            label = None if why else daily_plan.category_label_for_type(rec["type_id"])
            if why or not label:
                skips[why or "category not listed"] += 1
                continue
            cands.append({"brand": "H&M", "key": rec["article"], "article": rec["article"],
                          "url": f"https://www2.hm.com/tr_tr/productpage.{rec['article']}.html",
                          "name": rec.get("title") or "", "label": label, "cost_try": rec.get("price_try"),
                          "offers": len(hc.sellable_sizes(rec))})
        if page % 25 == 0:
            log(f"  H&M all products: page {page}/{total}, {len(cands)} candidate(s) so far")
        page += 1
    st["products_read"] = len(seen)
    st["complete"] = st["total_pages"] is not None and page > st["total_pages"] and not guard.stopped
    if guard.stopped:
        st["complete"] = False
        st["stopped"] = guard.reason
        st["blocked_reads"] = guard.blocked_reads
        log(f"  H&M all products: stopped ({guard.reason}) after page {page - 1}")
    st["skips"] = dict(skips)
    return pages, cands, st


def scan_listings(report, started, today=None, test=False):
    """Step 0: read the M&S and H&M all-products pages (listing pages only) and save the plan's
    candidates to product_rules.LISTING_FILE, which targets_for_today (product_rules.load_candidates)
    and the app read. A brand that can't be read keeps its last saved entry, and the run goes on
    (with that, or with the older cached data). report["listing"] = per-brand numbers without the
    candidates; the H&M pages stay in _HM_PAGES for hm_candidates. Never raises.
    -> the brands read now (["M&S", "H&M"])."""
    import product_rules as pr
    _HM_PAGES.clear()
    if not day_has_room(today, test):
        log("Nothing can be created today -- the all-products pages are not read")
        return []
    # Owner 2026-12-15: the products come from the local product list (site_products.py, 00:15), so the job
    # doesn't read the sites to find what to add. Only when the list is old or incomplete are the sites read.
    try:
        import site_products
        if site_products.listing_is_fresh():
            pages, built = site_products.pages_for_job()
            _HM_PAGES.update(pages)
            listing = pr.load_listing()
            report["listing"] = {b: {k: v for k, v in d.items() if k != "candidates"}
                                 | {"candidates": len(d.get("candidates") or [])} for b, d in listing.items()}
            report["listing_source"] = f"product list {built}"
            log(f"Products from the local product list ({site_products.LIST_FILE}, built {built}): "
                + ", ".join(f"{b} {len(d.get('candidates') or [])} candidate(s)" for b, d in listing.items())
                + f"; {len(pages)} H&M listing page(s) cached -- the sites are not read to find products")
            return sorted(listing)
        log(f"The local product list ({site_products.LIST_FILE}) is missing, older than "
            f"{site_products.FRESH_HOURS} h or incomplete -- reading the all-products pages")
    except Exception as e:
        log(f"! local product list not usable ({type(e).__name__}: {e}) -- reading the all-products pages")
    brands = {}
    now = lambda: datetime.now().isoformat(timespec="seconds")   # noqa: E731
    try:
        ids = ozon_offer_ids_incl_archived()
    except Exception as e:
        log(f"! Ozon offer list (with archived) not read: {type(e).__name__}: {str(e)[:200]}")
        ids = None
    try:
        import crawler
        import ms_listing
        if ids is None:
            raise RuntimeError("no Ozon offer list to tell new products from listed ones")
        log(f"M&S: reading the all-products page {ms_listing.ALL_PRODUCTS_URL} ...")
        t0 = time.time()
        tokens = ms_listing.ozon_tokens(ids)

        def get(url):
            r = crawler.scraper.get(url, timeout=30)
            r.raise_for_status()
            return r.text

        cards, st = ms_listing.scan(get, log=log, deadline=time.monotonic() + MS_SCAN_MAX_S)
        if not st["pages_read"]:
            # nothing read: the last saved M&S entry stays (never replaced by an empty one)
            raise RuntimeError(f"no page read ({st['stopped'] or 'no products on the page'})")
        import site_categories   # kids products are not women's (2026-12-15): left out like an unlisted category
        cands, skips = ms_listing.candidates(cards, tokens, lambda n, url=None: site_categories.job_label("M&S", n, url=url))
        brands["M&S"] = dict(st, read_at=now(), source=ms_listing.ALL_PRODUCTS_URL, products_read=len(cards),
                             skips=skips, minutes=round((time.time() - t0) / 60, 1), candidates=cands)
        log(f"M&S all products: {len(cards)} product(s) on {st['pages_read']}/{st['total_pages'] or '?'} page(s) "
            f"in {brands['M&S']['minutes']} min -> {len(cands)} candidate(s) "
            f"(~{sum(c['offers'] for c in cands)} offer(s)); skipped {skips}"
            + ("" if st["complete"] else f"; NOT complete ({st['stopped']})"))
    except Exception as e:
        log(f"! M&S all-products page not read: {type(e).__name__}: {str(e)[:200]}")
        report["ms_listing_error"] = f"{type(e).__name__}: {str(e)[:300]}"
    hm_left = started.timestamp() + HM_READ_UNTIL_S - time.time()
    try:
        from hm_site import HMBrowser
        if hm_left <= 0:
            raise RuntimeError(f"the run is already {hm_limit_text()} old")
        hm_deadline = time.monotonic() + hm_left
        port_wait = max(1, int(min(1800, hm_left)))
        if not wait_for_hm_port(max_wait_s=port_wait):
            raise RuntimeError(f"H&M Chrome port still busy after {max(1, round(port_wait / 60))} min")
        left = hm_deadline - time.monotonic()
        log(f"H&M: reading the all-products page {HM_ALL_PRODUCTS_PATH} ...")
        t0 = time.time()
        # task #422: hidden (no window, no focus), like every H&M Chrome
        with HMBrowser(lock_wait_s=max(60, int(min(hm_chrome_lock.WAIT_S, max(1, left)))), hidden=True) as hm:
            import product_rules as _pr
            pages, cands, st = hm_scan(hm, deadline=hm_deadline, also_on_ozon=_pr.live_hm_tokens(ids or []))
        _HM_PAGES.update(pages)
        if st["stopped"] in ("blocked", "run_time_limit"):
            # H&M is blocking us (or the run is out of H&M time): the H&M product reads are skipped too, so a
            # run never sends more than #367's 20 blocked reads (the new-products-hm-flood check)
            report["hm_stopped"] = {"reason": st["stopped"], "blocked_reads": st.get("blocked_reads", 0),
                                    "sections_not_read": 1, "at": datetime.now().strftime("%H:%M:%S")}
        if st["pages_read"]:
            brands["H&M"] = dict(st, read_at=now(), source="https://www2.hm.com" + HM_ALL_PRODUCTS_PATH,
                                 minutes=round((time.time() - t0) / 60, 1), candidates=cands)
        log(f"H&M all products: {st['products_read']} product(s) on {st['pages_read']}/{st['total_pages'] or '?'} "
            f"page(s) in {round((time.time() - t0) / 60, 1)} min -> {len(cands)} candidate(s) "
            f"(~{sum(c['offers'] for c in cands)} offer(s)); skipped {st['skips']}"
            + ("" if st["complete"] else f"; NOT complete ({st['stopped'] or 'unreadable pages'})"))
    except Exception as e:
        log(f"! H&M all-products page not read: {type(e).__name__}: {str(e)[:200]}")
        report["hm_listing_error"] = f"{type(e).__name__}: {str(e)[:300]}"
    report["listing"] = {b: {k: v for k, v in d.items() if k != "candidates"} | {"candidates": len(d["candidates"])}
                         for b, d in brands.items()}
    if brands:
        try:
            pr.save_listing(brands)
        except Exception as e:
            log(f"! {pr.LISTING_FILE} not saved: {type(e).__name__}: {e}")
    return sorted(brands)


# --- the product-database path (task #441, epic #435 phase 6) ----------------------------------
# 2026-12-20 the run created 1,202 of 2,000: it discovered and read products inside the night window. With a
# usable product database (product_db.usable_for_plan, the app's own rule) the job only PICKS: the ready
# products by the owner's priorities up to the day's number plus the reserve (product_rules.db_plan), then
# refreshes just those products' price and stock -- M&S by product page, H&M from the listing pages the
# product list saved (no H&M request at all) -- and builds from the stored details. No listing scan for
# candidates, no SlowHM, no hm_candidates / ms_candidates / ms_top_up. Any problem before the build -> the
# site read, exactly as before.

DB_MS_PAUSE_S = (1.0, 2.0)     # between M&S product pages of the refresh (product_details_reader's pace)
DB_MS_FAILS_STOP = 10          # unreadable M&S pages in a row -> no more M&S page this run
DROP_SOLD_OUT = "sold out"
DROP_GONE = "gone"
DROP_PRICE = "price outside the rules"
DROP_NO_SIZE = "no size could be mapped"
DROP_UNVERIFIABLE = "unverifiable"
DROP_NO_LISTING = "no listing data"
DROP_NOT_READABLE = "not readable"
DROP_NO_DETAILS = "no stored details"


def db_path_state(now=None):
    """(usable, reason, rows): may tonight's products come from the product database? product_db.load_plan =
    usable_for_plan + the plan rows from one read (missing / unreadable / stale / nothing ready -> False with
    the reason). Never raises."""
    try:
        import product_db
        loaded = product_db.load_plan(now=now)
        return bool(loaded.get("ok")), str(loaded.get("reason") or ""), loaded.get("rows") or []
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:200]}", []


def load_saved_hm_pages():
    """The H&M listing pages the product list saved (site_products.pages_for_job: only from a fresh list with
    a complete women's read) into _HM_PAGES; no H&M request. -> pages loaded. Never raises."""
    try:
        import site_products
        pages, _built = site_products.pages_for_job()
        _HM_PAGES.update(pages)
        return len(pages)
    except Exception as e:
        log(f"  (saved H&M listing pages not loaded: {type(e).__name__}: {str(e)[:160]})")
        return 0


def hm_hit_index(pages):
    """{10-digit article: listing hit} over the saved listing pages (the first hit of an article wins)."""
    out = {}
    for (_path, _page), value in sorted(pages.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        try:
            for hit in value[0] or []:
                art = hit.get("articleCode") if isinstance(hit, dict) else None
                if art and art not in out:
                    out[art] = hit
        except (TypeError, IndexError, AttributeError):
            continue
    return out


def hit_has_stock_data(hit):
    """True when the listing hit says, per size, whether it is in stock (a name and H&M's stock code 0 / 1 /
    2 on every size; the rule of hm_rolling_stock.hit_result: skip rather than guess)."""
    sizes = hit.get("sizes") if isinstance(hit, dict) else None
    if not isinstance(sizes, list) or not sizes:
        return False
    for s in sizes:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"].strip():
            return False
        if isinstance(s.get("stock"), bool) or s.get("stock") not in (0, 1, 2):
            return False
    return True


def ran_out_text(report):
    """'ran out: M&S/Pajama (wanted 120, ready 64), ...' for the categories whose ready products did not cover
    their share (report["db"]), or "". Pure, never raises."""
    try:
        db = report.get("db") or {}
        detail = db.get("ran_out_detail") or {}
        parts = []
        for key in db.get("ran_out") or []:
            d = detail.get(key) or {}
            parts.append(f"{key} (wanted {d.get('wanted', '?')}, ready {d.get('ready', '?')})")
        return "ran out: " + ", ".join(parts) if parts else ""
    except Exception:
        return ""


def day_number(report):
    """The day's number of a run: what the plan left to create, or Ozon's quota at the upload when that was
    lower (the new-products-day-filled check's rule). None when the run has no plan. Never raises."""
    try:
        plan = report.get("plan") or {}
        total = plan.get("left")
        if not isinstance(total, int) or isinstance(total, bool):
            return None
        at_upload = plan.get("quota_left_at_upload")
        if isinstance(at_upload, int) and not isinstance(at_upload, bool) and 0 <= at_upload < total:
            total = at_upload
        return total
    except Exception:
        return None


class DBRefresh:
    """Tonight's price and stock of the products picked from the database, and nothing else. refresh(p) ->
    "ok" (the product is in ms_found / hm_found, in today's shapes: {url, name, rows} / {rec, detail}),
    "dropped" (reason counted; the caller takes the category's next reserve product) or "cut" (M&S: the
    run's MS_READ_UNTIL_S mark is reached or M&S refuses us; not attempted).
    M&S: the product page (crawler.extract_product through product_details_reader.read_ms_product: identity
    rule #342, one re-read of a page without its identifier), DB_MS_PAUSE_S apart; the fresh rows replace the
    stored details and the status is worked out again (sold out -> no longer ready, 404 -> gone).
    H&M: the saved listing hit of the article (sizes in stock, lowest price; hm_catalog.summarize_hit, as
    hm_candidates does) with the stored product-page details; no H&M request. A product without a hit, or
    whose hit carries no stock data, is dropped for tonight and its row left alone.
    conn None (a dry run): nothing is written to the database."""

    def __init__(self, remaining, hm_hits, conn=None, deadline=None, clock=time.monotonic, sleep=time.sleep,
                 gap=random.uniform, now=datetime.now):
        self.remaining, self.hm_hits, self.conn = remaining, hm_hits, conn
        self.deadline, self.clock, self.sleep, self.gap, self.now = deadline, clock, sleep, gap, now
        self.ms_found, self.hm_found = defaultdict(list), defaultdict(list)
        self.offers = Counter()          # '<brand>/<label>' -> offers of the refreshed products
        self.products = Counter()
        self.dropped = Counter()
        self.refreshed = 0
        self.cut = []                    # M&S labels the time mark (or a block) cut short
        self.ms_stop = None              # why no further M&S page is read
        self.keys = {}                   # (brand, source as pick_and_build reports it) -> product_key
        self.db_errors = 0
        self._ms_pages = self._ms_fails = 0
        self._budget = None
        self._count = None

    def _store(self, fn, *args, **kw):
        """A database write; a failure is counted and logged once, never costs the product."""
        if self.conn is None:
            return
        try:
            fn(self.conn, *args, **kw)
        except Exception as e:
            self.db_errors += 1
            if self.db_errors == 1:
                log(f"  WARNING: product database not updated: {type(e).__name__}: {str(e)[:160]}")

    def _row(self, p):
        import product_db
        conn = self.conn if self.conn is not None else product_db.open_readonly()
        try:
            return product_db.product_with_details(conn, p["brand"], p.get("key")) if conn is not None \
                else (None, None)
        finally:
            if self.conn is None and conn is not None:
                conn.close()

    def _drop(self, reason, row=None):
        self.dropped[reason] += 1
        if row and reason in (DROP_SOLD_OUT, DROP_NO_SIZE, DROP_PRICE):
            import product_db
            text = {DROP_SOLD_OUT: "size: no size in stock", DROP_NO_SIZE: "size: no in-stock size mapped",
                    DROP_PRICE: "price: outside the rules"}[reason]
            self._store(lambda c: product_db.mark_not_ready(c, row["brand"], row["product_key"], text, self.now()))
        return "dropped"

    def _ok(self, p, found, product, offers, source):
        key = f"{p['brand']}/{p['label']}"
        found[p["label"]].append(product)
        self.offers[key] += offers
        self.products[key] += 1
        self.refreshed += 1
        self.keys[(p["brand"], source)] = p.get("key")
        return "ok"

    def refresh(self, p):
        return self._ms(p) if p["brand"] == "M&S" else self._hm(p)

    def _ms(self, p):
        import crawler
        import product_details_reader as pdr
        label = p["label"]
        if self.ms_stop is None and self.deadline is not None and self.clock() >= self.deadline:
            self.ms_stop = "run_time_limit"
        if self.ms_stop:
            if label not in self.cut:
                self.cut.append(label)
            return "cut"
        row, _details = self._row(p)
        if not row or not row.get("url"):
            return self._drop(DROP_NO_DETAILS)
        if self._budget is None:
            self._budget = {"refetches": pdr.MS_MAX_REFETCHES}
            self._count = ms_offer_counter()
        if self._ms_pages:
            self.sleep(self.gap(*DB_MS_PAUSE_S))
        self._ms_pages += 1
        result, payload = pdr.read_ms_product(row, lambda url: crawler.extract_product(url), self.sleep,
                                              self._budget)
        if result == "blocked":
            log(f"  ! M&S {row['url']}: {payload} - no more M&S product pages this run")
            self.ms_stop = f"M&S answered {payload}"
            self.cut.append(label)
            return "cut"
        if result != "ok":
            gone = result == "gone"
            self._store(pdr.store_fail, row, result, payload, self.now(), gone=gone)
            self._ms_fails = self._ms_fails + 1 if result == "unreadable" else 0
            if self._ms_fails >= DB_MS_FAILS_STOP:
                log(f"  ! M&S: {self._ms_fails} unreadable product pages in a row - no more M&S pages this run")
                self.ms_stop = f"{self._ms_fails} unreadable pages in a row"
            if gone:
                return self._drop(DROP_GONE)
            if result == "other_product" or payload == pdr.NO_IDENTITY:
                return self._drop(DROP_UNVERIFIABLE)
            return self._drop(DROP_NOT_READABLE)
        self._ms_fails = 0
        self._store(pdr.store_ok, row, payload, self.now())
        rows = pdr.rows_from_raw(payload.get("raw_json"))
        if not rows:
            return self._drop(DROP_NOT_READABLE)
        n = self._count(rows)
        if not n:
            return self._drop(DROP_NO_SIZE if _in_stock_count(rows) else DROP_SOLD_OUT, row)
        if not price_ok(rows[0].get("price"), self.remaining):
            return self._drop(DROP_PRICE, row)
        product = {"url": row["url"], "name": rows[0].get("name") or p.get("name") or "", "rows": rows}
        return self._ok(p, self.ms_found, product, n, row["url"])

    def _hm(self, p):
        import hm_catalog as hc
        import product_details_reader as pdr
        article = str(p.get("article") or p.get("key") or "")
        hit = self.hm_hits.get(article)
        if not hit_has_stock_data(hit):
            return self._drop(DROP_NO_LISTING)     # not judged sold out: the row is left as it is
        men = str(p["label"]).startswith(MEN_PREFIX)
        rec = hc.summarize_hit(hit, men=True) if men else hc.summarize_hit(hit)
        row, details = self._row(p)
        try:
            detail = json.loads((details or {}).get("raw_json") or "null")
        except ValueError:
            detail = None
        if not row or not isinstance(detail, dict) or not isinstance(detail.get("variation"), dict):
            return self._drop(DROP_NO_DETAILS)
        stock = {str(s.get("name") or "").strip().upper(): s.get("stock") for s in hit["sizes"]}
        self._store(pdr.store_listing_stock, row, stock, rec.get("price_try"), self.now())
        why = hc.skip_reason(rec, ())
        if why == "no in-stock mappable size":
            why = DROP_NO_SIZE if any(s["stock"] > 0 for s in rec["sizes"]) else DROP_SOLD_OUT
        elif why == "no price":
            why = DROP_NO_LISTING
        if not why and not price_ok(rec.get("price_try"), self.remaining):
            why = DROP_PRICE
        if why:
            return self._drop(why, row)
        return self._ok(p, self.hm_found, {"rec": rec, "detail": detail}, len(hc.sellable_sizes(rec)), article)


def db_prepare(report, started, today, rows, test_products=None, test_offers=None, day_started=True,
               dry_run=False):
    """The product-database path up to the build: the plan (targets_for_today over the database's ready
    products: daily number, quota, rules), the pick (product_rules.db_plan over what is left of the day:
    priorities, H&M limit, price limits, plus the reserve), the refresh of the picked products only
    (DBRefresh: every category's picks first -- a dropped one is replaced by its category's next reserve
    product -- then the reserve, so the M&S time mark cuts spares, not shares).
    -> None when nothing is planned (report state set), else (remaining, want, open_brands, ms_found,
    hm_found, keys {(brand, source): product_key}). Raises on any problem: run() then uses the site read.
    report["db"] = {ready_before, ready_offers_before, picked, reserve_picked, refreshed, dropped_at_refresh
    {reason: n}, replaced_from_reserve, ran_out [keys], ran_out_detail {key: {wanted, ready}}, short_offers};
    wanted / ready are offers."""
    import product_db
    import product_rules as pr
    pages = load_saved_hm_pages()
    if not pages and any(r.get("brand") == "H&M" for r in rows):
        # no saved listing page = no H&M stock for tonight: the day is planned from M&S alone
        log("H&M: the product list's saved listing pages are not usable (list old or incomplete) -- tonight "
            "is planned from M&S only")
        rows = [r for r in rows if r.get("brand") != "H&M"]
        report["hm_error"] = "H&M listing pages of the product list not usable - no H&M product tonight"
    if not pr.rules_exist():
        raise RuntimeError("no saved rules (new_product_rules.json)")
    cands = pr.db_candidates(rows, pr.load_rules())
    remaining, want, open_brands = targets_for_today(
        today, test_products, test_offers, candidates=cands["candidates"],
        **({} if day_started else {"day_started": False}))
    rules = remaining["rules"]
    plan = pr.db_plan(rows, rules, daily=remaining["total"])
    if plan.get("error"):
        raise RuntimeError(f"database plan failed: {plan['error']}")
    # one source for the night's split: the database plan over what is left of the day
    want = {tuple(k.split("/", 1)): n for k, n in (plan.get("allocation") or {}).items() if n > 0}
    open_brands = set()
    report["plan"] = {"total": remaining["plan_total"], "left": remaining["total"],
                      "created_before": remaining["created_before"], "quota_left": remaining["quota_left"],
                      "allocations": {f"{b}/{l}": n for (b, l), n in want.items()}, "open_brands": []}
    report["plan"]["allocations_final"] = dict(report["plan"]["allocations"])
    totals = plan.get("totals") or {}
    db = report["db"] = {"ready_before": totals.get("ready_products", 0),
                         "ready_offers_before": totals.get("ready_offers", 0), "picked": 0, "reserve_picked": 0,
                         "refreshed": 0, "dropped_at_refresh": {}, "replaced_from_reserve": 0, "ran_out": [],
                         "ran_out_detail": {}, "short_offers": 0}
    if remaining["total"] <= 0:
        log("Nothing planned / left for today -- done.")
        report["state"] = "nothing_planned"
        return None
    picks = list(plan.get("products") or [])
    key_of = lambda p: f"{p['brand']}/{p['label']}"   # noqa: E731
    # reserve products of a category without a share are never built (pick_and_build): not refreshed
    reserve = [p for p in plan.get("reserve_products") or [] if tuple(key_of(p).split("/", 1)) in want]
    spare = defaultdict(list)
    for p in reserve:
        spare[key_of(p)].append(p)
    db["picked"], db["reserve_picked"] = len(picks), len(reserve)
    by_key = plan.get("by_key") or {}
    detail = {k: {"wanted": s.get("wanted", 0), "ready": s.get("usable_offers", 0)}
              for k, s in by_key.items() if s.get("short") and s.get("wanted", 0) > 0}
    log(f"Product database: {db['ready_before']} ready product(s) ({db['ready_offers_before']} offer(s)); "
        f"picked {len(picks)} product(s) for {plan.get('total', 0)} of {remaining['total']} offer(s), reserve "
        f"{len(reserve)} product(s) ({plan.get('reserve_total', 0)} of {plan.get('reserve_target', 0)} offer(s))")
    conn = None
    if not dry_run:
        try:
            conn = product_db.connect()
        except Exception as e:
            log(f"  WARNING: product database not updated: {type(e).__name__}: {str(e)[:160]}")
    ms_deadline = time.monotonic() + (started.timestamp() + MS_READ_UNTIL_S - time.time())
    ref = DBRefresh(remaining, hm_hit_index(_HM_PAGES), conn=conn, deadline=ms_deadline)
    exhausted = []

    def refresh(p):
        # task #473: a product whose refresh takes over SLOW_PRODUCT_S gets its own line
        t0 = time.monotonic()
        got = ref.refresh(p)
        sec = time.monotonic() - t0
        if sec > SLOW_PRODUCT_S:
            log(f"  slow product: {p.get('brand')}/{p.get('key')} refresh took {int(sec)} s ({got})")
        return got

    t_refresh = time.monotonic()
    try:
        for p in picks:
            key = key_of(p)
            got = refresh(p)
            while got == "dropped" and spare[key]:
                got = refresh(spare[key].pop(0))
                if got == "ok":
                    db["replaced_from_reserve"] += 1
            if got == "dropped" and key not in exhausted:
                exhausted.append(key)        # the category has no reserve product left to take its place
        for p in reserve:
            if p in spare[key_of(p)]:
                spare[key_of(p)].remove(p)
                refresh(p)
    finally:
        note_step_time(report, "DB refresh", t_refresh)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    cut = {f"M&S/{label}" for label in ref.cut}
    for key in exhausted:
        wanted = want.get(tuple(key.split("/", 1)), 0)
        if key not in cut and ref.offers[key] < wanted:
            detail.setdefault(key, {"wanted": wanted, "ready": ref.offers[key]})
    for key, d in detail.items():
        if key not in cut:
            d["ready"] = min(d["ready"], ref.offers[key])
    db.update(refreshed=ref.refreshed, dropped_at_refresh=dict(ref.dropped), ran_out=sorted(detail),
              ran_out_detail=detail, short_offers=max(0, remaining["total"] - sum(ref.offers.values())))
    for brand, found, name in (("M&S", ref.ms_found, "ms_found"), ("H&M", ref.hm_found, "hm_found")):
        for label in sorted({l for (b, l) in want if b == brand} | set(found)):
            key = f"{brand}/{label}"
            report[name][label] = {"products": ref.products[key], "offers_est": ref.offers[key]}
            found.setdefault(label, [])
    if ref.cut:
        why = "run_time_limit" if ref.ms_stop == "run_time_limit" else "blocked"
        log(f"  M&S: product reads stopped ({ref.ms_stop if why == 'blocked' else 'the ' + hm_limit_text(MS_READ_UNTIL_S) + ' mark'}); short: {ref.cut}")
        report["ms_stopped"] = {"reason": why, "categories": list(ref.cut),
                                "at": datetime.now().strftime("%H:%M:%S")}
    dropped = sum(ref.dropped.values())
    log(f"Product database: {db['ready_before']} ready product(s), picked {db['picked']}, refreshed "
        f"{db['refreshed']}, dropped {dropped}"
        + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(ref.dropped.items())) + ")" if dropped else "")
        + f", replaced from the reserve {db['replaced_from_reserve']}")
    out_text = ran_out_text(report)
    if out_text:
        log(out_text)
    return remaining, want, open_brands, dict(ref.ms_found), dict(ref.hm_found), dict(ref.keys)


def db_mark_created(report, entries, created_ids, keys, mark=None):
    """After the import: the products with a created offer are on Ozon in the database too (the next plan
    must not pick them before the next list sync says so). entries: every (brand, label, items, source) sent;
    created_ids: the offers Ozon imported and did not refuse. A failure is one WARNING line; never raises,
    never changes the run's state."""
    try:
        import product_db
        done = [(b, keys[(b, s)]) for b, _l, items, s in entries
                if (b, s) in keys and any(it["offer_id"] in created_ids for it in items)]
        if not done:
            return 0
        n, err = (mark or product_db.mark_on_ozon)(done)
        if err:
            log(f"WARNING: product database not updated: {err}")
            return 0
        log(f"Product database: {n} created product(s) marked on Ozon")
        if isinstance(report.get("db"), dict):
            report["db"]["marked_on_ozon"] = n
        return n
    except Exception as e:
        log(f"WARNING: product database not updated: {type(e).__name__}: {str(e)[:160]}")
        return 0


# --- size chart photo on new items (task #441) ------------------------------------------------

_CHART_CACHE = {}    # this run: "charts" (the manifest's), chart file -> its public URL (None = upload failed)


def add_size_chart(items, stats=None, live=None, upload=None):
    """The new offers of ONE product get their brand x gender x category size chart (size_guides.py) as their
    LAST photo, in place; the main photo and the other photos stay. Gated like the size edit: a strict no-op
    until ru_size_rules.NEW_PRODUCTS_LIVE (the owner's go; live=True forces it, for tests). The chart must be
    usable under the size edit's own rules (size_chart_push.chart_file: built, on disk, built with today's
    size rules); never on an offer whose size is an age in months / years (kids_size) or that already has 15
    photos; the URL is the shared bucket copy (media_storage.upload_shared_photo, one upload per chart a run).
    A missing chart or any error leaves the items as they are: a product is never dropped for its chart.
    stats (a Counter): offers, products, no_chart, errors. Never raises. -> items."""
    stats = stats if stats is not None else Counter()
    try:
        import ru_size_rules as rr
        if not (rr.NEW_PRODUCTS_LIVE if live is None else live) or not items:
            return items
        import size_chart_push as scp
        import size_guides as sg
        first = items[0]
        brand = daily_plan.brand_for_offer_id(first.get("offer_id") or "")
        gender, label = rr._gender_of_item(first), sg.label_for_type(first.get("type_id"))
        if brand not in ("M&S", "H&M") or not gender or not label or label in sg.NOT_CLOTHING:
            stats["no_chart"] += 1
            return items
        if "charts" not in _CHART_CACHE:
            _CHART_CACHE["charts"] = (sg.load_manifest() or {}).get("charts") or {}
        path, why = scp.chart_file(_CHART_CACHE["charts"].get(sg.chart_key(brand, gender, label)), sg.OUT_DIR,
                                   rr.RULES_DATE)
        if why:
            stats["no_chart"] += 1
            return items
        path = str(path)
        if path not in _CHART_CACHE:
            try:
                if upload is None:
                    import media_storage
                    upload = lambda f: media_storage.upload_shared_photo(f, scp.GROUP)   # noqa: E731
                _CHART_CACHE[path] = upload(path) or None
            except Exception as e:
                _CHART_CACHE[path] = None
                log(f"  ! size chart {os.path.basename(path)} not uploaded ({type(e).__name__}: {str(e)[:120]}) "
                    "- new items go without it")
        url = _CHART_CACHE[path]
        if not url:
            stats["errors"] += 1
            return items
        added = 0
        for it in items:
            images = [u for u in it.get("images") or [] if u]
            if scp.kids_size(it) or url in images or scp.photo_count(it) >= scp.MAX_IMAGES:
                continue
            it["images"] = images + [url]
            added += 1
        stats["offers"] += added
        stats["products"] += 1 if added else 0
    except Exception as e:
        stats["errors"] += 1
        log(f"  ! size chart not added ({type(e).__name__}: {str(e)[:120]})")
    return items


# --- 4-6. pick, translate, build -------------------------------------------------------------

def ms_items_for(product, translations, dry_run, dup_checks):
    import pandas as pd
    import upload_to_ozon as u
    from ozon_translations import PRODUCT_TRANSLATIONS
    live_codes, live_by_article = dup_checks
    items = []
    for row in product["rows"]:
        r = pd.Series(row)
        art = row.get("ms_article_code")
        if not art:
            continue
        if live_codes.get(art, set()) - {"MS"}:
            return [], "already live under another prefix"
        if u.is_color_duplicate_risk(art, row.get("color"), live_by_article):
            return [], "possible colour duplicate of a live listing"
        if art in translations:
            PRODUCT_TRANSLATIONS.setdefault(art, translations[art])
        item, _w = u.build_ozon_item(r)
        if item:
            item["_stock"] = int(row.get("stock_count") or 0)
            items.append(item)
    return items, None if items else "no size/colour could be mapped"


def translate(brand, article, name, specs_json, dry_run, client_box, report=None, men=False):
    """The article's translation entry: the one on file, a placeholder in a dry run, else a new one from
    auto_translate (specs_json = the source page's facts, passed through unchanged; task #398: the
    description is 300-480 characters from them), appended to ozon_translations.py and counted in
    report["new_descriptions"]. -> (entry, None) or (None, reason).
    Task #413: runs in the build's translation threads too; the file append, PRODUCT_TRANSLATIONS and
    new_descriptions are updated under one lock, and the Anthropic client is made once per client_box."""
    from ozon_translations import PRODUCT_TRANSLATIONS
    if article in PRODUCT_TRANSLATIONS:
        return PRODUCT_TRANSLATIONS[article], None
    if dry_run:
        return dict(PLACEHOLDER_TRANSLATION), None
    import auto_translate as at
    client = anthropic_client(client_box)
    entry, err = at.generate_translation(article, name, specs_json, client=client, brand=brand, **({"men": True} if men else {}))
    if err:
        return None, err
    if men and "женск" in json.dumps(entry, ensure_ascii=False).lower():
        return None, "a men's product got women's words (женск...) - skipped"
    with _TRANSLATION_LOCK:
        at.append_translation_to_file(article, entry)
        PRODUCT_TRANSLATIONS[article] = entry
        note_new_description(report, entry)
    return entry, None


def anthropic_client(client_box):
    """client_box["c"], made on first use (one client per run, shared by the translation threads)."""
    with _CLIENT_LOCK:
        if "c" not in client_box:
            import jiter_fallback  # noqa: F401  (Windows Smart App Control may block the jiter DLL, task #470)
            import anthropic
            # task #475: bounded (a slow network night must not hang the build on one call)
            client_box["c"] = anthropic.Anthropic(timeout=TRANSLATE_TIMEOUT_S, max_retries=TRANSLATE_MAX_RETRIES)
        return client_box["c"]


def note_new_description(report, entry):
    """Task #398: report["new_descriptions"] = {generated, min_chars, max_chars} over the translations
    generated in this run (description length, stripped). Set only once one was generated (additive
    report / history key; the content-descriptions health check reads it). Never raises."""
    try:
        if not isinstance(report, dict) or not isinstance(entry, dict):
            return
        desc = entry.get("description")
        if not isinstance(desc, str):
            return
        n = len(desc.strip())
        nd = report.get("new_descriptions")
        if not isinstance(nd, dict) or not isinstance(nd.get("generated"), int):
            report["new_descriptions"] = {"generated": 1, "min_chars": n, "max_chars": n}
            return
        nd["generated"] += 1
        nd["min_chars"] = min(n, nd.get("min_chars", n)) if isinstance(nd.get("min_chars"), int) else n
        nd["max_chars"] = max(n, nd.get("max_chars", n)) if isinstance(nd.get("max_chars"), int) else n
    except Exception:
        pass


class Translations:
    """Task #413: the build's translations, up to `workers` at once, for the next `ahead` products of the build
    order (prefetch(), called by the build loop before each product). The build takes each product's result with
    get(): it waits for a translation started ahead, or calls translate() itself, as before. translate() is
    looked up at call time (tests replace it). One translate() call per article key -- ("M&S", T-code) or
    ("H&M", 10-digit article) -- in a run, a failed one included: a second page of the article gets the same
    result. Nothing is started once clock() reaches the deadline. A dry run or workers 1 starts no thread
    (translations one at a time in the build loop). finish() drops the translations not started and waits for
    the running ones: what they made is in ozon_translations.py, for the night the product is built. Every pick
    decision stays with the caller, so the chosen products are the same as one at a time."""

    def __init__(self, dry_run, client_box, report, workers=None, ahead=None, deadline=None, clock=time.monotonic):
        self.dry_run, self.client_box, self.report = dry_run, client_box, report
        self.workers = max(1, int(TRANSLATE_WORKERS if workers is None else workers))
        self.ahead = max(0, int(TRANSLATE_AHEAD if ahead is None else ahead))
        self.deadline, self.clock = deadline, clock
        self.pool = None
        self.jobs = {}          # key -> Future, translations started ahead
        self.results = {}       # key -> (entry, err), taken by the build
        self.new_ok = set()     # keys translated (new) in this run
        self.generated = self.failed = 0
        self._lock = threading.Lock()

    @staticmethod
    def key_for(brand, p):
        if brand == "M&S":
            art = p["rows"][0].get("ms_article_code")
            return ("M&S", art) if art else None
        return ("H&M", p["rec"]["article"])

    def _call(self, brand, p):
        """translate() for one product (the same arguments as before task #413), counted when it is new."""
        import hm_catalog as hc
        import ozon_translations
        key = self.key_for(brand, p)
        new = not self.dry_run and key[1] not in ozon_translations.PRODUCT_TRANSLATIONS
        try:
            if brand == "M&S":
                res = translate("M&S", key[1], p["name"], p["rows"][0].get("specs_json"), self.dry_run,
                                self.client_box, report=self.report)
            else:
                rec, det = p["rec"], p["detail"]
                res = translate("H&M", rec["article"], rec["title"], hc.specs_for_translation(det), self.dry_run,
                                self.client_box, report=self.report, men=bool(rec.get("men")))
        except BaseException:
            if new:
                with self._lock:
                    self.failed += 1
            raise
        if new:
            with self._lock:
                if res[0]:
                    self.generated += 1
                    self.new_ok.add(key)
                else:
                    self.failed += 1
        return res

    def prefetch(self, order, start):
        """Starts the translations of the `ahead` products order[start:start + ahead] (order = (brand, label,
        product) in build order, order[start] = the product about to be built) that have none on file and none
        started."""
        if self.dry_run or self.workers <= 1:
            return
        import ozon_translations
        for brand, _label, p in order[start:start + self.ahead]:
            if self.deadline is not None and self.clock() >= self.deadline:
                return
            try:
                key = self.key_for(brand, p)
            except (KeyError, IndexError, TypeError, AttributeError):
                continue                                # the build reports it when it gets there
            if key is None or key in self.jobs or key in self.results \
                    or key[1] in ozon_translations.PRODUCT_TRANSLATIONS:
                continue
            if self.pool is None:
                try:
                    anthropic_client(self.client_box)   # made once, before the first translation starts
                except Exception:
                    pass                                # translate() makes it (and reports the error) itself
                self.pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="translate")
            self.jobs[key] = self.pool.submit(self._call, brand, p)

    def get(self, brand, p):
        """-> translate()'s (entry, None) or (None, reason) for the product the build handles now."""
        key = self.key_for(brand, p)
        if key is None:
            return None, "no article"
        if key not in self.results:
            job = self.jobs.get(key)
            self.results[key] = job.result() if job is not None else self._call(brand, p)
        return self.results[key]

    def finish(self):
        """Stops the pool (translations not started are dropped, running ones finish) -> report["translations"]
        = {workers, generated, failed, ahead_unused}."""
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)
        with self._lock:
            out = {"workers": 1 if self.dry_run else self.workers, "generated": self.generated,
                   "failed": self.failed, "ahead_unused": len(self.new_ok - set(self.results))}
        if isinstance(self.report, dict):
            self.report["translations"] = out
        return out


def account_offer_ids_for_build():
    """Task #475: every offer_id on the account, archived ones too, read ONCE before the build (it was one
    /v3/product/list call per product: on the slow night of 2026-12-24 the build made 66 products in 4h11m).
    -> set, or None when Ozon can't be read (then only run()'s batched check before the upload catches them)."""
    try:
        t0 = time.time()
        ids = set(ozon_offer_ids_incl_archived())
        log(f"Ozon: {len(ids):,} offer_id(s) on the account (archived included), read in "
            f"{time.time() - t0:.0f} s for the build's 'already exists' check")
        return ids
    except Exception as e:
        log(f"! Ozon offer list (with archived) not read for the build: {type(e).__name__}: {str(e)[:200]} -- "
            "the batched check before the upload still runs")
        return None


def drop_existing_before_upload(chosen, spares, report, find=None):
    """Task #475: ONE batched /v3/product/list check (upload_to_ozon.find_existing_offer_ids) over every chosen
    and spare offer_id, right before the upload, for offers created since the build's account list was read.
    A product with a hit is dropped whole ("offer_id already exists on Ozon" in skipped_at_build) and the chosen
    ones are replaced from the spares (take_spares). A failing check is one line; everything is kept (Ozon
    refuses a duplicate offer_id at import anyway). -> (chosen, spares, dropped products). Never raises."""
    try:
        if find is None:
            from upload_to_ozon import find_existing_offer_ids as find
        ids = [it["offer_id"] for (_b, _l, its, _s) in list(chosen) + list(spares) for it in its]
        if not ids:
            return chosen, spares, 0
        hits = set(find(ids) or ())
    except Exception as e:
        log(f"! 'already exists' check before the upload failed ({type(e).__name__}: {str(e)[:200]}) -- "
            "uploading as built")
        return chosen, spares, 0
    if not hits:
        return chosen, spares, 0
    has_hit = lambda e: any(it["offer_id"] in hits for it in e[2])   # noqa: E731
    gone = [e for e in chosen if has_hit(e)]
    spares = [e for e in spares if not has_hit(e)]
    chosen = [e for e in chosen if not has_hit(e)]
    n_gone = sum(len(e[2]) for e in gone)
    extra = take_spares(spares, n_gone) if n_gone else []
    chosen += extra
    skipped = report.setdefault("skipped_at_build", {})
    if isinstance(skipped, dict):
        skipped["offer_id already exists on Ozon"] = skipped.get("offer_id already exists on Ozon", 0) + len(gone)
    log(f"Check before the upload: {len(hits)} offer_id(s) already on Ozon -- {len(gone)} product(s) "
        f"({n_gone} offer(s)) dropped, {sum(len(e[2]) for e in extra)} spare offer(s) of {len(extra)} product(s) "
        "take their place")
    return chosen, spares, len(gone)


def pick_and_build(ms_found, hm_found, want, open_brands, remaining, dry_run, report, deadline=None,
                   clock=time.monotonic, account_ids=None):
    """Whole products, category by category, in priority order, until each category's
    allocation (and the day's total) is covered. Products past a category's allocation are
    built as the reserve (daily_plan.reserve_for, 100% of the day since 2026-12-18) -- kept separate
    and used only to complete the day's total: first for categories that came up short, later
    (run()) for offers Ozon did not import. A category whose share is full leaves its other products
    for after every category's share (owner 2026-12-18: with a reserve as big as the day, building
    spares inline could use up the build time before the later categories got their share).
    deadline (a clock() value; None = remaining["build_deadline"], the run's BUILD_UNTIL_S mark, or none): no
    further product is built (translated) once it is reached, so the upload starts in time;
    report["build_stopped"] says so.
    Task #413: the next TRANSLATE_AHEAD products' translations run in the background, TRANSLATE_WORKERS at a
    time (Translations; report["translations"]); the products are still built one by one, in this order.
    Task #475: no Ozon call per product: the 'already exists' check is against account_ids (every offer_id on
    the account, archived included; None = account_offer_ids_for_build() reads it once here), and run() makes
    one batched check before the upload (drop_existing_before_upload). The build's time is logged ("Build: ...")
    and kept in report["build_timing"].
    -> (chosen, spares), both lists of (brand, label, items, source)."""
    import hm_catalog as hc
    import ru_size_rules
    import upload_to_ozon as u
    import variant_aspects as va
    if account_ids is None:
        account_ids = account_offer_ids_for_build()
    account_ids = set(account_ids or ())
    if deadline is None:
        deadline = remaining.get("build_deadline")
    total_left = remaining["total"]
    reserve_left = daily_plan.reserve_for(remaining.get("plan_total") or remaining["total"])
    per_left = {k: v for k, v in want.items()}
    client_box = {}
    dup_checks = (u.fetch_live_article_codes_by_prefix(), u.fetch_live_offer_ids_by_article()) if ms_found else ({}, {})
    queues = [("M&S", lbl, ms_found.get(lbl, [])) for lbl in ms_found] + \
             [("H&M", lbl, hm_found.get(lbl, [])) for lbl in hm_found]
    # allocated categories first, then by the owner's priority (urgent ... low), then (fill_remainder) open ones
    rules = remaining.get("rules")
    if rules:
        import product_rules as pr
        weight = lambda b, l: pr.WEIGHTS[pr.priority_of(rules, b, l)]  # noqa: E731
    else:
        weight = lambda b, l: 0  # noqa: E731
    queues.sort(key=lambda q: (0 if (q[0], q[1]) in per_left else 1, -weight(q[0], q[1])))
    chosen, spares, skipped = [], [], Counter()
    later, overflow = [], []   # not built yet / built but too big for its category's share
    built_ids = set()
    built_variants = set()   # variant_aspects.variant_key of every item built in this run
    chart_stats = Counter()  # add_size_chart: offers / products with a chart, products without one, errors
    translations = Translations(dry_run, client_box, report, deadline=deadline, clock=clock)
    # the build order, for the translations started ahead: the queues the loop below does not leave at once
    flat, flat_at = [], {}
    for qi, (brand, label, products) in enumerate(queues):
        flat_at[qi] = len(flat)
        if not (per_left.get((brand, label)) is None and brand not in open_brands):
            flat.extend((brand, label, p) for p in products)

    timing = {"products": 0, "total": 0.0, "translation": 0.0, "chart": 0.0, "slowest_s": 0.0, "slowest": None}
    timer = _perf_counter   # its own clock: tests replace the module's `time`
    build_t0 = timer()

    def build(brand, label, p):
        """-> (entry, None) or (None, reason). Task #473: a product over SLOW_PRODUCT_S gets a line naming
        where its time went (translation, the rest of the build). Task #475: timed (report["build_timing"]);
        no Ozon call per product any more (the account list read once)."""
        times = {"translation": 0.0}
        t0, c0 = timer(), clock()
        try:
            return _build(brand, label, p, times)
        finally:
            dt = timer() - t0
            timing["products"] += 1
            timing["total"] += dt
            if dt > timing["slowest_s"]:
                timing["slowest_s"] = dt
                try:
                    timing["slowest"] = f"{brand} {p.get('url') or p.get('rec', {}).get('article')}"[:120]
                except Exception:
                    timing["slowest"] = brand
            sec = clock() - c0
            if sec > SLOW_PRODUCT_S:
                key = p.get("url") or (p.get("rec") or {}).get("article") or "?"
                log(f"  slow product: {brand}/{label} {key} took {int(sec)} s (translation "
                    f"{int(times['translation'])} s, build {int(max(0.0, sec - times['translation']))} s)")
            if BUILD_PROGRESS_EVERY and timing["products"] % BUILD_PROGRESS_EVERY == 0:
                log(f"  build: {timing['products']} product(s) in {(timer() - build_t0) / 60:.1f} min "
                    f"(translations waited {timing['translation'] / 60:.1f} min, charts {timing['chart'] / 60:.1f} min)")

    def _translation(brand, p, times):
        t0, c0 = timer(), clock()
        try:
            return translations.get(brand, p)
        finally:
            timing["translation"] += timer() - t0
            times["translation"] += clock() - c0

    def _build(brand, label, p, times):
        if brand == "M&S":
            art = p["rows"][0].get("ms_article_code")
            tr, err = _translation("M&S", p, times)
            if not tr:
                return None, f"translation: {err}"[:80]
            items, why = ms_items_for(p, {art: tr}, dry_run, dup_checks)
        else:
            rec, det = p["rec"], p["detail"]
            tr, err = _translation("H&M", p, times)
            if not tr:
                return None, f"translation: {err}"[:80]
            items = hc.build_items(rec, det, tr, u.TRY_TO_USD_RATE, u.package_dimensions(rec["title"]))
            why = None if items else "no image/colour/size"
        if why:
            return None, why
        t0 = timer()
        # Russian sizes by the rules of 2026-12-19 (ru_size_rules.py): a no-op until the owner's go
        # (ru_size_rules.NEW_PRODUCTS_LIVE); never raises, never drops an offer. Before the clash check below,
        # which compares the Russian sizes.
        ru_size_rules.apply_to_new_items(items, log=log)
        # task #441: the size chart photo as the last image; the same switch (a no-op until the owner's go)
        add_size_chart(items, chart_stats)
        timing["chart"] += timer() - t0
        # task #475: against the account list read once (no Ozon call per product)
        if any(it["offer_id"] in account_ids for it in items):
            return None, "offer_id already exists on Ozon"
        ids = [it["offer_id"] for it in items]
        if len(set(ids)) != len(ids):
            return None, "two sizes map to the same offer_id (ambiguous)"
        # Real run 2026-11-27: M&S lists one article/colour under two page URLs (…452607, …452610)
        # -> the same offer_id was built twice, sent twice and counted twice.
        if built_ids.intersection(ids):
            return None, "same offer_id already built in this run (product on another page)"
        # Task #223 (after #197): same 8292 page + same colour/size aspects -> Ozon flags the clash.
        if va.find_clash(items, built_variants):
            return None, "variant clash with an item already built in this run"
        built_ids.update(ids)
        built_variants.update(va.keys_for(items))
        return (brand, label, items, p.get("url") or p.get("rec", {}).get("article")), None

    def out_of_time():
        if deadline is None or clock() < deadline:
            return False
        if "build_stopped" not in report:
            mark = remaining.get("build_mark") or "build_until"
            report["build_stopped"] = {"reason": "run_time_limit", "at": datetime.now().strftime("%H:%M:%S"),
                                       "mark": mark}
            if mark == "run_end":
                log(f"  ! building stopped: {UPLOAD_TAIL_RESERVE_S // 60} min before the run end "
                    f"({hm_limit_text(RUN_END_S)} after the start, task time limit {RUN_LIMIT_TEXT}), kept for the "
                    f"upload; the upload goes ahead with what is built")
            else:
                log(f"  ! building stopped: the run is {hm_limit_text(BUILD_UNTIL_S)} old (task time limit "
                    f"{RUN_LIMIT_TEXT}); the upload goes ahead with what is built")
        return True

    try:
        for qi, (brand, label, products) in enumerate(queues):
            key = (brand, label)
            for i, p in enumerate(products):
                if out_of_time():
                    break
                cap = per_left.get(key)
                if cap is None and brand not in open_brands:
                    break
                main_open = total_left > 0 and (cap is None or cap > 0)
                if not main_open:
                    # share full: the rest waits until every category's share is built (spares come then)
                    later.extend((brand, label, q) for q in products[i:])
                    break
                translations.prefetch(flat, flat_at[qi] + i)
                entry, why = build(brand, label, p)
                if why:
                    skipped[why] += 1
                    continue
                n = len(entry[2])
                if main_open and n <= total_left and (cap is None or n <= cap):
                    chosen.append(entry)
                    total_left -= n
                    if cap is not None:
                        per_left[key] = cap - n
                elif reserve_left > 0:
                    spares.append(entry)
                    reserve_left -= n
                else:
                    overflow.append(entry)
        # Reserve, step 1: categories came up short -> complete the day's total from the spares.
        used = 0
        for entry in list(spares) + overflow:
            if total_left <= 0:
                break
            n = len(entry[2])
            if n <= total_left:
                chosen.append(entry)
                if entry in spares:
                    spares.remove(entry)
                else:
                    overflow.remove(entry)
                total_left -= n
                used += n
        # Still short (whole products / sold out / duplicates): keep building the products found in the
        # planned categories, best priority first, until the day's number is reached (+ the reserve).
        for j, (brand, label, p) in enumerate(later):
            if (total_left <= 0 and reserve_left <= 0) or out_of_time():
                break
            translations.prefetch(later, j)
            entry, why = build(brand, label, p)
            if why:
                skipped[why] += 1
                continue
            n = len(entry[2])
            if 0 < total_left and n <= total_left:
                chosen.append(entry)
                total_left -= n
                used += n
            elif reserve_left > 0:
                spares.append(entry)
                reserve_left -= n
    finally:
        translations.finish()
        try:
            wall = timer() - build_t0
            other = max(0.0, timing["total"] - timing["translation"] - timing["chart"])
            report["build_timing"] = {"products": timing["products"], "minutes": round(wall / 60, 1),
                                      "translation_wait_min": round(timing["translation"] / 60, 1),
                                      "chart_min": round(timing["chart"] / 60, 1),
                                      "other_min": round(other / 60, 1),
                                      "slowest_s": round(timing["slowest_s"], 1)}
            log(f"Build: {timing['products']} product(s) in {wall / 60:.1f} min; waited for translations "
                f"{timing['translation'] / 60:.1f} min, size charts {timing['chart'] / 60:.1f} min, other "
                f"{other / 60:.1f} min; slowest product {timing['slowest'] or '-'} {timing['slowest_s']:.0f} s")
        except Exception:
            pass
    if overflow:
        skipped["does not fit in what is left of the plan"] += len(overflow)
    report["skipped_at_build"] = dict(skipped)
    report["reserve"] = {"planned": daily_plan.reserve_for(remaining.get("plan_total") or remaining["total"]),
                         "built": used + sum(len(e[2]) for e in spares),
                         "used_for_shortfall": used, "used_for_failed_imports": 0}
    nd = report.get("new_descriptions")
    if isinstance(nd, dict):
        log(f"New descriptions (task #398): {nd.get('generated')} generated, "
            f"{nd.get('min_chars')}-{nd.get('max_chars')} characters")
    tr = report.get("translations") or {}
    log(f"Translations: {tr.get('generated', 0)} generated (up to {tr.get('workers', 1)} at a time), "
        f"{tr.get('failed', 0)} failed, {tr.get('ahead_unused', 0)} translated ahead but not built "
        f"(kept for a later run)")
    ru_line = ru_size_rules.new_items_line()
    if ru_line:     # only once the rules are live for new listings
        report["ru_sizes"] = {k: ru_size_rules.NEW_ITEM_STATS[k]
                              for k in ("offers", "changed", "products_held", "errors")}
        log(ru_line)
    if ru_size_rules.NEW_PRODUCTS_LIVE:   # task #441: the charts follow the same switch
        report["charts_added"] = {k: chart_stats[k] for k in ("offers", "products", "no_chart", "errors")}
        log(f"Size charts: added to {chart_stats['offers']} offer(s) of {chart_stats['products']} product(s); "
            f"{chart_stats['no_chart']} without a chart"
            + (f", {chart_stats['errors']} error(s)" if chart_stats["errors"] else ""))
    return chosen, spares


def take_spares(spares, n_needed):
    """Whole spare products (in order) adding up to at most n_needed offers; removes them
    from spares. -> list of entries."""
    out = []
    for entry in list(spares):
        n = len(entry[2])
        if n <= n_needed:
            out.append(entry)
            spares.remove(entry)
            n_needed -= n
        if n_needed <= 0:
            break
    return out


# --- 7-8. upload, wait, stock ---------------------------------------------------------------

def save_ms_rows(chosen_ms_products):
    """Persist the fresh M&S crawl rows (products.csv, product_urls.txt, processed_log.txt) so the
    01:00 stock job and the reports know these products."""
    import pandas as pd
    if not chosen_ms_products:
        return
    rows = [r for p in chosen_ms_products for r in p["rows"]]
    urls = {p["url"] for p in chosen_ms_products}
    df = pd.read_csv("products.csv", encoding="utf-8-sig", low_memory=False)
    df = pd.concat([df[~df["url"].isin(urls)], pd.DataFrame(rows)], ignore_index=True)
    tmp = "products.csv.tmp"
    df.to_csv(tmp, index=False, encoding="utf-8-sig")
    os.replace(tmp, "products.csv")
    for f in ("product_urls.txt", "processed_log.txt"):
        with open(f, "a", encoding="utf-8") as fh:
            for url in sorted(urls):
                fh.write(url + "\n")


def log_new_items(items, today):
    from upload_to_ozon import NEW_ITEMS_LOG
    prior = {}
    try:
        with open(NEW_ITEMS_LOG, encoding="utf-8") as f:
            prior = json.load(f)
    except (OSError, ValueError):
        pass
    if prior.get("date") != today:
        prior = {"date": today, "quota_before": None, "new_offer_ids": [], "labels": {}}
    prior.setdefault("labels", {})
    for it in items:
        prior["new_offer_ids"].append(it["offer_id"])
        lbl = daily_plan.category_label_for_type(it.get("type_id"))
        if lbl:
            prior["labels"][it["offer_id"]] = lbl
    tmp = NEW_ITEMS_LOG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prior, f, ensure_ascii=False, indent=2)
    os.replace(tmp, NEW_ITEMS_LOG)


def upload(items):
    from ozon_client import call
    from upload_to_ozon import TASK_LOG
    task_ids = []
    for i in range(0, len(items), 100):
        batch = [{k: v for k, v in it.items() if not k.startswith("_")} for it in items[i:i + 100]]
        r = call("/v3/product/import", {"items": batch})
        tid = (r.get("result") or {}).get("task_id")
        log(f"  batch {i // 100 + 1}: {len(batch)} item(s) -> task_id {tid}")
        with open(TASK_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"task_id": tid, "batch_size": len(batch), "source": "run_new_products"}) + "\n")
        if tid:
            task_ids.append(tid)
        time.sleep(1)
    return task_ids


def wait_for_import(task_ids, max_wait_s=IMPORT_WAIT_S):
    """-> ({offer_id: status}, {offer_id: errors}) once nothing is pending (or time is up)."""
    from ozon_client import call
    status, errors = {}, {}
    t0 = time.time()
    while True:
        pending = 0
        for tid in task_ids:
            try:
                r = call("/v1/product/import/info", {"task_id": tid})
            except Exception as e:
                log(f"  import/info {tid}: {e}")
                pending += 1
                continue
            for it in (r.get("result") or {}).get("items", []):
                status[it["offer_id"]] = it.get("status")
                if it.get("errors"):
                    errors[it["offer_id"]] = it["errors"]
                if it.get("status") in ("pending", "processing", None):
                    pending += 1
        if not pending or time.time() - t0 > max_wait_s:
            return status, errors
        time.sleep(30)


# --- 9. status -------------------------------------------------------------------------------

def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def telegram(text):
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass
    try:
        import telegram_notify
        telegram_notify.send_telegram(text)
    except Exception as e:
        log(f"Telegram not sent: {e}")


def run(dry_run=False, today=None, test_products=None, test_offers=None, started=None):
    """started: when the job began (main() passes its own start, before the product list step), so the time
    marks count from the task's start; None = now."""
    today = today or job_day()
    started = started or datetime.now()
    _RUN_END.update(at=None, text="")
    day_started = not seconds_until_day(today)   # False: a 00:10 start, the Ozon day begins at 03:00 local
    report = {"date": today, "dry_run": dry_run, "started_at": started.isoformat(timespec="seconds"),
              "state": "running", "ms_found": {}, "hm_found": {}, "created": {}, "failed": {}}
    if test_products:
        report["test_products"] = test_products
    if test_offers:
        report["test_offers"] = test_offers
    if not dry_run:
        write_json(STATUS_FILE, report)
    # Task #441: with a usable product database the night only picks ready products and refreshes their
    # price and stock (db_prepare); anything else -- no database, stale, nothing ready, an error before the
    # build -- is the site read below, exactly as before.
    _HM_PAGES.clear()
    prepared, db_keys = None, {}
    usable, why_not, db_rows = db_path_state()
    if usable:
        report["source"] = "product_db"
        try:
            prepared = db_prepare(report, started, today, db_rows, test_products, test_offers, day_started,
                                  dry_run)
            if prepared is None:      # nothing planned / left for today
                return report
            remaining, want, open_brands, ms_found, hm_found, db_keys = prepared
        except Exception as e:
            usable, prepared = False, None
            why_not = f"{type(e).__name__}: {str(e)[:200]}"
            for k in ("db", "plan", "ms_stopped", "ms_unmappable", "hm_error"):
                report.pop(k, None)
            report.update(state="running", ms_found={}, hm_found={})
            _HM_PAGES.clear()
    if not usable:
        log(f"Product database not usable ({why_not}) - using the site read")
        report["source"] = "listing"
        report["db_fallback"] = why_not
        # step 0 (2026-12-14): the all-products pages -> new_products_listing.json, the plan's candidates
        _HM_PAGES.clear()
        scan_listings(report, started, today, bool(test_products or test_offers))
        remaining, want, open_brands = targets_for_today(today, test_products, test_offers,
                                                         **({} if day_started else {"day_started": False}))
        report["plan"] = {"total": remaining["plan_total"], "left": remaining["total"],
                          "created_before": remaining["created_before"], "quota_left": remaining["quota_left"],
                          "allocations": {f"{b}/{l}": n for (b, l), n in want.items()}, "open_brands": sorted(open_brands)}
        if remaining["total"] <= 0:
            log("Nothing planned / left for today -- done.")
            report["state"] = "nothing_planned"
            return report
        hm_labels = labels_for("H&M", want, open_brands)
        hm_found = {}
        # Owner 2026-12-16: H&M first and slowly (SlowHM), until HM_READ_UNTIL_S after the run started (task #369's
        # mark, now 4h20m); the M&S product pages are read after it, so they also cover what H&M did not deliver
        # (ms_top_up) and their prices and stock are fresh at the upload.
        hm_left = started.timestamp() + HM_READ_UNTIL_S - time.time()
        if hm_labels and hm_left <= 0:
            hm_skipped_for_time(report, hm_labels)
        elif hm_labels and isinstance(report.get("hm_stopped"), dict):
            # step 0's H&M read was stopped (blocked / out of time): no H&M product reads this run
            log(f"H&M skipped: the all-products read stopped ({report['hm_stopped'].get('reason')})")
        elif hm_labels:
            hm = None
            try:
                # Inside the try (2026-11-30: an ImportError here killed the M&S part of the day too).
                import hm_site  # noqa: F401  (SlowHM needs it; an import error must not cost the M&S part)
                hm_deadline = time.monotonic() + hm_left     # the same mark on hm_candidates' clock
                log(f"H&M: categories {hm_labels}; reading slowly ({HM_GROUP_PAGES} product pages a group, one "
                    f"group every {HM_GROUP_EVERY_S // 60} min, until {hm_limit_text()} after the start)")
                # the all-products pages of step 0 are not read again (SlowHM answers listing() from them)
                hm = SlowHM(dict(_HM_PAGES), deadline=hm_deadline)
                hm_found = hm_candidates(hm_labels, want, remaining, report, hm, deadline=hm_deadline)
                report["hm_slow"] = {"groups": hm.groups, "product_pages": hm.pages_read}
                log(f"H&M: {hm.pages_read} product page(s) read in {hm.groups} group(s)")
            except Exception as e:
                # H&M down must not cost the M&S part of the day (M&S makes up for it, ms_top_up).
                log(f"! H&M unavailable, continuing with M&S only: {type(e).__name__}: {str(e)[:200]}")
                report["hm_error"] = f"{type(e).__name__}: {str(e)[:300]}"
                hm_found = {}
            finally:
                if hm is not None:
                    hm.close()
                    # task #422 (additive): did a hidden H&M Chrome take the foreground (after the last group closed)?
                    if getattr(hm, "window_groups", 0) and isinstance(report.get("hm_slow"), dict):
                        report["hm_slow"]["chrome_foreground_taken"] = bool(hm.foreground_taken)

        try:
            ms_top_up(want, remaining, report)
        except Exception as e:   # the day then keeps its first split; the reserve still fills a little
            log(f"! M&S top-up not computed: {type(e).__name__}: {str(e)[:200]}")
        report["plan"]["allocations_final"] = {f"{b}/{l}": n for (b, l), n in want.items()}
        ms_labels = labels_for("M&S", want, open_brands)
        ms_deadline = time.monotonic() + (started.timestamp() + MS_READ_UNTIL_S - time.time())
        ms_found = ms_candidates(ms_labels, want, remaining, report, ms_deadline)


    log("Picking whole products and building Ozon items...")
    # task #473: the build stops at the BUILD_UNTIL_S mark, or earlier when the run end less the upload's
    # reserve comes first (equal with today's constants); everything after the build is cut at RUN_END_S
    build_mark = time.monotonic() + (started.timestamp() + BUILD_UNTIL_S - time.time())
    tail_mark = set_run_end(started) - UPLOAD_TAIL_RESERVE_S
    remaining["build_deadline"] = min(build_mark, tail_mark)
    remaining["build_mark"] = "run_end" if tail_mark < build_mark else "build_until"
    t_build = time.monotonic()
    chosen, spares = pick_and_build(ms_found, hm_found, want, open_brands, remaining, dry_run, report)
    note_step_time(report, "build", t_build)
    if test_products and len(chosen) > test_products:
        # test runs: exactly N products (best priority first); the rest stay spare for failed imports
        chosen.sort(key=lambda e: -_weight(remaining, e[0], e[1]))
        spares = chosen[test_products:] + spares
        chosen = chosen[:test_products]
    items = [it for (_b, _l, its, _s) in chosen for it in its]
    sel = Counter()
    for b, l, its, _s in chosen:
        sel[f"{b}/{l}"] += len(its)
    report["selected"] = dict(sel)
    report["selected_products"] = [{"brand": b, "category": l, "source": s, "offers": [i["offer_id"] for i in its],
                                    "price_usd": its[0]["price"], "name": its[0]["name"]} for b, l, its, s in chosen]
    rs = report["reserve"]
    log(f"Selected {len(items)} offer(s) from {len(chosen)} product(s): {dict(sel)}")
    log(f"Reserve (+{daily_plan.RESERVE_TEXT}): planned {rs['planned']}, built {rs['built']}, used for short categories "
        f"{rs['used_for_shortfall']}, {sum(len(e[2]) for e in spares)} spare offer(s) kept for failed imports")
    if dry_run:
        report["state"] = "dry_run_ok"
        return report
    if not items:
        report["state"] = "nothing_found"
        return report
    t_between = time.monotonic()
    if not day_started:
        # a 00:10 start: the offers are for Ozon day `today`; wait for it, then read its real quota
        wait = seconds_until_day(today)
        if wait > 0:
            log(f"Waiting {round(wait / 60)} min for Ozon day {today} to begin before the upload...")
            time.sleep(wait)
        try:
            from upload_to_ozon import check_quota
            dc = (check_quota() or {}).get("daily_create") or {}
            q_left = dc["limit"] - dc.get("usage", 0) if "limit" in dc else None
        except Exception as e:
            log(f"  (Ozon quota not read before the upload: {type(e).__name__}: {e})")
            q_left = None
        report["plan"]["quota_left_at_upload"] = q_left
        chosen, dropped = trim_to_quota(chosen, q_left)
        if dropped:
            n = sum(len(e[2]) for e in dropped)
            log(f"! Ozon's daily limit leaves room for {q_left} new offer(s): {n} built offer(s) of "
                f"{len(dropped)} product(s) are not uploaded today")
            report["over_quota"] = {"offers": n, "products": len(dropped)}
            items = [it for (_b, _l, its, _s) in chosen for it in its]
            sel = Counter()
            for b, l, its, _s in chosen:
                sel[f"{b}/{l}"] += len(its)
            report["selected"] = dict(sel)
            if not items:
                report["state"] = "nothing_found"
                return report

    # Task #475: the build checked 'already exists' against the account list read before it; ONE batched check
    # now catches offers created since then (whole products dropped, spares take their place).
    chosen, spares, n_gone = drop_existing_before_upload(chosen, spares, report)
    if n_gone:
        items = [it for (_b, _l, its, _s) in chosen for it in its]
        sel = Counter()
        for b, l, its, _s in chosen:
            sel[f"{b}/{l}"] += len(its)
        report["selected"] = dict(sel)
        report["selected_products"] = [{"brand": b, "category": l, "source": s,
                                        "offers": [i["offer_id"] for i in its], "price_usd": its[0]["price"],
                                        "name": its[0]["name"]} for b, l, its, s in chosen]
        if not items:
            report["state"] = "nothing_found"
            return report

    sent, imported_ids = [], set()

    def send(entries, step="upload"):
        its = [it for (_b, _l, x, _s) in entries for it in x]
        sent.extend(entries)
        urls = {s for b, _l, _i, s in entries if b == "M&S"}
        t0 = time.monotonic()
        log_new_items(its, today)
        note_step_time(report, f"{step}: new_items_submitted.json", t0)
        log(f"Uploading {len(its)} new offer(s)...")
        t0 = time.monotonic()
        tids = upload(its)
        note_step_time(report, step, t0)
        # task #473: products.csv (read and rewritten whole, slow on a big file) after the upload, not before
        t0 = time.monotonic()
        try:
            save_ms_rows([p for lst in ms_found.values() for p in lst if p["url"] in urls])
        except Exception as e:
            log(f"  WARNING: M&S rows not saved to products.csv: {type(e).__name__}: {str(e)[:200]}")
        note_step_time(report, f"{step}: products.csv", t0)
        t0 = time.monotonic()
        budget, cut = wait_budget(report, f"{step}: import wait", IMPORT_WAIT_S)
        st, er = wait_for_import(tids, max_wait_s=budget) if cut else wait_for_import(tids)
        note_step_time(report, f"{step}: import wait", t0)
        imported_ids.update(o for o, v in st.items() if v == "imported")
        return its, st, er

    note_step_time(report, "before the upload (Ozon day, quota)", t_between)
    items, status, errors = send(chosen)
    ok = [it for it in items if status.get(it["offer_id"]) == "imported"]
    bad = [it for it in items if status.get(it["offer_id"]) != "imported"]
    # Reserve, step 2: replace offers Ozon did not import with spare products (once).
    if bad and spares and may_run(report, "reserve upload for offers not imported", RESERVE_UPLOAD_MIN_S):
        extra = take_spares(spares, len(bad))
        if extra:
            log(f"{len(bad)} offer(s) not imported -- uploading {sum(len(e[2]) for e in extra)} reserve offer(s) instead")
            x_items, x_status, x_errors = send(extra, "reserve upload")
            status.update(x_status)
            errors.update(x_errors)
            items += x_items
            ok += [it for it in x_items if x_status.get(it["offer_id"]) == "imported"]
            bad += [it for it in x_items if x_status.get(it["offer_id"]) != "imported"]
            rs["used_for_failed_imports"] = len(x_items)
            for b, l, its, _s in extra:
                sel[f"{b}/{l}"] += len(its)
            report["selected"] = dict(sel)
    for it in ok:
        k = f"{daily_plan.brand_for_offer_id(it['offer_id'])}/{daily_plan.category_label_for_type(it['type_id'])}"
        report["created"][k] = report["created"].get(k, 0) + 1
    report["failed"] = {it["offer_id"]: {"status": status.get(it["offer_id"]), "errors": errors.get(it["offer_id"])}
                        for it in bad}
    log(f"Ozon import: {len(ok)} imported, {len(bad)} not imported")

    def push_stock(its):
        import update_stocks as us
        if not may_run(report, "stock push", STOCK_PUSH_MIN_S):
            report.setdefault("stock_not_pushed_run_end", []).extend(it["offer_id"] for it in its)
            return
        t0 = time.monotonic()
        # Real run 2026-11-27: the push ran 1 s after a fast import, Ozon had no prices yet, the
        # warehouse routing skipped 499 of 500 offers and none got stock. Wait for the prices first.
        budget, cut = wait_budget(report, "price wait", PRICE_WAIT_S)
        ids = [it["offer_id"] for it in its]
        priced = wait_for_prices(ids, timeout=budget) if cut else wait_for_prices(ids)
        note_step_time(report, "price wait", t0)
        updates = [{"offer_id": it["offer_id"], "stock": it["_stock"]} for it in its if it["offer_id"] in priced]
        missing = [it["offer_id"] for it in its if it["offer_id"] not in priced]
        if missing:
            log(f"  ! {len(missing)} offer(s) still have no Ozon price -- stock not pushed for them")
            report.setdefault("stock_not_pushed", []).extend(missing)
        if not updates:
            return
        log(f"Pushing stock for the {len(updates)} new offer(s) only...")
        t0 = time.monotonic()
        res = us.push_stock_updates_for(updates)
        note_step_time(report, "stock push", t0)
        report["stock_pushed"] = report.get("stock_pushed", 0) + len(updates)
        if isinstance(res, tuple) and res[1]:
            report["stock_push_failed_rows"] = report.get("stock_push_failed_rows", 0) + res[1]

    def count_rejected(its):
        rej = rejected_after_import([it["offer_id"] for it in its])
        for it in its:
            if it["offer_id"] in rej:
                k = (f"{daily_plan.brand_for_offer_id(it['offer_id'])}/"
                     f"{daily_plan.category_label_for_type(it['type_id'])}")
                report["created"][k] -= 1
                if not report["created"][k]:
                    del report["created"][k]
        report.setdefault("rejected", {}).update(rej)
        return rej

    if ok:
        imported_at = time.time()
        push_stock(ok)
        # Real run 2026-11-27: two SPU_ALREADY_EXISTS refusals came ~1 min after the check ran.
        wait = imported_at + REJECT_CHECK_DELAY_S - time.time()
        if wait > 0:
            left = time_left_s()
            if left is not None and left - REJECT_CHECK_MIN_S < wait:
                wait = max(0.0, left - REJECT_CHECK_MIN_S)
                run_end_note(report, "moderation wait before the reject check", "shortened" if wait else "skipped")
            if wait > 0:
                log(f"Waiting {int(wait)} s for Ozon moderation before checking for refused cards...")
                time.sleep(wait)
        # Reserve, step 3 (added 2026-11-26, real test 2): an offer can be imported and still be
        # refused at moderation (e.g. SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT). Those never go on
        # sale, so they don't count as created and are replaced with spare products once.
        t0 = time.monotonic()
        rej = count_rejected(ok) if may_run(report, "reject check", REJECT_CHECK_MIN_S) else {}
        note_step_time(report, "reject check", t0)
        if rej:
            log(f"{len(rej)} imported offer(s) rejected by Ozon after moderation: "
                f"{sorted({c for v in rej.values() for c in v})}")
            # Refused only for the hashtags (real run 2026-11-27: BR_hashtag_brand on brand-free tags,
            # BR_hashtags_symbols_validation): send the same cards again without hashtags.
            tag_only = [it for it in ok if it["offer_id"] in rej and all(is_hashtag_error(c)
                                                                         for c in rej[it["offer_id"]])]
            if tag_only and may_run(report, "re-send without hashtags", RESERVE_UPLOAD_MIN_S):
                fixed = resend_without_hashtags(tag_only)
                for it in tag_only:
                    if it["offer_id"] in fixed:
                        del report["rejected"][it["offer_id"]]
                        k = (f"{daily_plan.brand_for_offer_id(it['offer_id'])}/"
                             f"{daily_plan.category_label_for_type(it['type_id'])}")
                        report["created"][k] = report["created"].get(k, 0) + 1
                        rej.pop(it["offer_id"])
                report["hashtags_removed"] = sorted(fixed)
                log(f"  {len(fixed)} of {len(tag_only)} card(s) sent again without hashtags")
            extra = take_spares(spares, len(rej)) if rej and may_run(
                report, "reserve upload for refused cards", RESERVE_UPLOAD_MIN_S) else []
            if extra:
                log(f"Uploading {sum(len(e[2]) for e in extra)} reserve offer(s) instead")
                x_items, x_status, _x_errors = send(extra, "reserve upload")
                x_ok = [it for it in x_items if x_status.get(it["offer_id"]) == "imported"]
                for it in x_ok:
                    k = (f"{daily_plan.brand_for_offer_id(it['offer_id'])}/"
                         f"{daily_plan.category_label_for_type(it['type_id'])}")
                    report["created"][k] = report["created"].get(k, 0) + 1
                rs["used_for_failed_imports"] += len(x_items)
                if x_ok:
                    push_stock(x_ok)
                    count_rejected(x_ok)
        # Real test 3, 2026-11-27: Ozon could not download some H&M photos for 50 of 100 cards
        # (pics_http_error; a test 4 h earlier had none). Send those cards' photos once more.
        live = [it for it in ok if it["offer_id"] not in (report.get("rejected") or {})]
        t0 = time.monotonic()
        retried = retry_failed_images(live) if may_run(report, "photo re-send", RESERVE_UPLOAD_MIN_S) else []
        note_step_time(report, "photo re-send", t0)
        if retried:
            report["images_resent"] = retried
            log(f"  photos sent again for {len(retried)} card(s) Ozon could not download them for")
    if db_keys:
        # task #441: the created products are on Ozon in the database too (never in a dry run: not reached)
        t0 = time.monotonic()
        db_mark_created(report, sent, imported_ids - set(report.get("rejected") or {}), db_keys)
        note_step_time(report, "product database update", t0)
    bad_any = bad or report.get("rejected") or report.get("stock_not_pushed") \
        or report.get("stock_not_pushed_run_end")
    report["state"] = "completed" if not bad_any else "completed_with_errors"
    return report


HASHTAG_ERROR_PREFIX = "BR_hashtag"


def is_hashtag_error(code):
    """BR_hashtag_brand, BR_hashtags_symbols_validation, FB_hashtag_prohibited (2026-11-30), ..."""
    return code.startswith(HASHTAG_ERROR_PREFIX) or "hashtag" in (code or "").lower()
PRICE_WAIT_S, PRICE_POLL_S = 900, 30
REJECT_CHECK_DELAY_S = 300


def wait_for_prices(offer_ids, timeout=None, every=None):
    """-> set of offer_ids Ozon already has a sale price for, polling until all have one or the
    timeout runs out. Stock routing ($60 rule) needs that price. Read-only."""
    from warehouse_routing import fetch_final_prices
    timeout = PRICE_WAIT_S if timeout is None else timeout
    every = PRICE_POLL_S if every is None else every
    want, have = set(offer_ids), set()
    deadline = time.time() + timeout
    while True:
        try:
            have = {o for o, p in fetch_final_prices(sorted(want)).items() if p}
        except Exception as e:
            log(f"  price check failed: {e}")
        if have >= want or time.time() >= deadline:
            return have
        log(f"  waiting for Ozon prices: {len(have)}/{len(want)} ready")
        time.sleep(every)


IMAGE_ERROR_CODES = {"pics_http_error", "primary_image_load_failed", "some_image_failed"}


def retry_failed_images(items):
    """Re-imports, unchanged, the cards Ozon flagged with an image download error -- Ozon then
    downloads the photos again (/v1/product/pictures/import is obsolete: "code 9"). -> sorted
    offer_ids re-imported. Errors are logged, never raised."""
    from ozon_client import call
    by_id = {it["offer_id"]: it for it in items if it.get("images")}
    flagged = []
    ids = sorted(by_id)
    for i in range(0, len(ids), 100):
        try:
            cards = call("/v3/product/info/list", {"offer_id": ids[i:i + 100]}).get("items", [])
        except Exception as e:
            log(f"  photo check failed: {e}")
            continue
        flagged += [by_id[c["offer_id"]] for c in cards if c.get("offer_id") in by_id and
                    IMAGE_ERROR_CODES.intersection(e.get("code") for e in c.get("errors") or [])]
    if not flagged:
        return []
    try:
        st, _er = wait_for_import(upload(flagged))
    except Exception as e:
        log(f"  ! photos not re-sent: {str(e)[:160]}")
        return []
    return sorted(o for o, s in st.items() if s == "imported")


def resend_without_hashtags(items):
    """Re-imports the same cards with the hashtags attribute removed. -> set of imported offer_ids."""
    from upload_to_ozon import ATTR_HASHTAGS
    clean = [dict(it, attributes=[a for a in it.get("attributes", []) if a.get("id") != ATTR_HASHTAGS])
             for it in items]
    try:
        st, _er = wait_for_import(upload(clean))
    except Exception as e:
        log(f"  re-sending without hashtags failed: {e}")
        return set()
    return {o for o, s in st.items() if s == "imported"}


def rejected_after_import(offer_ids):
    """-> {offer_id: [error codes]} for new offers Ozon refused to create (card not created and
    an ERROR-level error, e.g. SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT, ML_INCORRECT_VOLUME_WEIGHT).
    Offers still waiting for moderation have no errors and are not counted. Read-only."""
    from ozon_client import call
    out = {}
    for i in range(0, len(offer_ids), 1000):
        try:
            items = call("/v3/product/info/list", {"offer_id": offer_ids[i:i + 1000]}).get("items", [])
        except Exception as e:
            log(f"  card check failed: {e}")
            continue
        for it in items:
            st = it.get("statuses") or {}
            errs = [e for e in it.get("errors") or [] if e.get("level") == "ERROR_LEVEL_ERROR"]
            if errs and not st.get("is_created", True):
                out[it["offer_id"]] = sorted({e.get("code") or "?" for e in errs})
    return out


# Modules this job imports lazily (inside functions). They are all loaded once at the start, so
# the whole run uses ONE version of the code. 2026-11-30: a merge into the live folder mid-run
# swapped refresh_hm_stock.py under the running job; it then failed to import against the
# already-loaded old margin_pricing.py.
PRELOAD = ("jiter_fallback", "margin_pricing", "ozon_client", "upload_to_ozon", "catalog_status", "warehouse_routing",
           "ozon_translations", "refresh_hm_stock", "hm_site", "hm_chrome_lock", "auto_translate",
           "content_text", "content_facts", "variant_aspects", "ms_listing", "product_rules", "hm_catalog",
           "hm_inventory", "site_categories", "site_products", "ru_size_rules", "size_guides",
           # task #441 (the product-database path): the database, the details reader's read / store helpers
           # and its mapper, the crawler, the size chart rules and the photo host
           "product_db", "product_details_reader", "product_mapping", "crawler", "size_chart_push",
           "media_storage")


def preload_modules(names=PRELOAD):
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as e:  # a broken optional module still fails later where it is used
            log(f"! preload {name}: {type(e).__name__}: {str(e)[:200]}")


# --- the job's own lock + a run cut off (task #350) ---------------------------------------------
# 2026-12-09 03:59 Windows Update restarted the PC during the 03:00 run: its new_products.lock (a
# dead pid) blocked any re-run for 6 h and new_products_status.json stayed "running" for ever.

def lock_state(path, now=None, alive=hm_chrome_lock.pid_alive, boot_ts=None):
    """(stale, reason, pid) for the new-products lock file (plain pid). Stale = missing, unreadable,
    no int pid, written before the PC last started (boot_ts; None = hm_chrome_lock.last_boot_ts()),
    LOCK_STALE_S old or more, or its pid isn't running. Pure apart from reading the file; never raises."""
    if not os.path.exists(path):
        return True, "no lock file", None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        mtime = os.path.getmtime(path)
    except OSError as e:
        return True, f"unreadable: {type(e).__name__}", None
    try:
        pid = int(text.strip())
    except ValueError:
        return True, "no pid in it", None
    now = time.time() if now is None else now
    if boot_ts is None:
        boot_ts = hm_chrome_lock.last_boot_ts()
    if hm_chrome_lock.started_before_boot(mtime, now, boot_ts):
        return True, "PC restarted since", pid
    if now - mtime >= LOCK_STALE_S:
        return True, f"{(now - mtime) / 3600:.1f} h old", pid
    try:
        running = alive(pid)
    except Exception:
        running = False
    if not running:
        return True, f"pid {pid} not running", pid
    return False, "pid running", pid


def _lock_since(path):
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%H:%M")
    except (OSError, ValueError, OverflowError):
        return "?"


def note_interrupted_run():
    """Call while holding the lock, before run() overwrites the status: a status still "running"
    belongs to a run that was cut off (it can't be alive, we hold the lock). Appends ONE "interrupted"
    line to HISTORY_FILE and returns it; a missing/corrupt/other status does nothing (None). Never raises."""
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or st.get("state") != "running":
        return None
    line = {"date": st.get("date"), "started_at": st.get("started_at"), "dry_run": False,
            "state": "interrupted", "finished_at": None,
            "detected_at": datetime.now().isoformat(timespec="seconds"), "note": INTERRUPTED_NOTE}
    try:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except OSError as e:
        log(f"! could not record the cut-off run in {HISTORY_FILE}: {e}")
    log(f"Previous run of {line['date']} (started {line['started_at']}) was cut off before it finished "
        f"-- this run starts over")
    return line


def hm_stopped_text(stopped):
    """The Telegram line for report["hm_stopped"] (tasks #367, #369); "" when the H&M part did not stop
    early. Never raises."""
    if not isinstance(stopped, dict):
        return ""
    k = stopped.get("sections_not_read", "?")
    if stopped.get("reason") == "run_time_limit":   # task #369
        return (f"\nH&M stopped early: the run reached {hm_limit_text()} (task limit {RUN_LIMIT_TEXT}) - {k} "
                f"section(s) not read")
    if stopped.get("reason") == "time_limit":
        return f"\nH&M stopped early: {HM_PART_MAX_MINUTES} min limit - {k} section(s) not read"
    return (f"\nH&M stopped early: H&M answered 403 ({stopped.get('blocked_reads', '?')} read(s)) - "
            f"{k} section(s) not read")


def listing_text(report):
    """Telegram lines for step 0 (the all-products pages): what each brand gave, and a warning when a
    page could not be read whole or at all; plus the M&S product reads' time stop. Never raises."""
    try:
        out = ""
        listing = report.get("listing") or {}
        if listing:
            out += "\nall products read: " + ", ".join(
                f"{b} {d.get('candidates', 0):,} new product(s) of {d.get('products_read', 0):,}"
                for b, d in sorted(listing.items()))
        for b, d in sorted(listing.items()):
            if not d.get("complete"):
                out += (f"\n{b} all-products page read only {d.get('pages_read', 0)}/{d.get('total_pages') or '?'} "
                        f"pages ({d.get('stopped') or 'unreadable pages'})")
        for b, key in (("M&S", "ms_listing_error"), ("H&M", "hm_listing_error")):
            if report.get(key):
                out += f"\n{b} all-products page not read: {str(report[key])[:200]}"
        if isinstance(report.get("ms_stopped"), dict):
            out += (f"\nM&S product reads stopped at the {hm_limit_text(MS_READ_UNTIL_S)} mark, short: "
                    f"{', '.join(report['ms_stopped'].get('categories') or [])}")
        return out
    except Exception:
        return ""


def created_text(report):
    """The Telegram message's created line: "created N of T offer(s): {...}", T = the day's number
    (day_number); a report without a plan (a failed run) keeps "created N offer(s): ...". Never raises."""
    try:
        made = report.get("created") or {}
        created = sum(v for v in made.values() if isinstance(v, int) and not isinstance(v, bool))
        total = day_number(report)
        of = f" of {total:,}" if total is not None else ""
        return f"created {created:,}{of} offer(s): {made or '-'}"
    except Exception:
        return "created ? offer(s)"


def db_text(report):
    """Telegram lines of a product-database run: what was picked and replaced, and the categories that ran out
    of ready products; "" for a site-read run. Never raises."""
    try:
        db = report.get("db")
        if report.get("source") != "product_db" or not isinstance(db, dict):
            return ""
        dropped = sum(v for v in (db.get("dropped_at_refresh") or {}).values() if isinstance(v, int))
        out = (f"\nfrom the product database: picked {db.get('picked', 0):,} product(s), {dropped:,} dropped at "
               f"the price / stock check, {db.get('replaced_from_reserve', 0):,} replaced from the reserve")
        ran = ran_out_text(report)
        return out + (f"\n{ran}" if ran else "")
    except Exception:
        return ""


# report["hm_stopped"]["reason"] -> the Done line's words (task #370); #369's run-time limit and #367's
# 60 min limit are both "time limit" there (the log and Telegram name which one).
HM_STOP_REASONS = {"blocked": "blocked: H&M answered 403", "time_limit": "time limit",
                   "run_time_limit": "time limit"}


def done_line(report, dry_run=False):
    """The run's last line on exit code 0 (task #370), plain, at line start: the log-new-products health
    check looks for ^Done\\. in new_products_daily_<date>.log (2026-12-09/10 the log had none: Task
    Scheduler's 4 h limit ended the job first; before, only update_stocks' "Done. N updated" line matched,
    so a run that pushed no stock had none either). A dry run says "Done (dry run)." instead, which that
    check doesn't count. Notes: "; H&M stopped early (...)" for report["hm_stopped"] (tasks #367/#369) or
    else report["hm_blocked"] (task #372), "; H&M skipped (...)" for report["hm_error"]. Never raises."""
    head = "Done (dry run). " if dry_run else "Done. "
    try:
        created = sum(v for v in (report.get("created") or {}).values()
                      if isinstance(v, int) and not isinstance(v, bool))
        line = (f"New products {report.get('date')}: {report.get('state')}, created {created} offer(s), "
                f"not imported {len(report.get('failed') or {})}")
        stopped = report.get("hm_stopped")
        if isinstance(stopped, dict):
            reason = stopped.get("reason")
            line += f"; H&M stopped early ({HM_STOP_REASONS.get(reason, reason)})"
        elif report.get("hm_blocked"):   # task #372: hm_site stopped reading product pages
            line += f"; H&M stopped early ({HM_STOP_REASONS['blocked']})"
        if report.get("hm_error"):
            line += f"; H&M skipped ({' '.join(str(report['hm_error']).split())[:120]})"
    except Exception as e:   # a strange report must not cost the Done line
        line = f"New products {report.get('date') if isinstance(report, dict) else '?'} ({type(e).__name__})"
    return head + line + "."


def main(argv=None):
    ap = argparse.ArgumentParser(description="Add new M&S + H&M products to Ozon (daily plan).")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", help="plan date YYYY-MM-DD (UTC) -- for --dry-run checks of a future day")
    ap.add_argument("--product-list", action="store_true",
                    help="first build the local product list (site_products.py) when it is older than "
                         f"{PRODUCT_LIST_MAX_AGE_H} h -- what the scheduled 00:10 task does")
    ap.add_argument("--test", type=int, metavar="N",
                    help="REAL run of about N whole products under the saved rules, ignoring what was "
                         "already created today (owner's pre-run tests)")
    ap.add_argument("--test-offers", type=int, metavar="N",
                    help="REAL one-off run of N offers under the saved rules, ignoring what was already "
                         "created today (owner's extra test runs)")
    a = ap.parse_args(argv)
    if a.test and a.test_offers:
        ap.error("use either --test or --test-offers")
    if a.date and not a.dry_run:
        ap.error("--date only with --dry-run")
    preload_modules()
    lock_name = os.path.basename(LOCK_FILE)
    stale, reason, holder = lock_state(LOCK_FILE, alive=hm_chrome_lock.pid_alive)
    if not stale:
        log(f"{lock_name} exists -- another run is active (pid {holder}, since {_lock_since(LOCK_FILE)}). Exiting.")
        return 3
    if os.path.exists(LOCK_FILE):
        log(f"{lock_name} from pid {holder if holder is not None else '?'} (since {_lock_since(LOCK_FILE)}) "
            f"is stale ({reason}) -- taking it over")
    with open(LOCK_FILE, "w") as f:
        f.write(str(os.getpid()))
    if not a.dry_run:
        note_interrupted_run()
    report = {"date": a.date or job_day(), "dry_run": a.dry_run}
    rc = 0
    _RUN_END.update(at=None, text="")
    try:
        began = datetime.now()
        if a.product_list and not a.dry_run:
            refresh_product_list()
        report = run(dry_run=a.dry_run, today=a.date, test_products=a.test, test_offers=a.test_offers,
                     **({"started": began} if a.product_list else {}))
    except Exception as e:
        rc = 1
        report.update(state="failed", error=f"{type(e).__name__}: {e}", traceback=traceback.format_exc()[-3000:])
        log(f"FAILED: {type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        try:
            os.remove(LOCK_FILE)
        except OSError:
            pass
    report["finished_at"] = datetime.now().isoformat(timespec="seconds")
    if a.dry_run:
        write_json(DRYRUN_FILE, report)
        log(f"Dry run report: {DRYRUN_FILE} (state {report.get('state')})")
    else:
        # task #473: no Telegram once the run end is reached (decided before the history line is written,
        # so the line says so)
        send_tg = report.get("state") not in ("nothing_planned",) and may_run(report, "Telegram", TELEGRAM_MIN_S)
        write_json(STATUS_FILE, report)
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({k: v for k, v in report.items() if k not in ("traceback", "selected_products")},
                               ensure_ascii=False, default=str) + "\n")
        if send_tg:
            text = (("TEST " if (a.test or a.test_offers) else "") + f"Ozon new products {report['date']}: {report.get('state')}\n"
                    + created_text(report) +
                    f"\nnot imported: {len(report.get('failed') or {})}")
            text += db_text(report)
            if report.get("hm_error"):
                text += f"\nH&M skipped: {report['hm_error'][:200]}"
            text += listing_text(report)
            stopped_text = hm_stopped_text(report.get("hm_stopped"))
            text += stopped_text
            if report.get("hm_blocked") and not stopped_text:
                # task #370: every H&M stop's line starts "H&M stopped early" (one such line per message)
                text += "\nH&M stopped early: " + str(report["hm_blocked"])[:200]
            if report.get("rejected"):
                codes = sorted({c for v in report["rejected"].values() for c in v})
                text += f"\nrejected by Ozon after moderation: {len(report['rejected'])} {codes}"
            if report.get("hashtags_removed"):
                text += f"\nsent again without hashtags: {len(report['hashtags_removed'])}"
            if report.get("stock_not_pushed"):
                text += f"\nNO STOCK pushed (no Ozon price yet): {len(report['stock_not_pushed'])}"
            rs = report.get("reserve") or {}
            if rs:
                text += (f"\nreserve +{daily_plan.RESERVE_TEXT}: {rs.get('built', 0)}/{rs.get('planned', 0)} built, used "
                         f"{rs.get('used_for_shortfall', 0)} for short categories, "
                         f"{rs.get('used_for_failed_imports', 0)} for failed imports")
            if report.get("error"):
                text += f"\nerror: {report['error'][:300]}"
            rer = report.get("run_end_reached")
            if isinstance(rer, dict):
                text += (f"\nrun end {rer.get('end')} reached: skipped "
                         f"{', '.join(rer.get('skipped') or []) or '-'}; shortened "
                         f"{', '.join(rer.get('shortened') or []) or '-'}")
            telegram(text)
    if rc == 0:
        print(done_line(report, a.dry_run), flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
