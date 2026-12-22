"""
Read-only "daily tasks" status for the UI (task #54).

Gathers three things:
  (a) Windows Task Scheduler entries for this pipeline -- found by name marker
      (TASK_NAME_MARKERS, e.g. 'MandsOzon*' and the 'OzonSales_*' tasks behind
      the run_*.bat price/stock/H&M stock launchers), never a hard-coded list.
      Only ever QUERIES the scheduler (SCHTASKS_ARGS); this module never
      creates, changes, runs or ends a task.
  (b) daily_run_status.json (written by daily_run.write_run_status) and
      whether it is from today (local date, same as daily_run.TODAY).
  (c) Optional per-job last-run files that already exist
      (hm_stock_last_run.json, catalog_status.json 'runs').
  (d) Per-task metrics from the LAST valid JSON line of each run-history file
      (load_task_metrics; blank/corrupt lines are skipped, missing files give
      no entry and no error; price_history.jsonl is never read):
        'ms_stock'  <- stock_update_history.jsonl (refresh_live_stock.py)
        'hm_stock'  <- hm_stock_update_history.jsonl (H&M stock update)
        'hm_rolling' <- hm_rolling_stock_history.jsonl (task #401, the H&M stock
                       check every 30 min): TODAY's lines (local date) summed:
                       urls_checked = category + product pages read,
                       sku_stock_checked = offers decided, sku_stock_updated =
                       stock_changed; runs / skipped / apply of the day; examples
                       from the newest line that has them.
        'price'     <- price_refresh_history.jsonl (refresh_prices.py) merged
                       with price_update_history.jsonl (daily_price_update.py);
                       each half keeps its own refresh_/update_ date and
                       finished_at.
        'fix_errors' <- product_error_fixes_history.jsonl (fix_product_errors.py,
                       task #241): date (the line's 'date', else 'at' as a local
                       date), finished_at ('at'), apply, not_for_sale,
                       with_errors, old_errors, archived, archived_old,
                       archive_fbo_pending, archive_failed, imported,
                       import_failed, reported. Lines from before task #240 have
                       no with_errors / reported: they are summed from 'counts'
                       (with_errors = every '<action>:<codes>' count whose codes
                       aren't 'stuck_no_error'; reported = the 'report:*'
                       counts); archived_old stays None.
        'oysho'     <- oysho_history.jsonl (oysho_daily.py, the nightly 00:30
                       Oysho run, task #460): the last valid line: date (the
                       line's 'date', else the local date of finished_at / at),
                       finished_at, apply, error, catalogue_colours /
                       catalogue_products / catalogue_complete /
                       catalogue_error, stock_live / stock_decided /
                       stock_changed / stock_pushed / stock_note, and
                       new_candidates / new_sent / new_created (imported) /
                       new_not_imported / new_stock_pushed.
      Every entry carries all of TASK_METRIC_FIELDS (None = not applicable or
      unknown, e.g. old records without the newer keys -- never 0).
      TASK_METRIC_KEYS maps a scheduled task's short name (case-insensitive)
      to its metrics key; see metric_key_for_task().

Public API: collect_status(now=None) -> dict (incl. 'task_metrics'). Never
raises; problems are put into the result as error strings. CLI:
`python task_status.py` prints tables.
"""
import csv
import io
import json
import locale
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

REPO_DIR = Path(__file__).resolve().parent
RUN_STATUS_NAME = "daily_run_status.json"
HM_LAST_RUN_NAME = "hm_stock_last_run.json"
CATALOG_STATUS_NAME = "catalog_status.json"
RUN_STATUS_FILE = REPO_DIR / RUN_STATUS_NAME
HM_LAST_RUN_FILE = REPO_DIR / HM_LAST_RUN_NAME
CATALOG_STATUS_FILE = REPO_DIR / CATALOG_STATUS_NAME
MS_STOCK_HISTORY_NAME = "stock_update_history.jsonl"
HM_STOCK_HISTORY_NAME = "hm_stock_update_history.jsonl"
PRICE_REFRESH_HISTORY_NAME = "price_refresh_history.jsonl"
PRICE_UPDATE_HISTORY_NAME = "price_update_history.jsonl"
FIX_ERRORS_HISTORY_NAME = "product_error_fixes_history.jsonl"
HM_ROLLING_HISTORY_NAME = "hm_rolling_stock_history.jsonl"
OYSHO_HISTORY_NAME = "oysho_history.jsonl"   # oysho_daily.py, task #460
HM_ROLLING_TAIL_BYTES = 2 * 1024 * 1024   # ~48 lines a day: today's are in the tail

# The six standard per-task metrics, in display order. Always present on every
# load_task_metrics() entry; None when not applicable or unknown.
TASK_METRIC_FIELDS = ("urls_checked", "prices_checked", "sku_price_updated",
                      "campaign_limit_updated", "sku_stock_checked", "sku_stock_updated")
