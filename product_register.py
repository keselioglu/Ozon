"""
Products list (task #400): one list of every live M&S and H&M product with its last stock check.

The app's Products tab shows it, and later daily jobs (price, content, error fixes) add their own checks to
the same rows (record_check / due_rows) instead of keeping a second list. Built from local files only: this
module never calls Ozon, M&S or H&M. Stdlib only, Tk-free; the public helpers never raise.

File product_register.json (gitignored, REGISTER_FILE), written atomically (.tmp, then os.replace) while
holding product_register.lock (hm_chrome_lock.acquire(name, wait_s=60, path=...); a lock whose pid is gone,
that is over 3 h old or was taken before the last boot is taken over):

    {"version": 1, "built_at": "2026-12-14T02:36:10",
     "live_sources": {"M&S": {"source": "ms_stock_last_run.json", "built": "..."}, "H&M": {...}},
     "products": {key: row}}

Row key: "H&M:<10-digit article>" (each H&M colour has its own page), "M&S:<source URL>" (the page the
01:00 job reads), or "M&S:offer:<offer_id without its size token>" for an M&S offer with no known URL.
Row:
    brand      "M&S" | "H&M"
    code       H&M: the article; M&S: the T-code in its offer_ids (T\\d{5,9}[A-Z]{0,2}), else the offer_id stem
    group      H&M: the 7-digit product (= one H&M product page); M&S: the code
    name, category (daily_plan's label: daily_plan.category_label_for_name, or the H&M walk's label), url
    offers     sorted live offer_ids
    first_seen when the row joined the list
    cost       {"try": 1299.95, "date": "2026-12-14"}: the newest cost among its offers, or None
    checks     {job: {...}}; checks["stock"] = {last_at, result, via, job, last_good_at, pushed, ozon_stock,
               next_due, detail}
               result in_stock | few_left | sold_out | gone | size_not_matched | not_readable
               via    category_page | product_page;  job "ms_nightly" | "hm_nightly"
               ozon_stock {offer_id: the last stock we pushed}; last_good_at = last check that read the source

refresh_from_local() rebuilds the rows:
  - live offers per brand from the freshest live list: catalog_live_offer_ids.json ("built") or a job's own
    list (the M&S 01:00 job's ms_stock_last_run.json: the created offers it read), recorded in live_sources;
    new offers join (first_seen), rows with no live offer leave. No live list at all: the rows stay as they are.
  - M&S stock checks from ms_stock_last_run.json (refresh_live_stock.py, 01:00); H&M stock checks from
    hm_stock_last_run.json (refresh_hm_stock.py, 02:00) when its "pushed" isn't false, last_at = the product's
    read_at in hm_stock_reads_today.json (same day) else the file's date. A check is imported only when it is
    newer than the row's checks.stock.last_at, so a later job's check is never overwritten.
  - nightly next_due = the next nightly_at after last_at (rolling: last_at + cycle_hours).
  - costs: the newest row per offer in the last 8 MB of price_history.jsonl / hm_price_history.jsonl.
  - names: M&S from products.csv by URL (csv module; a locked or missing file keeps the old names), H&M from
    hm_inventory.json titles.
Who rebuilds it: the 01:00 M&S job (refresh_live_stock.py), run_hm_stock_update.bat after the 02:00 H&M job
(`python product_register.py`), the app's Products tab (Refresh, and on open / every 15 min when
needs_rebuild() sees an input file modified after built_at) and the CLI.

Settings: DEFAULT_SETTINGS deep-merged with the optional product_register_settings.json (gitignored; an
invalid file gives the defaults). Per brand: stock = {mode, cycle_hours, overdue_grace_hours, nightly_at}; H&M
(task #401) is "rolling" every 72 h with the rolling job's run_interval_minutes, listing_pass_hours,
max_product_pages_per_run, run_max_minutes and chrome_window ("hidden" since task #422: no window, no focus;
"minimized" / "offscreen" are the older modes, the quick undo).

The H&M rolling stock job (task #401, hm_rolling_stock.py, every 30 min) keeps the H&M rows itself, under
the same lock (update()): sync_hm_offers() sets the rows from its own /v3/product/list read (live_sources
["H&M"] = hm_rolling_stock.py; build() keeps that list while it is newer than every file, so an older
catalog_live_offer_ids.json never brings archived offers back) and it writes checks["stock"] (job / scheduled_by
"hm_rolling", via category_page | product_page, next_due from hm_rolling_schedule.py; a dry run writes
checks["stock_dry_run"]). Its hm_stock_last_run.json ("job": "hm_rolling", every decision with its own "at")
is imported per decision time (import_hm_rolling_checks), only where newer than the row's check.

    python product_register.py            # rebuild and save; prints "Products list: M&S N products (+a, -b), ..."
    python product_register.py --dry-run  # print only, write nothing
"""
import argparse
import copy
import csv
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta

import hm_chrome_lock

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = 1
REGISTER_FILE = "product_register.json"
LOCK_FILE = "product_register.lock"
SETTINGS_FILE = "product_register_settings.json"
LOCK_NAME = "product_register"
LOCK_WAIT_S = 60

# Inputs, all in the repo folder and written by other jobs (never by this module).
LIVE_IDS_FILE = "catalog_live_offer_ids.json"   # catalog_status.py / run_new_products.py / the app
MS_LAST_RUN_FILE = "ms_stock_last_run.json"     # refresh_live_stock.py (01:00)
HM_LAST_RUN_FILE = "hm_stock_last_run.json"     # refresh_hm_stock.py (02:00)
HM_READS_FILE = "hm_stock_reads_today.json"     # refresh_hm_stock.py: today's good reads with read_at
MS_COST_FILE = "price_history.jsonl"            # refresh_prices.py (55 MB: only its tail is read)
HM_COST_FILE = "hm_price_history.jsonl"         # refresh_hm_stock.py
PRODUCTS_CSV = "products.csv"                   # crawler.py
HM_INVENTORY_FILE = "hm_inventory.json"         # hm_inventory.py (H&M walk)
LEGACY_URL_FILES = ("legacy_product_urls.csv", "found_product_urls.csv")   # offer_id -> URL (ID, URL)
# The files refresh_from_local() reads: one modified after the list's built_at means the list is behind
# (needs_rebuild; the app's Products tab rebuilds it on open and every 15 min).
REBUILD_INPUT_FILES = (MS_LAST_RUN_FILE, HM_LAST_RUN_FILE, HM_READS_FILE, LIVE_IDS_FILE, MS_COST_FILE,
                       HM_COST_FILE, PRODUCTS_CSV, HM_INVENTORY_FILE) + LEGACY_URL_FILES
COST_TAIL_BYTES = 8 * 1024 * 1024
STALE_HOURS = 26                                # the list is old after this (app colour, health check)

BRANDS = ("M&S", "H&M")
# Same rules as warehouse_routing.MS_FAMILY_PREFIXES, daily_plan.HM_RE, refresh_hm_stock.parse_offer and
# ozon_mapping.ARTICLE_CODE_IN_OFFER_ID_RE (a test keeps them in step; those modules aren't stdlib-only).
MS_PREFIXES = ("MS-", "MAR-", "SML-", "MARKS-", "MARK-", "SMLMS-")
HM_RE = re.compile(r"^(HM\d?-|\d-HM-)")
HM_ARTICLE_RE = re.compile(r"(\d{10})(?:-(.+))?$")
MS_CODE_RE = re.compile(r"T\d{5,9}[A-Z]{0,2}")
SKU_TOKEN_RE = re.compile(r"^\d{9,}$")          # legacy numeric-SKU offer_ids: matched on parent_sku

