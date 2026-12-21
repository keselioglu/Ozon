"""
Slow detail reader (task #438, epic #435 phase 3): reads the product pages of the products that are NOT on Ozon
yet into the product database (product_db.sqlite, table product_details), a few at a time around the clock, so
the nightly new products job no longer has to read product pages to find what it can add.

What is read: products of product_db with status needs_details (supported, not on Ozon, not gone; details never
read or older than product_db.DETAILS_MAX_AGE_DAYS, 14 days). Order: the owner's category priorities
(product_rules, key "<brand>/<label>"): urgent first, then medium. A category set to NEVER IS SKIPPED (counted
and printed, never read). Inside a level: never tried, then tried without a good read, then the oldest read.
A product that keeps failing waits (BACKOFF: 3+ failures in a row 24 h, 6+ 7 days; a 404 seen again in the
list GONE_RETRY_DAYS). on_ozon comes from the database: this job never calls Ozon.

What is stored per product (committed right after its read, so a restart just continues): every size label with
its stock, colours (name + code), price and sale price, photo URLs, description, facts, composition, care,
attributes, raw_json (what the Ozon build needs: M&S the crawler rows incl. specs_json as {"base", "variants"},
see rows_from_raw(); H&M {"details", "variation"} as hm_catalog's builders take them), read_at, result (ok /
gone / unreadable / other_product / blocked) and attempts. A failed read never overwrites an earlier good read.
After a good read products.details_read_at is set and the status recomputed with product_db.compute_status
(needs_mapping until phase 4); a 404 sets gone_at (status gone).

M&S: crawler.extract_product(url). Identity (task #342): the page's article code must be the product's T-code
(a product without a T-code: the page SKU); a page without the identifier is read once more after 3 s (at most
MS_MAX_REFETCHES a run) and then counted unreadable; another code = other_product; neither is stored as this
product. Pace: MS_PAUSE_S 1-2 s between pages (the M&S listing reader's pace), at most MS_MAX_PAGES 300 and
MS_MAX_MINUTES 12 a run, the M&S part ends after MS_FAILS_STOP 5 unreadable pages in a row or an HTTP 403 / 429.
No M&S read when the run starts in MS_QUIET 00:05-07:00 (the 00:10 product list, the 01:00 stock job, the new
products job's M&S read until 05:10 and the 05:00 price refresh read M&S then).

H&M: SLOW, and never faster to catch up. One group a run: at most HM_GROUP_PAGES 15 product pages, HM_PAGE_GAP_S
20-30 s apart, in a new hidden Chrome and a new H&M session (hm_site.HMBrowser(hidden=True, fresh_start=True,
renew=False): 15 pages never reach #372's renewal interval, and renew=False means a 403 is not retried, so a
block costs ONE blocked request). Never in HM_QUIET 00:05-05:00 (the new products job's H&M window, = the
rolling stock job's quiet hours). The task starts at :20 / :50; a page is only started in minutes :20-:30 /
:50-:00 (HM_SLOT), so the group is over before the rolling stock job's :35 / :05 start; a run started outside
the slot reads no H&M. The H&M Chrome lock is waited for HM_LOCK_WAIT_S 20 s only: held -> H&M skipped this run.
Block rules: a blocked home page, the first 403 / 429 (HMBlocked) or product_pages_blocked ends the H&M part at
once; the next group waits HM_BLOCK_REST_S (30 min, so the next run is skipped); HM_BLOCKED_GROUPS_STOP 3 blocked
groups in a row = no more H&M that day. No BlockGuard waits. State: product_details_state.json.
Task #449 (2026-12-21: the first group's 5 product pages all answered 200 without __NEXT_DATA__): after the home
page, ONE women's view-all category page (HM_WARMUP_PATH, the rolling job's first) is read before the product pages
(a 403 / 429 there is a block, any other failure one log line). A product page answering 200 without __NEXT_DATA__
(H&M's challenge page; retry_challenge=False, so one request, the error names the page title and size) gets one
re-warm (HMBrowser.rewarm, HM_CHALLENGE_REWARM_WAIT_S 30 s on the home page) and one retry; the next challenge
answer in the group ends it (HM_CHALLENGE_STOP). A challenge answer is stored with no attempt counted (no
back-off) and is not a block; history key hm.challenge counts them.
H&M stock per size: the product page carries no availability (that is a separate H&M request, not made here), so
the stock is the last listing read's (site_products_hm_pages.json, 2 / 1 / 0; stock_source "listing"), else null.

Each run: run lock product_details.lock (a run still going -> skipped), the H&M group first, then M&S.
Log (run_product_details.bat -> product_details_YYYY-MM-DD.log): one line per brand, "Still waiting: ...", last
line
    Done. Product details YYYY-MM-DD HH:MM: M&S read a (failed b), H&M read c (failed d, blocked yes/no); still waiting: M&S x, H&M y.
or  Done. Product details YYYY-MM-DD HH:MM skipped (<reason>).
Exit 0 also when blocked or skipped, 1 on an error. History: product_details_history.jsonl, one line per run.

    python product_details_reader.py                 one run
    python product_details_reader.py --dry-run       no site, no browser, no lock, nothing written: the read order
    python product_details_reader.py --brand H&M --limit 5 [--ignore-quiet-hours] [--db PATH]
"""
import argparse
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta

import product_db as pdb

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = None                                   # None = product_db.db_path()
HISTORY_FILE = os.path.join(HERE, "product_details_history.jsonl")
STATE_FILE = os.path.join(HERE, "product_details_state.json")
LOCK_FILE = os.path.join(HERE, "product_details.lock")
HM_PAGES_FILE = os.path.join(HERE, "site_products_hm_pages.json")   # the product list's H&M listing pages
RULES_FILE = os.path.join(HERE, "new_product_rules.json")           # the owner's category priorities

BRANDS = ("M&S", "H&M")
RESULTS = ("ok", "gone", "unreadable", "other_product", "blocked")
LEVEL_ORDER = {"urgent": 0, "medium": 1}         # never = skipped
SKIP_LEVEL = "never"

