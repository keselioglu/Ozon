"""
Weekly product check (task #442, epic #435 phase 7; Task Scheduler OzonSales_WeeklyProductCheck, Sunday 12:00,
hidden: pythonw hidden_launch.pyw -> run_product_weekly.bat; installer install_product_weekly_task.py).

Works only from product_db.sqlite (the nightly site_products.py sync keeps first_seen / last_seen / gone_at
current, the slow detail reader stores the details) and its product_events table (written by that sync, the
status recompute and the stored details since task #442). It makes NO site read and NO Ozon call; the only
network use is the one Telegram message (telegram_notify, imported lazily).

For the week (the last --days 7 days up to --date, today by default), per brand (M&S, H&M):
  new              products first seen on the site in the week (a first_seen event, or the row's first_seen
                   date in the week for weeks before the events table; the database's very first import is not
                   "new"); new_supported = those in a category the job can add; top_new_categories over both
  reopened         a 'reopened' event in the week (gone and back on the site, or stored details that went from
                   no size in stock to stock) and not gone now
  gone             gone_at in the week and still gone; gone_ready = those that were ready when they went
  details_stale    supported, not on Ozon, not gone, details read more than 14 days ago
  queued_for_reread products newly asked to be re-read (stale ones and reopened ones not on Ozon whose details
                   are older than the reopening): product_db.queue_for_reread marks them needs_details and the
                   detail reader reads them first in their category level, at its own pace (never faster)
  ready / needs_details / needs_mapping now, and the change against the week before (product_weekly_history)

Outputs (gitignored): product_weekly_report.json, product_weekly_history.jsonl, one Telegram message; the last
stdout line is `Done. Weekly product check <date>: new N, reopened R, gone G, queued for re-read Q.`

    python product_weekly_check.py                    the weekly run
    python product_weekly_check.py --dry-run          compute and print; nothing queued, written or sent
    python product_weekly_check.py --check            the health check (read-only): the report exists, is at
                                                      most 8 days old, has both brands, the app's card works
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta

import product_db as pdb

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT_FILE = os.path.join(HERE, "product_weekly_report.json")
HISTORY_FILE = os.path.join(HERE, "product_weekly_history.jsonl")
DB_PATH = None                     # None = product_db.db_path()
VERSION = 1
BRANDS = pdb.BRANDS
DAYS = 7
STALE_DAYS = pdb.DETAILS_MAX_AGE_DAYS    # 14: the detail reader's own freshness rule
REPORT_MAX_AGE_DAYS = 8                  # the card turns amber and --check fails past this
PREVIOUS_WEEK_DAYS = (5, 9)              # the earlier week to compare with: its week_to 5-9 days before ours
TOP_CATEGORIES = 10
EXAMPLES = 5
CARD_TITLE = "Weekly check"
NO_REPORT_TEXT = "no weekly check yet"
INT_KEYS = ("new", "reopened", "gone", "queued_for_reread", "ready")
COUNT_KEYS = ("new", "new_supported", "reopened", "gone", "gone_ready", "details_stale", "queued_for_reread",
              "ready", "needs_details", "needs_mapping")
CHANGE_KEYS = ("ready", "needs_details", "needs_mapping")
CARD_COLUMNS = ("Brand", "New", "Reopened", "Gone", "Queued for re-read", "Ready now")


def _date(value):
    try:
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def window(day, days=DAYS):
    """(week_from, week_to) as dates: the `days` days ending with `day` (inclusive)."""
    days = max(1, int(days))
    return day - timedelta(days=days - 1), day


def _in(value, lo, hi):
    d = _date(value)
    return d is not None and lo <= d <= hi


def _example(row):
    return {"code": row.get("code") or row.get("product_key"), "name": row.get("name"),
            "category": row.get("category") or row.get("label"), "url": row.get("url")}


def _category(row):
    return row.get("label") or row.get("category") or "(no category)"


# --- the numbers ------------------------------------------------------------------------------------------

def compute(conn, now, week_from, week_to):
    """The week's numbers from an open connection (nothing written). -> (report without queueing / changes,
    {brand: [product keys to queue]}). Never raises on odd rows."""
    products = [dict(r) for r in conn.execute("SELECT * FROM products")]
    by_key = {(r["brand"], r["product_key"]): r for r in products}
    events = pdb.events_between(conn, week_from.isoformat(), week_to.isoformat())
    brands = {b: dict.fromkeys(COUNT_KEYS, 0) for b in BRANDS}
    examples = {b: {"new": [], "reopened": [], "gone": []} for b in BRANDS}
    notes = []
    stale_before = now - timedelta(days=STALE_DAYS)

    # the database's first import of a brand is not "new on the site"
    first_import = {}
    for r in products:
        fs = r.get("first_seen")
        if fs and (r["brand"] not in first_import or fs < first_import[r["brand"]]):
            first_import[r["brand"]] = fs
    ev_by = {}
    for e in events:
        ev_by.setdefault(e["event"], {}).setdefault((e["brand"], e["product_key"]), []).append(e)

    # new
    new_keys, skipped_first = set(ev_by.get("first_seen", {})), dict.fromkeys(BRANDS, 0)
    for r in products:
        key = (r["brand"], r["product_key"])
        if key in new_keys or not _in(r.get("first_seen"), week_from, week_to):
            continue
        if r.get("first_seen") == first_import.get(r["brand"]):
            skipped_first[r["brand"]] = skipped_first.get(r["brand"], 0) + 1
            continue
        new_keys.add(key)
    cats = {}
    for key in sorted(new_keys):
        r = by_key.get(key)
        if r is None or r["brand"] not in brands:
            continue
        b = brands[r["brand"]]
        b["new"] += 1
        b["new_supported"] += bool(r.get("supported"))
        cat = (r["brand"], _category(r), bool(r.get("supported")))
        cats[cat] = cats.get(cat, 0) + 1
        if len(examples[r["brand"]]["new"]) < EXAMPLES:
            examples[r["brand"]]["new"].append(_example(r))
    for brand, n in skipped_first.items():
        if n:
            notes.append(f"{brand}: {n:,} product(s) of the database's first import "
                         f"({str(first_import.get(brand))[:10]}) not counted as new")
    top = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:TOP_CATEGORIES]
    top_new = [{"brand": b, "category": c, "supported": s, "count": n} for (b, c, s), n in top]

    # reopened (not gone now)
    reopened = {}
    for key, evs in ev_by.get("reopened", {}).items():
        r = by_key.get(key)
        if r is None or r.get("gone_at") or r["brand"] not in brands:
            continue
        reopened[key] = max(e["at"] for e in evs)
        brands[r["brand"]]["reopened"] += 1
        if len(examples[r["brand"]]["reopened"]) < EXAMPLES:
            examples[r["brand"]]["reopened"].append(_example(r))

    # gone (gone_at in the week and still gone)
    gone_events, no_event = ev_by.get("gone", {}), dict.fromkeys(BRANDS, 0)
    for r in products:
        if r["brand"] not in brands or not r.get("gone_at") or not _in(r["gone_at"], week_from, week_to):
            continue
        b = brands[r["brand"]]
        b["gone"] += 1
        evs = gone_events.get((r["brand"], r["product_key"]))
        if evs:
            b["gone_ready"] += any((e.get("detail") or {}).get("was_ready") for e in evs)
        else:
            no_event[r["brand"]] += 1
        if len(examples[r["brand"]]["gone"]) < EXAMPLES:
            examples[r["brand"]]["gone"].append(_example(r))
    for brand, n in no_event.items():
        if n:
            notes.append(f"{brand}: {n:,} gone product(s) without a recorded event - "
                         f"not known whether they were ready")

    # stale details and the re-read queue
    queue = {b: [] for b in BRANDS}
    for r in products:
        if r["brand"] not in brands or r.get("on_ozon") or r.get("gone_at") or not r.get("supported"):
            continue
        key = (r["brand"], r["product_key"])
        read_at = pdb.parse_time(r.get("details_read_at"))
        stale = read_at is not None and read_at < stale_before
        brands[r["brand"]]["details_stale"] += stale
        wanted = stale
        if key in reopened:
            reopened_at = pdb.parse_time(reopened[key])
            wanted = wanted or read_at is None or (reopened_at is not None and read_at < reopened_at)
        if wanted and not pdb.reread_pending(r):
            queue[r["brand"]].append(r["product_key"])
    on_ozon_reopened = sum(1 for k in reopened if by_key[k].get("on_ozon"))
    if on_ozon_reopened:
        notes.append(f"{on_ozon_reopened:,} reopened product(s) already on Ozon: left to the stock jobs "
                     f"(not queued)")
    report = {"version": VERSION, "week_from": week_from.isoformat(), "week_to": week_to.isoformat(),
              "built_at": pdb._iso(now), "days": (week_to - week_from).days + 1, "brands": brands,
              "top_new_categories": top_new, "examples": examples, "notes": notes,
              "events_in_week": len(events)}
    return report, queue


def status_totals(conn, report):
    """ready / needs_details / needs_mapping now (after the re-read requests) per brand."""
    for brand, status, n in conn.execute("SELECT brand, status, COUNT(*) FROM products GROUP BY brand, status"):
        if brand in report["brands"] and status in CHANGE_KEYS:
            report["brands"][brand][status] = n


def read_history(path=None):
    """The history lines (dicts), oldest first; [] when missing. Never raises."""
    out = []
    try:
        with open(path or HISTORY_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def previous_week(history, week_to):
    """The latest history line whose week_to is 5-9 days before `week_to`, else None."""
    best = None
    for line in history:
        d = _date(line.get("week_to"))
        if d is None:
            continue
        gap = (week_to - d).days
        if PREVIOUS_WEEK_DAYS[0] <= gap <= PREVIOUS_WEEK_DAYS[1] and isinstance(line.get("brands"), dict):
            if best is None or str(line.get("built_at")) >= str(best.get("built_at")):
                best = line
    return best


def add_changes(report, previous):
    report["previous_week_to"] = previous.get("week_to") if previous else None
    for brand, b in report["brands"].items():
        prev = ((previous or {}).get("brands") or {}).get(brand) or {}
        for key in CHANGE_KEYS:
            old = prev.get(key)
            b[f"{key}_change"] = (b[key] - old) if isinstance(old, int) and not isinstance(old, bool) else None


def add_totals(report):
    report["totals"] = {k: sum(b.get(k) or 0 for b in report["brands"].values()) for k in COUNT_KEYS}


# --- texts --------------------------------------------------------------------------------------------------

def change_text(value):
    if not isinstance(value, int) or isinstance(value, bool):
        return "no earlier week"
    return f"{value:+,}" if value else "±0"


def brand_line(brand, b):
    """'M&S: new 120 (80 supported) · reopened 5 · gone 30 (4 were ready) · queued for re-read 200 · ready now
    312 (+56)'. Never raises."""
    try:
        return (f"{brand}: new {b['new']:,} ({b['new_supported']:,} supported) · reopened {b['reopened']:,} · "
                f"gone {b['gone']:,} ({b['gone_ready']:,} were ready) · queued for re-read "
                f"{b['queued_for_reread']:,} · ready now {b['ready']:,} ({change_text(b.get('ready_change'))})")
    except Exception:
        return f"{brand}: -"


