"""
Product database (task #436, epic #435 phase 1; owner 2026-12-20: "i need sth bigger to solve this product
adding shortage everyday"): every M&S and H&M product of the local product list in one SQLite database with a
status, so later tasks can read details slowly over days, map them, and let the nightly new-products job only
pick ready products.

The feed is site_products.json (site_products.py, the first step of the 00:10 new products job). This module
never calls a site or Ozon: it only reads that list and writes product_db.sqlite (gitignored, next to its -wal
and -shm files; WAL mode with a busy timeout, so a reader such as the app never blocks a job).

Row unit: one row per entry of the list.
  * H&M: the 10-digit article (one colour). product_key = code = the article.
  * M&S: one colour page. The list has one entry per page, each with its own page SKU, and several pages can
    share one T-code (2026-12-20: 9,645 pages, 7,038 T-codes). product_key = the page SKU (else the url);
    code = the T-code (T + 5-9 digits + up to 2 capitals) when the entry's article is one, else the page SKU,
    else the url. `code` is indexed: group by it for "one row per T-code".
Primary key (brand, product_key).

Status, exactly one of STATUSES, from compute_status(row, now), first match:
  on_ozon        this product's own colour is on Ozon, live or archived (the list's on_ozon flag; per colour
                 since 2026-12-22, colour_on_ozon.py: a new colour of a listed product is NOT on Ozon)
  gone           no longer on the site (gone_at set)
  not_supported  a department / category the job can't list yet (the list's `supported` is false)
  needs_details  details never read, or older than DETAILS_MAX_AGE_DAYS (14)
  needs_mapping  details read, but the category or the colour is not mapped, no in-stock size maps, or the
                 price is outside the owner's rules (status_reason names the parts)
  ready          category ok, colour ok, at least one in-stock size mapped (size "partial" counts), price ok
The map columns (task #439) are worked out by product_mapping.py with the build's own functions: after every
detail read, at the end of every sync and by --remap.

Sync (sync_from_site_products): upsert every entry, first_seen kept, last_seen = the list's built_at (when the
sites were read, so importing the same list twice changes nothing). A product missing from a COMPLETE brand read
(every source of the brand complete and not stopped) gets gone_at; an incomplete read marks nothing gone, and
neither does a read that would mark over GONE_MAX_SHARE (40%) of the brand gone (a note instead). A product seen
again loses gone_at.

    python product_db.py              import site_products.json
    python product_db.py --dry-run    the same, nothing written
    python product_db.py --summary    last sync and the counts per brand and status (no write)
    python product_db.py --remap      map status of every product with stored details (no site / Ozon request)
    python product_db.py --worklist   unmapped sizes / categories / colours grouped, most products first
Last line of an import: "Product database: M&S N products (+a new, -b gone), H&M M products (+c, -d); saved
product_db.sqlite".

Public helpers never raise: they return (result, error) or an empty value.
Later tasks add migrations to MIGRATIONS (details, map status) and extend compute_status.
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DB_FILE = "product_db.sqlite"
DB_PATH = None                 # an absolute path here wins over the repo folder (tests/conftest.py sets it)
LIST_FILE = "site_products.json"
BRANDS = ("M&S", "H&M")
STATUSES = ("on_ozon", "ready", "needs_details", "needs_mapping", "not_supported", "gone")
# task #439: the map statuses product_mapping.py writes (None = not worked out yet)
CATEGORY_MAP = ("ok", "check", "not_supported")
SIZE_MAP = ("ok", "partial", "check")      # partial = some in-stock sizes map: the product can still be added
COLOUR_MAP = ("ok", "check")
SIZE_READY = ("ok", "partial")
DETAILS_MAX_AGE_DAYS = 14
# owner 2026-12-22: on Ozon is decided per colour (colour_on_ozon.py; the list sets the flag)
ON_OZON_REASON = "this colour is on Ozon (live or archived), or can't be told apart from a listed colour"
REREAD_REASON = "re-read requested by the weekly product check"
# task #442: product_events.event values
EVENTS = ("first_seen", "gone", "reopened", "became_ready", "left_ready")
GONE_MAX_SHARE = 0.40          # a "complete" read that drops more of a brand than this marks nothing gone
BUSY_TIMEOUT_MS = 30000
MS_TCODE_RE = re.compile(r"^T\d{5,9}[A-Z]{0,2}$")
HM_ARTICLE_RE = re.compile(r"^\d{10}$")

MIGRATIONS = [
    (1, [
        """CREATE TABLE products (
            brand TEXT NOT NULL, product_key TEXT NOT NULL, code TEXT, sku TEXT, url TEXT, name TEXT,
            department TEXT, category TEXT, label TEXT, ozon_type TEXT, ozon_category_id INTEGER,
            ozon_type_id INTEGER, supported INTEGER NOT NULL DEFAULT 0, on_ozon INTEGER NOT NULL DEFAULT 0,
            price_try REAL, sizes INTEGER, offers_in_stock INTEGER, source TEXT,
            first_seen TEXT, last_seen TEXT, gone_at TEXT, status TEXT, status_reason TEXT,
            details_read_at TEXT, category_map_status TEXT, size_map_status TEXT, updated_at TEXT,
            PRIMARY KEY (brand, product_key))""",
        "CREATE INDEX products_brand_status ON products (brand, status)",
        "CREATE INDEX products_brand_code ON products (brand, code)",
        "CREATE INDEX products_status_details ON products (status, details_read_at)",
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)",
    ]),
    # task #438 (epic #435 phase 3): what product_details_reader.py read on each product's own page. One row
    # per products row; read_at = the last GOOD read (a failed read only changes result / attempts /
    # last_attempt_at / last_error). JSON columns: colours [{name, code}], sizes [{label, stock, ...}],
    # photos [url], facts {...}, composition, care, attributes, raw (what the Ozon build needs).
    (2, [
        """CREATE TABLE product_details (
            brand TEXT NOT NULL, product_key TEXT NOT NULL, read_at TEXT, result TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, last_attempt_at TEXT, last_error TEXT, source_url TEXT,
            name TEXT, article_code TEXT, colours_json TEXT, sizes_json TEXT, price REAL, sale_price REAL,
            currency TEXT, photos_json TEXT, description TEXT, facts_json TEXT, composition_json TEXT,
            care_json TEXT, attributes_json TEXT, raw_json TEXT, stock_source TEXT,
            PRIMARY KEY (brand, product_key))""",
        "CREATE INDEX product_details_brand_result ON product_details (brand, result)",
    ]),
    # task #439 (epic #435 phase 4): the map status per product (product_mapping.py). size_map_detail is JSON
    # {mapped, unmapped, in_stock, stock_known, ru, ru_rules, note}; colour_map_detail the colour text that did
    # not map; price_block '' or the owner's price rule the product fails; mapped_at the last change.
    (3, [
        "ALTER TABLE products ADD COLUMN colour_map_status TEXT",
        "ALTER TABLE products ADD COLUMN category_map_detail TEXT",
        "ALTER TABLE products ADD COLUMN size_map_detail TEXT",
        "ALTER TABLE products ADD COLUMN colour_map_detail TEXT",
        "ALTER TABLE products ADD COLUMN price_block TEXT",
        "ALTER TABLE products ADD COLUMN mapped_at TEXT",
    ]),
    # task #442 (epic #435 phase 7, the weekly product check): what happened to a product and when (EVENTS),
    # written by the sync, the remap / detail reader's status recompute and the stored details; and the weekly
    # check's re-read request (the detail reader reads a product whose details are older than it first).
    (4, [
        """CREATE TABLE product_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, date TEXT NOT NULL, brand TEXT NOT NULL,
            product_key TEXT NOT NULL, code TEXT, event TEXT NOT NULL, detail TEXT)""",
        "CREATE INDEX product_events_date_event ON product_events (date, event)",
        "CREATE INDEX product_events_product ON product_events (brand, product_key)",
        "ALTER TABLE products ADD COLUMN reread_requested_at TEXT",
    ]),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]

# the columns a sync takes from the list entry (everything else belongs to the database or to later jobs)
ENTRY_COLS = ("code", "sku", "url", "name", "department", "category", "label", "ozon_type", "ozon_category_id",
              "ozon_type_id", "supported", "on_ozon", "price_try", "sizes", "offers_in_stock", "source")
ALL_COLS = ("brand", "product_key") + ENTRY_COLS + (
    "first_seen", "last_seen", "gone_at", "status", "status_reason", "details_read_at", "category_map_status",
    "size_map_status", "updated_at",
    "colour_map_status", "category_map_detail", "size_map_detail", "colour_map_detail", "price_block", "mapped_at",
    "reread_requested_at")
ORDERS = {"last_seen": "last_seen DESC, brand, product_key", "first_seen": "first_seen DESC, brand, product_key",
          "code": "brand, code, product_key", "name": "name, brand, product_key",
          "updated_at": "updated_at DESC, brand, product_key"}


def db_path(repo=None):
    return DB_PATH or os.path.join(repo or HERE, DB_FILE)


# --- small pure helpers -----------------------------------------------------------------------------------

def parse_time(value):
    """A datetime (naive local) from a datetime or an ISO string, else None. Never raises."""
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str) and value.strip():
            dt = datetime.fromisoformat(value.strip())
        else:
            return None
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    except Exception:
        return None


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _get(row, key):
    try:
        return row[key]
    except Exception:
        return None


def _text(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _int(v):
    try:
        return None if v is None or isinstance(v, bool) else int(v)
    except Exception:
        return None


def _float(v):
    try:
        f = float(v)
        return f if f == f and not isinstance(v, bool) else None
    except Exception:
        return None


def product_key(entry):
    """The row key of a list entry: H&M = the 10-digit article; M&S = the page SKU, else the url. None when
    the entry has neither (it is skipped)."""
    try:
        if entry.get("brand") == "H&M":
            return _text(entry.get("article")) or _text(entry.get("key"))
        if entry.get("brand") == "M&S":
            return _text(entry.get("sku")) or _text(entry.get("url")) or _text(entry.get("key"))
    except Exception:
        pass
    return None


def product_code(entry):
    """The product code: H&M = the 10-digit article; M&S = the T-code, and for an M&S product whose article is
    not a T-code (8 on 2026-12-20, e.g. '013') its page SKU, else its url."""
    try:
        article = _text(entry.get("article"))
        if entry.get("brand") == "M&S":
            if article and MS_TCODE_RE.match(article):
                return article
            return _text(entry.get("sku")) or _text(entry.get("url")) or _text(entry.get("key"))
        return article or _text(entry.get("key"))
    except Exception:
        return None


_TYPE_CATEGORY = None


def ozon_category_id(type_id):
    """Ozon's description category id of a type id, offline from ozon_mapping.TYPE_CATEGORY; None when it is
    not a type the job builds or the table can't be loaded (never guessed). Never raises."""
    global _TYPE_CATEGORY
    if _TYPE_CATEGORY is None:
        try:
            import ozon_mapping
            _TYPE_CATEGORY = {int(k): int(v) for k, v in ozon_mapping.TYPE_CATEGORY.items()}
        except Exception:
            _TYPE_CATEGORY = {}
    try:
        return _TYPE_CATEGORY.get(int(type_id))
    except Exception:
        return None