# local-time windows as minutes of the day (from, until)
MS_QUIET = (5, 420)            # 00:05-07:00: the night jobs read M&S
HM_QUIET = (5, 300)            # 00:05-05:00: the new products job's slow H&M read (= the rolling job's quiet hours)
HM_SLOT = (20, 31)             # minutes of each half hour in which an H&M page may start (:20-:30 / :50-:00)

MS_PAUSE_S = (1.0, 2.0)        # between M&S pages (ms_listing.PAUSE_S)
MS_MAX_PAGES = 300
MS_MAX_MINUTES = 12
MS_FAILS_STOP = 5              # unreadable M&S pages in a row -> no more M&S this run
MS_REFETCH_WAIT_S = 3
MS_MAX_REFETCHES = 100

# H&M: slow on purpose. Never raise these to catch up; a longer wait is the safe way.
HM_GROUP_PAGES = 15
HM_PAGE_GAP_S = (20, 30)
HM_LOCK_WAIT_S = 20
HM_BLOCK_REST_S = 30 * 60
HM_BLOCKED_GROUPS_STOP = 3
HM_FAILS_STOP = 5              # unreadable H&M pages in a row (not blocks) -> the group ends
# task #449: before the first product page one women's view-all category page (the page the rolling stock job
# reads first, hm_rolling_stock.HM_STOCK_LISTING_PATHS[0]); a product page answering 200 without __NEXT_DATA__
# (H&M's challenge page) gets ONE re-warm of HM_CHALLENGE_REWARM_WAIT_S and one retry, the next ends the group
HM_WARMUP_PATH = "/tr_tr/kadin/urune-gore-satin-al/view-all.html"
HM_CHALLENGE_REWARM_WAIT_S = 30
HM_CHALLENGE_STOP = "H&M answered a challenge page (no __NEXT_DATA__) even after a re-warm"

BACKOFF = ((6, 7 * 24), (3, 24))   # (failed reads in a row, hours to wait after the last attempt)
GONE_RETRY_DAYS = 3                # a product whose page was 404 but that the list shows again
STATE_VERSION = 1
MS_VARIANT_KEYS = ("variant_sku", "size_value", "size_label", "stock_count", "in_stock")
RAW_VALUE_MAX = 4000               # JSON characters per productArticleDetails key kept in raw_json
DETAIL_COLS = ("brand", "product_key", "read_at", "result", "attempts", "last_attempt_at", "last_error",
               "source_url", "name", "article_code", "colours_json", "sizes_json", "price", "sale_price",
               "currency", "photos_json", "description", "facts_json", "composition_json", "care_json",
               "attributes_json", "raw_json", "stock_source")


# --- small helpers ----------------------------------------------------------------------------------------

def one_line(e, limit=200):
    return " ".join(str(e).split())[:limit]


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _j(value):
    return json.dumps(value, ensure_ascii=False)


def _float(v):
    try:
        if v is None or isinstance(v, bool):
            return None
        f = float(str(v).replace(",", ".")) if isinstance(v, str) else float(v)
        return f if f == f and 0 < f < float("inf") else None
    except Exception:
        return None


def _text(v):
    s = str(v).strip() if v is not None else ""
    return s or None


def minute_of_day(dt):
    return dt.hour * 60 + dt.minute


def in_window(minute, window):
    """True when the minute of the day is inside (from, until); over midnight when from > until."""
    f, u = window
    return f <= minute < u if f < u else (minute >= f or minute < u)


def window_text(window):
    return "-".join(f"{m // 60:02d}:{m % 60:02d}" for m in window)


def hm_slot_open(dt):
    """True in the minutes an H&M page may start: :20-:30 and :50-:00 (so the group is over before the rolling
    stock job's :35 / :05 start)."""
    m = dt.minute % 30
    return m >= HM_SLOT[0] or m + 30 < HM_SLOT[1]


# --- state and history ------------------------------------------------------------------------------------

def _empty_hm_state(day):
    return {"day": day, "blocked_groups_in_row": 0, "rest_until": None, "stopped_today": False,
            "last_group_at": None, "groups_today": 0, "blocked_groups_today": 0}


def load_state(now, path=None):
    """The H&M block state for today; a missing / broken file or another day's state starts clean (a rest
    still running is kept over midnight). Never raises, never writes."""
    day = now.strftime("%Y-%m-%d")
    hm = _empty_hm_state(day)
    try:
        with open(path or STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        old = data.get("hm") if isinstance(data, dict) else None
        if isinstance(old, dict):
            if old.get("day") == day:
                for k in hm:
                    if k in old:
                        hm[k] = old[k]
            else:
                hm["rest_until"] = old.get("rest_until")
                hm["last_group_at"] = old.get("last_group_at")
    except (OSError, ValueError):
        pass
    return {"version": STATE_VERSION, "hm": hm}


def save_state(state, path=None):
    path = path or STATE_FILE
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)


def append_history(line, path=None, log=print):
    try:
        with open(path or HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        log(f"WARNING: could not write {os.path.basename(path or HISTORY_FILE)}: {one_line(e)}")


def read_history(path=None, max_bytes=2_000_000):
    """The history's last lines as dicts (oldest first); [] when missing. Never raises."""
    out = []
    try:
        with open(path or HISTORY_FILE, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            text = f.read().decode("utf-8", errors="replace")
        for raw in text.splitlines():
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if isinstance(d, dict):
                out.append(d)
    except OSError:
        pass
    return out


# --- the queue --------------------------------------------------------------------------------------------

def _table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def load_rules():
    try:
        import product_rules
        return product_rules.load_rules(RULES_FILE)
    except Exception:
        return {}


def priority(rules, row):
    """urgent / medium / never of a product's category ("<brand>/<label>"); medium when it can't be told."""
    try:
        import product_rules
        return product_rules.priority_of_key(rules or {}, f"{row['brand']}/{row['label']}")
    except Exception:
        return "medium"


def backed_off(row, now):
    """True while a product that failed waits for its next try (BACKOFF, GONE_RETRY_DAYS)."""
    last = pdb.parse_time(row.get("d_last_attempt_at"))
    if last is None:
        return False
    attempts = row.get("d_attempts") or 0
    hours = 0
    if row.get("d_result") == "gone":
        hours = GONE_RETRY_DAYS * 24
    for need, wait in BACKOFF:
        if attempts >= need:
            hours = max(hours, wait)
            break
    return now - last < timedelta(hours=hours)


def _has_column(conn, table, column):
    try:
        return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))
    except Exception:
        return False


