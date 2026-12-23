"""
Health check `product-details` (task #438, see health_checks.json and CLAUDE.md "Health checks"): does the slow
detail reader (product_details_reader.py, OzonSales_ProductDetails, every 30 min) keep reading the product
pages of the products that are not on Ozon yet?

Epic #435: the nightly new products job is to pick products whose details are already in product_db.sqlite.
If the reader stops, or H&M blocks it, nothing new becomes ready to add.

Read-only (the history, the state file, a query_only database connection; the reader's own queue rules): no
site or Ozon call, no writes. Fails when:
  (a) the newest line of product_details_history.jsonl (a skipped run counts: the job is alive) is more than
      3 h old or there is none; not applied between 00:05 and 07:30 (the night, when both brands are quiet);
  (b) H&M was stopped for today after 3 blocked groups in a row (the state file, or one of today's history
      lines);
  (c) M&S has products waiting to be read (due now, urgent / medium categories) and no M&S product got a good
      read in the last 26 h; the same for H&M with 48 h. Nothing waiting passes. A missing or unreadable
      database is a problem.

Prints one line per part, one PROBLEM: line per problem, then "Product details OK" or "Product details: N
problem(s)"; exit 1 on a problem, 0 otherwise.
  python health_product_details_check.py
  python health_product_details_check.py --history PATH --db PATH --state PATH --now 2026-12-21T11:00:00
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta

import product_db as pdb
import product_details_reader as pdr

MAX_RUN_AGE_HOURS = 3
NIGHT = (5, 450)                       # 00:05-07:30: rule (a) is not applied
MAX_NO_READ_HOURS = {"M&S": 26, "H&M": 48}
TASK_NAME = "OzonSales_ProductDetails"
DISABLED_HINT = (f" - the scheduled task {TASK_NAME} is disabled (the H&M rolling job's ensure_scheduled_tasks.py "
                 f"switches it on again within 30 min unless keep_disabled is set in "
                 f"ensure_scheduled_tasks_state.json)")


TASK_RUN = None                        # a fake schtasks runner; tests/conftest.py sets one (no real schtasks)


def task_disabled(run=None):
    """Read-only: True when Task Scheduler shows OzonSales_ProductDetails disabled, else False (also on any
    problem, off Windows or without schtasks). Never raises. Task #469."""
    try:
        import ensure_scheduled_tasks as est
        run = run or TASK_RUN
        if run is None:
            if sys.platform != "win32":
                return False
            run = est._run
        x = run(["schtasks", "/query", "/tn", TASK_NAME, "/xml"], timeout=est.QUERY_TIMEOUT)
        enabled = est.task_enabled(x.stdout) if x.returncode == 0 else None
        if enabled is None:
            c = run(["schtasks", "/query", "/tn", TASK_NAME, "/fo", "CSV", "/nh"], timeout=est.QUERY_TIMEOUT)
            enabled = est.task_enabled_csv(c.stdout) if c.returncode == 0 else None
        return enabled is False
    except Exception:
        return False


def _alive(history, now, lines, problems, task_run=None):
    newest = None
    for line in history:
        at = pdb.parse_time(line.get("finished_at")) or pdb.parse_time(line.get("at"))
        if at is not None and (newest is None or at > newest):
            newest = at
    if pdr.in_window(pdr.minute_of_day(now), NIGHT):
        lines.append(f"runs: last run {newest.isoformat(timespec='minutes') if newest else 'never'} "
                     f"(night {pdr.window_text(NIGHT)}: not checked)")
        return
    if newest is None:
        lines.append("runs: no run recorded")
        problems.append("no run in product_details_history.jsonl: the task OzonSales_ProductDetails is not "
                        "registered (python install_product_details_task.py) or never ran")
        return
    age = (now - newest).total_seconds() / 3600
    lines.append(f"runs: last run {newest.isoformat(timespec='minutes')} ({max(age, 0):.1f} h ago)")
    if age > MAX_RUN_AGE_HOURS:
        hint = DISABLED_HINT if task_disabled(task_run) else ""
        problems.append(f"the last run ended {age:.1f} h ago ({newest.isoformat(timespec='minutes')}, at most "
                        f"{MAX_RUN_AGE_HOURS} h): the reader has stopped running{hint}")