def entry_record(entry):
    """A list entry as the columns a sync writes, or None for an entry that is not an M&S / H&M product with
    a key. on_ozon is None when the entry doesn't say (an existing row then keeps its value). Never raises."""
    try:
        if not isinstance(entry, dict) or entry.get("brand") not in BRANDS:
            return None
        key = product_key(entry)
        if not key:
            return None
        type_id = _int(entry.get("ozon_type_id"))
        on_ozon = entry.get("on_ozon")
        return {"brand": entry["brand"], "product_key": key, "code": product_code(entry) or key,
                "sku": _text(entry.get("sku")), "url": _text(entry.get("url")), "name": _text(entry.get("name")),
                "department": _text(entry.get("department")), "category": _text(entry.get("category")),
                "label": _text(entry.get("label")), "ozon_type": _text(entry.get("ozon_type")),
                "ozon_category_id": ozon_category_id(type_id), "ozon_type_id": type_id,
                "supported": 1 if entry.get("supported") else 0,
                "on_ozon": None if on_ozon is None else (1 if on_ozon else 0),
                "price_try": _float(entry.get("price_try")), "sizes": _int(entry.get("sizes")),
                "offers_in_stock": _int(entry.get("offers")), "source": _text(entry.get("source"))}
    except Exception:
        return None


def mapping_gaps(row):
    """What keeps a row with fresh details from being ready, as short texts; [] = ready. Task #439: the
    category and the colour must be "ok", the size "ok" or "partial" (a product with some in-stock sizes mapped
    is added with those sizes), and the price inside the owner's rules (price_block, stored by the remap).
    Pure, never raises."""
    try:
        cat, size, colour = (_get(row, c) for c in ("category_map_status", "size_map_status", "colour_map_status"))
        if size is None and colour is None:     # the category alone is set at every sync, without details
            return ["mapping not worked out yet"]
        gaps = []
        if cat != "ok":
            detail = _text(_get(row, "category_map_detail"))
            gaps.append(("category not supported" if cat == "not_supported" else "category to confirm")
                        + (f" ({detail})" if detail else ""))
        if colour != "ok":
            detail = _text(_get(row, "colour_map_detail"))
            gaps.append(f'colour: "{detail}" not mapped' if detail else "colour not mapped")
        if size not in SIZE_READY:
            gaps.append(_size_gap(_get(row, "size_map_detail")))
        block = _text(_get(row, "price_block"))
        if block:
            gaps.append(f"price: {block}")
        return gaps
    except Exception as e:
        return [f"mapping not readable ({type(e).__name__})"]


def _size_gap(detail):
    try:
        d = json.loads(detail) if isinstance(detail, str) and detail else {}
        unmapped = [str(x) for x in d.get("unmapped") or []]
        if unmapped:
            more = f" +{len(unmapped) - 3} more" if len(unmapped) > 3 else ""
            return (f"size: none of {len(unmapped)} in-stock size(s) mapped "
                    f"({', '.join(unmapped[:3])}{more})")
        if d.get("note"):
            return f"size: {d['note']}"
    except Exception:
        pass
    return "size not mapped"


def reread_pending(row):
    """True while the weekly check's re-read request (reread_requested_at, task #442) waits for a good detail
    read: requested, and the details were never read or read before the request. Pure, never raises."""
    try:
        asked = parse_time(_get(row, "reread_requested_at"))
        if asked is None:
            return False
        read_at = parse_time(_get(row, "details_read_at"))
        return read_at is None or read_at < asked
    except Exception:
        return False


def compute_status(row, now=None):
    """(status, reason) of a row (dict or sqlite3.Row). Pure, never raises; the first rule that applies:
    on_ozon, gone, not_supported, needs_details, needs_mapping (mapping_gaps names what is missing), ready."""
    try:
        if _get(row, "on_ozon"):
            return "on_ozon", ON_OZON_REASON
        if _get(row, "gone_at"):
            return "gone", f"no longer on the site since {_get(row, 'gone_at')}"
        if not _get(row, "supported"):
            if _get(row, "label") is None:
                return "not_supported", "not a category the job adds"
            return "not_supported", f"{_get(row, 'department') or 'Other'} product"
        read_at = parse_time(_get(row, "details_read_at"))
        if reread_pending(row):
            return "needs_details", REREAD_REASON
        if read_at is None:
            return "needs_details", "details not read yet"
        if (parse_time(now) or datetime.now()) - read_at > timedelta(days=DETAILS_MAX_AGE_DAYS):
            return "needs_details", f"details older than {DETAILS_MAX_AGE_DAYS} days"
        gaps = mapping_gaps(row)
        if gaps:
            return "needs_mapping", "; ".join(gaps)
        return "ready", ""
    except Exception as e:
        return "needs_details", f"status not worked out ({type(e).__name__})"