RESULTS = ("in_stock", "few_left", "sold_out", "gone", "size_not_matched", "not_readable")
VIA = ("category_page", "product_page")
MS_JOB, HM_JOB = "ms_nightly", "hm_nightly"
# refresh_live_stock.build_stock_updates_for_url's warnings for a page that could not be read
MS_FETCH_ERROR_PREFIX = "fetch error"
MS_NO_DATA_WARNING = "no product data found on page"
HM_GONE_WHYS = ("product_gone", "colour_gone")
DETAIL_MAX = 200

MODES = ("nightly", "rolling")
CHROME_WINDOWS = ("hidden", "minimized", "offscreen")   # task #422: "hidden" = hm_site's default
# Task #401: H&M stock is checked around the clock by hm_rolling_stock.py (OzonSales_HMRollingStock, every
# run_interval_minutes): each run reads its share of the H&M category pages (all of them every
# listing_pass_hours) and at most max_product_pages_per_run product pages for products still unseen at their
# deadline, within run_max_minutes; every product at least once every cycle_hours. nightly_at stays for a
# switch back to the nightly mode. M&S stays on the 01:00 job.
DEFAULT_SETTINGS = {
    "M&S": {"stock": {"mode": "nightly", "cycle_hours": 24, "overdue_grace_hours": 6, "nightly_at": "01:00"}},
    "H&M": {"stock": {"mode": "rolling", "cycle_hours": 72, "overdue_grace_hours": 2, "nightly_at": "02:00",
                      "run_interval_minutes": 30, "listing_pass_hours": 24, "max_product_pages_per_run": 20,
                      "run_max_minutes": 20, "chrome_window": "hidden",
                      "quiet_hours": {"from": "00:05", "until": "05:00"}}},
}
# quiet_hours (owner 2026-12-15): the H&M rolling job doesn't run from..until (local time; over midnight
# when from > until), so the new-products job has H&M to itself; null = no quiet hours. 00:05-05:00 since
# 2026-12-16 (was 02:30-06:00): the new-products job starts at 00:10 and reads H&M slowly until 04:30.
# Positive numbers a brand's stock settings may carry (the rolling job's); checked only when present.
ROLLING_NUMBERS = ("run_interval_minutes", "listing_pass_hours", "run_max_minutes")
# The H&M rolling job (task #401): its checks' job / scheduled_by, and the live-list source it records in
# live_sources["H&M"] (its own /v3/product/list read, kept by build() while it is the newest list).
ROLLING_JOB = "hm_rolling"
ROLLING_LIVE_SOURCE = "hm_rolling_stock.py"
JOB_LIVE_SOURCES = (ROLLING_LIVE_SOURCE,)


# --- small helpers ----------------------------------------------------------------------------------------

def _path(repo, name):
    return os.path.join(repo or HERE, name)


def parse_time(value):
    """An ISO time ("2026-12-14T02:36:10", "2026-12-14 02:36", "2026-12-14") or a datetime -> naive local
    datetime, else None. Aware times are converted to local time. Never raises."""
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str) and value.strip():
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        else:
            return None
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        return None


def iso(dt):
    """datetime -> "YYYY-MM-DDTHH:MM:SS"; None stays None."""
    return dt.isoformat(timespec="seconds") if isinstance(dt, datetime) else None


def _now(now):
    return parse_time(now) or datetime.now()


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value:   # NaN
        return None
    return value


def _hhmm(text):
    """'01:00' -> (1, 0), else None."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(text or "").strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    return (h, mi) if 0 <= h <= 23 and 0 <= mi <= 59 else None


def quiet_minutes(value):
    """{"from": "02:30", "until": "06:00"} -> (150, 360): minutes of the local day; None for null, a
    malformed value or from == until. Never raises."""
    try:
        if not isinstance(value, dict):
            return None
        f, u = _hhmm(value.get("from")), _hhmm(value.get("until"))
        if f is None or u is None:
            return None
        f, u = f[0] * 60 + f[1], u[0] * 60 + u[1]
        return (f, u) if f != u else None
    except Exception:
        return None


def brand_of(offer_id):
    """'M&S', 'H&M' or None (another brand) from the offer_id prefix."""
    oid = offer_id if isinstance(offer_id, str) else ""
    if oid.startswith(MS_PREFIXES):
        return "M&S"
    if HM_RE.match(oid):
        return "H&M"
    return None


def hm_article(offer_id):
    """The 10-digit H&M article in an H&M offer_id, else None."""
    m = HM_ARTICLE_RE.search(offer_id or "")
    return m.group(1) if m else None


def offer_stem(offer_id):
    """The offer_id without its size token (the last hyphen segment)."""
    oid = str(offer_id or "")
    return oid.rsplit("-", 1)[0] if "-" in oid else oid


def ms_code(offer_ids):
    """M&S row code: the most common T-code in the offer_ids (ties: alphabetical), else the stem of the
    first offer_id."""
    codes = Counter()
    for oid in offer_ids or ():
        m = MS_CODE_RE.search(str(oid))
        if m:
            codes[m.group(0)] += 1
    if codes:
        return sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    first = sorted(str(o) for o in (offer_ids or ()))
    return offer_stem(first[0]) if first else None


def hm_product_url(article):
    return f"https://www2.hm.com/tr_tr/productpage.{article}.html"


# --- settings -----------------------------------------------------------------------------------------------

def deep_merge(base, over):
    """A copy of base with over's values on top; dicts are merged key by key."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def settings_problems(cfg):
    """What is wrong with a (merged) settings dict; [] when it is usable."""
    problems = []
    if not isinstance(cfg, dict):
        return ["not a JSON object"]
    for brand in BRANDS:
        sec = cfg.get(brand)
        stock = sec.get("stock") if isinstance(sec, dict) else None
        if not isinstance(stock, dict):
            problems.append(f"{brand}: no stock settings")
            continue
        if stock.get("mode") not in MODES:
            problems.append(f"{brand}: mode must be one of {', '.join(MODES)}")
        cyc = _number(stock.get("cycle_hours"))
        if cyc is None or cyc <= 0:
            problems.append(f"{brand}: cycle_hours must be a number above 0")
        grace = _number(stock.get("overdue_grace_hours"))
        if grace is None or grace < 0:
            problems.append(f"{brand}: overdue_grace_hours must be 0 or more")
        if _hhmm(stock.get("nightly_at")) is None:
            problems.append(f"{brand}: nightly_at must be HH:MM")
        for name in ROLLING_NUMBERS:
            if name in stock:
                value = _number(stock.get(name))
                if value is None or value <= 0:
                    problems.append(f"{brand}: {name} must be a number above 0")
        if "max_product_pages_per_run" in stock:
            pages = stock.get("max_product_pages_per_run")
            if isinstance(pages, bool) or not isinstance(pages, int) or pages < 0:
                problems.append(f"{brand}: max_product_pages_per_run must be a whole number, 0 or more")
        if "chrome_window" in stock and stock.get("chrome_window") not in CHROME_WINDOWS:
            problems.append(f"{brand}: chrome_window must be one of {', '.join(CHROME_WINDOWS)}")
        if "quiet_hours" in stock and quiet_minutes(stock.get("quiet_hours")) is None \
                and stock.get("quiet_hours") is not None:
            problems.append(f"{brand}: quiet_hours must be null or {{\"from\": \"HH:MM\", \"until\": \"HH:MM\"}}"
                            " with two different times")
    return problems