def _sort_key(row):
    never_read = row.get("details_read_at") is None
    tried = bool(row.get("d_attempts"))
    # task #442: inside a category level, products the weekly check asked to re-read come first
    return (LEVEL_ORDER.get(row["priority"], 9), 0 if pdb.reread_pending(row) else 1,
            0 if never_read and not tried else 1 if never_read else 2,
            row.get("details_read_at") or "", row.get("first_seen") or "", row.get("product_key") or "")


def build_queue(conn, now, rules=None):
    """What is due. -> {"ready": {brand: [rows in read order]}, "waiting": {brand: n}, "never": {brand: n},
    "backoff": {brand: n}}. waiting = due products in urgent / medium categories (those waiting after a failure
    included); ready = the ones a run may read now."""
    cutoff = _iso(now - timedelta(days=pdb.DETAILS_MAX_AGE_DAYS))
    if _table_exists(conn, "product_details"):
        sql = ("SELECT p.*, d.result AS d_result, d.attempts AS d_attempts, d.last_attempt_at AS "
               "d_last_attempt_at FROM products p LEFT JOIN product_details d "
               "ON d.brand = p.brand AND d.product_key = p.product_key ")
    else:
        sql = "SELECT p.*, NULL AS d_result, 0 AS d_attempts, NULL AS d_last_attempt_at FROM products p "
    sql += ("WHERE p.supported = 1 AND p.on_ozon = 0 AND p.gone_at IS NULL "
            "AND (p.details_read_at IS NULL OR p.details_read_at < ?")
    if _has_column(conn, "products", "reread_requested_at"):    # task #442: the weekly check's re-read requests
        sql += " OR (p.reread_requested_at IS NOT NULL AND p.details_read_at < p.reread_requested_at)"
    sql += ")"
    out = {"ready": {b: [] for b in BRANDS}, "waiting": dict.fromkeys(BRANDS, 0),
           "never": dict.fromkeys(BRANDS, 0), "backoff": dict.fromkeys(BRANDS, 0)}
    rules = load_rules() if rules is None else rules
    for r in conn.execute(sql, (cutoff,)):
        row = dict(r)
        brand = row["brand"]
        if brand not in BRANDS:
            continue
        row["priority"] = priority(rules, row)
        if row["priority"] == SKIP_LEVEL:
            out["never"][brand] += 1
            continue
        out["waiting"][brand] += 1
        if backed_off(row, now):
            out["backoff"][brand] += 1
        else:
            out["ready"][brand].append(row)
    for brand in BRANDS:
        out["ready"][brand].sort(key=_sort_key)
    return out


# --- storing ----------------------------------------------------------------------------------------------

def _set_status(conn, row, now, events=(), **changes):
    new = dict(row, **changes)
    status, reason = pdb.compute_status(new, now)
    cols = dict(changes, status=status, status_reason=reason, updated_at=_iso(now))
    conn.execute(f"UPDATE products SET {', '.join(c + ' = ?' for c in cols)} WHERE brand = ? AND product_key = ?",
                 list(cols.values()) + [row["brand"], row["product_key"]])
    _write_events(conn, list(events) + [pdb.status_event(row, status, now)])
    return status


def _write_events(conn, events):
    """Task #442: the product_events of this change (became_ready / left_ready, reopened = back in stock), in the
    same transaction; a failure is one WARNING line and never stops the read."""
    events = [e for e in events if e]
    if events and _table_exists(conn, pdb.EVENTS_TABLE):
        err = pdb.write_events(conn, events)
        if err:
            print(f"WARNING: product events not recorded: {err}")


def _old_sizes(conn, row):
    try:
        found = conn.execute("SELECT sizes_json FROM product_details WHERE brand = ? AND product_key = ?",
                             (row["brand"], row["product_key"])).fetchone()
        return found[0] if found else None
    except Exception:
        return None


def mapping_of(row, rec, now_s):
    """Task #439: the map columns of the product just read (category / size / colour map status, price rule),
    by product_mapping with the build's own functions; {} when Ozon's dictionaries are not cached yet or on any
    problem (the next remap fills them). Only columns the products table has; no request; never raises."""
    try:
        import product_mapping
        changes = product_mapping.map_changes(row, rec)
        if changes:
            changes["mapped_at"] = now_s
        return {c: v for c, v in changes.items() if c in row}
    except Exception:
        return {}


def store_ok(conn, row, data, now):
    """A good read: the details row is replaced, details_read_at set, the status recomputed. One commit."""
    now_s = _iso(now)
    rec = dict.fromkeys(DETAIL_COLS)
    rec.update(data)
    rec.update(brand=row["brand"], product_key=row["product_key"], read_at=now_s, result="ok", attempts=0,
               last_attempt_at=now_s, last_error=None)
    conn.execute("BEGIN IMMEDIATE")
    try:
        back = pdb.stock_event(row, _old_sizes(conn, row), rec.get("sizes_json"), now)
        conn.execute(f"INSERT OR REPLACE INTO product_details ({', '.join(DETAIL_COLS)}) "
                     f"VALUES ({', '.join('?' * len(DETAIL_COLS))})", [rec[c] for c in DETAIL_COLS])
        status = _set_status(conn, row, now, events=[back], details_read_at=now_s, **mapping_of(row, rec, now_s))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return status