def brand_of_source(url, src):
    try:
        if isinstance(src, dict) and src.get("brand") in BRANDS:
            return src["brand"]
        host = str(url).lower()
        if "marksandspencer" in host:
            return "M&S"
        if "hm.com" in host:
            return "H&M"
    except Exception:
        pass
    return None


def brand_read_complete(doc, brand):
    """True when the list read this brand completely: it has at least one source of the brand and every one
    of them is complete and not stopped. Never raises."""
    try:
        srcs = [s for u, s in (doc.get("sources") or {}).items() if brand_of_source(u, s) == brand]
        return bool(srcs) and all(isinstance(s, dict) and s.get("complete") and not s.get("stopped")
                                  for s in srcs)
    except Exception:
        return False


# --- the database -----------------------------------------------------------------------------------------

def connect(path=None, readonly=False):
    """A connection in WAL mode with a busy timeout (autocommit; writers use explicit transactions).
    readonly: query_only, nothing is created or changed, and a missing file raises FileNotFoundError."""
    path = path or db_path()
    if readonly and not os.path.isfile(path):
        raise FileNotFoundError(f"{os.path.basename(path)} missing")
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        conn.close()
        raise
    return conn


def schema_version(conn):
    """The stored schema version, 0 for a database without one."""
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone()
    if not has:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return int(row[0] or 0)


def migrate(conn):
    """Apply every migration above the stored version, in one transaction. -> error text or None. A database
    newer than this code is refused and left alone."""
    try:
        have = schema_version(conn)
        if have > SCHEMA_VERSION:
            return (f"{DB_FILE} is schema version {have}, this code knows {SCHEMA_VERSION} "
                    f"(written by newer code) - not touched")
        if have == SCHEMA_VERSION:
            return None
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            for version, statements in MIGRATIONS:
                if version <= have:
                    continue
                for sql in statements:
                    conn.execute(sql)
                conn.execute("DELETE FROM schema_version")
                conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return None
    except Exception as e:
        return f"{DB_FILE} schema not updated: {type(e).__name__}: {e}"


def _dry_run_connection(path):
    """An in-memory copy of the database (empty when there is none): a dry run never writes the file."""
    mem = sqlite3.connect(":memory:", isolation_level=None)
    mem.row_factory = sqlite3.Row
    if os.path.isfile(path):
        src = connect(path, readonly=True)
        try:
            src.backup(mem)
        finally:
            src.close()
    return mem


def _empty_result(dry_run=False):
    return {"brands": {}, "notes": [], "source_built_at": None, "saved": False, "dry_run": bool(dry_run)}


def sync_from_site_products(doc, now=None, path=None, brands=None, mark_seen=True, dry_run=False):
    """Bring the database in line with a site_products.json document. -> (result, error or None); never raises.

    brands: None = every brand with products in the doc; a list restricts the sync (site_products.build passes
    the brands it really read in that run: a brand that failed keeps its old products and its old source entry).
    mark_seen False (after a recount: no site was read) refreshes classification, on_ozon and status only:
    last_seen and gone_at of existing rows are left alone and nothing is marked gone.
    result = {brands: {brand: {rows, on_site, new, gone, reopened, changed, complete, by_status}}, notes,
    source_built_at, saved, dry_run}."""
    try:
        result, err = _sync(doc, now, path or db_path(), brands, mark_seen, dry_run)
    except Exception as e:
        return _empty_result(dry_run), f"{type(e).__name__}: {e}"
    if not err and not dry_run:
        # task #439: names, prices and the owner's price rules may have changed -> the map status again
        mapped, map_err = remap(path, brands=list(result["brands"]) or None, now=now)
        result["mapping"] = {"error": map_err} if map_err else mapped
    return result, err


def remap(path=None, brands=None, now=None, dry_run=False):
    """Task #439: the map status (category / size / colour, price rule) and the status of every product with
    stored details, and the category map status of every other product not on Ozon and not gone (from its
    name; no details or dictionaries needed), by product_mapping.remap (no site or Ozon request).
    -> (result, error); never raises."""
    try:
        import product_mapping
        return product_mapping.remap(path, brands=brands, now=now, dry_run=dry_run)
    except Exception as e:
        return {"brands": {}, "dictionaries": True, "saved": False, "dry_run": bool(dry_run), "changed": 0}, \
            f"{type(e).__name__}: {e}"


def _sync(doc, now, path, brands, mark_seen, dry_run):
    result = _empty_result(dry_run)
    if not isinstance(doc, dict) or not isinstance(doc.get("products"), list):
        return result, f"{LIST_FILE} missing or not a product list"
    now = parse_time(now) or datetime.now()
    now_s = _iso(now)
    seen = parse_time(doc.get("built_at"))
    seen_s = _iso(seen) if seen else now_s
    result["source_built_at"] = _iso(seen) if seen else None
    notes = result["notes"]

    by_brand, skipped, dupes = {b: {} for b in BRANDS}, 0, 0
    for entry in doc["products"]:
        rec = entry_record(entry)
        if rec is None:
            skipped += 1
            continue
        dupes += rec["product_key"] in by_brand[rec["brand"]]
        by_brand[rec["brand"]][rec["product_key"]] = rec
    if skipped:
        notes.append(f"{skipped:,} list entr{'y' if skipped == 1 else 'ies'} skipped (not an M&S / H&M product "
                     f"with a key)")
    if dupes:
        notes.append(f"{dupes:,} list entr{'y' if dupes == 1 else 'ies'} with a key already in the list "
                     f"(the last one kept)")
    todo = [b for b in BRANDS if (by_brand[b] if brands is None else b in brands)]

    conn = _dry_run_connection(path) if dry_run else connect(path)
    try:
        err = migrate(conn)
        if err:
            return result, err
        conn.execute("BEGIN IMMEDIATE")
        try:
            for brand in todo:
                result["brands"][brand] = _sync_brand(conn, doc, brand, by_brand[brand], now, now_s, seen_s,
                                                      mark_seen, notes)
            all_counts = _counts(conn)
            for brand in todo:
                result["brands"][brand]["by_status"] = all_counts.get(brand, {})
            stored = {"at": now_s, "source_built_at": result["source_built_at"], "mark_seen": bool(mark_seen),
                      "brands": result["brands"], "notes": notes}
            for key, value in (("last_sync_at", now_s), ("source_built_at", result["source_built_at"] or ""),
                               ("last_sync_result", json.dumps(stored, ensure_ascii=False)),
                               ("counts", json.dumps(all_counts, ensure_ascii=False))):
                conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    result["saved"] = not dry_run
    return result, None