def settings(repo=HERE, path=None):
    """DEFAULT_SETTINGS deep-merged with product_register_settings.json. A missing file gives the defaults;
    an unreadable, non-object or invalid one too. Never raises."""
    try:
        target = path or _path(repo, SETTINGS_FILE)
        if not os.path.exists(target):
            return copy.deepcopy(DEFAULT_SETTINGS)
        with open(target, encoding="utf-8") as f:
            over = json.load(f)
        if not isinstance(over, dict):
            return copy.deepcopy(DEFAULT_SETTINGS)
        merged = deep_merge(DEFAULT_SETTINGS, over)
        return merged if not settings_problems(merged) else copy.deepcopy(DEFAULT_SETTINGS)
    except Exception:
        return copy.deepcopy(DEFAULT_SETTINGS)


def _section(brand_settings, check="stock"):
    """The settings of one check: brand_settings[check] when present, else brand_settings itself."""
    if isinstance(brand_settings, dict):
        sec = brand_settings.get(check)
        return sec if isinstance(sec, dict) else brand_settings
    return {}


def brand_settings(brand, cfg=None):
    cfg = cfg if isinstance(cfg, dict) else DEFAULT_SETTINGS
    sec = cfg.get(brand)
    return sec if isinstance(sec, dict) else DEFAULT_SETTINGS.get(brand, DEFAULT_SETTINGS["M&S"])


def cycle_hours(brand, cfg=None, check="stock"):
    """The brand's check cycle in hours (24 by default). cfg None = settings() (reads the settings file)."""
    try:
        cfg = settings() if cfg is None else cfg
        value = _number(_section(brand_settings(brand, cfg), check).get("cycle_hours"))
        return value if value and value > 0 else 24
    except Exception:
        return 24


def stock_setting(brand, name, cfg=None, default=None):
    """One value of the brand's stock settings (e.g. "run_interval_minutes"), else `default`. cfg None =
    settings() (reads the settings file). Never raises."""
    try:
        cfg = settings() if cfg is None else cfg
        value = _section(brand_settings(brand, cfg)).get(name)
        return default if value is None else value
    except Exception:
        return default


def next_nightly(after, hhmm):
    """The first moment at hh:mm strictly after `after` (a datetime)."""
    h, m = _hhmm(hhmm) or (0, 0)
    cand = after.replace(hour=h, minute=m, second=0, microsecond=0)
    return cand if cand > after else cand + timedelta(days=1)


def next_due_after(last_at, brand_settings_or_section, check="stock"):
    """next_due for a check done at last_at: nightly -> the next nightly_at after it; any other mode ->
    last_at + cycle_hours. None when last_at is unknown. Never raises."""
    try:
        last = parse_time(last_at)
        if last is None:
            return None
        sec = _section(brand_settings_or_section, check)
        if sec.get("mode", "nightly") == "nightly" and _hhmm(sec.get("nightly_at")):
            return next_nightly(last, sec["nightly_at"])
        hours = _number(sec.get("cycle_hours")) or 24
        return last + timedelta(hours=hours)
    except Exception:
        return None


def due_at(row, brand_settings_or_section, check="stock"):
    """When the row's `check` is due: its next_due; a row never checked is due one cycle after first_seen.
    None when neither is known. Never raises."""
    try:
        chk = ((row or {}).get("checks") or {}).get(check)
        if isinstance(chk, dict):
            due = parse_time(chk.get("next_due"))
            if due is not None:
                return due
            if parse_time(chk.get("last_at")) is not None:
                return next_due_after(chk.get("last_at"), brand_settings_or_section, check)
        first = parse_time((row or {}).get("first_seen"))
        if first is None:
            return None
        hours = _number(_section(brand_settings_or_section, check).get("cycle_hours")) or 24
        return first + timedelta(hours=hours)
    except Exception:
        return None


def is_overdue(row, brand_settings_or_section, now, check="stock"):
    """True when now > the row's due time (due_at) + overdue_grace_hours. Never raises."""
    try:
        due = due_at(row, brand_settings_or_section, check)
        if due is None:
            return False
        grace = _number(_section(brand_settings_or_section, check).get("overdue_grace_hours")) or 0
        return _now(now) > due + timedelta(hours=grace)
    except Exception:
        return False


# --- the register file ----------------------------------------------------------------------------------

def empty_register(now=None):
    return {"version": VERSION, "built_at": iso(now) if now else None, "live_sources": {}, "products": {}}


def is_register(data):
    return (isinstance(data, dict) and data.get("version") == VERSION
            and isinstance(data.get("products"), dict))


def load_with_status(repo=HERE, path=None):
    """(register, status): status "ok", "missing" or "corrupt" (unreadable, not JSON, wrong shape or
    version); the register is None unless ok. Never raises."""
    target = path or _path(repo, REGISTER_FILE)
    try:
        if not os.path.exists(target):
            return None, "missing"
        with open(target, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None, "corrupt"
    if not is_register(data):
        return None, "corrupt"
    for key, row in list(data["products"].items()):
        if not isinstance(row, dict):
            data["products"].pop(key)
    if not isinstance(data.get("live_sources"), dict):
        data["live_sources"] = {}
    return data, "ok"


def load(repo=HERE, path=None):
    """The register, or None when it is missing or corrupt. Never raises."""
    return load_with_status(repo, path)[0]


def _write_atomic(target, reg):
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False)
    os.replace(tmp, target)


def _lock_log(message):
    print(str(message).replace("H&M Chrome lock", "Products list lock").replace("H&M Chrome", "products list"))


class _Locked:
    """Holds product_register.lock (hm_chrome_lock) for a read-modify-write of the register."""

    def __init__(self, repo, wait_s=LOCK_WAIT_S):
        self.path = _path(repo, LOCK_FILE)
        self.wait_s = wait_s

    def __enter__(self):
        hm_chrome_lock.acquire(LOCK_NAME, wait_s=self.wait_s, path=self.path, log=_lock_log)
        return self

    def __exit__(self, *exc):
        hm_chrome_lock.release(self.path)
        return False


def save(reg, repo=HERE, path=None, wait_s=LOCK_WAIT_S):
    """Writes the register atomically under the lock -> None, or the error text. Never raises."""
    try:
        with _Locked(repo, wait_s):
            _write_atomic(path or _path(repo, REGISTER_FILE), reg)
        return None
    except hm_chrome_lock.ChromeBusy:
        return f"{LOCK_FILE} is held by another job (waited {int(wait_s)} s)"
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def record_check(reg, key, job, /, **fields):
    """Adds or updates checks[job] of one row with `fields` (datetimes become ISO text); other checks are
    left as they are. -> True when recorded, False for an unknown key or a malformed register. Never
    raises. Later jobs use it for checks["price"], checks["content"], ... reg / key / job are
    positional-only, so `fields` may carry a "job" field of its own (checks["stock"]["job"])."""
    try:
        row = reg["products"].get(key)
        if not isinstance(row, dict) or not isinstance(job, str) or not job:
            return False
        checks = row.get("checks")
        if not isinstance(checks, dict):
            checks = row["checks"] = {}
        check = dict(checks.get(job) or {})
        for name, value in fields.items():
            check[name] = iso(value) if isinstance(value, datetime) else value
        checks[job] = check
        return True
    except Exception:
        return False


def due_rows(reg, job, now=None, cfg=None):
    """Keys of the rows whose `job` check is due at `now` (never checked rows first, then by due time).
    A row is due when it has no next_due for the job or its next_due is not after now. Never raises."""
    try:
        now = _now(now)
        cfg = cfg if isinstance(cfg, dict) else DEFAULT_SETTINGS
        out = []
        for key, row in (reg or {}).get("products", {}).items():
            chk = ((row or {}).get("checks") or {}).get(job)
            due = parse_time(chk.get("next_due")) if isinstance(chk, dict) else None
            if due is None or due <= now:
                out.append((0 if due is None else 1, due or datetime.min, key))
        return [k for _, _, k in sorted(out)]
    except Exception:
        return []