def store_fail(conn, row, result, error, now, count=True, gone=False):
    """A read that gave no details: only result / attempts / last_attempt_at / last_error change (an earlier
    good read stays). count False (a block) leaves attempts alone. gone: the product gets gone_at."""
    now_s = _iso(now)
    step = 1 if count else 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO product_details (brand, product_key, result, attempts, last_attempt_at, last_error, "
            "source_url) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(brand, product_key) DO UPDATE SET "
            "result = excluded.result, attempts = product_details.attempts + ?, "
            "last_attempt_at = excluded.last_attempt_at, last_error = excluded.last_error",
            (row["brand"], row["product_key"], result, step, now_s, one_line(error or ""), row.get("url"), step))
        if gone:
            _set_status(conn, row, now, gone_at=now_s)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def store_listing_stock(conn, row, stock_by_name, price, now):
    """Task #441 (the new products job, an H&M product it picked): the stock H&M's listing page shows now
    ({SIZE NAME upper case: 0 | 1 | 2}) and its lowest price go into the stored details, and the map status /
    status are worked out again (a product sold out now is no longer ready). read_at and the other details stay:
    no product page was read. -> the new status, or None when the product has no stored details. One commit."""
    now_s = _iso(now)
    cur = conn.execute("SELECT * FROM product_details WHERE brand = ? AND product_key = ?",
                       (row["brand"], row["product_key"]))
    found = cur.fetchone()
    if found is None:
        return None
    rec = {d[0]: v for d, v in zip(cur.description, found)}
    old_sizes = rec.get("sizes_json")
    try:
        sizes = json.loads(rec.get("sizes_json") or "[]")
    except ValueError:
        sizes = []
    for s in sizes if isinstance(sizes, list) else []:
        if isinstance(s, dict):
            s["stock"] = stock_by_name.get(str(s.get("label") or "").strip().upper(), 0)
    rec["sizes_json"], rec["stock_source"] = _j(sizes), "listing"
    price, stored = _float(price), _float(rec.get("price"))
    if price:
        if stored and price < stored:
            rec["sale_price"] = price
        else:
            rec["price"], rec["sale_price"] = price, None
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("UPDATE product_details SET sizes_json = ?, stock_source = ?, price = ?, sale_price = ? "
                     "WHERE brand = ? AND product_key = ?",
                     (rec["sizes_json"], rec["stock_source"], rec["price"], rec["sale_price"], row["brand"],
                      row["product_key"]))
        status = _set_status(conn, row, now, events=[pdb.stock_event(row, old_sizes, rec["sizes_json"], now)],
                             **mapping_of(row, rec, now_s))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return status


# --- M&S --------------------------------------------------------------------------------------------------

NO_IDENTITY = "the page has no article code / SKU to check it against the product"


def _default_fetch_ms(url):
    import crawler
    return crawler.extract_product(url)


def ms_identity(row, rows):
    """('ok' | 'missing' | 'other', the page's identifier). Task #342: a T-coded product is checked by the
    page's article code, any other by the page SKU; a page (or a product) without that identifier is 'missing'."""
    first = rows[0] if rows and isinstance(rows[0], dict) else {}
    code = _text(row.get("code"))
    if code and pdb.MS_TCODE_RE.match(code):
        ours, page = code, _text(first.get("ms_article_code"))
    else:
        ours, page = _text(row.get("sku")), _text(first.get("parent_sku"))
    if not ours or not page:
        return "missing", page
    return ("ok" if page.upper() == ours.upper() else "other"), page


def ms_details(row, rows):
    """The product_details columns of a good M&S read (crawler.extract_product rows of one colour page)."""
    import content_facts
    first = rows[0]
    facts = content_facts.ms_facts_from_specs(first.get("specs_json"))
    sizes = [{"label": r.get("size_label"), "value": r.get("size_value"), "stock": r.get("stock_count"),
              "in_stock": r.get("in_stock"), "sku": r.get("variant_sku")}
             for r in rows if r.get("size_label") or r.get("size_value")]
    photos = [u.strip() for u in str(first.get("image_urls") or "").split("|") if u.strip()]
    colour = _text(first.get("color")) or facts.get("colour") or None
    raw = {"base": {k: v for k, v in first.items() if k not in MS_VARIANT_KEYS},
           "variants": [{k: r.get(k) for k in MS_VARIANT_KEYS} for r in rows]}
    return {"source_url": row.get("url"), "name": _text(first.get("name")),
            "article_code": _text(first.get("ms_article_code")),
            # M&S has no colour code: the colour page's own SKU identifies the colour
            "colours_json": _j([{"name": colour, "code": _text(first.get("parent_sku"))}]),
            "sizes_json": _j(sizes),
            # the page gives one price: the current selling price (a sale price when there is a sale)
            "price": _float(first.get("price")), "sale_price": None,
            "currency": _text(first.get("currency")) or "TRY", "photos_json": _j(photos),
            "description": facts.get("description") or _text(first.get("description")),
            "facts_json": _j(facts), "composition_json": _j(facts.get("composition") or ""),
            "care_json": _j(facts.get("care") or []), "attributes_json": _j(facts.get("other") or {}),
            "raw_json": _j(raw), "stock_source": "product_page"}


def rows_from_raw(raw):
    """The crawler rows (one per size) back from a stored M&S raw_json (dict or text). [] when it isn't one."""
    try:
        raw = json.loads(raw) if isinstance(raw, str) else raw
        return [{**raw["base"], **v} for v in raw["variants"]]
    except Exception:
        return []


def read_ms_product(row, fetch, sleep, budget):
    """One M&S page -> (result, details dict | error text). budget: {"refetches": left}. Never raises."""
    url = row.get("url")
    if not url:
        return "unreadable", "no page address in the product list"

    def get():
        try:
            return fetch(url), None
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (404, 410):
                return None, ("gone", f"HTTP {status}")
            if status in (403, 429):
                return None, ("blocked", f"HTTP {status}")
            return None, ("unreadable", f"{type(e).__name__}: {one_line(e)}")

    rows, err = get()
    if err:
        return err
    if not rows:
        return "unreadable", "no product data on the page"
    ident, page = ms_identity(row, rows)
    if ident == "missing" and budget.get("refetches", 0) > 0:
        budget["refetches"] -= 1
        sleep(MS_REFETCH_WAIT_S)
        again, err = get()
        if again:
            rows = again
            ident, page = ms_identity(row, rows)
    if ident == "missing":
        return "unreadable", NO_IDENTITY
    if ident == "other":
        return "other_product", f"the page is product {page}, not {row.get('code')}"
    try:
        return "ok", ms_details(row, rows)
    except Exception as e:
        return "unreadable", f"page data not usable: {type(e).__name__}: {one_line(e)}"