def _sync_brand(conn, doc, brand, records, now, now_s, seen_s, mark_seen, notes):
    existing = {r["product_key"]: dict(r)
                for r in conn.execute("SELECT * FROM products WHERE brand = ?", (brand,))}
    on_site_before = sum(1 for r in existing.values() if not r["gone_at"])
    stats = {"rows": 0, "on_site": 0, "new": 0, "gone": 0, "reopened": 0, "changed": 0,
             "complete": brand_read_complete(doc, brand)}
    inserts, updates, events = [], {}, []
    first_import = not existing     # the brand's first sync: its products are not "new on the site" (no event)

    for key, rec in records.items():
        old = existing.get(key)
        if old is None:
            row = dict.fromkeys(ALL_COLS)
            row.update(rec, on_ozon=rec["on_ozon"] or 0, first_seen=seen_s, last_seen=seen_s, updated_at=now_s)
            row["status"], row["status_reason"] = compute_status(row, now)
            inserts.append(row)
            stats["new"] += 1
            if not first_import:
                events.append(event(now, brand, key, row["code"], "first_seen",
                                    {"supported": bool(row["supported"]), "label": row["label"],
                                     "category": row["category"], "status": row["status"]}))
            continue
        upd = {c: rec[c] for c in ENTRY_COLS
               if old[c] != rec[c] and not (c == "on_ozon" and rec[c] is None)}
        if mark_seen:
            if (old["last_seen"] or "") < seen_s:
                upd["last_seen"] = seen_s
            if old["gone_at"] and old["gone_at"] < seen_s:   # seen again in a newer read
                upd["gone_at"] = None
                stats["reopened"] += 1
                events.append(event(now, brand, key, rec["code"] or old["code"], "reopened",
                                    {"reason": "back_on_site", "gone_at": old["gone_at"]}))
        if upd:
            updates[key] = upd
            old.update(upd)

    if mark_seen and stats["complete"] and records:
        missing = [k for k, r in existing.items()
                   if k not in records and not r["gone_at"] and (r["last_seen"] or "") < seen_s]
        if missing and len(missing) > GONE_MAX_SHARE * on_site_before:
            notes.append(f"{brand}: {len(missing):,} of {on_site_before:,} products missing from the list - "
                         f"not marked gone (over {GONE_MAX_SHARE:.0%})")
        else:
            for k in missing:
                updates.setdefault(k, {})["gone_at"] = seen_s
                was = existing[k]
                events.append(event(now, brand, k, was["code"], "gone",
                                    {"was_status": was["status"], "was_ready": was["status"] == "ready",
                                     "on_ozon": bool(was["on_ozon"]), "supported": bool(was["supported"])}))
                existing[k]["gone_at"] = seen_s
            stats["gone"] = len(missing)

    for key, row in existing.items():
        status, reason = compute_status(row, now)
        if (row["status"], row["status_reason"]) != (status, reason):
            updates.setdefault(key, {}).update(status=status, status_reason=reason)
            ev = status_event(row, status, now)
            if ev:
                events.append(ev)

    if inserts:
        conn.executemany(
            f"INSERT INTO products ({', '.join(ALL_COLS)}) VALUES ({', '.join('?' * len(ALL_COLS))})",
            [tuple(row[c] for c in ALL_COLS) for row in inserts])
    for key, upd in updates.items():
        cols = list(upd) + ["updated_at"]
        conn.execute(f"UPDATE products SET {', '.join(c + ' = ?' for c in cols)} "
                     f"WHERE brand = ? AND product_key = ?",
                     [upd[c] for c in upd] + [now_s, brand, key])
    stats["changed"] = len(updates)
    err = write_events(conn, events)
    if err:
        notes.append(f"WARNING: {brand}: product events not recorded ({err})")
    stats["events"] = 0 if err else len(events)
    total, gone = conn.execute("SELECT COUNT(*), COUNT(gone_at) FROM products WHERE brand = ?",
                               (brand,)).fetchone()
    stats["rows"], stats["on_site"] = total, total - gone
    return stats


def _counts(conn):
    out = {}
    for brand, status, n in conn.execute("SELECT brand, status, COUNT(*) FROM products GROUP BY brand, status"):
        out.setdefault(brand, {})[status if status is not None else ""] = n
    return out


# --- events and re-read requests (task #442, epic #435 phase 7: the weekly product check) -------------------

EVENTS_TABLE = "product_events"


def event(now, brand, key, code, name, detail=None):
    """One product_events row as a dict (at = local ISO, date = its local date). Pure."""
    now = parse_time(now) or datetime.now()
    return {"at": _iso(now), "date": now.date().isoformat(), "brand": brand, "product_key": key, "code": code,
            "event": name, "detail": json.dumps(detail, ensure_ascii=False) if detail else None}


def write_events(conn, events):
    """Insert the events inside the caller's transaction. -> error text or None; never raises (a failing event
    write never breaks a sync or a detail read: the caller prints one WARNING line)."""
    try:
        events = [e for e in events or () if isinstance(e, dict)]
        if not events:
            return None
        conn.executemany(f"INSERT INTO {EVENTS_TABLE} (at, date, brand, product_key, code, event, detail) "
                         f"VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [(e["at"], e["date"], e["brand"], e["product_key"], e.get("code"), e["event"],
                           e.get("detail")) for e in events])
        return None
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def status_event(row, new_status, now):
    """became_ready / left_ready when a row's status moves into / out of ready, else None. Pure, never raises."""
    try:
        if not _get(row, "brand") or not _get(row, "product_key"):
            return None
        old = _get(row, "status")
        if old == new_status or "ready" not in (old, new_status):
            return None
        name = "became_ready" if new_status == "ready" else "left_ready"
        detail = {"from": old} if name == "became_ready" else {"to": new_status}
        return event(now, _get(row, "brand"), _get(row, "product_key"), _get(row, "code"), name, detail)
    except Exception:
        return None


def sizes_in_stock(sizes_json):
    """True when stored sizes (product_details.sizes_json) show at least one size in stock, False when every
    size has a known stock of 0 (or there is no size), None when the stock is not known (no stock values).
    Never raises."""
    try:
        sizes = json.loads(sizes_json) if isinstance(sizes_json, str) else sizes_json
        if not isinstance(sizes, list):
            return None
        known = [_float(s.get("stock")) for s in sizes if isinstance(s, dict)]
        known = [v for v in known if v is not None]
        if not sizes:
            return False
        if not known:
            return None
        return any(v > 0 for v in known)
    except Exception:
        return None


def stock_event(row, old_sizes_json, new_sizes_json, now):
    """'reopened' (reason back_in_stock) when stored details went from no size in stock to some stock, else None.
    Unknown stock on either side gives None. Pure, never raises."""
    try:
        if sizes_in_stock(old_sizes_json) is False and sizes_in_stock(new_sizes_json) is True:
            return event(now, _get(row, "brand"), _get(row, "product_key"), _get(row, "code"), "reopened",
                         {"reason": "back_in_stock"})
    except Exception:
        pass
    return None


def events_between(db, date_from, date_to):
    """product_events rows (dicts, detail parsed) whose local date is in [date_from, date_to] (YYYY-MM-DD), in
    order. db: a path, None (the repo's database) or an open connection. [] for a database without the table or
    on any problem. Never raises."""
    def fn(conn):
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (EVENTS_TABLE,)).fetchone()
        if not has:
            return []
        out = []
        cur = conn.execute(f"SELECT * FROM {EVENTS_TABLE} WHERE date >= ? AND date <= ? ORDER BY id",
                           (str(date_from), str(date_to)))
        for rec in cur.fetchall():
            d = _as_dict(cur, rec)
            try:
                d["detail"] = json.loads(d["detail"]) if d.get("detail") else {}
            except Exception:
                d["detail"] = {}
            out.append(d)
        return out
    if isinstance(db, sqlite3.Connection):
        try:
            return fn(db)
        except Exception:
            return []
    return _read(db, fn, [])


def queue_for_reread(conn, keys, now=None):
    """Ask the slow detail reader to read these products again before anything else of their category level:
    reread_requested_at = now and the status worked out again (needs_details, REREAD_REASON). Only products that
    are supported, not on Ozon and not gone; one whose earlier request still waits is left alone (so a second run
    queues nothing twice). In the caller's transaction or its own when the connection is in autocommit.
    -> ({brand: products newly queued}, error or None). Never raises."""
    out = dict.fromkeys(BRANDS, 0)
    own_tx = False
    try:
        now_s = _iso(parse_time(now) or datetime.now())
        cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
        if "reread_requested_at" not in cols:
            return out, "product database without re-read requests (schema older than version 4)"
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            own_tx = True
        events = []
        for brand, key in keys or ():
            cur = conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?", (brand, key))
            row = _as_dict(cur, cur.fetchone())
            if row is None or row.get("on_ozon") or row.get("gone_at") or not row.get("supported"):
                continue
            if reread_pending(row):
                continue
            row["reread_requested_at"] = now_s
            status, reason = compute_status(row, now_s)
            ev = status_event(row, status, now_s)
            if ev:
                events.append(ev)
            conn.execute("UPDATE products SET reread_requested_at = ?, status = ?, status_reason = ?, updated_at = ? "
                         "WHERE brand = ? AND product_key = ?", (now_s, status, reason, now_s, brand, key))
            out[brand] = out.get(brand, 0) + 1
        err = write_events(conn, events)
        if own_tx:
            conn.execute("COMMIT")
        return out, (f"product events not recorded: {err}" if err else None)
    except Exception as e:
        if own_tx:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        return dict.fromkeys(BRANDS, 0), f"{type(e).__name__}: {e}"


