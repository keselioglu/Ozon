"""
Health check for the Ozon Sales app's Overview tab (run daily by Dev Manager's health check, see
health_checks.json and CLAUDE.md "Health checks"). Owner, 2026-12-02: the Overview "is not working anymore"
-- it showed week-old numbers and "price up to date 0" after the job that fed it was retired, and nothing
noticed. This check does what the app does, then fails on what the owner would see:

  1. Rebuild the Overview data the way the app does: overview_refresh.py when it exists (the app's Refresh:
     read-only toward Ozon), else account_snapshot.py (offline).
  2. account_snapshot.json must be rebuilt just now, every source ok and younger than MAX_SOURCE_AGE_H.
  3. Offers and for-sale > 0; for every brand that has offers: stock and price "up to date" > 0.
  4. When the overview_metrics source is ok: the lowest-margin data (tasks #237/#238, the "Lowest margin
     (cost / live price)" card and the Campaigns card's lowest-margin rows) is there: a top-level
     lowest_margin block, an M&S lowest-margin offer when M&S has offers, and an M&S campaign lowest-margin
     offer when campaigns.ratio_count > 0. H&M gaps are not flagged: H&M cost capture is the 02:00 H&M
     job's concern and is checked elsewhere (log-hm-stock, H&M price up to date in 3.).
  5. The Overview tab's own helpers (kpi_cards, brand_rows, warehouse_rows, campaign_card, sales_card,
     catalog_margin_card) run on it without an error (each called as fn(snap), no `now`).

Prints one line per problem; exit 1 if there is any, 0 if the Overview is fine.
  python health_overview_check.py              rebuild, then check
  python health_overview_check.py --no-rebuild check the current account_snapshot.json only
"""
import argparse
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT = os.path.join(HERE, "account_snapshot.json")
MAX_SOURCE_AGE_H = 30
MARGIN_BRAND = "M&S"  # the brand whose lowest margin must be there (H&M: checked elsewhere)
NO_LOWEST_MARGIN = "lowest margin missing from the Overview data (overview_metrics.json has no lowest_margin)"
NO_MS_LOWEST_MARGIN = "lowest margin: no M&S offer with a cost and a live price"
NO_CAMPAIGN_LOWEST_MARGIN = "campaign lowest margin missing"
UI_HELPERS = ("kpi_cards", "brand_rows", "warehouse_rows", "campaign_card", "sales_card",
              "catalog_margin_card")
REBUILD_TIMEOUT_S = {"overview_refresh.py": 45 * 60, "account_snapshot.py": 10 * 60}

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _ts(value):
    """ISO text -> naive local datetime, None if missing/unreadable."""
    try:
        d = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def rebuild():
    """-> problem text or None."""
    script = "overview_refresh.py" if os.path.exists(os.path.join(HERE, "overview_refresh.py")) else "account_snapshot.py"
    print(f"Rebuilding the Overview data: {script}")
    try:
        p = subprocess.run([sys.executable, script], cwd=HERE, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=REBUILD_TIMEOUT_S[script])
    except subprocess.TimeoutExpired:
        return f"{script} did not finish within {REBUILD_TIMEOUT_S[script] // 60} min"
    if p.returncode:
        tail = ((p.stdout or "") + (p.stderr or "")).strip()[-800:]
        return f"{script} failed (exit code {p.returncode}): {tail}"
    return None