def categories_text(top, n=5):
    try:
        parts = [f"{t['brand']}/{t['category']} {t['count']:,}" + ("" if t.get("supported") else " (not added yet)")
                 for t in (top or [])[:n]]
        return ", ".join(parts) if parts else "none"
    except Exception:
        return "none"


def telegram_text(report):
    """The short Telegram message: the week, one line per brand, the top 5 new categories. Never raises."""
    try:
        lines = [f"Weekly product check {report['week_from']} - {report['week_to']}"]
        for brand in BRANDS:
            lines.append(brand_line(brand, report["brands"].get(brand) or dict.fromkeys(COUNT_KEYS, 0)))
        lines.append(f"Top new categories: {categories_text(report.get('top_new_categories'))}")
        return "\n".join(lines)
    except Exception as e:
        return f"Weekly product check: report not readable ({type(e).__name__})"


def done_line(report, dry_run=False):
    t = report.get("totals") or {}
    head = "Done (dry run). Weekly product check" if dry_run else "Done. Weekly product check"
    queued = "would queue for re-read" if dry_run else "queued for re-read"
    return (f"{head} {report['week_to']}: new {t.get('new', 0)}, reopened {t.get('reopened', 0)}, "
            f"gone {t.get('gone', 0)}, {queued} {t.get('queued_for_reread', 0)}.")