def summary_line(result):
    """'Product database: M&S N products (+a new, -b gone), H&M M products (+c, -d); saved product_db.sqlite'.
    N = the brand's products on the site (rows not gone). Never raises."""
    try:
        parts = []
        for i, brand in enumerate(BRANDS):
            s = (result.get("brands") or {}).get(brand)
            if not s:
                parts.append(f"{brand} not synced")
            elif i == 0:
                parts.append(f"{brand} {s['on_site']:,} products (+{s['new']:,} new, -{s['gone']:,} gone)")
            else:
                parts.append(f"{brand} {s['on_site']:,} products (+{s['new']:,}, -{s['gone']:,})")
        tail = f"saved {DB_FILE}" if result.get("saved") else "dry run, nothing saved"
        return f"Product database: {', '.join(parts)}; {tail}"
    except Exception as e:
        return f"Product database: summary not available ({type(e).__name__})"


# --- read-only queries (for the app and later jobs) --------------------------------------------------------

def _read(path, fn, default):
    try:
        conn = connect(path or db_path(), readonly=True)
    except Exception:
        return default
    try:
        return fn(conn)
    except Exception:
        return default
    finally:
        conn.close()


def counts(path=None):
    """{brand: {status: rows}}; {} for a missing / unreadable database."""
    return _read(path, _counts, {})


def meta(path=None):
    """The meta table as a dict (last_sync_at, source_built_at as text; last_sync_result, counts parsed);
    {} for a missing / unreadable database."""
    def fn(conn):
        out = {}
        for key, value in conn.execute("SELECT key, value FROM meta"):
            if key in ("last_sync_result", "counts", "mapping"):
                try:
                    value = json.loads(value)
                except Exception:
                    value = None
            out[key] = value
        return out
    return _read(path, fn, {})


def rows(brand=None, status=None, department=None, category=None, code=None, search=None, limit=None,
         offset=0, order="last_seen", path=None):
    """Rows as dicts, filtered; search looks in code, product_key and name. [] on any problem."""
    where, args = [], []
    for col, value in (("brand", brand), ("status", status), ("department", department),
                       ("category", category), ("code", code)):
        if value is not None:
            where.append(f"{col} = ?")
            args.append(value)
    if search:
        like = f"%{str(search).strip()}%"
        where.append("(code LIKE ? OR product_key LIKE ? OR name LIKE ?)")
        args += [like, like, like]
    sql = "SELECT * FROM products"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + ORDERS.get(order, ORDERS["last_seen"])
    try:
        sql += f" LIMIT {int(limit) if limit is not None else -1} OFFSET {max(0, int(offset or 0))}"
    except Exception:
        return []
    return _read(path, lambda conn: [dict(r) for r in conn.execute(sql, args)], [])


def due_for_details(brand=None, now=None, limit=None, max_age_days=DETAILS_MAX_AGE_DAYS, path=None):
    """The products whose details a later job should read: supported, not on Ozon, not gone, details never
    read or older than max_age_days; never-read first, then the oldest read, then the oldest first_seen.
    [] on any problem."""
    try:
        cutoff = _iso((parse_time(now) or datetime.now()) - timedelta(days=max_age_days))
        sql = ("SELECT * FROM products WHERE supported = 1 AND on_ozon = 0 AND gone_at IS NULL "
               "AND (details_read_at IS NULL OR details_read_at < ?)")
        args = [cutoff]
        if brand is not None:
            sql += " AND brand = ?"
            args.append(brand)
        sql += (" ORDER BY details_read_at IS NOT NULL, details_read_at, first_seen, brand, product_key "
                f"LIMIT {int(limit) if limit is not None else -1}")
    except Exception:
        return []
    return _read(path, lambda conn: [dict(r) for r in conn.execute(sql, args)], [])


# --- the app's Product DB tab (task #437): pure, Tk-free, read-only helpers that never raise -----------------

VIEW_STALE_HOURS = 26
VIEW_READ_TIMEOUT_S = 5
NO_DB_TEXT = "No product database yet"
UNREADABLE_DB_TEXT = f"{DB_FILE} is unreadable"
DASH = "—"
MAP_OK = "ok"                  # the category / colour map status compute_status accepts as mapped
SIZE_MAPPED = SIZE_READY       # sizes: "partial" counts too (task #439: the product is added with the sizes that map)
ON_OZON_MAP = "on Ozon"         # map columns of a product already on Ozon (never mapped here; not a dash)
MAP_EMPTY = "empty"            # the map-status filter's choice for "not processed yet"
ALL = "All"
STATUS_LABELS = {"on_ozon": "On Ozon", "ready": "Ready", "needs_details": "Needs details",
                 "needs_mapping": "Needs mapping", "not_supported": "Not supported", "gone": "Gone"}
# the progress card's bars, in display order: (key, title)
PROGRESS_BARS = (("codes_found", "Unique products"), ("details_read", "Details read"),
                 ("category_mapped", "Category mapped"), ("sizes_mapped", "Sizes mapped"),
                 ("ready_to_push", "Ready to push"), ("on_ozon", "On Ozon"))
ON_OZON_NOTE = ("On Ozon is counted per colour (owner 2026-12-22): a new colour of a product that is already on "
                "Ozon is not on Ozon and is added like a new product.")
PROGRESS_NOTE = ("% of: unique products, category mapped and on Ozon = the brand's products on the site (gone left "
                 "out; category mapped counts the not-supported categories as not mapped); details read and sizes "
                 "mapped = the products in supported categories, with those already on Ozon counted as done "
                 "(sizes: at least one in-stock size maps); ready to push = the products the job can add that "
                 "are not on Ozon yet. " + ON_OZON_NOTE)
DB_SORTS = (("Code", "code"), ("Name", "name"), ("Status", "status"), ("Price", "price"),
            ("Last details read", "details"))
_VIEW_COLS = ("brand", "product_key", "code", "url", "name", "department", "category", "price_try", "gone_at",
              "status", "details_read_at", "category_map_status", "size_map_status")
_VIEW_MORE_COLS = ("colour_map_status",)   # task #439; a database from before that migration has none (dashes)
_STATUS_ORDER = {s: i for i, s in enumerate(STATUSES)}


def open_readonly(path=None):
    """A read-only connection for the app (SQLite URI mode=ro: this connection can't write, and a WAL
    database never makes a reader wait for a job's write). Never immutable=1: jobs write to the file. A missing
    file is never created: None. None on any problem; never raises."""
    try:
        path = path or db_path()
        if not os.path.isfile(path):
            return None
        from pathlib import Path
        return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=VIEW_READ_TIMEOUT_S)
    except Exception:
        return None


def _fold(text):
    """Lower case for the search, Turkish dotted / dotless i folded to i."""
    return str(text).replace("İ", "i").replace("ı", "i").lower()


_SORT_LETTERS = str.maketrans("çğöşü", "cgosu")


def _name_key(text):
    """Sort key of a name: Turkish letters next to their plain ones (ç with c), not after z."""
    return _fold(text).translate(_SORT_LETTERS)


def _link_text(url):
    try:
        tail = str(url).split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        return (tail[:47] + "...") if len(tail) > 50 else (tail or DASH)
    except Exception:
        return DASH