# Scheduled task short name -> load_task_metrics() key (matched case-insensitively).
TASK_METRIC_KEYS = {
    "OzonSales_DailyStockUpdate": "ms_stock",
    "OzonSales_DailyHMStockUpdate": "hm_stock",
    "OzonSales_DailyPriceUpdate": "price",
    "OzonSales_DailyFixProductErrors": "fix_errors",
    "OzonSales_HMRollingStock": "hm_rolling",
    "OzonSales_Oysho": "oysho",   # task #460
}
# Only the tail of a history file is read first; the whole file only if the
# tail holds no valid line.
HISTORY_TAIL_BYTES = 64 * 1024

SCHTASKS_TIMEOUT = 30
# Case-insensitive substrings of the task's short name. The price / stock /
# H&M stock tasks behind run_*.bat are named OzonSales_Daily*, not MandsOzon*.
TASK_NAME_MARKERS = ("MandsOzon", "OzonSales_")
# The ONLY scheduler invocation in this module: a read-only query.
SCHTASKS_ARGS = ["schtasks", "/query", "/fo", "CSV", "/v"]

KNOWN_STATES = ("running", "completed", "failed", "blocked")

# Column key -> accepted header names (English first, then localized aliases).
COLUMN_ALIASES = {
    "task_name": ("TaskName", "Görev Adı", "Görev adı", "Görev Adi"),
    "next_run": ("Next Run Time", "Sonraki Çalışma Zamanı", "Sonraki Çalıştırma Zamanı"),
    "status": ("Status", "Durum"),
    "last_run": ("Last Run Time", "Son Çalışma Zamanı", "Son Çalıştırma Zamanı"),
    "last_result": ("Last Result", "Son Sonuç"),
    "action": ("Task To Run", "Çalıştırılacak Görev"),
    "state": ("Scheduled Task State", "Zamanlanmış Görev Durumu"),
    "start_time": ("Start Time", "Başlangıç Saati"),
    "schedule_type": ("Schedule Type", "Zamanlama Türü"),
}
# Fixed English `/v` column order, used when a header name isn't recognised.
POSITIONAL_FALLBACK = {
    "task_name": 1,
    "next_run": 2,
    "status": 3,
    "last_run": 5,
    "last_result": 6,
    "action": 8,
}

NULL_VALUES = {"", "n/a", "yok", "none", "never"}

RESULT_CODES = {
    0: ("Success", True),
    0x41300: ("Ready", None),
    0x41301: ("Running", None),
    0x41302: ("Disabled", None),
    0x41303: ("Never run", None),
    0x41304: ("No more runs scheduled", None),
    0x41306: ("Terminated by user", False),
    0x40010004: ("Stopped by a restart or sign-out", False),  # process ended at shutdown/sign-out (task #353)
    0x8004131F: ("An instance is already running", False),
    0x800710E0: ("Refused (operator/admin)", False),
    0x80070002: ("File not found", False),
    2: ("File not found", False),
    1: ("Error (exit code 1)", False),
}


# --------------------------------------------------------------------------
# (a) Scheduled tasks
# --------------------------------------------------------------------------

def _clean(value, is_time=False):
    """'N/A' / 'Yok' / '' (and, for times, never-run 1999 placeholders) -> None."""
    if value is None:
        return None
    v = str(value).strip()
    if v.lower() in NULL_VALUES:
        return None
    if is_time and re.search(r"(?<!\d)1999(?!\d)", v):
        return None
    return v


def describe_result(raw):
    """Last Result value -> (code_or_None, readable text, ok True/False/None)."""
    if raw is None:
        return None, "unknown", None
    s = str(raw).strip()
    if not s or s.lower() in NULL_VALUES:
        return None, "unknown", None
    try:
        code = int(s, 16) if s.lower().startswith("0x") else int(s)
    except ValueError:
        return None, s, None
    if code < 0:
        code &= 0xFFFFFFFF
    if code in RESULT_CODES:
        text, ok = RESULT_CODES[code]
        return code, text, ok
    return code, f"Error (code {code} / 0x{code:X})", False


def _resolve_columns(header):
    norm = [h.strip().lower() for h in header]
    cols = {}
    for key, aliases in COLUMN_ALIASES.items():
        idx = None
        for alias in aliases:
            a = alias.lower()
            if a in norm:
                idx = norm.index(a)
                break
        if idx is None:
            idx = POSITIONAL_FALLBACK.get(key)
            if idx is not None and idx >= len(header):
                idx = None
        cols[key] = idx
    return cols


def _bat_from_action(action):
    if not action:
        return None
    m = re.findall(r"([^\\/\"'\s]+\.(?:bat|cmd|pyw?))\b", action, flags=re.IGNORECASE)
    return m[-1] if m else None


