"""
Health check `products-list` (task #400, see health_checks.json and CLAUDE.md "Health checks"): is the
products list (product_register.json) fresh and complete?

The owner's Products tab and later daily jobs work from this one list: every live M&S product page and H&M
colour article with its last stock check. The 01:00 M&S stock job rebuilds it (product_register.
refresh_from_local), as do `python product_register.py` and the tab's Refresh.

Read-only, stdlib only (product_register.py is stdlib too): no Ozon, M&S or H&M call, no file writes.
Fails when:
  - product_register.json is missing or corrupt, or its built_at is older than 26 h (or missing);
  - a brand with live offers in catalog_live_offer_ids.json has 0 rows;
  - a brand's row count is off its live products computed from that file. H&M: outside +-10% of the live
    10-digit articles (one colour each). M&S: the list keeps one row per M&S product page, and since the
    2026-12-22 colour check the 01:00 job reads one page per colour (a colour without a page of its own
    shares its code's first page), so the rows must lie between the live T-codes -10% (every T-code needs a
    row) and the live colour groups (offer_id without its size token = T-code + colour) +10% (never more
    than one row per colour). 2026-12-23: 5,305 rows, 4,216 T-codes, 5,699 colour groups (task #467);
  - products_summary or products_rows (the tab's helpers) raise or return nothing for a brand with rows.
A missing or unreadable catalog_live_offer_ids.json is a note (counts not compared); a brand without rows
is a problem anyway (the tab would be empty).

Prints one line per brand, the notes, one PROBLEM: line per problem, then "Products list OK" or "Products
list: N problem(s)"; exit 1 on a problem, 0 otherwise.
  python health_products_check.py
  python health_products_check.py --register PATH --live-ids PATH
"""
import argparse
import json
import os
import sys
from datetime import datetime

import product_register as pr

HERE = os.path.dirname(os.path.abspath(__file__))
REGISTER = os.path.join(HERE, pr.REGISTER_FILE)
LIVE_IDS = os.path.join(HERE, pr.LIVE_IDS_FILE)
MAX_AGE_HOURS = pr.STALE_HOURS   # 26
TOLERANCE = 0.10                 # row count within +-10% of the live groups

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def read_live(path):
    """catalog_live_offer_ids.json -> {"built": str|None, "groups": {brand: set}, "colour_groups": {brand:
    set}, "offers": {brand: int}}, or None when it is missing, unreadable or has no offer_ids list."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("offer_ids"), list):
        return None
    groups = {b: set() for b in pr.BRANDS}
    colour_groups = {b: set() for b in pr.BRANDS}
    offers = {b: 0 for b in pr.BRANDS}
    for oid in data["offer_ids"]:
        brand = pr.brand_of(oid)
        if brand is None:
            continue
        offers[brand] += 1
        if brand == "H&M":
            groups[brand].add(pr.hm_article(oid) or pr.offer_stem(oid))
        else:
            groups[brand].add(pr.ms_code([oid]))
            colour_groups[brand].add(pr.offer_stem(oid))
    return {"built": data.get("built") if isinstance(data.get("built"), str) else None,
            "groups": groups, "colour_groups": colour_groups, "offers": offers}


def check(reg, status, live, now=None):
    """(lines, problems, notes) for the register (load_with_status' pair) and read_live()'s result. Pure;
    never raises."""
    lines, problems, notes = [], [], []
    try:
        now = pr.parse_time(now) or datetime.now()
        if status == "missing" or (reg is None and status != "corrupt"):
            return lines, [f"{pr.REGISTER_FILE} missing: the products list was never built "
                           f"(python product_register.py, or tonight's 01:00 stock job)"], notes
        if status == "corrupt" or not pr.is_register(reg):
            return lines, [f"{pr.REGISTER_FILE} is corrupt (not a version {pr.VERSION} products list)"], notes
        age = pr.built_age_hours(reg, now)
        if age is None:
            problems.append(f"{pr.REGISTER_FILE} has no readable built_at")
        elif age > MAX_AGE_HOURS:
            problems.append(f"{pr.REGISTER_FILE} is {age:.0f} h old (built {reg.get('built_at')}, "
                            f"at most {MAX_AGE_HOURS} h): no job or Refresh rebuilt it")
        if live is None:
            notes.append(f"{pr.LIVE_IDS_FILE} missing or unreadable - row counts not compared with the live list")
        for brand in pr.BRANDS:
            rows = [r for r in reg["products"].values() if isinstance(r, dict) and r.get("brand") == brand]
            n = len(rows)
            text = f"{brand}: {n:,} rows"
            if live is not None:
                groups, offers = len(live["groups"][brand]), live["offers"][brand]
                colours = len((live.get("colour_groups") or {}).get(brand) or ())
                per_colour = brand == "M&S" and colours >= groups
                built = live.get('built') or '?'
                if per_colour:
                    text += (f"; live list {offers:,} offers in {groups:,} T-codes / {colours:,} colour groups "
                             f"({built})")
                else:
                    text += f"; live list {offers:,} offers in {groups:,} groups ({built})"
                if offers and not n:
                    problems.append(f"{brand}: {offers:,} live offer(s) in {pr.LIVE_IDS_FILE} but no row "
                                    f"in {pr.REGISTER_FILE}")
                elif per_colour and groups:
                    lo, hi = groups * (1 - TOLERANCE), colours * (1 + TOLERANCE)
                    if not (lo <= n <= hi):
                        problems.append(f"{brand}: {n:,} rows outside {lo:,.0f}-{hi:,.0f} ({groups:,} live "
                                        f"T-codes to {colours:,} live colour groups in {pr.LIVE_IDS_FILE}, "
                                        f"+-{TOLERANCE:.0%})")
                elif groups and not (groups * (1 - TOLERANCE) <= n <= groups * (1 + TOLERANCE)):
                    problems.append(f"{brand}: {n:,} rows vs {groups:,} live groups in {pr.LIVE_IDS_FILE} "
                                    f"(outside +-{TOLERANCE:.0%})")
            if not n:
                if live is None or not live["offers"][brand]:
                    problems.append(f"{brand}: no rows in {pr.REGISTER_FILE} (the Products tab shows nothing)")
                lines.append(text)
                continue
            try:
                summary = pr.products_summary(reg, brand, now)
                if not isinstance(summary, dict) or not summary.get("products"):
                    problems.append(f"{brand}: products_summary returned nothing")
                else:
                    text += f"; {pr.summary_text(summary)}"
            except Exception as e:
                problems.append(f"{brand}: products_summary raised {type(e).__name__}: {e}")
            try:
                if not pr.products_rows(reg, brand, now=now):
                    problems.append(f"{brand}: products_rows returned nothing")
            except Exception as e:
                problems.append(f"{brand}: products_rows raised {type(e).__name__}: {e}")
            lines.append(text)
    except Exception as e:   # a strange file is a problem, never a crash
        problems.append(f"could not check {pr.REGISTER_FILE} ({type(e).__name__}: {e})")
    return lines, problems, notes


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: is the products list (product_register.json) "
                                             "fresh and complete (task #400)?")
    ap.add_argument("--register", default=REGISTER, metavar="PATH", help="the products list file")
    ap.add_argument("--live-ids", default=LIVE_IDS, metavar="PATH", help="catalog_live_offer_ids.json")
    args = ap.parse_args(argv)
    reg, status = pr.load_with_status(path=args.register)
    lines, problems, notes = check(reg, status, read_live(args.live_ids))
    for line in lines:
        print(line)
    for note in notes:
        print(note)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Products list OK" if not problems else f"Products list: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