def needs_rebuild(reg, repo=HERE, inputs=None):
    """True when the products list should be rebuilt from the local job files: reg is None (the list is
    missing or corrupt), it has no readable built_at, or one of the input files (REBUILD_INPUT_FILES,
    names in `repo`; missing ones are ignored) was modified after built_at. The 02:00 H&M job writes
    hm_stock_last_run.json / hm_stock_reads_today.json after the 01:00 rebuild, so without this its checks
    would reach the list only at the next 01:00 run. Only os.stat calls; never raises (an unexpected error
    -> True: a rebuild is local and harmless)."""
    try:
        if not is_register(reg):
            return True
        built = parse_time(reg.get("built_at"))
        if built is None:
            return True
        for name in REBUILD_INPUT_FILES if inputs is None else inputs:
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(_path(repo, name)))
            except (OSError, TypeError, ValueError, OverflowError):
                continue
            if mtime > built:
                return True
        return False
    except Exception:
        return True


def built_age_hours(reg, now=None):
    """Hours since the register's built_at, or None when it is missing/unreadable. Never raises."""
    try:
        built = parse_time((reg or {}).get("built_at"))
        return None if built is None else (_now(now) - built).total_seconds() / 3600
    except Exception:
        return None


# --- local inputs -----------------------------------------------------------------------------------------

def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def live_lists(repo=HERE):
    """{brand: [(built datetime, source file, set of offer_ids)]} from every local live list:
    catalog_live_offer_ids.json (all brands) and the M&S 01:00 job's own list (ms_stock_last_run.json: the
    created offers on the pages it read; its started_at, else finished_at). Lists without a readable stamp
    or empty ones are left out. Never raises."""
    out = {b: [] for b in BRANDS}
    data = _read_json(_path(repo, LIVE_IDS_FILE))
    if isinstance(data, dict) and isinstance(data.get("offer_ids"), list):
        built = parse_time(data.get("built"))
        if built is not None:
            by = {b: set() for b in BRANDS}
            for oid in data["offer_ids"]:
                b = brand_of(oid)
                if b:
                    by[b].add(oid)
            for b in BRANDS:
                if by[b]:
                    out[b].append((built, LIVE_IDS_FILE, by[b]))
    ms = _read_json(_path(repo, MS_LAST_RUN_FILE))
    if isinstance(ms, dict) and isinstance(ms.get("pages"), dict):
        built = parse_time(ms.get("started_at")) or parse_time(ms.get("finished_at"))
        offers = set()
        for page in ms["pages"].values():
            if isinstance(page, dict) and isinstance(page.get("offers"), list):
                offers.update(o for o in page["offers"] if brand_of(o) == "M&S")
        if built is not None and offers:
            out["M&S"].append((built, MS_LAST_RUN_FILE, offers))
    return out


def read_legacy_urls(repo=HERE):
    """offer_id -> URL from legacy_product_urls.csv, then found_product_urls.csv on top (the same order as
    refresh_live_stock.load_legacy_url_map). Missing files are skipped. Never raises."""
    out = {}
    for name in LEGACY_URL_FILES:
        try:
            with open(_path(repo, name), encoding="utf-8-sig", newline="") as f:
                for rec in csv.DictReader(f):
                    oid, url = (rec.get("ID") or "").strip(), (rec.get("URL") or "").strip()
                    if oid and url:
                        out[oid] = url
        except Exception:
            continue
    return out


def read_products_csv(repo=HERE):
    """products.csv -> {"names": {url: name}, "by_code": {T-code: url}, "by_sku": {parent_sku: url}} (first
    row with a URL wins), or None when it is missing, locked or unreadable. csv module only."""
    try:
        csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
        names, by_code, by_sku = {}, {}, {}
        with open(_path(repo, PRODUCTS_CSV), encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            header = next(reader)
            idx = {h.strip(): i for i, h in enumerate(header)}
            iu = idx.get("url")
            if iu is None:
                return None
            iname, icode, isku = idx.get("name"), idx.get("ms_article_code"), idx.get("parent_sku")
            for rec in reader:
                if len(rec) <= iu:
                    continue
                url = rec[iu].strip()
                if not url:
                    continue
                if iname is not None and len(rec) > iname and url not in names and rec[iname].strip():
                    names[url] = rec[iname].strip()
                if icode is not None and len(rec) > icode:
                    code = rec[icode].strip()
                    if code and code not in by_code:
                        by_code[code] = url
                if isku is not None and len(rec) > isku:
                    sku = rec[isku].strip()
                    if sku.endswith(".0"):
                        sku = sku[:-2]
                    if sku and sku not in by_sku:
                        by_sku[sku] = url
        return {"names": names, "by_code": by_code, "by_sku": by_sku}
    except Exception:
        return None


def read_hm_titles(repo=HERE):
    """article -> (title, category label) from hm_inventory.json's candidates; {} when unreadable."""
    data = _read_json(_path(repo, HM_INVENTORY_FILE))
    out = {}
    try:
        for c in (data or {}).get("candidates") or []:
            if isinstance(c, dict) and isinstance(c.get("article"), str):
                title = c.get("title") if isinstance(c.get("title"), str) else None
                label = c.get("label") if isinstance(c.get("label"), str) else None
                if title or label:
                    out[c["article"]] = (title, label)
    except Exception:
        return out
    return out


def _price(value):
    try:
        if isinstance(value, bool):
            return None
        p = float(value)
    except (TypeError, ValueError):
        return None
    return p if 0 < p < float("inf") else None


def latest_costs(path, tail_bytes=COST_TAIL_BYTES):
    """offer_id -> (date, price TRY) of the newest row in the last `tail_bytes` of a price history file
    (price_history.jsonl / hm_price_history.jsonl rows {date, offer_id, price, currency}). The first
    partial line of the tail is skipped, as are rows without a positive price or not in TRY. Never raises."""
    out = {}
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - int(tail_bytes))
            f.seek(start)
            data = f.read()
    except Exception:
        return out
    lines = data.split(b"\n")
    if start > 0 and lines:
        lines = lines[1:]
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        oid, day, price = rec.get("offer_id"), rec.get("date"), _price(rec.get("price"))
        if not isinstance(oid, str) or not isinstance(day, str) or price is None:
            continue
        if rec.get("currency") not in (None, "TRY"):
            continue
        day = day[:10]
        prev = out.get(oid)
        if prev is None or day >= prev[0]:
            out[oid] = (day, price)
    return out


def category_for_name(name):
    """daily_plan's category label for a product name (daily_plan.category_label_for_name, imported lazily:
    it loads the upload's keyword cascade), or None. Never raises."""
    try:
        import daily_plan
        return daily_plan.category_label_for_name(name)
    except Exception:
        return None


# --- stock checks from the nightly jobs -------------------------------------------------------------------

def _clip(text):
    text = " ".join(str(text or "").split())
    return text[:DETAIL_MAX] or None


def _row_ozon_stock(row, offers):
    prev = ((row.get("checks") or {}).get("stock") or {}).get("ozon_stock")
    return {o: v for o, v in (prev or {}).items() if o in offers} if isinstance(prev, dict) else {}


def _newer(row, last_at):
    """True when last_at is newer than the row's checks.stock.last_at (or the row has none)."""
    prev = parse_time(((row.get("checks") or {}).get("stock") or {}).get("last_at"))
    return prev is None or last_at > prev