def parse_schtasks_csv(text, markers=TASK_NAME_MARKERS):
    """Pure: `schtasks /query /fo CSV /v` text -> list of task dicts whose
    short name contains one of `markers` (case-insensitive). Skips repeated
    header rows and dedupes multi-trigger rows (first row wins)."""
    rows = [r for r in csv.reader(io.StringIO(text or "")) if any(c.strip() for c in r)]
    if not rows:
        return []
    header = rows[0]
    cols = _resolve_columns(header)
    name_idx = cols.get("task_name")
    if name_idx is None:
        return []
    lowered = [m.lower() for m in markers]
    out, seen = [], set()
    for row in rows[1:]:
        if row == header or (row and header and row[0].strip() == header[0].strip()):
            continue
        if len(row) <= name_idx:
            continue

        def get(key):
            i = cols.get(key)
            return row[i] if i is not None and i < len(row) else None

        path = (get("task_name") or "").strip()
        if not path or path in seen:
            continue
        short = path.replace("/", "\\").rstrip("\\").split("\\")[-1]
        if not any(m in short.lower() for m in lowered):
            continue
        seen.add(path)
        code, text_, ok = describe_result(get("last_result"))
        action = _clean(get("action"))
        out.append({
            "name": short,
            "path": path,
            "status": _clean(get("status")),
            "state": _clean(get("state")),
            "last_run": _clean(get("last_run"), is_time=True),
            "last_result_code": code,
            "last_result_text": text_,
            "ok": ok,
            "next_run": _clean(get("next_run"), is_time=True),
            "action": action,
            "bat": _bat_from_action(action),
        })
    return out


def _decode(data):
    if isinstance(data, str):
        return data
    data = data or b""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    candidates = []
    if sys.platform == "win32":
        try:
            import ctypes
            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            if cp:
                candidates.append(f"cp{cp}")
        except Exception:
            pass
    try:
        candidates.append(locale.getpreferredencoding(False))
    except Exception:
        pass
    for enc in candidates:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    for enc in ("mbcs", "cp1254", "latin-1"):
        try:
            return data.decode(enc, errors="replace")
        except LookupError:
            continue
    return data.decode("latin-1", errors="replace")


