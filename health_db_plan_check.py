"""
Health check `new-products-db-plan` (task #440, epic #435 phase 5; see health_checks.json and CLAUDE.md "Health
checks"): can the app's New Product Adding tab plan from the product database, and does that plan keep its rules?

The tab shows, per category, what the product database has ready, what tonight's run would add by the owner's
saved priorities and the day's number, the reserve and what still waits for details / mapping
(product_rules.db_candidates / db_plan over product_db.plan_rows). When the database is not usable
(product_db.usable_for_plan: missing, unreadable, last sync older than 30 h, nothing ready) the tab falls back to
the site-list plan with a visible note.

Read-only (a mode=ro SQLite connection and the saved rules file), stdlib + product_db / product_rules /
daily_plan (+ planner_ui's pure text helpers): no site or Ozon call, no writes.
Fails when:
  - the database is not usable for a plan (the tab is planning from the site list: the reason is named);
  - the plan helpers fail or return a broken plan;
  - tonight's total is above the day's number, H&M's above the H&M limit, a category's tonight + reserve is above
    its ready offers, the reserve is above its target (100% of the day's number), a 'never' category is planned,
    or a product is both planned and reserve;
  - the tab's text helpers (the category cells and the summary lines) raise or give no text.

Prints one summary line, the categories that run out, one PROBLEM: line per problem, then "DB plan OK" or
"DB plan: N problem(s)"; exit 1 on a problem, 0 otherwise. Never a traceback.
  python health_db_plan_check.py
  python health_db_plan_check.py --db PATH --rules PATH --now 2026-12-20T11:00:00
"""
import argparse
import os
import sys

import product_db as pdb
import product_rules

HERE = os.path.dirname(os.path.abspath(__file__))


def _ui():
    import planner_ui
    return planner_ui


def helper_problems(plan, info, ui=None):
    """The tab's text helpers run on this plan and give texts. -> problems. Never raises."""
    try:
        ui = ui or _ui()
        by_key = plan.get("by_key") or {}
        for key, stats in by_key.items():
            for col in product_rules.DB_COLUMNS:
                text = ui.db_cell_text(stats, col, True, stats.get("level"))
                if not isinstance(text, str):
                    return [f"the tab's cell helper gave no text for {key} / {col}"]
            if not ui.db_cell_text(stats, "ready", True, stats.get("level")):
                return [f"the tab's cell helper gave an empty Ready in DB cell for {key}"]
        texts = (ui.db_ready_text(plan.get("totals")), ui.db_asof_text(info.get("last_sync")),
                 ui.planned_summary_text(plan.get("total") or 0, len(plan.get("products") or []),
                                         plan.get("daily") or 0, plan.get("reserve_total") or 0)[0],
                 ui.planned_title_text(plan, plan.get("daily") or 0, plan.get("reserve_total") or 0),
                 ui.plan_fallback_text("test"))
        if not all(isinstance(t, str) and t for t in texts):
            return ["the tab's summary helpers gave an empty text"]
        if not texts[0].startswith("Ready in the database:") or not texts[1].startswith("database as of "):
            return ["the tab's summary lines changed their wording (Ready in the database / database as of)"]
        return []
    except Exception as e:
        return [f"the New Product Adding tab's database helpers fail ({type(e).__name__}: {e})"]


def check(path, rules, now=None, ui=None):
    """(lines, problems) for the database at path with these rules. Never raises."""
    lines, problems = [], []
    try:
        ok, reason, info = pdb.usable_for_plan(path, now)
        if not ok:
            return lines, [f"the New Product Adding tab is planning from the site list: {reason} "
                           f"({product_rules.PLAN_FALLBACK_NOTE})"]
        rows = pdb.plan_rows(path)
        cands = product_rules.db_candidates(rows, rules)
        plan = product_rules.db_plan(rows, rules)
        if not cands["candidates"]:
            problems.append("the database is usable but db_candidates found no ready product")
        problems += product_rules.db_plan_problems(plan, rules)
        totals = plan.get("totals") or {}
        lines.append(f"DB plan ({product_rules.db_asof_text(info.get('last_sync'))}): ready "
                     f"{totals.get('ready_products', 0):,} product(s) / {totals.get('ready_offers', 0):,} offer(s); "
                     f"tonight {plan.get('total', 0):,} of {plan.get('daily', 0):,} offer(s) from "
                     f"{len(plan.get('products') or []):,} product(s); reserve {plan.get('reserve_total', 0):,} of "
                     f"{plan.get('reserve_target', 0):,}; waiting for details {totals.get('needs_details', 0):,}, "
                     f"for mapping {totals.get('needs_mapping', 0):,}")
        short = sorted(k for k, s in (plan.get("by_key") or {}).items() if s.get("short"))
        if short:
            more = f" +{len(short) - 8} more" if len(short) > 8 else ""
            lines.append(f"categories running out (fewer ready offers than their share): "
                         f"{', '.join(short[:8])}{more}")
        if not plan.get("error"):
            problems += helper_problems(plan, info, ui)
    except Exception as e:
        problems.append(f"the database plan check failed ({type(e).__name__}: {e})")
    return lines, problems


def main(argv=None):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Health check: the New Product Adding tab's plan from the product "
                                             "database (task #440).")
    ap.add_argument("--db", default=None, metavar="PATH", help="the database file")
    ap.add_argument("--rules", default=None, metavar="PATH", help="the rules file (new_product_rules.json)")
    ap.add_argument("--now", default=None, metavar="ISO", help="check as of this time (tests)")
    args = ap.parse_args(argv)
    rules = product_rules.load_rules(args.rules or os.path.join(HERE, product_rules.RULES_FILE))
    lines, problems = check(args.db or pdb.db_path(), rules, args.now)
    for line in lines:
        print(line)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("DB plan OK" if not problems else f"DB plan: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