def _stock_result(values):
    """Pushed stocks (0/1/2) -> in_stock (any 2), few_left (any 1), else sold_out."""
    nums = [v for v in (_number(x) for x in values) if v is not None]
    if any(v >= 2 for v in nums):
        return "in_stock"
    if any(v >= 1 for v in nums):
        return "few_left"
    return "sold_out"


def _store_stock_check(row, brand_cfg, job, last_at, result, pushed, ozon_stock, detail):
    prev = (row.get("checks") or {}).get("stock") or {}
    good = result != "not_readable"
    check = {"last_at": iso(last_at), "result": result, "via": "product_page", "job": job,
             "last_good_at": iso(last_at) if good else prev.get("last_good_at"),
             "pushed": pushed, "ozon_stock": dict(sorted(ozon_stock.items())),
             "next_due": iso(next_due_after(last_at, brand_cfg)), "detail": _clip(detail)}
    row.setdefault("checks", {})["stock"] = check


def import_ms_checks(products, ms, cfg):
    """Stock checks from ms_stock_last_run.json into the M&S URL rows -> how many rows got one. Per page:
    a fetch error or no data -> not_readable; only offers without an identifier on the page (unverifiable)
    -> not_readable (stock unchanged); otherwise from the pushed stocks: any 2 -> in_stock, any 1 ->
    few_left, else sold_out. A page marked not_read (task #471: the run's time limit) imports nothing, so the
    row keeps its last check. Offers whose push failed (or that weren't routed) keep their earlier
    ozon_stock and make pushed false. Only checks newer than the row's are imported."""
    if not isinstance(ms, dict) or not isinstance(ms.get("pages"), dict):
        return 0
    last_at = parse_time(ms.get("finished_at")) or parse_time(ms.get("date"))
    if last_at is None:
        return 0
    stock = ms.get("stock") if isinstance(ms.get("stock"), dict) else {}
    failed = set(ms.get("failed_push") or ()) | set(ms.get("routing_skipped") or ())
    unverifiable = set(ms.get("unverifiable") or ())
    wrong = set(ms.get("wrong_url") or ())
    unmatched = set(ms.get("unmatched") or ())
    run_pushed = ms.get("pushed") is True
    bcfg = brand_settings("M&S", cfg)
    n = 0
    for url, page in ms["pages"].items():
        row = products.get("M&S:" + str(url))
        if not isinstance(row, dict) or not isinstance(page, dict) or not _newer(row, last_at):
            continue
        if page.get("not_read") is True:
            continue   # task #471: not read (time limit): the row keeps its last check
        offers = [o for o in (page.get("offers") or []) if isinstance(o, str)]
        warning = page.get("warning") if isinstance(page.get("warning"), str) else ""
        read_failed = bool(page.get("read_failed")) or warning.startswith(MS_FETCH_ERROR_PREFIX) \
            or warning == MS_NO_DATA_WARNING
        ozon = _row_ozon_stock(row, set(row.get("offers") or ()) | set(offers))
        sent = [o for o in offers if o in stock]
        ok = [o for o in sent if o not in failed] if run_pushed else []
        ozon.update({o: stock[o] for o in ok})
        checked = [o for o in offers if o not in unverifiable]
        bits = []
        if read_failed:
            result = "not_readable"
            bits.append(warning or "page not read")
        elif not checked:
            result = "not_readable"
            bits.append("no article code / SKU on the page: stock left unchanged")
        else:
            result = _stock_result(stock.get(o) for o in checked if o in stock)
            gone = [o for o in checked if o in unmatched]
            wrong_here = [o for o in checked if o in wrong]
            if gone:
                bits.append(f"{len(gone)} size(s) not on the page (stock 0)")
            if wrong_here:
                bits.append(f"{len(wrong_here)} offer(s) on a wrong URL (stock 0)")
            if len(checked) < len(offers):
                bits.append(f"{len(offers) - len(checked)} offer(s) unverifiable (unchanged)")
        not_sent = [o for o in sent if o in failed]
        if not_sent:
            bits.append(f"push failed or not routed for {len(not_sent)} offer(s)")
        pushed = bool(ok) and not not_sent
        _store_stock_check(row, bcfg, MS_JOB, last_at, result, pushed, ozon, "; ".join(bits))
        n += 1
    return n


def _hm_reads(repo, day):
    """pn -> (read_at datetime or None, set of the articles requested) from hm_stock_reads_today.json when
    it is for `day` (YYYY-MM-DD), else None (the file can't tell which products were read)."""
    data = _read_json(_path(repo, HM_READS_FILE))
    if not isinstance(data, dict) or data.get("date") != day or not isinstance(data.get("products"), dict):
        return None
    out = {}
    for pn, entry in data["products"].items():
        if isinstance(entry, dict):
            arts = entry.get("arts") if isinstance(entry.get("arts"), list) else []
            out[pn] = (parse_time(entry.get("read_at")), {a for a in arts if isinstance(a, str)})
    return out


def import_hm_checks(products, hm, cfg, repo=HERE):
    """Stock checks from hm_stock_last_run.json into the H&M article rows -> (rows imported, note). Skipped
    when its "pushed" is false (an aborted or dry run). Per article, from its offers' decisions: any
    in_stock -> in_stock, any few_left -> few_left, all gone -> gone, else sold_out; no decision and its
    product failed to read -> not_readable; read (the article among the ones requested in
    hm_stock_reads_today.json) but no decision -> size_not_matched; otherwise (not read in that run)
    nothing is imported. last_at = the product's read_at (hm_stock_reads_today.json, same day), else the
    file's date. Only checks newer than the row's are imported."""
    if not isinstance(hm, dict) or not isinstance(hm.get("decisions"), dict):
        return 0, None
    if hm.get("pushed") is False:
        return 0, f"{HM_LAST_RUN_FILE}: latest H&M run not pushed (aborted or dry run) - not imported"
    if is_rolling_detail(hm):
        return import_hm_rolling_checks(products, hm, cfg), None
    file_dt = parse_time(hm.get("date"))
    if file_dt is None:
        return 0, f"{HM_LAST_RUN_FILE}: no date - not imported"
    reads = _hm_reads(repo, file_dt.strftime("%Y-%m-%d")) or {}
    failed = {str(p) for p in (hm.get("read_failed_products") or [])}
    by_art = {}
    for oid, d in hm["decisions"].items():
        art = hm_article(oid)
        if art and isinstance(d, dict):
            by_art.setdefault(art, []).append((oid, d.get("stock"), d.get("why")))
    run_pushed = hm.get("pushed") is True
    bcfg = brand_settings("H&M", cfg)
    n = 0
    for key, row in products.items():
        if row.get("brand") != "H&M" or not key.startswith("H&M:") or key.startswith("H&M:offer:"):
            continue
        art = row.get("code")
        if not art:
            continue
        pn = art[:7]
        read_at, requested = reads.get(pn) or (None, set())
        last_at = read_at or file_dt
        if not _newer(row, last_at):
            continue
        decs = by_art.get(art) or []
        ozon = _row_ozon_stock(row, set(row.get("offers") or ()) | {o for o, _, _ in decs})
        if decs:
            whys = Counter(w for _, _, w in decs)
            if whys.get("in_stock"):
                result = "in_stock"
            elif whys.get("few_left"):
                result = "few_left"
            elif all(w in HM_GONE_WHYS for w in whys):
                result = "gone"
            else:
                result = "sold_out"
            if run_pushed:
                ozon.update({o: s for o, s, _ in decs if _number(s) is not None})
            detail = ", ".join(f"{k} {v}" for k, v in sorted(whys.items()))
            sized = len(row.get("offers") or ()) - len(decs)
            if sized > 0:
                detail += f"; {sized} size(s) not matched (unchanged)"
            pushed = run_pushed or None
        elif pn in failed:
            result, detail, pushed, last_at = "not_readable", "H&M product page not read", False, file_dt
        elif art in requested:
            result, detail, pushed = "size_not_matched", "no size of this article matched (unchanged)", False
        else:
            continue
        if not _newer(row, last_at):
            continue
        _store_stock_check(row, bcfg, HM_JOB, last_at, result, pushed, ozon, detail)
        n += 1
    return n, None