def _view_row(rec):
    brand, key, code, url, name, department, category, price, gone_at, status, read_at, cat_map, size_map = rec[:13]
    colour_map = _text(rec[13]) if len(rec) > 13 else None
    price = _float(price)
    read = parse_time(read_at)
    cat_map, size_map = _text(cat_map), _text(size_map)
    # a product on Ozon is never mapped here (it was added by the old path): say so instead of a dash (owner 12-21)
    shown = (lambda v: v or ON_OZON_MAP) if status == "on_ozon" else (lambda v: v or DASH)
    code = _text(code) or _text(key) or ""
    name = _text(name) or ""
    return {"key": f"{brand}:{key}", "brand": brand, "code": code, "name": name or DASH,
            "category": _text(category) or DASH, "department": _text(department) or "",
            "status": STATUS_LABELS.get(status, str(status) if status else DASH), "status_key": status,
            "category_map": shown(cat_map), "size_map": shown(size_map),
            "colour_map": shown(colour_map),
            "category_map_key": cat_map, "size_map_key": size_map, "colour_map_key": colour_map,
            "price": f"₺{price:,.2f}" if price is not None else DASH, "price_value": price,
            "details_read": f"{read:%Y-%m-%d %H:%M}" if read else (_text(read_at) or DASH),
            "details_at": _text(read_at) or "", "gone_at": _text(gone_at),
            "link": _link_text(url) if url else DASH, "url": _text(url),
            "search": _fold(f"{code} {name} {key}")}


def load_view(path=None):
    """The database as the Product DB tab's snapshot, read through open_readonly and closed again:
    {status 'ok' | 'missing' | 'unreadable', error, path, synced_at, source_built_at, rows [display row]}.
    A display row has the table's texts (brand, code, name, category, status, category_map, size_map, colour_map, price,
    details_read, link; an empty value is a dash) plus key, url and the raw values the filters use. This is
    the `db` argument of progress_summary / db_rows / filter_options / db_asof. Never raises."""
    snap = {"status": "missing", "error": None, "path": None, "synced_at": None, "source_built_at": None,
            "rows": []}
    try:
        path = path or db_path()
        snap["path"] = str(path)
        if not os.path.isfile(path):
            return snap
        conn = open_readonly(path)
        if conn is None:
            snap.update(status="unreadable", error="could not be opened")
            return snap
        try:
            have = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
            cols = _VIEW_COLS + tuple(c for c in _VIEW_MORE_COLS if c in have)
            recs = conn.execute(f"SELECT {', '.join(cols)} FROM products").fetchall()
            try:
                m = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            except Exception:
                m = {}
        finally:
            conn.close()
        snap["rows"] = [_view_row(r) for r in recs]
        snap["synced_at"] = _text(m.get("last_sync_at"))
        snap["source_built_at"] = _text(m.get("source_built_at"))
        snap["status"] = "ok"
    except Exception as e:
        snap.update(status="unreadable", error=f"{type(e).__name__}: {e}", rows=[])
    return snap


def _view_rows(db):
    try:
        rows_ = db.get("rows") if isinstance(db, dict) and db.get("status") == "ok" else None
        return [r for r in rows_ if isinstance(r, dict)] if isinstance(rows_, list) else []
    except Exception:
        return []


def _bar(n, of):
    pct = None if not of else max(0.0, min(100.0, 100.0 * n / of))
    return {"n": n, "of": of, "pct": pct}


def _progress_entry(by_status, cat_ok, size_ok, codes):
    g = lambda s: by_status.get(s, 0)   # noqa: E731
    site = sum(n for s, n in by_status.items() if s != "gone")
    to_add = g("ready") + g("needs_details") + g("needs_mapping")     # supported, not on Ozon yet
    supported = g("on_ozon") + to_add
    return {"codes_found": _bar(site, site),
            "details_read": _bar(g("on_ozon") + g("ready") + g("needs_mapping"), supported),
            "category_mapped": _bar(g("on_ozon") + cat_ok, site),   # owner 12-21: not-supported = not mapped
            "sizes_mapped": _bar(g("on_ozon") + size_ok, supported),
            "ready_to_push": _bar(g("ready"), to_add),
            "on_ozon": _bar(g("on_ozon"), site),
            "gone": g("gone"), "codes": codes}


def progress_summary(db):
    """The progress card's numbers: {brands: {'M&S': entry, 'H&M': entry}, total: entry, gone: {brand: n}}.
    entry = the six PROGRESS_BARS keys, each {n, of, pct} (pct 0-100, None when `of` is 0), plus `gone` (rows
    no longer on the site, left out of every bar) and `codes` (distinct product codes on the site: one M&S
    T-code can have several colour pages).

    With site = rows not gone and supported = site rows the job can add (status on_ozon, ready, needs_details
    or needs_mapping; not_supported left out):
      codes_found      n = of = site
      details_read     n = on Ozon + details read and fresh (status ready or needs_mapping); of = supported
      category_mapped  n = on Ozon + not on Ozon with category_map_status "ok";              of = site
                       (owner 2026-12-21: a not-supported category is not mapped, so it counts against the bar)
      sizes_mapped     n = on Ozon + not on Ozon with size_map_status "ok" or "partial"      of = supported
                       (task #439: at least one in-stock size maps, so the product can be added)
      ready_to_push    n = status ready;  of = supported and not on Ozon (ready + needs_details + needs_mapping)
      on_ozon          n = status on_ozon; of = site
    A product already on Ozon counts as done for details and mapping, so a finished database reads 100% on
    details, sizes and ready, and 100% on category once no category is left unsupported. Total = both brands summed, then the percentages. Never raises."""
    data = {b: {"by": {}, "cat": 0, "size": 0, "codes": set()} for b in BRANDS}
    try:
        for r in _view_rows(db):
            d = data.get(r.get("brand"))
            if d is None:
                continue
            status = r.get("status_key")
            d["by"][status] = d["by"].get(status, 0) + 1
            if status in ("ready", "needs_details", "needs_mapping"):
                d["cat"] += r.get("category_map_key") == MAP_OK
                d["size"] += r.get("size_map_key") in SIZE_MAPPED
            if status != "gone":
                d["codes"].add(r.get("code"))
    except Exception:
        data = {b: {"by": {}, "cat": 0, "size": 0, "codes": set()} for b in BRANDS}
    brands = {b: _progress_entry(d["by"], d["cat"], d["size"], len(d["codes"])) for b, d in data.items()}
    total_by = {}
    for d in data.values():
        for s, n in d["by"].items():
            total_by[s] = total_by.get(s, 0) + n
    total = _progress_entry(total_by, sum(d["cat"] for d in data.values()),
                            sum(d["size"] for d in data.values()), sum(len(d["codes"]) for d in data.values()))
    return {"brands": brands, "total": total, "gone": {b: e["gone"] for b, e in brands.items()}}


def progress_text(bar):
    """A bar's text: '7,399 · 100%', '1,204 of 5,100 · 24%', or a dash when there is nothing to count (`of` 0
    or not a bar). A share above 0 and under 1% reads '<1%'; under 100% never rounds up to 100%. Never raises."""
    try:
        n, of, pct = int(bar["n"]), int(bar["of"]), bar["pct"]
        if not of or pct is None:
            return DASH
        pct = max(0.0, min(100.0, float(pct)))
        share = "<1%" if 0 < pct < 1 else f"{int(pct)}%"
        return f"{n:,} · {share}" if n == of else f"{n:,} of {of:,} · {share}"
    except Exception:
        return DASH


def _sort_name(sort):
    names = {key for _label, key in DB_SORTS}
    return sort if sort in names else dict(DB_SORTS).get(sort, "code")


def _wanted(filters, name):
    try:
        value = (filters or {}).get(name)
    except Exception:
        return None
    if value is None or not str(value).strip() or str(value).strip() == ALL:
        return None
    return str(value).strip()