def check_snapshot(snap, now=None, rebuilt=True):
    """Problems (list of text) in an account_snapshot.json dict."""
    now = now or datetime.now()
    problems = []
    built = _ts(snap.get("built_at"))
    if built is None:
        problems.append("account_snapshot.json has no built_at")
    elif rebuilt and now - built > timedelta(hours=2):
        problems.append(f"account_snapshot.json was not rebuilt (built {snap.get('built_at')})")
    for name, src in sorted((snap.get("sources") or {}).items()):
        src = src or {}
        if src.get("status") != "ok":
            problems.append(f"source {name}: {src.get('status') or 'unknown status'}")
            continue
        at = _ts(src.get("built")) or _ts(src.get("mtime"))
        if at is not None and now - at > timedelta(hours=MAX_SOURCE_AGE_H):
            problems.append(f"source {name} is {int((now - at).total_seconds() // 3600)} h old "
                            f"(max {MAX_SOURCE_AGE_H} h): the Overview shows old numbers")
    total = snap.get("total") or {}
    for key in ("offers", "for_sale"):
        if not total.get(key):
            problems.append(f"total {key} is {total.get(key)!r}")
    for brand, b in sorted((snap.get("brands") or {}).items()):
        if not (b or {}).get("offers"):
            continue
        for key in ("stock_up_to_date", "price_up_to_date"):
            if not b.get(key):
                why = ((snap.get("notes") or {}).get(key) or {}).get(brand) if isinstance(
                    (snap.get("notes") or {}).get(key), dict) else None
                problems.append(f"{brand}: {key.replace('_', ' ')} is {b.get(key)!r} of {b['offers']} offers"
                                + (f" ({why})" if why else ""))
    if ((snap.get("sources") or {}).get("overview_metrics") or {}).get("status") == "ok":
        problems += check_lowest_margin(snap)
    return problems


def _has_offer(entry):
    return isinstance(entry, dict) and isinstance(entry.get("offer_id"), str) and bool(entry["offer_id"].strip())


def _positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def check_lowest_margin(snap):
    """Problems when the Overview's lowest-margin data is missing (check_snapshot calls it only when the
    overview_metrics source is ok): no top-level lowest_margin block; M&S has offers but no M&S
    lowest-margin offer (the Lowest margin card shows a dash); campaigns.ratio_count > 0 but no M&S
    campaign lowest-margin offer (the Campaigns card's lowest-margin row shows a dash). H&M gaps are not
    flagged (see the module docstring)."""
    problems = []
    lm = snap.get("lowest_margin")
    if not isinstance(lm, dict):
        problems.append(NO_LOWEST_MARGIN)
    else:
        offers = ((snap.get("brands") or {}).get(MARGIN_BRAND) or {}).get("offers")
        by_brand = lm.get("brands") if isinstance(lm.get("brands"), dict) else {}
        if _positive(offers) and not _has_offer(by_brand.get(MARGIN_BRAND)):
            problems.append(NO_MS_LOWEST_MARGIN)
    campaigns = snap.get("campaigns")
    if isinstance(campaigns, dict) and _positive(campaigns.get("ratio_count")):
        c_lm = campaigns.get("lowest_margin") if isinstance(campaigns.get("lowest_margin"), dict) else {}
        if not _has_offer(c_lm.get(MARGIN_BRAND)):
            problems.append(NO_CAMPAIGN_LOWEST_MARGIN)
    return problems


def load_ui():
    loader = importlib.machinery.SourceFileLoader("planner_ui", os.path.join(HERE, "planner_ui.pyw"))
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def check_ui_helpers(snap, ui=None):
    """The Overview tab's helpers on this snapshot -> problems."""
    problems = []
    try:
        ui = ui or load_ui()
    except Exception as e:  # noqa: BLE001
        return [f"planner_ui.pyw does not load: {type(e).__name__}: {e}"]
    for name in UI_HELPERS:
        fn = getattr(ui, name, None)
        if fn is None:
            problems.append(f"planner_ui.{name} is missing (update this check if it was renamed)")
            continue
        try:
            out = fn(snap)
        except Exception as e:  # noqa: BLE001
            problems.append(f"planner_ui.{name} failed: {type(e).__name__}: {e}")
            continue
        if not out:
            problems.append(f"planner_ui.{name} returned nothing")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check of the Ozon Sales app's Overview tab.")
    ap.add_argument("--no-rebuild", action="store_true", help="check the current account_snapshot.json only")
    args = ap.parse_args(argv)
    problems = []
    if not args.no_rebuild:
        p = rebuild()
        if p:
            problems.append(p)
    try:
        with open(SNAPSHOT, encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError) as e:
        problems.append(f"account_snapshot.json unreadable: {e}")
        snap = None
    if snap is not None:
        problems += check_snapshot(snap, rebuilt=not args.no_rebuild)
        problems += check_ui_helpers(snap)
        total = snap.get("total") or {}
        print(f"Overview: {total.get('offers')} offers, {total.get('for_sale')} for sale, stock up to date "
              f"{total.get('stock_up_to_date')}, price up to date {total.get('price_up_to_date')}")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("Overview OK" if not problems else f"Overview: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