def is_rolling_detail(hm):
    """True for an hm_stock_last_run.json written by the H&M rolling job (task #401): its "job" marker, or
    decisions that carry their own "at" (the rolling job merges every run's decisions into the file)."""
    try:
        if hm.get("job") == ROLLING_JOB:
            return True
        return any(isinstance(d, dict) and d.get("at") for d in (hm.get("decisions") or {}).values())
    except Exception:
        return False


def _hm_result(whys):
    """An H&M article's check result from its offers' decision reasons (Counter)."""
    if whys.get("in_stock"):
        return "in_stock"
    if whys.get("few_left"):
        return "few_left"
    if whys and all(w in HM_GONE_WHYS for w in whys):
        return "gone"
    return "sold_out"


def import_hm_rolling_checks(products, hm, cfg):
    """The rolling job's hm_stock_last_run.json (task #401): each decision carries its own "at" / "via", so
    an article's check is its newest decision time (only when newer than the row's check: the rolling job
    records its checks in the list itself, this only catches a run whose list update failed). Never marks an
    article not_readable or size_not_matched (read_failed_products are the products not read in the last
    run, which stay due); next_due = last_at + cycle. Only the rolling job's own decisions count (a "via" of
    category_page / product_page): the 02:00 job's decisions the rolling job carries over in the file only got
    the old file's date as "at" (for the Overview's 24 h count), were already imported by the nightly path,
    and importing them would replace the run windows the rolling job planned. -> rows imported."""
    bcfg = brand_settings("H&M", cfg)
    by_art = {}
    for oid, d in hm["decisions"].items():
        if not isinstance(d, dict) or d.get("via") not in VIA:
            continue
        art = hm_article(oid)
        at = parse_time(d.get("at"))
        if art and at is not None:
            by_art.setdefault(art, []).append((at, oid, d))
    n = 0
    for key, row in products.items():
        if row.get("brand") != "H&M" or not key.startswith("H&M:") or key.startswith("H&M:offer:"):
            continue
        decs = by_art.get(row.get("code")) or []
        if not decs:
            continue
        last_at = max(at for at, _, _ in decs)
        if not _newer(row, last_at):
            continue
        newest = [(oid, d) for at, oid, d in decs if at == last_at]
        whys = Counter(d.get("why") for _, d in newest)
        ozon = _row_ozon_stock(row, set(row.get("offers") or ()) | {o for o, _ in newest})
        ozon.update({o: d.get("stock") for o, d in newest if _number(d.get("stock")) is not None})
        via = newest[0][1]["via"]
        _store_stock_check(row, bcfg, ROLLING_JOB, last_at, _hm_result(whys), True, ozon,
                           ", ".join(f"{k} {v}" for k, v in sorted(whys.items())))
        row["checks"]["stock"].update(via=via, scheduled_by=ROLLING_JOB)
        n += 1
    return n


# --- rebuild ------------------------------------------------------------------------------------------------

def _choose_live(lists):
    """The freshest (built, source, offers) of a brand's live lists, or None."""
    return max(lists, key=lambda t: t[0]) if lists else None


def _ms_url_for(oid, job_urls, legacy, products_csv, old_urls):
    url = job_urls.get(oid) or legacy.get(oid)
    if url:
        return url
    if products_csv:
        m = MS_CODE_RE.search(oid)
        if m and m.group(0) in products_csv["by_code"]:
            return products_csv["by_code"][m.group(0)]
        for tok in oid.split("-"):
            if SKU_TOKEN_RE.match(tok) and tok in products_csv["by_sku"]:
                return products_csv["by_sku"][tok]
    return old_urls.get(oid)


def _key_for(oid, brand, url_for):
    if brand == "H&M":
        art = hm_article(oid)
        return f"H&M:{art}" if art else f"H&M:offer:{offer_stem(oid)}"
    url = url_for(oid)
    return f"M&S:{url}" if url else f"M&S:offer:{offer_stem(oid)}"


def build(old, now, repo=HERE, cfg=None):
    """The new register from the old one (or None) and the local files -> (register, stats). stats: {brand:
    {products, groups, offers, joined, left, checks_imported, live_source, live_built}, "notes": [...]}."""
    cfg = cfg if isinstance(cfg, dict) else settings(repo)
    old = old if is_register(old) else empty_register()
    old_products = old["products"]
    notes = []
    lists = live_lists(repo)

    ms = _read_json(_path(repo, MS_LAST_RUN_FILE))
    job_urls = {}   # offer_id -> the page the 01:00 job read it on
    if isinstance(ms, dict) and isinstance(ms.get("pages"), dict):
        for url, page in ms["pages"].items():
            page_offers = page.get("offers") if isinstance(page, dict) else None
            for oid in page_offers if isinstance(page_offers, list) else ():
                if isinstance(oid, str):
                    job_urls[oid] = url
    legacy = read_legacy_urls(repo)
    products_csv = read_products_csv(repo)
    if products_csv is None:
        notes.append(f"{PRODUCTS_CSV} not readable (missing or locked): M&S names kept from the last list")
    old_urls = {}
    for key, row in old_products.items():
        if key.startswith("M&S:") and not key.startswith("M&S:offer:"):
            for oid in row.get("offers") or ():
                old_urls[oid] = key[len("M&S:"):]

    def url_for(oid):
        return _ms_url_for(oid, job_urls, legacy, products_csv, old_urls)

    products, live_sources, stats = {}, dict(old.get("live_sources") or {}), {}
    for brand in BRANDS:
        chosen = _choose_live(lists.get(brand) or [])
        old_keys = {k for k, r in old_products.items() if r.get("brand") == brand}
        own = live_sources.get(brand) if isinstance(live_sources.get(brand), dict) else {}
        own_built = parse_time(own.get("built")) if own.get("source") in JOB_LIVE_SOURCES else None
        if own_built is not None and (chosen is None or own_built > chosen[0]):
            # task #401: a job's own live list (the H&M rolling job reads /v3/product/list every 30 min) is
            # newer than every file: keep the rows' offers, so an older file never brings archived offers back
            chosen = (own_built, own.get("source"), {o for k in old_keys for o in old_products[k].get("offers") or ()})
        if chosen is None:
            offers = set()
            for k in old_keys:
                offers.update(old_products[k].get("offers") or ())
            notes.append(f"{brand}: no live list ({LIVE_IDS_FILE} missing or empty) - rows kept as they were")
            src = live_sources.get(brand) or {}
        else:
            built, source, offers = chosen
            src = {"source": source, "built": iso(built)}
        live_sources[brand] = src
        grouped = {}
        for oid in sorted(offers):
            if brand_of(oid) != brand:
                continue
            grouped.setdefault(_key_for(oid, brand, url_for), []).append(oid)
        joined = left = 0
        for key, oids in grouped.items():
            prev = old_products.get(key)
            row = copy.deepcopy(prev) if isinstance(prev, dict) else None
            if row is None:
                joined += 1
                row = {"first_seen": iso(now), "checks": {}}
            row["brand"] = brand
            row["offers"] = sorted(oids)
            if brand == "H&M":
                art = hm_article(oids[0])
                row["code"] = art or offer_stem(oids[0])
                row["group"] = art[:7] if art else row["code"]
                row["url"] = hm_product_url(art) if art else None
            else:
                row["code"] = ms_code(oids)
                row["group"] = row["code"]
                row["url"] = key[len("M&S:"):] if not key.startswith("M&S:offer:") else None
            for field in ("name", "category", "cost", "first_seen"):
                row.setdefault(field, None)
            if not isinstance(row.get("checks"), dict):
                row["checks"] = {}
            products[key] = row
        left = len(old_keys - set(grouped))
        stats[brand] = {"joined": joined, "left": left, "live_source": src.get("source"),
                        "live_built": src.get("built")}

    _fill_names(products, products_csv, read_hm_titles(repo))
    _fill_costs(products, repo)

    stats["M&S"]["checks_imported"] = import_ms_checks(products, ms, cfg)
    hm_n, hm_note = import_hm_checks(products, _read_json(_path(repo, HM_LAST_RUN_FILE)), cfg, repo)
    stats["H&M"]["checks_imported"] = hm_n
    if hm_note:
        notes.append(hm_note)
    for brand in BRANDS:
        rows = [r for r in products.values() if r.get("brand") == brand]
        stats[brand].update(products=len(rows), groups=len({r.get("group") for r in rows}),
                            offers=sum(len(r.get("offers") or ()) for r in rows))
    stats["notes"] = notes
    reg = {"version": VERSION, "built_at": iso(now), "live_sources": live_sources,
           "products": dict(sorted(products.items()))}
    return reg, stats