def db_rows(db, filters=None, search="", sort="code"):
    """The table's rows (load_view's display rows; do not change them), filtered and sorted.
    filters = {brand, status, category, map_status}; 'All' / None / missing = no filter. status takes the label
    ('Needs details') or the key; map_status matches ANY of the category / size / colour map columns, 'empty' =
    category or size map not filled yet. search: case-insensitive, every word must be in code / name / page key.
    sort (label or key of DB_SORTS): code, name, status, price (lowest first, none last), details (newest
    first, never read last). Gone products are included (filter them with status Gone). [] on any problem."""
    try:
        out = _view_rows(db)
        brand, status = _wanted(filters, "brand"), _wanted(filters, "status")
        category, map_status = _wanted(filters, "category"), _wanted(filters, "map_status")
        if brand:
            out = [r for r in out if r["brand"] == brand]
        if status:
            out = [r for r in out if status in (r["status"], r["status_key"])]
        if category:
            out = [r for r in out if r["category"] == category]
        if map_status == MAP_EMPTY:
            out = [r for r in out if not r["category_map_key"] or not r["size_map_key"]]
        elif map_status:
            out = [r for r in out if map_status in (r["category_map_key"], r["size_map_key"],
                                                    r.get("colour_map_key"))]
        words = _fold(search or "").split()
        for w in words:
            out = [r for r in out if w in r["search"]]
        sort = _sort_name(sort)
        base = lambda r: (r["brand"], r["code"], r["key"])   # noqa: E731
        if sort == "name":
            out.sort(key=lambda r: (_name_key(r["name"]),) + base(r))
        elif sort == "status":
            out.sort(key=lambda r: (_STATUS_ORDER.get(r["status_key"], 99),) + base(r))
        elif sort == "price":
            out.sort(key=lambda r: (r["price_value"] is None, r["price_value"] or 0.0) + base(r))
        elif sort == "details":
            out.sort(key=base)
            out.sort(key=lambda r: r["details_at"], reverse=True)   # stable: newest first, never read last
        else:
            out.sort(key=base)
        return out
    except Exception:
        return []


def filter_options(db):
    """The comboboxes' choices: {brand, status, category, map_status}, each starting with 'All'. Categories and
    map statuses are the ones in the database (sorted); map_status always offers 'empty'. Never raises."""
    opts = {"brand": [ALL] + list(BRANDS), "status": [ALL] + [STATUS_LABELS[s] for s in STATUSES],
            "category": [ALL], "map_status": [ALL, MAP_EMPTY]}
    try:
        rows_ = _view_rows(db)
        opts["category"] += sorted({r["category"] for r in rows_ if r["category"] != DASH}, key=_name_key)
        maps = {v for r in rows_ for v in (r["category_map_key"], r["size_map_key"], r.get("colour_map_key"))
                if v and v != MAP_EMPTY}
        opts["map_status"] += sorted(maps)
    except Exception:
        pass
    return opts


def db_asof(db, now=None):
    """(text, stale) for the tab's header: 'database as of 2026-12-20 00:41', with ' (older than 26h)' and
    stale True past VIEW_STALE_HOURS or without a readable last sync; no database -> ('No product database
    yet', True); unreadable -> ('product_db.sqlite is unreadable', True). Never raises."""
    try:
        if not isinstance(db, dict) or db.get("status") in (None, "missing"):
            return NO_DB_TEXT, True
        if db.get("status") != "ok":
            return UNREADABLE_DB_TEXT, True
        synced = parse_time(db.get("synced_at"))
        if synced is None:
            return "database as of ? (no sync recorded)", True
        text = f"database as of {synced:%Y-%m-%d %H:%M}"
        if ((parse_time(now) or datetime.now()) - synced).total_seconds() > VIEW_STALE_HOURS * 3600:
            return f"{text} (older than {VIEW_STALE_HOURS}h)", True
        return text, False
    except Exception:
        return NO_DB_TEXT, True


def count_text(shown, total):
    """'1,204 of 21,975 products'. Never raises."""
    try:
        return f"{int(shown):,} of {int(total):,} products"
    except Exception:
        return ""


# --- the plan's feed (task #440, epic #435 phase 5): read-only, never raise -------------------------------------

# --- the new products job (task #441, epic #435 phase 6) ---------------------------------------------------

def _as_dict(cur, rec):
    return None if rec is None else {d[0]: v for d, v in zip(cur.description, rec)}


def product_with_details(conn, brand, key):
    """(products row, product_details row) of one product as plain dicts, each None when there is none. conn:
    any open connection (connect() or open_readonly()). Never raises."""
    try:
        cur = conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?", (brand, key))
        row = _as_dict(cur, cur.fetchone())
        cur = conn.execute("SELECT * FROM product_details WHERE brand = ? AND product_key = ?", (brand, key))
        return row, _as_dict(cur, cur.fetchone())
    except Exception:
        return None, None


def mark_not_ready(conn, brand, key, reason, now=None):
    """The new products job found a ready product sold out / without a mappable size / outside the price rules
    at refresh time: if its status is still 'ready' (the map columns are only worked out again when Ozon's
    dictionaries are cached) it becomes needs_mapping with the reason, so no later night picks it. The next
    detail read or remap works the real status out. -> True when a row changed. Never raises."""
    try:
        now_s = _iso(parse_time(now) or datetime.now())
        cur = conn.execute("UPDATE products SET status = 'needs_mapping', status_reason = ?, updated_at = ? "
                           "WHERE brand = ? AND product_key = ? AND status = 'ready'",
                           (str(reason)[:200], now_s, brand, key))
        conn.commit()
        return cur.rowcount > 0
    except Exception:
        return False


def mark_on_ozon(keys, now=None, path=None):
    """The new products job, after Ozon imported its offers: each (brand, product_key) gets on_ozon 1 and its
    status worked out again (on_ozon), in one transaction, so the next night's plan does not pick it before the
    next list sync says the same. -> (rows changed, error text or None). Never raises; a missing database is
    not created."""
    conn = None
    try:
        keys = [(str(b), str(k)) for b, k in keys or () if b and k]
        if not keys:
            return 0, None
        path = path or db_path()
        if not os.path.isfile(path):
            return 0, f"{os.path.basename(str(path))} missing"
        conn = connect(path)
        now_s = _iso(parse_time(now) or datetime.now())
        changed = 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            for brand, key in keys:
                cur = conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?", (brand, key))
                row = _as_dict(cur, cur.fetchone())
                if row is None or row.get("on_ozon"):
                    continue
                row["on_ozon"] = 1
                status, reason = compute_status(row, now_s)
                conn.execute("UPDATE products SET on_ozon = 1, status = ?, status_reason = ?, updated_at = ? "
                             "WHERE brand = ? AND product_key = ?", (status, reason, now_s, brand, key))
                changed += 1
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return changed, None
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


PLAN_MAX_AGE_HOURS = 30        # the ONE freshness rule of a plan made from the database (usable_for_plan)
PLAN_STATUSES = ("ready", "needs_details", "needs_mapping")   # supported, not on Ozon, not gone


def _plan_offers(size_detail):
    """The offers a ready product gives: its in-stock sizes the build can map (size_map_detail "mapped")."""
    try:
        d = json.loads(size_detail) if isinstance(size_detail, str) and size_detail else {}
        mapped = d.get("mapped")
        return len(mapped) if isinstance(mapped, list) else 0
    except Exception:
        return 0


def _plan_cost(price, sale, listed):
    """The product's cost in TRY: the page's current price (the lower of price / sale price), else the list's."""
    known = [v for v in (_float(price), _float(sale)) if v is not None and v > 0]
    if known:
        return min(known)
    listed = _float(listed)
    return listed if listed is not None and listed > 0 else None


def _plan_read(db):
    """(state 'ok' | 'missing' | 'unreadable', error, last_sync text, rows). db: a path, None (the repo's
    database) or an open sqlite3 connection (left open). The only code that knows the schema."""
    own = None
    try:
        if isinstance(db, sqlite3.Connection):
            conn = db
        else:
            path = db or db_path()
            if not os.path.isfile(path):
                return "missing", f"{os.path.basename(str(path))} missing", None, []
            conn = own = open_readonly(path)
            if conn is None:
                return "unreadable", "could not be opened", None, []
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
        if "products" not in tables or "size_map_detail" not in cols:
            return "unreadable", "not a product database with map statuses", None, []
        details = "product_details" in tables
        marks = ", ".join("?" * len(PLAN_STATUSES))
        sql = ("SELECT p.brand, p.product_key, p.code, p.label, p.status, p.name, p.url, p.price_try, "
               "p.size_map_detail, " + ("d.price, d.sale_price" if details else "NULL, NULL")
               + " FROM products p "
               + ("LEFT JOIN product_details d ON d.brand = p.brand AND d.product_key = p.product_key "
                  if details else "")
               + f"WHERE p.status IN ({marks}) AND p.label IS NOT NULL ORDER BY p.rowid")
        out = []
        for brand, key, code, label, status, name, url, listed, size_detail, price, sale in conn.execute(
                sql, PLAN_STATUSES):
            ready = status == "ready"
            out.append({"brand": brand, "label": label, "key": f"{brand}/{label}", "status": status,
                        "offers": _plan_offers(size_detail) if ready else 0,
                        "cost_try": _plan_cost(price, sale, listed) if ready else _float(listed),
                        "name": _text(name) or "", "url": _text(url), "article": _text(code) or _text(key),
                        "product_key": _text(key)})
        try:
            synced = dict(conn.execute("SELECT key, value FROM meta").fetchall()).get("last_sync_at")
        except Exception:
            synced = None
        return "ok", None, _text(synced), out
    except Exception as e:
        return "unreadable", f"{type(e).__name__}: {e}", None, []
    finally:
        if own is not None:
            try:
                own.close()
            except Exception:
                pass