def ms_skip_reason(start, ignore=False):
    if not ignore and in_window(minute_of_day(start), MS_QUIET):
        return f"quiet hours {window_text(MS_QUIET)}: the night jobs read M&S"
    return None


def _new_stats(due):
    return {"due": due, "read": 0, "ok": 0, "gone": 0, "unreadable": 0, "other_product": 0, "blocked": False,
            "skipped_reason": None, "stopped": None}


def ms_part(conn, ready, start, now, sleep, gap, fetch, log, limit=None, ignore=False):
    stats = _new_stats(len(ready))
    stats["skipped_reason"] = ms_skip_reason(start, ignore) or (None if ready else "nothing due")
    if stats["skipped_reason"]:
        return stats
    cap = MS_MAX_PAGES if limit is None else min(MS_MAX_PAGES, limit)
    budget, fails, began = {"refetches": MS_MAX_REFETCHES}, 0, now()
    for i, row in enumerate(ready[:cap]):
        if (now() - began).total_seconds() > MS_MAX_MINUTES * 60:
            stats["stopped"] = f"{MS_MAX_MINUTES} min a run"
            break
        if i:
            sleep(gap(*MS_PAUSE_S))
        result, payload = read_ms_product(row, fetch, sleep, budget)
        if result == "blocked":
            store_fail(conn, row, "blocked", payload, now(), count=False)
            stats["blocked"] = True
            stats["stopped"] = f"M&S answered {payload}"
            log(f"  ! M&S {row['product_key']}: {payload} - no more M&S pages this run")
            break
        stats["read"] += 1
        stats[result] += 1
        if result == "ok":
            store_ok(conn, row, payload, now())
            fails = 0
            continue
        store_fail(conn, row, result, payload, now(), gone=result == "gone")
        log(f"  ! M&S {row['product_key']} ({row.get('code')}): {result.replace('_', ' ')}: {payload}")
        fails = fails + 1 if result == "unreadable" else 0
        if fails >= MS_FAILS_STOP:
            stats["stopped"] = f"{fails} unreadable pages in a row"
            break
    return stats


# --- H&M --------------------------------------------------------------------------------------------------

def _default_open_browser(log):
    from hm_site import HMBrowser
    return HMBrowser(hidden=True, fresh_start=True, renew=False, retry_challenge=False,
                     lock_wait_s=HM_LOCK_WAIT_S, log=log)


def is_challenge(e):
    """True for H&M's challenge answer: a page read that gave HTTP 200 without __NEXT_DATA__ (task #449). Not
    a block (403 / 429) and not the product's fault."""
    from hm_site import HMBlocked, HMError
    return isinstance(e, HMError) and not isinstance(e, HMBlocked) and "no __NEXT_DATA__" in str(e)


def hm_warm_up(hm, log):
    """Task #449: read one category page before the product pages, as the rolling stock job does (its
    sessions read product pages fine). -> a block text when it answered 403 / 429, else None. Never raises; a
    browser without listing() (a test stand-in) is left alone."""
    from hm_site import HMBlocked
    listing = getattr(hm, "listing", None)
    if not callable(listing):
        return None
    try:
        hits, pages = listing(HM_WARMUP_PATH)
        log(f"  H&M: warm-up category page read ({len(hits or [])} product(s), {pages} page(s))")
    except HMBlocked as e:
        return f"category page answered {getattr(e, 'status', None) or 403}"
    except Exception as e:
        log(f"  H&M: warm-up category page not read: {type(e).__name__}: {one_line(e, 160)}")
    return None


def _hm_read(hm, article):
    """One product read -> ("ok", detail | None) | ("blocked", HMBlocked) | ("challenge", e) | ("error", e)."""
    from hm_site import HMBlocked
    try:
        return "ok", hm.product(article)
    except HMBlocked as e:
        return "blocked", e
    except Exception as e:
        return ("challenge" if is_challenge(e) else "error"), e