def sync_hm_offers(reg, offer_ids, now, source=ROLLING_LIVE_SOURCE, repo=HERE):
    """The H&M rows from a job's own live list (task #401: the rolling job's created H&M offers from
    /v3/product/list): rows for new articles join (first_seen = now; name / category from hm_inventory.json
    when known, the next full rebuild fills the rest), rows with no live offer leave, every row's offers are
    set; live_sources["H&M"] = {source, built: now} (build() keeps it while it is the newest list).
    -> (joined, left). Never raises (an error -> (0, 0), the register unchanged)."""
    try:
        now = _now(now)
        products = reg["products"]
        grouped = {}
        for oid in sorted(set(offer_ids or ())):
            if brand_of(oid) == "H&M":
                grouped.setdefault(_key_for(oid, "H&M", None), []).append(oid)
        old_keys = {k for k, r in products.items() if isinstance(r, dict) and r.get("brand") == "H&M"}
        new_keys = set(grouped) - old_keys
        titles = read_hm_titles(repo) if new_keys else {}
        for key, oids in grouped.items():
            row = products.get(key)
            if not isinstance(row, dict):
                art = hm_article(oids[0])
                code = art or offer_stem(oids[0])
                name, label = titles.get(code, (None, None))
                row = products[key] = {"brand": "H&M", "code": code, "group": art[:7] if art else code,
                                       "name": name, "category": label, "url": hm_product_url(art) if art else None,
                                       "offers": [], "first_seen": iso(now), "cost": None, "checks": {}}
            row["offers"] = sorted(oids)
        for key in old_keys - set(grouped):
            products.pop(key, None)
        reg["products"] = dict(sorted(products.items()))
        reg.setdefault("live_sources", {})["H&M"] = {"source": source, "built": iso(now)}
        return len(new_keys), len(old_keys - set(grouped))
    except Exception:
        return 0, 0


def update(fn, repo=HERE, wait_s=LOCK_WAIT_S, path=None):
    """Read-modify-write of the products list under its lock (task #401: the H&M rolling job): loads the
    list (a missing or corrupt one is first built from the local files), calls fn(register), writes it
    atomically. -> (fn's result, None) or (None, the error text). Never raises."""
    target = path or _path(repo, REGISTER_FILE)
    try:
        with _Locked(repo, wait_s):
            reg, status = load_with_status(repo, target)
            if reg is None:
                reg, _stats = build(None, datetime.now(), repo, settings(repo))
            result = fn(reg)
            _write_atomic(target, reg)
        return result, None
    except hm_chrome_lock.ChromeBusy:
        return None, f"{LOCK_FILE} is held by another job (waited {int(wait_s)} s)"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _fill_names(products, products_csv, hm_titles):
    cache = {}
    for key, row in products.items():
        name, label = None, None
        if row["brand"] == "M&S":
            if products_csv is not None and row.get("url"):
                name = products_csv["names"].get(row["url"])
        else:
            name, label = hm_titles.get(row.get("code"), (None, None))
        if name and name != row.get("name"):
            row["name"] = name
            row["category"] = None          # the name changed: look the category up again
        if label:
            row["category"] = label
        elif row.get("name") and not row.get("category"):
            nm = row["name"]
            if nm not in cache:
                cache[nm] = category_for_name(nm)
            row["category"] = cache[nm]


def _fill_costs(products, repo):
    costs = {"M&S": latest_costs(_path(repo, MS_COST_FILE)), "H&M": latest_costs(_path(repo, HM_COST_FILE))}
    for row in products.values():
        table = costs.get(row["brand"]) or {}
        best = None
        for oid in row.get("offers") or ():
            hit = table.get(oid)
            if hit and (best is None or hit[0] > best[0]):
                best = hit
        if best:
            row["cost"] = {"try": best[1], "date": best[0]}


def refresh_from_local(now=None, repo=HERE, dry_run=False, wait_s=LOCK_WAIT_S):
    """Rebuilds the products list from the local files (see the module doc) and saves it under the lock
    (dry_run: builds only, takes no lock and writes nothing). -> {"ok", "error", "saved", "dry_run", "path",
    "brands": {brand: stats}, "notes", "register"}. Never raises."""
    now = _now(now)
    target = _path(repo, REGISTER_FILE)
    out = {"ok": False, "error": None, "saved": False, "dry_run": bool(dry_run), "path": target,
           "brands": {}, "notes": [], "register": None}
    try:
        cfg = settings(repo)
        if dry_run:
            old, _status = load_with_status(repo)
            reg, stats = build(old, now, repo, cfg)
        else:
            with _Locked(repo, wait_s):
                old, _status = load_with_status(repo)
                reg, stats = build(old, now, repo, cfg)
                _write_atomic(target, reg)
                out["saved"] = True
        out["notes"] = stats.pop("notes", [])
        out.update(ok=True, brands=stats, register=reg)
    except hm_chrome_lock.ChromeBusy:
        out["error"] = f"{LOCK_FILE} is held by another job (waited {int(wait_s)} s)"
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def result_line(res):
    """'Products list: M&S N products (+a, -b), H&M M products (+c, -d); saved product_register.json'."""
    try:
        if not res or not res.get("ok"):
            return f"Products list not updated: {(res or {}).get('error') or 'unknown error'}"
        parts = []
        for brand in BRANDS:
            b = res["brands"].get(brand) or {}
            parts.append(f"{brand} {b.get('products', 0):,} products (+{b.get('joined', 0):,}, "
                         f"-{b.get('left', 0):,})")
        tail = f"saved {REGISTER_FILE}" if res.get("saved") else "dry run, nothing saved"
        return f"Products list: {', '.join(parts)}; {tail}"
    except Exception as e:
        return f"Products list: (summary failed: {e})"


# --- view helpers (the app's Products tab and health_products_check.py; pure, never raise) ----------------

DASH = "—"
RESULT_TEXT = {"in_stock": "in stock", "few_left": "few left", "sold_out": "sold out", "gone": "gone",
               "size_not_matched": "size not matched", "not_readable": "not readable"}