def plan_rows(db=None):
    """Every product the job could add, for the plan (product_rules.db_candidates / db_plan): the rows with
    status ready / needs_details / needs_mapping as plain dicts {brand, label, key ('<brand>/<label>', the
    plan key; an H&M men's label is already 'Men <label>'), status, offers (a ready product's in-stock sizes
    the build can map; 0 while it waits), cost_try, name, url, article, product_key}, in the database's own
    order (the order the list gave them). db: a path, None (the repo's database) or an open connection. The
    database is opened read-only and never created. [] for a missing / unreadable database. Never raises."""
    return _plan_read(db)[3]


def _plan_usable(state, error, last_sync, rows, now=None):
    ready = [r for r in rows if r.get("status") == "ready" and (r.get("offers") or 0) > 0]
    info = {"last_sync": last_sync, "ready_products": len(ready),
            "ready_offers": sum(r["offers"] for r in ready)}
    if state == "missing":
        return False, "no product database yet", info
    if state != "ok":
        return False, f"product database unreadable: {error}" if error else "product database unreadable", info
    synced = parse_time(last_sync)
    if synced is None:
        return False, "product database has no sync time", info
    age_h = ((parse_time(now) or datetime.now()) - synced).total_seconds() / 3600
    if age_h > PLAN_MAX_AGE_HOURS:
        return False, (f"product database last synced {synced:%Y-%m-%d %H:%M}, older than "
                       f"{PLAN_MAX_AGE_HOURS} h"), info
    if not ready:
        return False, "no product is ready in the database yet", info
    return True, "", info


def usable_for_plan(db=None, now=None):
    """May a plan be made from the database now? -> (ok, reason, info {last_sync, ready_products,
    ready_offers}). False with a plain reason when the file is missing, unreadable (locked, corrupt, not a
    product database), its last sync is unreadable or older than PLAN_MAX_AGE_HOURS (30; exactly 30 h is still
    ok), or no product is ready with an offer. THE freshness rule of a database plan: the app's New Product
    Adding tab and the new-products-db-plan check use it, and so must the job (epic #435 phase 6). Read-only,
    never raises."""
    try:
        return _plan_usable(*_plan_read(db), now=now)
    except Exception as e:
        return False, f"product database unreadable: {type(e).__name__}", {
            "last_sync": None, "ready_products": 0, "ready_offers": 0}


def load_plan(db=None, now=None):
    """usable_for_plan and plan_rows from ONE read (the app's worker thread): {ok, reason, info, rows}; rows
    is [] when the database is not usable. Never raises."""
    try:
        state, error, last_sync, rows_ = _plan_read(db)
        ok, reason, info = _plan_usable(state, error, last_sync, rows_, now=now)
        return {"ok": ok, "reason": reason, "info": info, "rows": rows_ if ok else []}
    except Exception as e:
        return {"ok": False, "reason": f"product database unreadable: {type(e).__name__}",
                "info": {"last_sync": None, "ready_products": 0, "ready_offers": 0}, "rows": []}


# --- CLI --------------------------------------------------------------------------------------------------

def load_list(repo=None):
    """site_products.json of the folder, or None (missing / broken). Never raises."""
    try:
        with open(os.path.join(repo or HERE, LIST_FILE), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def summary_lines(path=None):
    """The --summary text: last sync, the list's time and one line per brand with its statuses."""
    path = path or db_path()
    if not os.path.isfile(path):
        return [f"{os.path.basename(path)} missing: run python product_db.py"]
    m, by = meta(path), counts(path)
    lines = [f"Last sync {m.get('last_sync_at') or 'never'} (list built {m.get('source_built_at') or '?'})"]
    for brand in BRANDS:
        lines.append(brand_line(brand, by.get(brand) or {}))
    return lines


def brand_line(brand, by_status):
    total = sum(by_status.values())
    known = [f"{s} {by_status.get(s, 0):,}" for s in STATUSES]
    other = [f"{s or '(none)'} {n:,}" for s, n in sorted(by_status.items()) if s not in STATUSES]
    return f"{brand}: {total:,} products - " + ", ".join(known + other)


def main(argv=None):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Product database: every M&S and H&M product of the local "
                                             "product list with a status (task #436).")
    ap.add_argument("--summary", action="store_true", help="print the counts per brand and status (no write)")
    ap.add_argument("--dry-run", action="store_true", help="work out the import (or the remap), write nothing")
    ap.add_argument("--remap", action="store_true",
                    help="map status of every product with stored details (task #439; no site / Ozon request)")
    ap.add_argument("--worklist", action="store_true",
                    help="print the unmapped sizes / categories / colours grouped by pattern (no write)")
    ap.add_argument("--repo", default=HERE, help="the folder with site_products.json")
    ap.add_argument("--db", metavar="PATH", help="the database file (default: product_db.sqlite in the repo)")
    a = ap.parse_args(argv)
    path = a.db or db_path(a.repo)
    if a.summary:
        for line in summary_lines(path):
            print(line)
        return 0 if os.path.isfile(path) else 1
    if a.worklist or a.remap:
        import product_mapping
        if a.worklist:
            for line in product_mapping.worklist_lines(product_mapping.mapping_worklist(path)):
                print(line)
            return 0 if os.path.isfile(path) else 1
        result, err = remap(path, now=datetime.now(), dry_run=a.dry_run)
        if err:
            print(f"Product mapping not updated: {err}")
            return 1
        for brand in BRANDS:
            s = result["brands"].get(brand)
            if s:
                print(f"{brand}: {s['with_details']:,} products with stored details, {s['changed']:,} changed; "
                      + ", ".join(f"{k} {v:,}" for k, v in sorted(s["by_status"].items()))
                      + f"; category status of {s.get('category_rows', 0):,} other product(s), "
                        f"{s.get('category_changed', 0):,} changed")
        print(product_mapping.remap_line(result))
        return 0 if result.get("dictionaries", True) else 1
    doc = load_list(a.repo)
    if doc is None:
        print(f"Product database not updated: {LIST_FILE} missing or unreadable")
        return 1
    result, err = sync_from_site_products(doc, datetime.now(), path=path, dry_run=a.dry_run)
    if err:
        print(f"Product database not updated: {err}")
        return 1
    print(f"List built {result['source_built_at'] or '?'}")
    for brand in BRANDS:
        s = result["brands"].get(brand)
        if not s:
            print(f"{brand}: no products in the list - not synced")
            continue
        print(f"{brand}: {s['rows']:,} rows, {s['new']:,} new, {s['gone']:,} gone, {s['reopened']:,} seen again, "
              f"source read complete: {'yes' if s['complete'] else 'no'}; "
              + ", ".join(f"{k} {v:,}" for k, v in sorted(s["by_status"].items())))
    for note in result["notes"]:
        print(note)
    mapping = result.get("mapping")
    if isinstance(mapping, dict) and (mapping.get("brands") or not mapping.get("dictionaries", True)
                                      or mapping.get("error")):
        import product_mapping
        print(f"Product mapping not updated: {mapping['error']}" if mapping.get("error")
              else product_mapping.remap_line(mapping))
    print(summary_line(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