def load_hm_listing_stock(articles, path=None):
    """{article: {SIZE NAME: 0 | 1 | 2}} for the wanted articles from the product list's saved H&M listing pages
    (H&M's own stock codes: 2 in stock, 1 few left, 0 sold out). {} when the file is missing. Never raises."""
    out, wanted = {}, set(articles)
    if not wanted:
        return out
    try:
        with open(path or HM_PAGES_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        by_path = raw.get("paths") or {"": raw}
        for d in by_path.values():
            for hits in (d.get("pages") or {}).values():
                for hit in hits or []:
                    art = hit.get("articleCode") if isinstance(hit, dict) else None
                    if art in wanted:
                        out[art] = {str(s.get("name") or "").strip().upper(): s.get("stock")
                                    for s in hit.get("sizes") or []
                                    if isinstance(s, dict) and s.get("stock") in (0, 1, 2)
                                    and not isinstance(s.get("stock"), bool)}
    except Exception:
        pass
    return out


def hm_details(row, detail, listing_stock=None):
    """The product_details columns of a good H&M read (hm_site.HMBrowser.product()'s {"details", "variation"})."""
    import content_facts
    v = detail["variation"]
    d = detail.get("details") if isinstance(detail.get("details"), dict) else {}
    article = row["product_key"]
    facts = content_facts.hm_facts_from_variation(v, d)
    stock = listing_stock or {}
    sizes = [{"label": s.get("name"), "sizeCode": s.get("sizeCode"),
              "stock": stock.get(str(s.get("name") or "").strip().upper())}
             for s in v.get("sizes") or [] if isinstance(s, dict)]
    white, red = _float(v.get("whitePriceValue")), _float(v.get("redPriceValue"))
    photos = []
    for im in v.get("images") or []:
        u = (im.get("baseUrl") if isinstance(im, dict) else None) or ""
        if u.startswith("https://") and u not in photos:
            photos.append(u)
    kept = {}
    for k, val in d.items():
        if k == "variations":
            continue
        try:
            if k == "productAttributes" or len(json.dumps(val, ensure_ascii=False)) <= RAW_VALUE_MAX:
                kept[k] = val
        except (TypeError, ValueError):
            pass
    return {"source_url": row.get("url"),
            "name": _text(v.get("productName")) or _text(d.get("productName")) or row.get("name"),
            "article_code": article,
            "colours_json": _j([{"name": _text(v.get("name")),
                                 "code": _text(v.get("colorCode")) or str(article)[7:]}]),
            "sizes_json": _j(sizes), "price": white or red,
            "sale_price": red if (red and white and red < white) else None,
            "currency": _text(v.get("priceCurrency")) or "TRY", "photos_json": _j(photos),
            "description": facts.get("description") or None, "facts_json": _j(facts),
            "composition_json": _j(facts.get("composition") or []), "care_json": _j(facts.get("care") or []),
            "attributes_json": _j(facts.get("attributes") or {}),
            "raw_json": _j({"details": kept, "variation": v}),
            "stock_source": "listing" if stock else None}


def hm_skip_reason(start, state, ignore=False):
    """Why a run starting now reads no H&M page, or None."""
    hm = state["hm"]
    if hm.get("stopped_today"):
        return (f"H&M answered 403 in {HM_BLOCKED_GROUPS_STOP} groups in a row today - no more H&M until "
                f"tomorrow")
    rest = pdb.parse_time(hm.get("rest_until"))
    if rest is not None and start < rest:
        return f"resting after a blocked group until {rest.strftime('%H:%M')}"
    if ignore:
        return None
    if in_window(minute_of_day(start), HM_QUIET):
        return f"quiet hours {window_text(HM_QUIET)}: the new products job has H&M to itself"
    if not hm_slot_open(start):
        return "outside its slot (:20-:30 / :50-:00), the rolling stock job reads H&M next"
    return None


def hm_part(conn, ready, start, now, sleep, gap, open_browser, log, state, limit=None, ignore=False):
    hm_state = state["hm"]
    stats = _new_stats(len(ready))
    stats.update(group=0, blocked_groups_in_row=hm_state["blocked_groups_in_row"],
                 stopped_today=bool(hm_state["stopped_today"]), renewals=0, chrome_window=None, block=None,
                 challenge=0)
    stats["skipped_reason"] = hm_skip_reason(start, state, ignore) or (None if ready else "nothing due")
    if stats["skipped_reason"]:
        return stats
    import hm_chrome_lock
    cap = HM_GROUP_PAGES if limit is None else min(HM_GROUP_PAGES, limit)
    todo = ready[:cap]
    ctx = open_browser(log)
    try:
        hm = ctx.__enter__()
    except hm_chrome_lock.ChromeBusy:
        stats["skipped_reason"] = "the H&M Chrome is in use by another job"
        return stats
    except Exception as e:
        stats["skipped_reason"] = f"the H&M Chrome did not start ({type(e).__name__}: {one_line(e, 120)})"
        return stats
    stats["group"] = 1
    block, good, fails, rewarmed = None, 0, 0, False

    def slot_ended():
        t = now()
        return not ignore and (not hm_slot_open(t) or in_window(minute_of_day(t), HM_QUIET))

    def challenge_fail(row, e):
        # task #449: H&M's challenge page is a site state, not the product's fault: no attempt counted, no block
        stats["challenge"] += 1
        store_fail(conn, row, "unreadable", f"H&M challenge page: {one_line(e)}", now(), count=False)

    try:
        home = getattr(hm, "home_state", None)
        if isinstance(home, dict) and home.get("blocked"):
            block = f"home page blocked ({home.get('status') or '?'})"
        else:
            block = hm_warm_up(hm, log)
            listing = load_hm_listing_stock([r["product_key"] for r in todo])
            for i, row in enumerate([] if block else todo):
                if i:
                    sleep(gap(*HM_PAGE_GAP_S))
                if slot_ended():
                    stats["stopped"] = "the H&M slot ended"
                    break
                article = row["product_key"]
                kind, detail = _hm_read(hm, article)
                if kind == "challenge":
                    if rewarmed:
                        challenge_fail(row, detail)
                        stats["stopped"] = HM_CHALLENGE_STOP
                        log(f"  ! H&M {article}: {HM_CHALLENGE_STOP} - the group ends ({one_line(detail, 160)})")
                        break
                    rewarmed = True
                    stats["challenge"] += 1
                    log(f"  H&M {article}: page answered without product data (challenge: {one_line(detail, 160)}) "
                        f"- re-warming the session")
                    rewarm = getattr(hm, "rewarm", None)
                    home_now = rewarm(wait_ms=HM_CHALLENGE_REWARM_WAIT_S * 1000) if callable(rewarm) else None
                    if isinstance(home_now, dict) and home_now.get("blocked"):
                        block = f"home page blocked after a re-warm ({home_now.get('status') or '?'})"
                        store_fail(conn, row, "blocked", block, now(), count=False)
                        break
                    if slot_ended():
                        store_fail(conn, row, "unreadable", f"H&M challenge page: {one_line(detail)}", now(),
                                   count=False)
                        stats["stopped"] = "the H&M slot ended"
                        break
                    kind, detail = _hm_read(hm, article)
                    if kind == "challenge":
                        challenge_fail(row, detail)
                        stats["stopped"] = HM_CHALLENGE_STOP
                        log(f"  ! H&M {article}: {HM_CHALLENGE_STOP} - the group ends ({one_line(detail, 160)})")
                        break
                if kind == "blocked":
                    block = f"product page answered {getattr(detail, 'status', None) or 403}"
                    store_fail(conn, row, "blocked", block, now(), count=False)
                    break
                if kind == "error":
                    e = detail
                    stats["read"] += 1
                    stats["unreadable"] += 1
                    store_fail(conn, row, "unreadable", f"{type(e).__name__}: {one_line(e)}", now())
                    log(f"  ! H&M {article}: unreadable: {type(e).__name__}: {one_line(e, 120)}")
                    fails += 1
                    if fails >= HM_FAILS_STOP:
                        stats["stopped"] = f"{fails} unreadable pages in a row"
                        break
                    continue
                stats["read"] += 1
                fails = 0
                good += 1
                if detail is None:
                    stats["gone"] += 1
                    store_fail(conn, row, "gone", "H&M no longer has the product page", now(), gone=True)
                else:
                    try:
                        data = hm_details(row, detail, listing.get(article))
                    except Exception as e:
                        good -= 1
                        stats["unreadable"] += 1
                        store_fail(conn, row, "unreadable",
                                   f"page data not usable: {type(e).__name__}: {one_line(e)}", now())
                        continue
                    stats["ok"] += 1
                    store_ok(conn, row, data, now())
                if getattr(hm, "product_pages_blocked", False):
                    block = "product pages blocked (403)"
                    break
    finally:
        try:
            ctx.__exit__(None, None, None)
        except Exception as e:
            log(f"  H&M: closing the browser failed: {type(e).__name__}: {one_line(e, 120)}")
        window = getattr(ctx, "window_stats", None)
        stats["chrome_window"] = window if isinstance(window, dict) else None
        renewals = getattr(ctx, "renewals", 0)
        stats["renewals"] = renewals if isinstance(renewals, int) and not isinstance(renewals, bool) else 0
    t = now()
    hm_state["groups_today"] += 1
    hm_state["last_group_at"] = _iso(t)
    if block:
        stats["blocked"], stats["block"] = True, block
        hm_state["blocked_groups_in_row"] += 1
        hm_state["blocked_groups_today"] += 1
        hm_state["rest_until"] = _iso(t + timedelta(seconds=HM_BLOCK_REST_S))
        if hm_state["blocked_groups_in_row"] >= HM_BLOCKED_GROUPS_STOP:
            hm_state["stopped_today"] = True
    elif good:
        hm_state["blocked_groups_in_row"] = 0
    stats["blocked_groups_in_row"] = hm_state["blocked_groups_in_row"]
    stats["stopped_today"] = bool(hm_state["stopped_today"])
    try:
        save_state(state)
    except OSError as e:
        log(f"WARNING: could not write {os.path.basename(STATE_FILE)}: {one_line(e)}")
    return stats


# --- output -----------------------------------------------------------------------------------------------

def nominal_per_day(brand):
    """Pages a day at the job's own pace (two runs an hour outside the brand's quiet hours)."""
    window, pages = (MS_QUIET, MS_MAX_PAGES) if brand == "M&S" else (HM_QUIET, HM_GROUP_PAGES)
    quiet = (window[1] - window[0]) % 1440
    return (1440 - quiet) // 30 * pages


def pages_per_day(brand, history, now):
    """The brand's real good reads a day over the last 3 days of history (needs a day of it), else the
    nominal rate."""
    key = "ms" if brand == "M&S" else "hm"
    since, total, oldest = now - timedelta(days=3), 0, None
    for line in history:
        at = pdb.parse_time(line.get("at"))
        if at is None or at < since or at > now:
            continue
        oldest = at if oldest is None or at < oldest else oldest
        part = line.get(key) if isinstance(line.get(key), dict) else {}
        total += (part.get("ok") or 0) + (part.get("gone") or 0)
    if oldest is not None and total and now - oldest >= timedelta(hours=24):
        return total / ((now - oldest).total_seconds() / 86400)
    return nominal_per_day(brand)


def waiting_line(waiting, history, now):
    parts = []
    for brand in BRANDS:
        n = waiting.get(brand, 0)
        rate = pages_per_day(brand, history, now)
        if not n:
            parts.append(f"{brand} 0")
        else:
            days = max(1, math.ceil(n / rate)) if rate > 0 else "?"
            parts.append(f"{brand} {n:,} (about {days} day(s) at ~{rate:,.0f} pages a day)")
    return "Still waiting: " + ", ".join(parts)


def brand_line(brand, s):
    if s is None:
        return f"{brand}: not part of this run"
    if s["skipped_reason"] and not s["read"] and not s["blocked"]:
        return f"{brand}: due {s['due']:,}, not read this run ({s['skipped_reason']})"
    text = (f"{brand}: due {s['due']:,}, read {s['ok'] + s['gone']:,} (details stored {s['ok']:,}, gone "
            f"{s['gone']:,}), failed {s['unreadable'] + s['other_product']:,} (unreadable {s['unreadable']:,}, "
            f"other product {s['other_product']:,})")
    if s.get("challenge"):
        text += f"; challenge pages {s['challenge']:,} (re-warmed once, not counted as failures)"
    if s.get("stopped"):
        text += f"; stopped: {s['stopped']}"
    if brand == "H&M" and s["blocked"]:
        text += (f"; BLOCKED: {s.get('block')} - blocked group {s['blocked_groups_in_row']} of "
                 f"{HM_BLOCKED_GROUPS_STOP}, " + ("no more H&M today" if s["stopped_today"]
                                                  else f"resting {HM_BLOCK_REST_S // 60} min"))
    return text


def _read_failed(s):
    if s is None:
        return 0, 0
    return s["ok"] + s["gone"], s["unreadable"] + s["other_product"]


def done_line(stamp, ms, hm, waiting):
    a, b = _read_failed(ms)
    c, d = _read_failed(hm)
    blocked = "yes" if hm and hm["blocked"] else "no"
    return (f"Done. Product details {stamp}: M&S read {a} (failed {b}), H&M read {c} (failed {d}, blocked "
            f"{blocked}); still waiting: M&S {waiting.get('M&S', 0)}, H&M {waiting.get('H&M', 0)}.")


def skipped_line(stamp, reason):
    return f"Done. Product details {stamp} skipped ({reason})."


# --- a run ------------------------------------------------------------------------------------------------

def _history_base(start, brands):
    return {"date": start.strftime("%Y-%m-%d"), "at": _iso(start), "finished_at": None, "skipped": False,
            "skip_reason": None, "brands": list(brands), "ms": None, "hm": None, "waiting": None,
            "never_skipped": None, "error": None}


def dry_run(path, brands, start, limit, ignore, log):
    stamp = start.strftime("%Y-%m-%d %H:%M")
    if not os.path.isfile(path):
        log(f"{os.path.basename(path)} missing: run python product_db.py first (or wait for the 00:10 job).")
        log(f"Done (dry run). Product details {stamp}: nothing to read (no product database).")
        return 0
    conn = pdb.connect(path, readonly=True)
    try:
        q = build_queue(conn, start)
    finally:
        conn.close()
    state = load_state(start)
    would = {}
    for brand in brands:
        cap = MS_MAX_PAGES if brand == "M&S" else HM_GROUP_PAGES
        rows = q["ready"][brand][:cap if limit is None else min(cap, limit)]
        would[brand] = len(rows)
        reason = ms_skip_reason(start, ignore) if brand == "M&S" else hm_skip_reason(start, state, ignore)
        log(f"{brand}: {q['waiting'][brand]:,} waiting ({q['backoff'][brand]:,} of them waiting after a failed "
            f"read), {q['never'][brand]:,} in categories set to never (not read). The next run reads "
            f"{len(rows):,}:")
        if reason:
            log(f"  a run starting now would read no {brand} page: {reason}")
        for r in rows:
            last = f"last read {r['details_read_at'][:10]}" if r.get("details_read_at") else "never read"
            log(f"  {brand}  {r['priority']:<6}  {r.get('label') or '-'}  {r['product_key']}  "
                f"{r.get('code') or ''}  {last}  {one_line(r.get('name') or '', 60)}")
    log("Dry run: no site read, no browser, nothing written.")
    log(f"Done (dry run). Product details {stamp}: would read M&S {would.get('M&S', 0)}, H&M "
        f"{would.get('H&M', 0)}; waiting: M&S {q['waiting']['M&S']}, H&M {q['waiting']['H&M']}.")
    return 0


def _run(path, brands, start, now, sleep, gap, open_browser, fetch_ms, log, limit, ignore, hist):
    stamp = start.strftime("%Y-%m-%d %H:%M")

    def skip(reason):
        hist.update(skipped=True, skip_reason=reason, finished_at=_iso(now()))
        append_history(hist, log=log)
        log(skipped_line(stamp, reason))
        return 0

    if not os.path.isfile(path):
        return skip(f"{os.path.basename(path)} missing: the product database is not built yet")
    conn = pdb.connect(path)
    try:
        err = pdb.migrate(conn)
        if err:
            raise RuntimeError(err)
        rules = load_rules()
        q = build_queue(conn, start, rules)
        hist["never_skipped"] = dict(q["never"])
        state = load_state(start)
        hm = ms = None
        if "H&M" in brands:     # first, so the group sits in its :20-:30 / :50-:00 slot
            hm = hm_part(conn, q["ready"]["H&M"], start, now, sleep, gap, open_browser, log, state, limit, ignore)
        if "M&S" in brands:
            ms = ms_part(conn, q["ready"]["M&S"], start, now, sleep, gap, fetch_ms, log, limit, ignore)
        end = now()
        waiting = build_queue(conn, end, rules)["waiting"]
    finally:
        conn.close()
    hist.update(ms=ms, hm=hm, waiting=waiting)
    parts = [(b, s) for b, s in (("M&S", ms), ("H&M", hm)) if s is not None]
    if all(s["skipped_reason"] and not s["read"] and not s["blocked"] for _, s in parts):
        reasons = [s["skipped_reason"] for _, s in parts]
        return skip(reasons[0] if len(set(reasons)) == 1
                    else "; ".join(f"{b}: {s['skipped_reason']}" for b, s in parts))
    for brand, s in parts:
        log(brand_line(brand, s))
    never = sum(q["never"].values())
    if never:
        log(f"Not read: {never:,} product(s) in categories set to never (M&S {q['never']['M&S']:,}, H&M "
            f"{q['never']['H&M']:,}).")
    log(waiting_line(waiting, read_history(), end))
    hist["finished_at"] = _iso(end)
    append_history(hist, log=log)
    log(done_line(stamp, ms, hm, waiting))
    return 0


def run(argv=None, *, now=datetime.now, sleep=time.sleep, gap=random.uniform, open_browser=None, fetch_ms=None,
        log=print):
    ap = argparse.ArgumentParser(description="Slow detail reader: product pages of products not on Ozon are "
                                             "read into product_db.sqlite (task #438).")
    ap.add_argument("--brand", choices=BRANDS, help="only this brand")
    ap.add_argument("--limit", type=int, metavar="N", help="at most N pages per brand in this run")
    ap.add_argument("--dry-run", action="store_true",
                    help="read no site, open no browser, write nothing: print what would be read, in order")
    ap.add_argument("--ignore-quiet-hours", action="store_true",
                    help="manual run: ignore the quiet hours and the H&M slot (never the block rest)")
    ap.add_argument("--db", metavar="PATH", help="the database file (default: product_db.sqlite)")
    a = ap.parse_args(argv)
    start = now()
    brands = [a.brand] if a.brand else list(BRANDS)
    path = a.db or DB_PATH or pdb.db_path()
    limit = None if a.limit is None else max(0, a.limit)
    if a.dry_run:
        try:
            return dry_run(path, brands, start, limit, a.ignore_quiet_hours, log)
        except Exception as e:
            log(f"ERROR: product details dry run failed: {type(e).__name__}: {one_line(e)}")
            return 1

    import hm_chrome_lock
    stamp = start.strftime("%Y-%m-%d %H:%M")
    hist = _history_base(start, brands)
    try:
        hm_chrome_lock.acquire("product_details_reader", wait_s=0, path=LOCK_FILE,
                               log=lambda m: log(str(m).replace("H&M Chrome lock", "Run lock")))
    except hm_chrome_lock.ChromeBusy:
        hist.update(skipped=True, skip_reason="a run is still going", finished_at=_iso(now()))
        append_history(hist, log=log)
        log(skipped_line(stamp, "a run is still going"))
        return 0
    try:
        return _run(path, brands, start, now, sleep, gap, open_browser or _default_open_browser,
                    fetch_ms or _default_fetch_ms, log, limit, a.ignore_quiet_hours, hist)
    except Exception as e:
        text = f"{type(e).__name__}: {one_line(e)}"
        log(f"ERROR: product details run failed: {text}")
        hist.update(error=text, finished_at=_iso(now()))
        append_history(hist, log=log)
        return 1
    finally:
        hm_chrome_lock.release(LOCK_FILE)


def main(argv=None):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