def _hm_blocked(history, state_path, now, lines, problems):
    today = now.strftime("%Y-%m-%d")
    stopped, blocked_groups = False, 0
    try:
        with open(state_path, encoding="utf-8") as f:
            hm = (json.load(f) or {}).get("hm") or {}
        if hm.get("day") == today:
            stopped = bool(hm.get("stopped_today"))
            blocked_groups = int(hm.get("blocked_groups_today") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    for line in history:
        hm = line.get("hm") if isinstance(line.get("hm"), dict) else {}
        if line.get("date") == today and hm.get("stopped_today"):
            stopped = True
    lines.append(f"H&M blocks today: {blocked_groups} blocked group(s), stopped for the day: "
                 f"{'yes' if stopped else 'no'}")
    if stopped:
        problems.append(f"H&M answered 403 in {pdr.HM_BLOCKED_GROUPS_STOP} groups in a row today: the reader "
                        f"reads no H&M page until tomorrow (and the H&M stock job may be blocked too)")


def _progress(db, now, lines, problems):
    name = os.path.basename(str(db))
    if not os.path.isfile(db):
        problems.append(f"{name} missing: the product database is not built (python product_db.py)")
        return
    try:
        conn = pdb.connect(db, readonly=True)
    except Exception as e:
        problems.append(f"{name} can't be opened ({type(e).__name__}: {e})")
        return
    try:
        q = pdr.build_queue(conn, now)
        has = pdr._table_exists(conn, "product_details")
        for brand in pdb.BRANDS:
            last, stored = None, 0
            if has:
                row = conn.execute("SELECT MAX(read_at), COUNT(read_at) FROM product_details WHERE brand = ?",
                                   (brand,)).fetchone()
                last, stored = pdb.parse_time(row[0]), row[1] or 0
            waiting, ready = q["waiting"][brand], len(q["ready"][brand])
            lines.append(f"{brand}: details stored for {stored:,} product(s), last good read "
                         f"{last.isoformat(timespec='minutes') if last else 'never'}; waiting {waiting:,} "
                         f"({ready:,} due now), {q['never'][brand]:,} in categories set to never")
            limit = MAX_NO_READ_HOURS[brand]
            if ready and (last is None or now - last > timedelta(hours=limit)):
                problems.append(f"{brand}: {ready:,} product(s) wait for their details and none was read in the "
                                f"last {limit} h (last good read "
                                f"{last.isoformat(timespec='minutes') if last else 'never'})")
    except Exception as e:
        problems.append(f"{name} is not a readable product database ({type(e).__name__}: {e})")
    finally:
        conn.close()


def check(history_path=None, db=None, state_path=None, now=None, task_run=None):
    """(lines, problems). Never raises. `task_run` = a fake schtasks runner (tests)."""
    lines, problems = [], []
    try:
        now = pdb.parse_time(now) or datetime.now()
        history = pdr.read_history(history_path or pdr.HISTORY_FILE)
        _alive(history, now, lines, problems, task_run)
        _hm_blocked(history, state_path or pdr.STATE_FILE, now, lines, problems)
        _progress(db or pdr.DB_PATH or pdb.db_path(), now, lines, problems)
    except Exception as e:
        problems.append(f"could not check the product details reader ({type(e).__name__}: {e})")
    return lines, problems


def main(argv=None):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Health check: does the slow product detail reader keep reading "
                                             "(task #438)?")
    ap.add_argument("--history", default=None, metavar="PATH")
    ap.add_argument("--db", default=None, metavar="PATH")
    ap.add_argument("--state", default=None, metavar="PATH")
    ap.add_argument("--now", default=None, metavar="ISO", help="check as of this time (tests)")
    a = ap.parse_args(argv)
    lines, problems = check(a.history, a.db, a.state, a.now)
    for line in lines:
        print(line)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Product details OK" if not problems else f"Product details: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