NOT_CHECKED_TEXT = "not checked yet"
VIA_TEXT = {"product_page": "product page", "category_page": "category page"}
SORTS = ("next_due", "last_check", "code")
GROUP_WORD = {"M&S": "M&S articles", "H&M": "H&M products"}


def _rows(reg):
    products = (reg or {}).get("products") if isinstance(reg, dict) else None
    return products.items() if isinstance(products, dict) else ()


def _fmt_hours(h):
    h = _number(h)
    if h is None:
        return "?"
    return f"{int(h)}" if float(h) == int(h) else f"{h:g}"


def products_summary(reg, brand, now=None, cfg=None):
    """{brand, products, groups, offers, checked_24h, within_cycle, overdue, never_checked, cycle_hours, mode,
    nightly_at} for one brand's rows. checked = checks.stock.last_at; within the cycle = last_at no older
    than cycle_hours; overdue = is_overdue. Never raises."""
    bcfg = brand_settings(brand, cfg)
    sec = _section(bcfg)
    out = {"brand": brand, "products": 0, "groups": 0, "offers": 0, "checked_24h": 0, "within_cycle": 0,
           "overdue": 0, "never_checked": 0, "cycle_hours": sec.get("cycle_hours"), "mode": sec.get("mode"),
           "nightly_at": sec.get("nightly_at")}
    try:
        now = _now(now)
        cyc = _number(sec.get("cycle_hours")) or 24
        groups = set()
        for _key, row in _rows(reg):
            if not isinstance(row, dict) or row.get("brand") != brand:
                continue
            out["products"] += 1
            out["offers"] += len(row.get("offers") or ())
            groups.add(row.get("group"))
            last = parse_time(((row.get("checks") or {}).get("stock") or {}).get("last_at"))
            if last is None:
                out["never_checked"] += 1
            else:
                age = (now - last).total_seconds() / 3600
                out["checked_24h"] += age <= 24
                out["within_cycle"] += age <= cyc
            out["overdue"] += is_overdue(row, bcfg, now)
        out["groups"] = len(groups)
    except Exception:
        pass
    return out


def summary_text(summary):
    """'H&M: 1,795 products (1,107 H&M products) · checked in the last 24 h N · within the cycle (24 h) N ·
    overdue 0 · nightly 02:00'. Never raises."""
    try:
        s = summary or {}
        brand = s.get("brand") or "?"
        text = f"{brand}: {s.get('products', 0):,} products"
        if s.get("groups") and s.get("groups") != s.get("products"):
            text += f" ({s['groups']:,} {GROUP_WORD.get(brand, 'groups')})"
        text += (f" · checked in the last 24 h {s.get('checked_24h', 0):,}"
                 f" · within the cycle ({_fmt_hours(s.get('cycle_hours'))} h) {s.get('within_cycle', 0):,}"
                 f" · overdue {s.get('overdue', 0):,}")
        if s.get("mode") == "nightly":
            text += f" · nightly {s.get('nightly_at') or '?'}"
        elif s.get("mode"):
            text += f" · {s['mode']}, every {_fmt_hours(s.get('cycle_hours'))} h"
        return text
    except Exception:
        return f"{(summary or {}).get('brand', '?')}: (summary unavailable)"


def _when(value):
    dt = parse_time(value)
    return dt.strftime("%Y-%m-%d %H:%M") if dt else DASH


def _stock_text(row, chk):
    offers = row.get("offers") or []
    ozon = (chk or {}).get("ozon_stock")
    if not offers or not isinstance(ozon, dict) or not any(o in ozon for o in offers):
        return DASH
    n = sum(1 for o in offers if (_number(ozon.get(o)) or 0) > 0)
    return f"{n} of {len(offers)} sizes in stock"


def _cost_text(cost):
    if not isinstance(cost, dict) or _number(cost.get("try")) is None:
        return DASH
    day = cost.get("date")
    return f"₺{cost['try']:,.2f}" + (f" ({day})" if day else "")


def products_rows(reg, brand="All", search="", overdue_only=False, sort="next_due", now=None, cfg=None):
    """Display rows for the Products tab: brand 'All' | 'M&S' | 'H&M'; search = case-insensitive text in the
    code, name or an offer_id; overdue_only keeps overdue rows; sort 'next_due' (due first, never checked
    rows by their first due), 'last_check' (oldest first, never checked first) or 'code'. Each row: key,
    brand, code, name, category, sizes, stock, last_check, result, via, next_due, cost, url, overdue.
    Never raises."""
    try:
        now = _now(now)
        needle = (search or "").strip().casefold()
        rows = []
        for key, row in _rows(reg):
            if not isinstance(row, dict):
                continue
            b = row.get("brand")
            if brand not in (None, "", "All") and b != brand:
                continue
            offers = [o for o in row.get("offers") or [] if isinstance(o, str)]
            if needle:
                hay = " ".join([str(row.get("code") or ""), str(row.get("name") or "")] + offers).casefold()
                if needle not in hay:
                    continue
            bcfg = brand_settings(b, cfg)
            overdue = is_overdue(row, bcfg, now)
            if overdue_only and not overdue:
                continue
            chk = (row.get("checks") or {}).get("stock")
            chk = chk if isinstance(chk, dict) else {}
            due = due_at(row, bcfg)
            last = parse_time(chk.get("last_at"))
            rows.append({
                "key": key, "brand": b or DASH, "code": row.get("code") or DASH, "name": row.get("name") or DASH,
                "category": row.get("category") or DASH, "sizes": len(offers), "stock": _stock_text(row, chk),
                "last_check": _when(chk.get("last_at")),
                "result": RESULT_TEXT.get(chk.get("result"), chk.get("result") or NOT_CHECKED_TEXT),
                "via": VIA_TEXT.get(chk.get("via"), chk.get("via") or DASH),
                "next_due": _when(chk.get("next_due")), "cost": _cost_text(row.get("cost")),
                "url": row.get("url") if isinstance(row.get("url"), str) else None, "overdue": overdue,
                "_due": due, "_last": last})
        if sort == "last_check":
            rows.sort(key=lambda r: (r["_last"] is not None, r["_last"] or datetime.min, r["code"], r["key"]))
        elif sort == "code":
            rows.sort(key=lambda r: (str(r["code"]).casefold(), r["brand"], r["key"]))
        else:
            rows.sort(key=lambda r: (r["_due"] is not None, r["_due"] or datetime.min, r["code"], r["key"]))
        for r in rows:
            r.pop("_due", None)
            r.pop("_last", None)
        return rows
    except Exception:
        return []


# --- CLI --------------------------------------------------------------------------------------------------

def main(argv=None):
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Rebuild the products list (product_register.json) from the "
                                             "local files of the daily jobs. No Ozon, M&S or H&M call.")
    ap.add_argument("--dry-run", action="store_true", help="print the counts only, write nothing")
    ap.add_argument("--repo", default=HERE, help="folder with the job files (default: this folder)")
    args = ap.parse_args(argv)
    res = refresh_from_local(repo=args.repo, dry_run=args.dry_run)
    if res.get("ok"):
        for brand in BRANDS:
            b = res["brands"].get(brand) or {}
            print(f"{brand}: {b.get('products', 0):,} products ({b.get('groups', 0):,} groups, "
                  f"{b.get('offers', 0):,} offers); live list {b.get('live_source') or '-'} "
                  f"({b.get('live_built') or '-'}); stock checks imported {b.get('checks_imported', 0):,}")
        for note in res.get("notes") or []:
            print(f"note: {note}")
    print(result_line(res))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