def query_scheduled_tasks(timeout=SCHTASKS_TIMEOUT):
    """Runs the read-only scheduler query. Returns (rows, error_or_None);
    never raises."""
    kwargs = {"capture_output": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(SCHTASKS_ARGS, **kwargs)
    except subprocess.TimeoutExpired:
        return [], f"schtasks timed out after {timeout}s"
    except FileNotFoundError:
        return [], "schtasks not found (not Windows?)"
    except Exception as e:
        return [], f"schtasks failed: {type(e).__name__}: {e}"
    try:
        if result.returncode != 0:
            err = _decode(result.stderr).strip() or _decode(result.stdout).strip()
            return [], f"schtasks exited with code {result.returncode}: {err[:300]}"
        return parse_schtasks_csv(_decode(result.stdout)), None
    except Exception as e:
        return [], f"could not parse schtasks output: {type(e).__name__}: {e}"


# --------------------------------------------------------------------------
# (b) Daily run status
# --------------------------------------------------------------------------

RUN_STATUS_FIELDS = ("date", "state", "started_at", "finished_at", "steps", "summary",
                     "attention", "created_today", "plan_total", "content_summary",
                     "upload_totals")


def _step_failed(step):
    if not isinstance(step, dict):
        return False
    if step.get("ok") is False:
        return True
    status = str(step.get("status") or "").lower()
    return any(w in status for w in ("fail", "timeout", "timed out", "error", "crash"))


def load_run_status(path=None, today=None):
    """daily_run_status.json -> dict with state/is_today/stale/failed_steps.
    Missing/corrupt -> state 'unknown' with an 'error'. Never raises."""
    path = Path(path) if path else RUN_STATUS_FILE
    if today is None:
        today = datetime.now().strftime("%Y-%m-%d")
    try:
        if not path.exists():
            return {"state": "unknown", "error": f"{path.name} not found",
                    "is_today": False, "stale": False, "failed_steps": []}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except Exception as e:
        return {"state": "unknown", "error": f"could not read {path.name}: {type(e).__name__}",
                "is_today": False, "stale": False, "failed_steps": []}
    out = {k: data.get(k) for k in RUN_STATUS_FIELDS}
    if out["state"] not in KNOWN_STATES:
        out["state"] = "unknown"
    steps = out["steps"] if isinstance(out["steps"], list) else []
    out["steps"] = steps
    out["is_today"] = out["date"] == today
    out["stale"] = not out["is_today"]
    out["failed_steps"] = [
        str(s.get("name") or s.get("script") or "?") for s in steps if _step_failed(s)
    ]
    return out


# --------------------------------------------------------------------------
# (c) Other last-run files
# --------------------------------------------------------------------------

def _read_json(path):
    """-> (data, error). Missing -> (None, None)."""
    if not path.exists():
        return None, None
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as e:
        return None, f"could not read {path.name}: {type(e).__name__}"


def load_last_run_rows(repo_dir=None):
    """-> (rows, errors); rows are {source, job, when, detail}."""
    base = Path(repo_dir) if repo_dir else REPO_DIR
    rows, errors = [], []

    hm, err = _read_json(base / HM_LAST_RUN_NAME)
    if err:
        errors.append(err)
    elif isinstance(hm, dict):
        when = next((hm.get(k) for k in ("date", "when", "finished_at", "run_at", "started_at")
                     if hm.get(k)), None)
        decisions = hm.get("decisions")
        n_dec = len(decisions) if isinstance(decisions, (dict, list)) else 0
        rf = hm.get("read_failed")
        n_rf = len(rf) if isinstance(rf, (dict, list)) else (rf if isinstance(rf, int) else 0)
        rows.append({"source": HM_LAST_RUN_NAME, "job": "hm_stock", "when": when,
                     "detail": f"decisions={n_dec}, read_failed={n_rf}"})
    elif hm is not None:
        errors.append(f"could not read {HM_LAST_RUN_NAME}: not a JSON object")

    cat, err = _read_json(base / CATALOG_STATUS_NAME)
    if err:
        errors.append(err)
    elif isinstance(cat, dict):
        runs = cat.get("runs")
        if isinstance(runs, dict):
            for job, info in runs.items():
                info = info if isinstance(info, dict) else {}
                rows.append({"source": CATALOG_STATUS_NAME, "job": str(job),
                             "when": info.get("when"),
                             "detail": f"ok={info.get('ok')}, fresh={info.get('fresh')}"})
    elif cat is not None:
        errors.append(f"could not read {CATALOG_STATUS_NAME}: not a JSON object")
    return rows, errors


# --------------------------------------------------------------------------
# (d) Per-task metrics
# --------------------------------------------------------------------------

def _last_json_line_from_text(text):
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def read_last_json_line(path):
    """-> (record_or_None, error_or_None). Last valid JSON-object line of a
    .jsonl file; blank/corrupt lines are skipped. Missing -> (None, None).
    Never raises."""
    path = Path(path)
    try:
        if not path.exists():
            return None, None
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            start = max(0, size - HISTORY_TAIL_BYTES)
            f.seek(start)
            data = f.read()
            if start:
                # drop the (probably partial) first line of the tail
                data = data.split(b"\n", 1)[1] if b"\n" in data else b""
            rec = _last_json_line_from_text(data.decode("utf-8", errors="replace"))
            if rec is None and start:
                f.seek(0)
                rec = _last_json_line_from_text(f.read().decode("utf-8", errors="replace"))
        if rec is None and size:
            return None, f"{path.name}: no valid JSON line"
        return rec, None
    except Exception as e:
        return None, f"could not read {path.name}: {type(e).__name__}"


def _num(value):
    """Count-like value or None (missing / null / non-numeric; never 0)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


STOCK_EXAMPLES_MAX = 3


def _clean_url(value):
    if isinstance(value, str) and value.strip().lower().startswith(("http://", "https://")):
        return value.strip()
    return None


STOCK_EXAMPLE_SIZE_MAX = 40


def _clean_examples(value):
    """Run-history `examples` (task #200) -> at most STOCK_EXAMPLES_MAX cleaned dicts
    {offer_id, sku, url, stock_before, stock_after, size}; size (task #226) is a non-empty
    stripped str of at most STOCK_EXAMPLE_SIZE_MAX chars, else None. Anything else -> [].
    Never raises."""
    try:
        if not isinstance(value, list):
            return []
        out = []
        for item in value:
            if len(out) >= STOCK_EXAMPLES_MAX:
                break
            if not isinstance(item, dict):
                continue
            oid = item.get("offer_id")
            size = item.get("size")
            size = size.strip()[:STOCK_EXAMPLE_SIZE_MAX] if isinstance(size, str) else ""
            sku = item.get("sku")
            if isinstance(sku, bool) or not isinstance(sku, (int, str)) or sku in ("", 0):
                sku = None
            out.append({
                "offer_id": oid.strip() if isinstance(oid, str) else "",
                "sku": sku,
                "url": _clean_url(item.get("url")),
                "stock_before": _num(item.get("stock_before")),
                "stock_after": _num(item.get("stock_after")),
                "size": size or None,
            })
        return out
    except Exception:
        return []


def _blank_metrics():
    return {k: None for k in TASK_METRIC_FIELDS}


def _ms_stock_metrics(rec):
    m = _blank_metrics()
    m.update(source=MS_STOCK_HISTORY_NAME, date=rec.get("date"),
             finished_at=rec.get("finished_at"))
    m["urls_checked"] = _num(rec.get("pages_checked"))
    m["sku_stock_checked"] = _num(rec.get("products_checked"))
    cmp_ = rec.get("comparison")
    if isinstance(cmp_, dict):
        inc, dec = _num(cmp_.get("increased")), _num(cmp_.get("decreased"))
        m["sku_stock_updated"] = inc + dec if inc is not None and dec is not None else None
    m["pages_failed"] = _num(rec.get("pages_failed"))
    m["products_pushed_ok"] = _num(rec.get("products_pushed_ok"))
    m["examples"] = _clean_examples(rec.get("examples"))
    return m


def _hm_stock_metrics(rec):
    m = _blank_metrics()
    m.update(source=HM_STOCK_HISTORY_NAME, date=rec.get("date"),
             finished_at=rec.get("finished_at"))
    m["urls_checked"] = _num(rec.get("products_read"))
    m["sku_stock_checked"] = _num(rec.get("offers_live"))
    m["sku_stock_updated"] = _num(rec.get("stock_changed"))
    m["examples"] = _clean_examples(rec.get("examples"))
    return m


def _hm_rolling_metrics(records, today):
    """Today's hm_rolling_stock_history.jsonl lines -> the 'hm_rolling' entry (task #401): the counts summed
    over today's runs (skipped runs count only as runs), examples from the newest line that has them. None
    when there is no line for today. Never raises."""
    try:
        recs = [r for r in records if isinstance(r, dict) and r.get("date") == today]
        if not recs:
            return None
        done = [r for r in recs if not r.get("skipped") and not r.get("error")]

        def total(*keys):
            vals = [_num(r.get(k)) for r in done for k in keys]
            vals = [v for v in vals if v is not None]
            return sum(vals) if vals else (0 if done else None)
        m = _blank_metrics()
        m.update(source=HM_ROLLING_HISTORY_NAME, date=today,
                 finished_at=next((r.get("finished_at") for r in reversed(recs) if r.get("finished_at")), None))
        m["urls_checked"] = total("listing_pages_read", "product_pages_read")
        decided = [sum(v for v in r["decisions"].values() if _num(v) is not None and not isinstance(v, bool))
                   for r in done if isinstance(r.get("decisions"), dict)]
        m["sku_stock_checked"] = sum(decided) if decided else (0 if done else None)
        m["sku_stock_updated"] = total("stock_changed")
        m["runs"] = len(recs)
        m["runs_skipped"] = sum(1 for r in recs if r.get("skipped"))
        m["apply"] = any(r.get("apply") is True for r in done) if done else None
        newest = next((r for r in reversed(recs) if isinstance(r.get("examples"), list) and r["examples"]), None)
        m["examples"] = _clean_examples(newest.get("examples")) if newest else []
        return m
    except Exception:
        return None


def _read_tail_records(path, tail_bytes=HM_ROLLING_TAIL_BYTES):
    """Every JSON-object line of the last tail_bytes of a .jsonl file -> (records, error). Missing -> ([], None)."""
    path = Path(path)
    try:
        if not path.exists():
            return [], None
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            start = max(0, size - tail_bytes)
            f.seek(start)
            data = f.read()
        if start:
            data = data.split(b"\n", 1)[1] if b"\n" in data else b""
        out = []
        for line in data.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
        return out, None
    except Exception as e:
        return [], f"could not read {path.name}: {type(e).__name__}"


def _price_metrics(refresh, update):
    m = _blank_metrics()
    m["source"] = ", ".join(n for n, r in ((PRICE_REFRESH_HISTORY_NAME, refresh),
                                           (PRICE_UPDATE_HISTORY_NAME, update)) if r)
    refresh = refresh or {}
    update = update or {}
    m["refresh_date"] = refresh.get("date")
    m["refresh_finished_at"] = refresh.get("finished_at")
    m["update_date"] = update.get("date")
    m["update_finished_at"] = update.get("finished_at")
    m["urls_checked"] = _num(refresh.get("urls_checked"))
    m["prices_checked"] = _num(refresh.get("prices_checked"))
    m["sku_price_updated"] = _num(update.get("price_changed_ok"))
    m["campaign_limit_updated"] = _num(update.get("limit_changed_ok"))
    return m


# fix_product_errors.py history keys copied as counts (through _num) onto the
# 'fix_errors' entry, task #241.
FIX_ERRORS_COUNT_KEYS = ("not_for_sale", "with_errors", "old_errors", "archived", "archived_old",
                         "archive_fbo_pending", "archive_failed", "imported", "import_failed",
                         "reported")
FIX_ERRORS_STUCK_CODE = "stuck_no_error"  # fix_product_errors.STUCK: no Ozon error code


def _local_date_from_iso(value):
    """Timezone-aware ISO time ('...+00:00' / '...Z') -> local 'YYYY-MM-DD'; a naive,
    unparsable or non-str value -> None. Never raises."""
    try:
        if not isinstance(value, str) or not value.strip():
            return None
        t = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if t.tzinfo is None or t.utcoffset() is None:
            return None
        return t.astimezone().strftime("%Y-%m-%d")
    except Exception:
        return None


def _counts_fallback(counts):
    """Pre-#240 history line's counts {'<action>:<codes>': n} -> (with_errors, reported):
    with_errors sums the int counts whose codes (after ':') aren't 'stuck_no_error',
    reported the 'report:*' ones. Keys without ':' and non-int counts are ignored."""
    with_errors = reported = 0
    for key, n in counts.items():
        if not isinstance(key, str) or ":" not in key or isinstance(n, bool) or not isinstance(n, int):
            continue
        if key.split(":", 1)[1] != FIX_ERRORS_STUCK_CODE:
            with_errors += n
        if key.startswith("report:"):
            reported += n
    return with_errors, reported


def _fix_errors_metrics(rec):
    """product_error_fixes_history.jsonl line -> 'fix_errors' entry (task #241). Never raises."""
    m = _blank_metrics()
    m.update(source=FIX_ERRORS_HISTORY_NAME, date=None, finished_at=None, apply=None,
             **{k: None for k in FIX_ERRORS_COUNT_KEYS})
    try:
        at = rec.get("at")
        at = at if isinstance(at, str) and at.strip() else None
        date = rec.get("date")
        date = date.strip() if isinstance(date, str) and date.strip() else _local_date_from_iso(at)
        apply = rec.get("apply")
        m.update(date=date, finished_at=at, apply=apply if isinstance(apply, bool) else None)
        for key in FIX_ERRORS_COUNT_KEYS:
            m[key] = _num(rec.get(key))
        counts = rec.get("counts")
        if isinstance(counts, dict) and (m["with_errors"] is None or m["reported"] is None):
            with_errors, reported = _counts_fallback(counts)
            if m["with_errors"] is None:
                m["with_errors"] = with_errors
            if m["reported"] is None:
                m["reported"] = reported
    except Exception:  # pragma: no cover - defensive
        pass
    return m


def _local_date_of(value):
    """ISO time (naive = local, or aware) -> local 'YYYY-MM-DD'; else None. Never raises."""
    try:
        if not isinstance(value, str) or not value.strip():
            return None
        t = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if t.tzinfo is not None and t.utcoffset() is not None:
            t = t.astimezone()
        return t.strftime("%Y-%m-%d")
    except Exception:
        return None


OYSHO_FIELDS = ("date", "finished_at", "apply", "error", "catalogue_colours", "catalogue_products",
                "catalogue_complete", "catalogue_error", "stock_live", "stock_decided", "stock_changed",
                "stock_pushed", "stock_note", "new_candidates", "new_sent", "new_created", "new_not_imported",
                "new_stock_pushed")


def _oysho_metrics(records, today=None):
    """oysho_history.jsonl records (oldest first) -> the 'oysho' entry from the LAST dict line (task #460):
    oysho_daily.main()'s hist {date, at, apply, catalogue {products, colours, complete, error}, stock
    (run_stock: live, decided, changed, pushed, note, ...), new {candidates, sent, imported, not_imported,
    stock_pushed, ...}, error, finished_at}. A part the run skipped (--no-stock / --no-new, or an error
    before it) stays None. `today` is not used for the counts (the last run is shown, the card warns when
    it is not today's). None when there is no line. Never raises."""
    try:
        rec = next((r for r in reversed(list(records or [])) if isinstance(r, dict)), None)
        if rec is None:
            return None
        m = _blank_metrics()
        m.update(source=OYSHO_HISTORY_NAME, **{k: None for k in OYSHO_FIELDS})
        fin = rec.get("finished_at") if isinstance(rec.get("finished_at"), str) else None
        at = rec.get("at") if isinstance(rec.get("at"), str) else None
        date = rec.get("date")
        date = (date.strip()[:10] if isinstance(date, str) and date.strip()
                else _local_date_of(fin) or _local_date_of(at))
        apply = rec.get("apply")
        err = rec.get("error")
        m.update(date=date, finished_at=fin or at, apply=apply if isinstance(apply, bool) else None,
                 error=str(err)[:300] if err else None)
        cat = rec.get("catalogue") if isinstance(rec.get("catalogue"), dict) else {}
        if cat:
            m["catalogue_colours"] = _num(cat.get("colours"))
            m["catalogue_products"] = _num(cat.get("products"))
            comp = cat.get("complete")
            m["catalogue_complete"] = comp if isinstance(comp, bool) else None
            m["catalogue_error"] = str(cat["error"])[:200] if cat.get("error") else None
        st = rec.get("stock") if isinstance(rec.get("stock"), dict) else None
        if st is not None:
            m["stock_live"] = _num(st.get("live"))
            m["stock_decided"] = _num(st.get("decided"))
            m["stock_changed"] = _num(st.get("changed"))
            pushed = st.get("pushed")
            m["stock_pushed"] = pushed if isinstance(pushed, bool) else None
            m["stock_note"] = str(st["note"])[:200] if st.get("note") else None
            m["sku_stock_checked"] = m["stock_live"]
            m["sku_stock_updated"] = m["stock_changed"]
        nw = rec.get("new") if isinstance(rec.get("new"), dict) else None
        if nw is not None:
            m["new_candidates"] = _num(nw.get("candidates"))
            m["new_sent"] = _num(nw.get("sent"))
            m["new_created"] = _num(nw.get("imported"))
            m["new_not_imported"] = _num(nw.get("not_imported"))
            m["new_stock_pushed"] = _num(nw.get("stock_pushed"))
        return m
    except Exception:
        return None


def metric_key_for_task(name):
    """Scheduled task name (short or full path) -> TASK_METRIC_KEYS value, or
    None. Case-insensitive."""
    if not name:
        return None
    short = str(name).replace("/", "\\").rstrip("\\").split("\\")[-1].strip().lower()
    for task, key in TASK_METRIC_KEYS.items():
        if task.lower() == short:
            return key
    return None


PRODUCT_REGISTER_NAME = "product_register.json"
HM_SALE_STATUS_NAME = "hm_sale_status.json"               # hm_sale_status.py
HM_FOR_SALE = ("Продаётся", "Продается", "Готов к продаже")  # = hm_sale_status.FOR_SALE


def _parse_local_iso(value):
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def hm_stock_age(register, now=None, for_sale=None):
    """product_register.json data -> how old the stock of each H&M OFFER (one per size) is (owner
    2026-12-16, the 'H&M stock (every 30 min)' card; 48-72 / 72-96 added and "change it to offers,
    include all that are ready to sale" the same day): {"offers", "for_sale_known", "up_to_date" (< 24 h),
    "hours_24_48", "hours_48_72", "hours_72_96", "older_96" (96 h or more, or never read), "never" (part
    of older_96)}. An offer's age = its colour article row's checks.stock.last_good_at.
    for_sale = the offer_ids Ozon shows on sale or ready to sell (hm_sale_status.json): only those are
    counted, and one with no register row is "never" read; None (no status file) counts every offer of
    the H&M rows (for_sale_known false). None when there is nothing to count. Never raises."""
    try:
        now = now if isinstance(now, datetime) else datetime.now()
        when = {}
        for row in ((register or {}).get("products") or {}).values():
            if not isinstance(row, dict) or row.get("brand") != "H&M":
                continue
            chk = (row.get("checks") or {}).get("stock")
            t = _parse_local_iso(chk.get("last_good_at")) if isinstance(chk, dict) else None
            for oid in row.get("offers") or ():
                if isinstance(oid, str) and (oid not in when or (when[oid] is not None and
                                                                 (t is None or t < when[oid]))):
                    when[oid] = t
        if for_sale is not None:
            when = {oid: when.get(oid) for oid in for_sale}
        if not when:
            return None
        out = {"offers": len(when), "for_sale_known": for_sale is not None, "up_to_date": 0,
               "hours_24_48": 0, "hours_48_72": 0, "hours_72_96": 0, "older_96": 0, "never": 0}
        for t in when.values():
            hours = (now - t).total_seconds() / 3600 if t is not None else None
            if hours is None:
                out["never"] += 1
                out["older_96"] += 1
            elif hours < 24:
                out["up_to_date"] += 1
            elif hours < 48:
                out["hours_24_48"] += 1
            elif hours < 72:
                out["hours_48_72"] += 1
            elif hours < 96:
                out["hours_72_96"] += 1
            else:
                out["older_96"] += 1
        return out
    except Exception:
        return None


def load_task_metrics(repo_dir=None, today=None):
    """-> (metrics, errors). metrics = {'ms_stock'|'hm_stock'|'price'|'fix_errors'|'hm_rolling'|'oysho':
    entry}; a key is absent when its history file(s) don't exist ('hm_rolling': no line for
    `today`, local YYYY-MM-DD, default now). Only reads files; never raises."""
    base = Path(repo_dir) if repo_dir else REPO_DIR
    metrics, errors = {}, []
    try:
        recs, err = _read_tail_records(base / HM_ROLLING_HISTORY_NAME)
        if err:
            errors.append(err)
        rolling = _hm_rolling_metrics(recs, str(today or datetime.now().strftime("%Y-%m-%d"))[:10])
        if rolling is not None:
            metrics["hm_rolling"] = rolling
    except Exception as e:  # pragma: no cover - defensive
        errors.append(f"hm_rolling metrics failed: {type(e).__name__}: {e}")
    try:   # task #460: the nightly Oysho run, its last line
        recs, err = _read_tail_records(base / OYSHO_HISTORY_NAME, HISTORY_TAIL_BYTES)
        if err:
            errors.append(err)
        oysho = _oysho_metrics(recs)
        if oysho is None and recs == [] and (base / OYSHO_HISTORY_NAME).exists():
            recs, err = _read_tail_records(base / OYSHO_HISTORY_NAME, 1 << 40)   # tail had no valid line
            oysho = _oysho_metrics(recs)
        if oysho is not None:
            metrics["oysho"] = oysho
    except Exception as e:  # pragma: no cover - defensive
        errors.append(f"oysho metrics failed: {type(e).__name__}: {e}")
    try:   # owner 2026-12-16: how old the H&M stock is, on the 'H&M stock (every 30 min)' card
        reg_path = base / PRODUCT_REGISTER_NAME
        if reg_path.exists():
            for_sale, sale_built = None, None
            try:   # hm_sale_status.json: Ozon's on sale / ready to sell H&M offers (owner 2026-12-16)
                with open(base / HM_SALE_STATUS_NAME, encoding="utf-8") as f:
                    sale = json.load(f)
                for_sale = {o for o, s in sale["offers"].items() if s in HM_FOR_SALE}
                sale_built = sale.get("built_at")
            except FileNotFoundError:
                pass
            except Exception as e:
                errors.append(f"{HM_SALE_STATUS_NAME} not read: {type(e).__name__}: {e}")
            with open(reg_path, encoding="utf-8") as f:
                age = hm_stock_age(json.load(f), for_sale=for_sale)
            if age is not None:
                age["sale_status_built"] = sale_built
                metrics["hm_stock_age"] = age
    except Exception as e:
        errors.append(f"H&M stock age not read ({PRODUCT_REGISTER_NAME}): {type(e).__name__}: {e}")
    try:
        for key, name, build in (("ms_stock", MS_STOCK_HISTORY_NAME, _ms_stock_metrics),
                                 ("hm_stock", HM_STOCK_HISTORY_NAME, _hm_stock_metrics),
                                 ("fix_errors", FIX_ERRORS_HISTORY_NAME, _fix_errors_metrics)):
            rec, err = read_last_json_line(base / name)
            if err:
                errors.append(err)
            if rec is not None:
                metrics[key] = build(rec)
        refresh, err1 = read_last_json_line(base / PRICE_REFRESH_HISTORY_NAME)
        update, err2 = read_last_json_line(base / PRICE_UPDATE_HISTORY_NAME)
        errors.extend(e for e in (err1, err2) if e)
        if refresh is not None or update is not None:
            metrics["price"] = _price_metrics(refresh, update)
    except Exception as e:  # pragma: no cover - defensive
        errors.append(f"load_task_metrics failed: {type(e).__name__}: {e}")
    return metrics, errors


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

def collect_status(now=None, *, repo_dir=None, run_schtasks=True):
    """Everything the 'Daily tasks' view needs. Never raises."""
    result = {"collected_at": None, "today": None, "tasks": [], "daily_run": {"state": "unknown"},
              "last_runs": [], "task_metrics": {}, "errors": []}
    try:
        now = now or datetime.now()
        result["collected_at"] = now.isoformat(timespec="seconds")
        result["today"] = now.strftime("%Y-%m-%d")
        base = Path(repo_dir) if repo_dir else REPO_DIR

        if run_schtasks:
            tasks, err = query_scheduled_tasks()
            result["tasks"] = tasks
            if err:
                result["tasks_error"] = err
                result["errors"].append(err)

        result["daily_run"] = load_run_status(base / RUN_STATUS_NAME, today=result["today"])
        if result["daily_run"].get("error"):
            result["errors"].append(result["daily_run"]["error"])

        rows, errs = load_last_run_rows(base)
        result["last_runs"] = rows
        result["errors"].extend(errs)

        metrics, errs = load_task_metrics(base, today=result["today"])
        result["task_metrics"] = metrics
        result["errors"].extend(errs)
    except Exception as e:  # pragma: no cover - defensive
        result["errors"].append(f"collect_status failed: {type(e).__name__}: {e}")
    return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _short(value, limit=120):
    v = "" if value is None else str(value)
    return v if len(v) <= limit else v[:limit - 3] + "..."


def _table(headers, rows):
    rows = [["" if c is None else str(c) for c in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths)),
             "  ".join("-" * w for w in widths)]
    lines += ["  ".join(c.ljust(w) for c, w in zip(r, widths)) for r in rows]
    return "\n".join(lines)


def main():
    st = collect_status()
    print(f"Collected {st['collected_at']}\n")
    print("Scheduled tasks")
    if st["tasks"]:
        print(_table(["Name", "Status", "Last run", "Result", "Next run", "Bat"],
                     [[t["name"], t["status"], t["last_run"], t["last_result_text"],
                       t["next_run"], t["bat"]] for t in st["tasks"]]))
    else:
        print("  (none found)" + (f" -- {st['tasks_error']}" if st.get("tasks_error") else ""))

    dr = st["daily_run"]
    print("\nDaily run")
    print(_table(["Field", "Value"], [
        ["date", dr.get("date")],
        ["state", dr.get("state")],
        ["today", "yes" if dr.get("is_today") else ("STALE" if dr.get("stale") else "n/a")],
        ["started", dr.get("started_at")],
        ["finished", dr.get("finished_at")],
        ["failed steps", ", ".join(dr.get("failed_steps") or []) or "-"],
        ["summary", _short(dr.get("summary"))],
    ]))

    print("\nOther last runs")
    if st["last_runs"]:
        print(_table(["Source", "Job", "When", "Detail"],
                     [[r["source"], r["job"], r["when"], r["detail"]] for r in st["last_runs"]]))
    else:
        print("  (none)")

    print("\nTask metrics (latest run)")
    tm = st.get("task_metrics") or {}
    if tm:
        keys = sorted(tm)

        def _when(m):
            if "refresh_date" in m or "update_date" in m:
                return (f"refresh {m.get('refresh_date') or '-'} / "
                        f"update {m.get('update_date') or '-'}")
            return m.get("date")

        rows = [["date"] + [_when(tm[k]) for k in keys]]
        rows += [[f] + ["-" if tm[k].get(f) is None else tm[k][f] for k in keys]
                 for f in TASK_METRIC_FIELDS]
        print(_table(["Metric"] + keys, rows))
    else:
        print("  (none)")

    fe = tm.get("fix_errors")
    if isinstance(fe, dict):
        print("\nFix product errors (latest run)")
        print(_table(["Field", "Value"],
                     [[f, "-" if fe.get(f) is None else fe[f]]
                      for f in ("date", "finished_at", "apply") + FIX_ERRORS_COUNT_KEYS]))

    if st["errors"]:
        print("\nErrors")
        for e in st["errors"]:
            print(f"  - {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