# --- the app's card (pure, never raises) ----------------------------------------------------------------------

def _num(v):
    return isinstance(v, int) and not isinstance(v, bool)


def report_age_days(doc, now=None):
    try:
        built = pdb.parse_time(doc.get("built_at"))
        if built is None:
            return None
        return ((pdb.parse_time(now) or datetime.now()) - built).total_seconds() / 86400
    except Exception:
        return None


def weekly_report_card(doc, now=None):
    """The Product DB tab's 'Weekly check' card from product_weekly_report.json:
    {empty, title, text, week_text, columns, rows [{brand, cells}], note, level 'ok' | 'warning'}.
    No / broken report -> empty True, text 'no weekly check yet'. A report older than 8 days (or without a
    readable built_at) -> level 'warning' and a note. Never raises."""
    empty = {"empty": True, "title": CARD_TITLE, "text": NO_REPORT_TEXT, "week_text": NO_REPORT_TEXT,
             "columns": CARD_COLUMNS, "rows": [], "note": "", "level": "ok"}
    try:
        if not isinstance(doc, dict) or not isinstance(doc.get("brands"), dict) or not doc["brands"]:
            return empty
        rows = []
        for brand in BRANDS:
            b = doc["brands"].get(brand)
            if not isinstance(b, dict):
                continue
            cell = lambda k: f"{b[k]:,}" if _num(b.get(k)) else "—"   # noqa: E731
            ready = cell("ready")
            if _num(b.get("ready")):
                ready += f" ({change_text(b.get('ready_change'))})"
            rows.append({"brand": brand, "cells": [brand, cell("new"), cell("reopened"), cell("gone"),
                                                   cell("queued_for_reread"), ready]})
        if not rows:
            return empty
        built = pdb.parse_time(doc.get("built_at"))
        week = f"Week {doc.get('week_from') or '?'} – {doc.get('week_to') or '?'}"
        week += f" · checked {built:%Y-%m-%d %H:%M}" if built else ""
        age = report_age_days(doc, now)
        level, note = "ok", ""
        if age is None:
            level, note = "warning", "report without a readable time"
        elif age > REPORT_MAX_AGE_DAYS:
            level = "warning"
            note = f"report from {built:%Y-%m-%d} (older than {REPORT_MAX_AGE_DAYS} days)"
        top = categories_text(doc.get("top_new_categories"))
        return {"empty": False, "title": CARD_TITLE, "text": week, "week_text": week, "columns": CARD_COLUMNS,
                "rows": rows, "note": note, "level": level, "top_text": f"Top new categories: {top}"}
    except Exception:
        return empty


