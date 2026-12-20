"""
Health check `product-db` (task #436, see health_checks.json and CLAUDE.md "Health checks"): is the product
database (product_db.sqlite) there, fresh and sane?

Epic #435 (owner 2026-12-20): the nightly new-products job is to pick ready products from this database
instead of discovering them at night. site_products.py (the first step of the 00:10 job) syncs it from the
local product list; `python product_db.py` does the same by hand.

Read-only (a query_only connection), stdlib + product_db: no site or Ozon call, no writes.
Fails when:
  - product_db.sqlite is missing, not a SQLite database, has no products table or can't be read;
  - the last sync (meta last_sync_at) is missing, unreadable or older than 26 h (exactly 26 h passes);
  - M&S or H&M has no rows;
  - a row has a status outside product_db.STATUSES (the count and the first 5 keys are named).

Task #439 (mapping_check): every product with fresh details (read in the last 14 days, supported, not on Ozon,
not gone) has its three map statuses (category / size / colour), each from its allowed set (the count and the
first 5 keys are named otherwise), and the mapping worklist helper runs on this database. Notes, not failures:
a database from before the map columns, no product with details yet, and products that wait for their first
mapping because no remap has run yet (Ozon's dictionaries not cached: ozon_dictionaries.json).

Prints one line per brand, the last sync, the last sync's notes, one PROBLEM: line per problem, then "Product
database OK" or "Product database: N problem(s)"; exit 1 on a problem, 0 otherwise.
  python health_product_db_check.py
  python health_product_db_check.py --db PATH --now 2026-12-20T11:00:00
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta

import product_db as pdb

MAX_AGE_HOURS = 26


def check(path, now=None):
    """(lines, problems, notes) for the database at path. Never raises."""
    lines, problems, notes = [], [], []
    name = os.path.basename(str(path))
    try:
        now = pdb.parse_time(now) or datetime.now()
        if not os.path.isfile(path):
            return lines, [f"{name} missing: the product database was never built (python product_db.py, "
                           f"or tonight's 00:10 new products job)"], notes
        try:
            conn = pdb.connect(path, readonly=True)
        except Exception as e:
            return lines, [f"{name} can't be opened ({type(e).__name__}: {e})"], notes
        try:
            try:
                by = {}
                for brand, status, n in conn.execute(
                        "SELECT brand, status, COUNT(*) FROM products GROUP BY brand, status"):
                    by.setdefault(brand, {})[status if status is not None else ""] = n
                meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            except Exception as e:
                return lines, [f"{name} is not a readable product database ({type(e).__name__}: {e})"], notes
            for brand in pdb.BRANDS:
                lines.append(pdb.brand_line(brand, by.get(brand) or {}))
                if not sum((by.get(brand) or {}).values()):
                    problems.append(f"{brand}: no rows in {name} (the job has nothing to pick from)")
            synced = pdb.parse_time(meta.get("last_sync_at"))
            lines.append(f"last sync {meta.get('last_sync_at') or 'never'} "
                         f"(list built {meta.get('source_built_at') or '?'})")
            if synced is None:
                problems.append(f"{name} has no readable last sync time")
            else:
                age = (now - synced).total_seconds() / 3600
                if age > MAX_AGE_HOURS:
                    problems.append(f"{name} was last synced {age:.0f} h ago ({meta.get('last_sync_at')}, at "
                                    f"most {MAX_AGE_HOURS} h): the product list step of the new products job "
                                    f"did not update it")
            try:
                last = json.loads(meta.get("last_sync_result") or "{}")
                notes += [str(n) for n in (last.get("notes") or [])]
            except Exception:
                pass
            marks = ", ".join("?" * len(pdb.STATUSES))
            bad = conn.execute(f"SELECT COUNT(*) FROM products WHERE status IS NULL OR status NOT IN ({marks})",
                               pdb.STATUSES).fetchone()[0]
            if bad:
                first = [f"{b} {k} ({s})" for b, k, s in conn.execute(
                    f"SELECT brand, product_key, status FROM products WHERE status IS NULL OR status NOT IN "
                    f"({marks}) ORDER BY brand, product_key LIMIT 5", pdb.STATUSES)]
                problems.append(f"{bad:,} row(s) with a status outside {', '.join(pdb.STATUSES)}: "
                                + ", ".join(first))
        finally:
            conn.close()
    except Exception as e:   # a strange file is a problem, never a crash
        problems.append(f"could not check {name} ({type(e).__name__}: {e})")
    return lines, problems, notes


def mapping_check(path, now=None):
    """(lines, problems, notes) for the map statuses (task #439). Read-only; never raises. Nothing for a
    missing / unreadable database (check() reports that)."""
    lines, problems, notes = [], [], []
    try:
        import product_mapping
        now = pdb.parse_time(now) or datetime.now()
        if not os.path.isfile(path):
            return lines, problems, notes
        conn = pdb.connect(path, readonly=True)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
            if not cols:
                return lines, problems, notes
            if "colour_map_status" not in cols:
                notes.append("map status: database from before task #439 (no map columns yet; the next sync "
                             "adds them) - not checked")
                return lines, problems, notes
            cutoff = (now - timedelta(days=pdb.DETAILS_MAX_AGE_DAYS)).isoformat(timespec="seconds")
            rows = conn.execute(
                "SELECT brand, product_key, category_map_status, size_map_status, colour_map_status, status "
                "FROM products WHERE supported = 1 AND on_ozon = 0 AND gone_at IS NULL "
                "AND details_read_at IS NOT NULL AND details_read_at >= ? ORDER BY brand, product_key",
                (cutoff,)).fetchall()
            remapped = conn.execute("SELECT 1 FROM meta WHERE key = 'mapping'").fetchone() is not None
        finally:
            conn.close()
        if not rows:
            notes.append("map status: no product with fresh details yet - not checked")
        missing = [r for r in rows if None in (r[2], r[3], r[4])]
        allowed = ((2, "category", pdb.CATEGORY_MAP), (3, "size", pdb.SIZE_MAP), (4, "colour", pdb.COLOUR_MAP))
        bad = [(r, name) for r in rows for i, name, ok in allowed if r[i] is not None and r[i] not in ok]
        if missing and not remapped:
            notes.append(f"map status: {len(missing):,} product(s) with details wait for their first mapping "
                         f"(no remap has run yet: Ozon's dictionaries were not cached; python product_mapping.py "
                         f"--cache-dictionaries, then python product_db.py --remap)")
        elif missing:
            problems.append(f"{len(missing):,} product(s) with fresh details have no category / size / colour "
                            f"map status: " + ", ".join(f"{r[0]} {r[1]}" for r in missing[:5]))
        if bad:
            problems.append(f"{len(bad):,} map status value(s) outside the allowed sets: "
                            + ", ".join(f"{r[0]} {r[1]} ({name} {r[2 + ('category', 'size', 'colour').index(name)]!r})"
                                        for r, name in bad[:5]))
        if rows:
            done = len(rows) - len(missing)
            lines.append(
                f"map status: {done:,} of {len(rows):,} product(s) with fresh details mapped - category ok "
                f"{sum(r[2] == 'ok' for r in rows):,}, sizes ok {sum(r[3] == 'ok' for r in rows):,} (partial "
                f"{sum(r[3] == 'partial' for r in rows):,}), colour ok {sum(r[4] == 'ok' for r in rows):,}, "
                f"ready {sum(r[5] == 'ready' for r in rows):,}")
        try:
            groups = product_mapping._worklist(path)
            lines.append(f"mapping worklist: {len(groups):,} group(s)"
                         + (": " + "; ".join(f"{g['brand']} {g['group']} {g['products']:,}" for g in groups[:3])
                            if groups else ""))
        except Exception as e:
            problems.append(f"the mapping worklist can't be built ({type(e).__name__}: {e})")
    except Exception as e:
        problems.append(f"could not check the map statuses ({type(e).__name__}: {e})")
    return lines, problems, notes


def main(argv=None):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Health check: is the product database (product_db.sqlite) "
                                             "there, fresh and sane (task #436)?")
    ap.add_argument("--db", default=None, metavar="PATH", help="the database file")
    ap.add_argument("--now", default=None, metavar="ISO", help="check as of this time (tests)")
    args = ap.parse_args(argv)
    lines, problems, notes = check(args.db or pdb.db_path(), args.now)
    if lines:   # the database could be read: the map statuses too (task #439)
        more = mapping_check(args.db or pdb.db_path(), args.now)
        lines, problems, notes = lines + more[0], problems + more[1], notes + more[2]
    for line in lines:
        print(line)
    for note in notes:
        print(note)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Product database OK" if not problems else f"Product database: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