def load_weekly_report(repo=None, path=None):
    """product_weekly_report.json of the folder as a dict, None when missing or broken. Never raises."""
    try:
        with open(path or (os.path.join(repo, os.path.basename(REPORT_FILE)) if repo else REPORT_FILE),
                  encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


# --- the health check ------------------------------------------------------------------------------------------

def check_problems(doc, now=None):
    """The --check problems of a report (missing = None). [] = OK. Never raises."""
    try:
        if doc is None:
            return [f"{os.path.basename(REPORT_FILE)} missing or unreadable ({NO_REPORT_TEXT}: the weekly task "
                    f"OzonSales_WeeklyProductCheck has not run; it registers itself and runs once through the H&M rolling job's ensure_scheduled_tasks.py)"]
        problems = []
        age = report_age_days(doc, now)
        if age is None:
            problems.append("report has no readable built_at")
        elif age > REPORT_MAX_AGE_DAYS:
            problems.append(f"report built {doc.get('built_at')} is {age:.1f} days old (more than "
                            f"{REPORT_MAX_AGE_DAYS}): the weekly check has stopped")
        brands = doc.get("brands") if isinstance(doc.get("brands"), dict) else {}
        for brand in BRANDS:
            b = brands.get(brand)
            if not isinstance(b, dict):
                problems.append(f"brand {brand} missing from the report")
                continue
            bad = [k for k in INT_KEYS if not _num(b.get(k))]
            if bad:
                problems.append(f"{brand}: no number for {', '.join(bad)}")
        try:
            card = weekly_report_card(doc, now)
            if not problems and card.get("empty"):
                problems.append("the Product DB tab's Weekly check card shows nothing for a valid report")
        except Exception as e:
            problems.append(f"the Weekly check card helper failed ({type(e).__name__}: {e})")
        return problems
    except Exception as e:
        return [f"report not checkable ({type(e).__name__}: {e})"]


def run_check(report_path, now, out):
    doc = load_weekly_report(path=report_path)
    if doc is not None:
        t = {b: (doc.get("brands") or {}).get(b) or {} for b in BRANDS}
        out(f"Weekly product report {doc.get('week_from')} - {doc.get('week_to')} (built {doc.get('built_at')}): "
            + "; ".join(f"{b} new {t[b].get('new')}, reopened {t[b].get('reopened')}, gone {t[b].get('gone')}, "
                        f"queued {t[b].get('queued_for_reread')}, ready {t[b].get('ready')}" for b in BRANDS))
    problems = check_problems(doc, now)
    for p in problems:
        out(f"PROBLEM: {p}")
    out(f"Weekly product check: {len(problems)} problem(s)" if problems else "Weekly product check OK")
    return 1 if problems else 0


# --- the run --------------------------------------------------------------------------------------------------

def _write_json(path, doc):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _append(path, line):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def _default_send(text):
    try:
        import telegram_notify
        return telegram_notify.send_telegram(text)
    except Exception as e:
        print(f"Telegram not sent: {type(e).__name__}: {e}")
        return False


def run(a, send, now, out):
    path = a.db or DB_PATH or pdb.db_path()
    if not os.path.isfile(path):
        out(f"Weekly product check not run: {os.path.basename(path)} missing")
        return 1
    day = _date(a.date) if a.date else now.date()
    if day is None:
        out(f"Weekly product check not run: --date {a.date!r} is not YYYY-MM-DD")
        return 1
    week_from, week_to = window(day, a.days)
    try:
        conn = pdb.connect(path, readonly=a.dry_run)
    except Exception as e:
        out(f"Weekly product check not run: {os.path.basename(path)} unreadable ({type(e).__name__}: {e})")
        return 1
    try:
        if not a.dry_run:
            err = pdb.migrate(conn)
            if err:
                out(f"Weekly product check not run: {err}")
                return 1
        report, queue = compute(conn, now, week_from, week_to)
        for brand in BRANDS:
            report["brands"][brand]["queued_for_reread"] = len(queue[brand])
        if not a.dry_run:
            conn.execute("BEGIN IMMEDIATE")
            try:
                queued, err = pdb.queue_for_reread(conn, [(b, k) for b in BRANDS for k in queue[b]], now)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            if err:
                report["notes"].append(f"WARNING: re-read queue: {err}")
            for brand in BRANDS:
                report["brands"][brand]["queued_for_reread"] = queued.get(brand, 0)
        status_totals(conn, report)
    except Exception as e:
        out(f"Weekly product check not run: {type(e).__name__}: {e}")
        return 1
    finally:
        conn.close()

    history_path = a.history or HISTORY_FILE
    add_changes(report, previous_week(read_history(history_path), week_to))
    add_totals(report)
    report["telegram_sent"] = False
    out(f"Weekly product check {report['week_from']} - {report['week_to']} ({report['events_in_week']:,} "
        f"product event(s) in the week)")
    for brand in BRANDS:
        b = report["brands"][brand]
        out(brand_line(brand, b) + f" · details older than {STALE_DAYS} days {b['details_stale']:,} · "
            f"needs_details {b['needs_details']:,} ({change_text(b.get('needs_details_change'))}) · "
            f"needs_mapping {b['needs_mapping']:,} ({change_text(b.get('needs_mapping_change'))})")
    out(f"Top new categories: {categories_text(report['top_new_categories'], TOP_CATEGORIES)}")
    for note in report["notes"]:
        out(note)
    if not a.dry_run:
        if a.no_telegram:
            out("Telegram not sent: --no-telegram")
        else:
            try:
                report["telegram_sent"] = bool(send(telegram_text(report)))
            except Exception as e:
                out(f"Telegram not sent: {type(e).__name__}: {e}")
            if not report["telegram_sent"]:
                out("Telegram message not sent (see the line above); the report is saved anyway.")
        report_path = a.report or REPORT_FILE
        try:
            _write_json(report_path, report)
            line = {k: v for k, v in report.items() if k != "examples"}
            _append(history_path, line)
        except OSError as e:
            out(f"WARNING: weekly report not written: {e}")
    out(done_line(report, a.dry_run))
    return 0


def main(argv=None, *, send=None, now=None, out=print):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    ap = argparse.ArgumentParser(description="Weekly product check from the product database (task #442): new, "
                                             "reopened and gone products, stale details queued for re-reading.")
    ap.add_argument("--days", type=int, default=DAYS, help="days in the week window (default 7)")
    ap.add_argument("--date", help="the window's last day, YYYY-MM-DD (default today)")
    ap.add_argument("--db", metavar="PATH", help="the database (default product_db.sqlite)")
    ap.add_argument("--report", metavar="PATH", help="the report file (default product_weekly_report.json)")
    ap.add_argument("--history", metavar="PATH", help="the history file (default product_weekly_history.jsonl)")
    ap.add_argument("--no-telegram", action="store_true", help="send no Telegram message")
    ap.add_argument("--dry-run", action="store_true", help="compute and print; nothing queued, written or sent")
    ap.add_argument("--check", action="store_true", help="health check of the saved report (read-only)")
    ap.add_argument("--now", help="the current time, ISO (tests)")
    a = ap.parse_args(argv)
    now = pdb.parse_time(a.now) or pdb.parse_time(now) or datetime.now()
    if a.check:
        return run_check(a.report or REPORT_FILE, now, out)
    return run(a, send or _default_send, now, out)


if __name__ == "__main__":
    sys.exit(main())
