"""
Ozon Sales -- tabbed desktop app (one ttk.Notebook window).

Tabs, in order:
  * Overview -- account status from account_snapshot.json (version 2):
    KPI cards (Total SKUs / For sale / Stock up to date (72h) / Price up to
    date (24h), each with the M&S / H&M / Other split and its share of total
    SKUs), Brands (SKUs / for sale + Total), Warehouses (live SKUs and
    avg / min / max live price in USD), a 'Lowest margin (cost / live price)'
    card under Warehouses (catalog_margin_card: per brand, M&S and H&M, the
    live offer with the highest cost / live Ozon price %, '$cost / $price' and
    its Offer ID), a 'Sales last 48 hours' card (from overview_metrics,
    warning colour when metrics_built_at is older than 26h: revenue, orders,
    SKUs, avg cost/sale, warehouse small / regular and brand sale % as whole
    numbers, the max cost/sale % sold with its offer, the % of units sold
    from campaigns) and an 'AI spend (Anthropic API)' card (last day and the
    7-day average from ai_usage.jsonl). The Brands table's For sale cells add
    the brand's for-sale % ('12,345 (85%)'). The Campaigns card was removed
    from the tab (task #427; campaign_card() stays for the health check).
    One click on an Offer ID copies it ('copied <id>' for 2 s; a Label with a
    click binding, so Refresh stays the tab's only button). 'data as of' is
    12pt bold, green when built_at is at most 24h old and no input is old,
    red otherwise (also when built_at is missing); then any source that
    isn't ok and the 'Old inputs (over 26h)' line (stale_inputs()).
    Under the KPI cards two column stacks: Brands, Warehouses, Lowest margin
    | Sales, AI spend (so it fits the default 1180x780 window, also with two
    warning lines); when the window is shorter the body scrolls, with a
    scrollbar only then. daily_run.py and the 10am report, which used to
    rebuild all of this, are retired.
    Refresh runs overview_refresh.py (read-only toward Ozon: catalog_status.py
    -> daily_report.py --overview-metrics-only -> account_snapshot.py) and
    reloads. On open, when needs_auto_refresh() says the snapshot is missing,
    corrupt, older than 26h or built on old Ozon inputs, the same refresh
    starts once per app session. On open and every 15 min the tab also
    rebuilds just the snapshot (offline account_snapshot.py) when
    snapshot_needs_rebuild() says it is over 1h old or older than one of its
    input files. All of it runs on a worker thread, never two runs at once.
  * Daily tasks -- view-only status (DailyTasksTab): scheduled MandsOzon* /
    OzonSales_* tasks, one scrollable card per task (build_task_sections:
    display name via TASK_DISPLAY_NAMES, next run, last run, coloured result
    and metrics from task_status' task_metrics: three stock metrics on the
    MS / H&M stock cards, six on the others), then collect errors and a
    footnote. There is no latest-daily_run panel, per-step list or stale
    banner. Data comes from task_status.collect_status() on a worker thread;
    Refresh (the only button) or the 60s auto-refresh, never two collects at
    once.
  * New Product Adding (opens first; class PrioritizationTab, alias
    NewProductAddingTab) -- the URL targets per brand x sub category from
    new_product_plan.json, plus the daily offer plan (daily_plan.json).
  * Products (ProductsTab, task #400) -- every live M&S product page and H&M
    colour article from product_register.json with its last stock check
    (time, result, read via, next due), stock on Ozon and cost: 'list as of'
    (warning colour past 26h), one summary line per brand, Brand / Search /
    Overdue only / Sort filters (pure helpers products_rows /
    products_summary from product_register.py), overdue rows highlighted,
    double-click opens the product page. Refresh (its only button) rebuilds
    the list from the local job files on a worker thread
    (product_register.refresh_from_local: no Ozon, M&S or H&M call); on
    open and every 15 min it rebuilds it the same way when
    product_register.needs_rebuild sees a job file newer than the list.

Later tasks add or replace tabs through the module-level hook
register_tab(name, builder), usable as a plain call or as a decorator;
builder(app, parent) gets the OzonSalesApp shell (root, tk, ttk, post, px,
label, button) and a tk.Frame already added to the notebook. Tabs must hand
worker-thread results back through app.post (the shell's single queue) and
never touch Tk from a thread or start their own poll loop.

New Product Adding tab:
  * header: Ozon daily_create quota (live read of /v4/product/info/limit,
    'unknown' if it fails), today's plan created/planned
    (new_items_submitted.json), deferred queue size, and per-brand catalog
    numbers from catalog_status.json
  * URL table (scrollable grid, new_product_plan.build_rows over
    category_inventory.json + new_product_plan.json): Brand | Sub category |
    Priority (Very high..Very low; changing it re-sorts the rows) | Total
    URLs | Eligible URLs | URLs to add (int entry, warning colour above
    eligible) | Add all / Add half. The H&M row is read-only ('—', no add
    pipeline yet / website check pending). Save writes new_product_plan.json
    (blocked while new_product_plan.validate_plan reports errors). 'Add a new
    website' opens a form whose Create epic calls new_sources.create_request
    (new_source_requests.json + an EPIC block under '## Todo' in TASKS.md;
    the URL is never fetched). These targets are saved only: the scheduled
    upload still caps by the daily plan (offers).
  * daily-plan editor: Default / Today / Today+1..+7 overrides, total, fill
    remainder, Save (daily_plan.save_plan, blocked while
    daily_plan.validate_plan reports errors), Clear override
  * 'Daily plan allocations (offers)' (collapsed by default): the old
    offer-allocation table (double-click Allocation to edit; H&M read-only)
    with Spread evenly / By pool size
  * actions: Refresh numbers, Full site walk (slow), Preview today's split
    (upload_to_ozon.py --dry-run)

The app is still READ-ONLY toward Ozon: the only Ozon call is the quota read, and the only
scripts it starts are the read-only snapshots (catalog_status.py, category_inventory.py, the offline
account_snapshot.py, overview_refresh.py which chains catalog_status.py,
daily_report.py --overview-metrics-only and account_snapshot.py) plus the upload's --dry-run.
Uploads happen in the scheduled runs, never from here. Every Ozon call and
subprocess runs off the UI thread; results come back through a queue
that the UI thread drains on a root.after poll.

Started from the Desktop shortcut made by install_desktop_shortcut.py. Tkinter + standard library only.
"""
import copy
import json
import os
import queue
import subprocess
import sys
import threading
from datetime import date as _date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent

# pythonw has no console: sys.stdout/stderr are None, and some repo modules
# call sys.stdout.reconfigure() at import. Point them at a log file first.
if sys.stdout is None or sys.stderr is None:
    try:
        _log = open(HERE / "planner_ui_log.txt", "w", encoding="utf-8", buffering=1)
    except OSError:
        _log = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = _log
    if sys.stderr is None:
        sys.stderr = _log

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import daily_plan  # noqa: E402  (pure logic + local JSON; never calls Ozon)
import new_product_plan  # noqa: E402  (pure logic + local JSON; never calls Ozon)
import new_sources  # noqa: E402  (offline: local JSON + TASKS.md; never fetches the URL)
import colour_on_ozon  # noqa: E402  (owner 2026-12-22: the "on Ozon per colour" rule text; stdlib only, no site / Ozon call)
import product_mapping  # noqa: E402  (task #439: the mapping worklist of that database; imports only product_db)
import product_db  # noqa: E402  (the Product DB tab: a read-only SQLite connection, never calls Ozon / M&S / H&M)
import product_weekly_check  # noqa: E402  (task #442: the Weekly check card reads its saved report; stdlib + product_db)
import product_register  # noqa: E402  (the Products tab's list: local job files only, never calls Ozon / M&S / H&M)
import oysho_rules  # noqa: E402  (task #459: the Oysho job's oysho_rules.json and its category rows; local files only)
import product_rules  # noqa: E402  (pure logic + local JSON; refresh_live_snapshot pages the Ozon product list via catalog_status, worker thread only)
import task_status  # noqa: E402  (read-only: local JSON + a scheduler query, never changes a task)

INVENTORY_FILE = "category_inventory.json"
HM_INVENTORY_FILE = "hm_inventory.json"
CATALOG_STATUS_FILE = "catalog_status.json"
DEFERRED_FILE = "deferred_items.json"
NEW_ITEMS_LOG = "new_items_submitted.json"
PLAN_FILE = daily_plan.PLAN_FILE

MS, HM = "M&S", "H&M"
DEFAULT_KEY = "Default"
OVERRIDE_DAYS = 7
HM_NOTE = "no add pipeline yet"

# The ONLY Ozon endpoint this app may call -- a read. Enforced in ozon_read().
QUOTA_ENDPOINT = "/v4/product/info/limit"
READ_ONLY_ENDPOINTS = frozenset({QUOTA_ENDPOINT})

# Every subprocess the app can start. None of them writes to Ozon (all are
# read-only toward Ozon): catalog_status.py / category_inventory.py are
# read-only snapshots, account_snapshot.py is offline (local JSON only, writes
# just the local account_snapshot.json), overview_refresh.py only chains
# catalog_status.py -> daily_report.py --overview-metrics-only (campaign and
# sales reads -> overview_metrics.json; no GitHub post or Telegram) ->
# account_snapshot.py, and the upload only runs with --dry-run (exits
# before /v3/product/import).
COMMANDS = {
    "catalog_status": ["catalog_status.py"],
    "inventory": ["category_inventory.py"],
    "walk": ["category_inventory.py", "--walk"],
    "preview": ["upload_to_ozon.py", "--dry-run"],
    "account_snapshot": ["account_snapshot.py"],
    "overview_refresh": ["overview_refresh.py"],
    "price_management": ["price_management.py"],
}
TIMEOUTS = {"catalog_status": 15 * 60, "inventory": 15 * 60, "walk": 8 * 3600, "preview": 30 * 60,
            "account_snapshot": 5 * 60, "overview_refresh": 40 * 60, "price_management": 15 * 60}

BG, CARD, FG, MUTED, LINE = "#1c1c1a", "#262624", "#ecebe7", "#a09f9a", "#3a3a37"
STATUS = {"good": "#3fa66a", "warning": "#d9a43a", "serious": "#e07b39", "critical": "#e5534b", "running": "#4c8bf5"}
FONT = "Segoe UI"
DIM = "#6b6a66"
LINK = "#6ea8fe"   # the category table's clickable URLs
# Accent palette (task #431, owner "more colour and stronger headings"): Ozon blue. ACCENT (lighter, for text
# on the dark background: tab titles, totals), OZON_BLUE (backgrounds with white text: table headings, the
# selected notebook tab, accent buttons), ACCENT_SOFT (the card title strips), ON_ACCENT (text on blue).
OZON_BLUE = "#005bff"
ACCENT = "#4c8bf5"
ACCENT_ACTIVE = "#2f74ff"   # hover on a blue background
ACCENT_SOFT = "#2c3550"
ON_ACCENT = "#ffffff"
BRAND_COLORS = {"M&S": "#4fc58a", "H&M": "#ff6b74", "Other": "#b49cf0", "Oysho": "#f0a6c8"}   # Oysho: task #459
TAB_TITLE_SIZE = 16
CARD_TITLE_SIZE = 10
POLL_MS = 100

COLUMNS = [  # (key, heading, width)
    ("brand", "Brand", 60),
    ("category", "Category", 110),
    ("live", "Live", 70),
    ("crawled_not_live", "Crawled, not live", 115),
    ("deferred", "Deferred", 70),
    ("discovered_est", "Discovered (est. offers)", 150),
    ("created_today", "Created today", 95),
    ("created_7d", "Created 7d", 80),
    ("allocation", "Allocation", 125),
    ("days_of_supply", "Days of supply", 100),
]


# --- Data loading (pure / local files only) -------------------------------------

def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def deferred_count(deferred_items):
    return len(deferred_items) if isinstance(deferred_items, list) else 0


def created_today_total(new_items_log, today):
    """Offers created today (UTC) per new_items_submitted.json."""
    if not isinstance(new_items_log, dict) or new_items_log.get("date") != today:
        return 0
    return sum(1 for o in new_items_log.get("new_offer_ids") or [] if isinstance(o, str))


def created_from_history(inventory, today, days=7):
    """{"today": {label: n}, "7d": {label: n}} from category_inventory.json's
    created_history (M&S only -- the only brand with an add pipeline)."""
    out = {"today": {}, "7d": {}}
    hist = (inventory or {}).get("created_history") or []
    t = _date.fromisoformat(today)
    window = {(t - timedelta(days=i)).isoformat() for i in range(days)}
    for entry in hist:
        if not isinstance(entry, dict) or entry.get("date") not in window:
            continue
        for label, n in (entry.get("by_category") or {}).items():
            if not isinstance(n, int):
                continue
            out["7d"][label] = out["7d"].get(label, 0) + n
            if entry["date"] == today:
                out["today"][label] = n
    return out


def merge_created_today(created, by_cat_counter):
    """Replaces created['today'] with a fresher daily_plan.created_today()
    split ({(brand, label): n}) and lifts the 7d numbers to match."""
    out = copy.deepcopy(created)
    old_today = out.get("today") or {}
    new_today = {label: n for (brand, label), n in (by_cat_counter or {}).items() if brand == MS}
    for label in set(old_today) | set(new_today):
        delta = new_today.get(label, 0) - old_today.get(label, 0)
        out["7d"][label] = max(0, out["7d"].get(label, 0) + delta)
    out["today"] = new_today
    return out


def pool_size(row):
    """Offers available to add for a row: crawled + deferred + discovered."""
    return sum(row.get(k) or 0 for k in ("crawled_not_live", "deferred", "discovered_est"))


def days_of_supply(pool, allocation):
    if not allocation:
        return None
    return round(pool / allocation, 1)


def build_rows(inventory, catalog_status, plan_day, created, hm_inventory=None, hm_created=None):
    """Table rows for one plan day. inventory: category_inventory.json dict
    (or None); catalog_status: catalog_status.json dict (or None); plan_day:
    {"total", "allocations", "fill_remainder"}; created: created_from_history()
    shape; hm_inventory: hm_inventory.json (or None); hm_created: {label: n}
    created today for H&M. One editable row per daily_plan category for each
    brand (H&M add pipeline since 2026-11-25: run_new_products.py)."""
    created = created or {}
    allocs = ((plan_day or {}).get("allocations") or {})
    brands = (inventory or {}).get("brands") or {}
    ms_cats = (brands.get(MS) or {}).get("categories") or {}
    rows = []
    for label in daily_plan.CATEGORY_LABELS.values():
        c = ms_cats.get(label) or {}
        row = {
            "brand": MS, "category": label,
            "live": c.get("live_offers", 0),
            "crawled_not_live": c.get("crawled_not_live_offers", 0),
            "deferred": c.get("deferred_offers", 0),
            "discovered_est": c.get("discovered_not_live_offers_est", 0),
            "created_today": (created.get("today") or {}).get(label, 0),
            "created_7d": (created.get("7d") or {}).get(label, 0),
            "allocation": (allocs.get(MS) or {}).get(label, 0),
            "editable": True, "note": "",
        }
        row["pool"] = pool_size(row)
        row["days_of_supply"] = days_of_supply(row["pool"], row["allocation"])
        rows.append(row)

    hm_counts = (hm_inventory or {}).get("counts") or {}
    hm_created = hm_created or {}
    for label in daily_plan.CATEGORY_LABELS.values():
        c = hm_counts.get(label) or {}
        row = {
            "brand": HM, "category": label,
            "live": None,  # Ozon doesn't tell us an H&M offer's category without a full attribute read
            "crawled_not_live": None, "deferred": None,
            "discovered_est": c.get("offers", 0) if hm_inventory else None,
            "created_today": hm_created.get(label, 0), "created_7d": None,
            "allocation": (allocs.get(HM) or {}).get(label, 0),
            "editable": True, "note": "",
        }
        row["pool"] = pool_size(row)
        row["days_of_supply"] = days_of_supply(row["pool"], row["allocation"])
        rows.append(row)
    return rows


def is_editable(row):
    return bool(row and row.get("editable"))


def fmt_cell(key, row):
    if key == "allocation" and not is_editable(row):
        return HM_NOTE
    v = row.get(key)
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:,.1f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def quota_text(quota):
    """(value, sub) for the quota card. quota None -> 'unknown'."""
    if not isinstance(quota, dict) or not isinstance(quota.get("limit"), int) \
            or not isinstance(quota.get("usage"), int):
        return "unknown", "live read failed or not done yet"
    rem = quota["limit"] - quota["usage"]
    return f"{quota['usage']:,} / {quota['limit']:,}", f"{rem:,} left · resets {quota.get('reset_at') or '?'}"


def brand_cards(catalog_status):
    """[(brand, value, sub)] for brands with live offers, from catalog_status.json."""
    out = []
    for brand, x in ((catalog_status or {}).get("brands") or {}).items():
        if not isinstance(x, dict) or not x.get("live"):
            continue
        def n(k):
            v = x.get(k)
            return f"{v:,}" if isinstance(v, int) else "—"
        out.append((brand, f"{n('live')} live",
                    f"{n('for_sale')} for sale\n"
                    f"stock ✓ {n('stock_fresh')} · price ✓ {n('price_fresh')}"))
    return out


# --- Plan editing (pure) -------------------------------------------------------

def day_keys(today):
    """Selector options: Default, then today and the next OVERRIDE_DAYS days."""
    t = _date.fromisoformat(today)
    return [DEFAULT_KEY] + [(t + timedelta(days=i)).isoformat() for i in range(OVERRIDE_DAYS + 1)]


def day_label(key, today):
    if key == DEFAULT_KEY:
        return DEFAULT_KEY
    n = (_date.fromisoformat(key) - _date.fromisoformat(today)).days
    rel = "Today" if n == 0 else f"Today+{n}"
    return f"{rel}  {key}"


def first_planned_day(plan, today):
    """The day the tab opens on: today or the first coming day (within the selector's range)
    that has an override, else Default -- so the numbers the next run will use are on screen."""
    for key in day_keys(today)[1:]:
        if has_override(plan, key):
            return key
    return DEFAULT_KEY


def planned_offers(day, brand, label):
    n = ((day or {}).get("allocations") or {}).get(brand, {}).get(label)
    return n if isinstance(n, int) and not isinstance(n, bool) else 0


def has_override(plan, key):
    return key != DEFAULT_KEY and key in (plan.get("overrides") or {})


def get_day(plan, key):
    """Editable copy of the day: the default, the date's override, or (no
    override yet) a copy of the default to start from."""
    if key != DEFAULT_KEY and key in (plan.get("overrides") or {}):
        src = plan["overrides"][key]
    else:
        src = plan.get("default") or daily_plan.default_plan()["default"]
    return {
        "total": src.get("total", daily_plan.DEFAULT_TOTAL),
        "allocations": copy.deepcopy(src.get("allocations") or {}),
        "fill_remainder": src.get("fill_remainder", True),
    }


def _clean_day(day):
    allocs = {}
    for brand, cats in (day.get("allocations") or {}).items():
        kept = {lbl: n for lbl, n in cats.items() if n}
        if kept:
            allocs[brand] = kept
    return {"total": day["total"], "allocations": allocs, "fill_remainder": bool(day["fill_remainder"])}


def set_day(plan, key, day):
    """New plan with `day` stored as the default or as the date's override."""
    out = copy.deepcopy(plan)
    out.setdefault("overrides", {})
    if key == DEFAULT_KEY:
        out["default"] = _clean_day(day)
    else:
        out["overrides"][key] = _clean_day(day)
    return out


def clear_override(plan, key):
    out = copy.deepcopy(plan)
    if key != DEFAULT_KEY:
        (out.get("overrides") or {}).pop(key, None)
    return out


def set_allocation(day, brand, label, n):
    """New day with allocation[brand][label] = n (M&S or H&M)."""
    if brand not in (MS, HM):
        raise ValueError(f"unknown brand {brand!r}")
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise ValueError(f"allocation must be an int >= 0 (got {n!r})")
    out = copy.deepcopy(day)
    out.setdefault("allocations", {}).setdefault(brand, {})[label] = n
    return out


def allocation_sum(day):
    return sum(n for cats in (day.get("allocations") or {}).values()
               for n in cats.values() if isinstance(n, int))


def spread_evenly(total, labels):
    """{label: n} splitting total as evenly as possible (remainder to the first)."""
    labels = list(labels)
    if not labels or total <= 0:
        return {lbl: 0 for lbl in labels}
    base, extra = divmod(total, len(labels))
    return {lbl: base + (1 if i < extra else 0) for i, lbl in enumerate(labels)}


def by_pool_size(total, pools):
    """{label: n} proportional to pool size (largest remainder), never more
    than a label's pool. Labels with an empty pool get 0."""
    pools = {lbl: max(0, p or 0) for lbl, p in pools.items()}
    pool_sum = sum(pools.values())
    if total <= 0 or pool_sum == 0:
        return {lbl: 0 for lbl in pools}
    if pool_sum <= total:
        return dict(pools)
    exact = {lbl: total * p / pool_sum for lbl, p in pools.items()}
    out = {lbl: int(v) for lbl, v in exact.items()}
    left = total - sum(out.values())
    for lbl in sorted(exact, key=lambda k: (-(exact[k] - out[k]), k))[:left]:
        out[lbl] += 1
    return out


def apply_helper(day, allocations):
    """New day whose allocations are replaced by `allocations`: {label: n} (M&S, the old
    shape) or {(brand, label): n} (both brands)."""
    out = copy.deepcopy(day)
    allocs = out.setdefault("allocations", {})
    if all(isinstance(k, tuple) for k in allocations):
        for brand in {b for b, _ in allocations}:
            allocs[brand] = {}
        for (brand, label), n in allocations.items():
            allocs[brand][label] = n
    else:
        allocs[MS] = dict(allocations)
    return out


def plan_errors(plan):
    return daily_plan.validate_plan(plan)


def save_plan_from_ui(plan, path=PLAN_FILE):
    """Saves via daily_plan.save_plan. Returns (saved_plan, []) or
    (None, errors) -- nothing is written when the plan is invalid."""
    errors = plan_errors(plan)
    if errors:
        return None, errors
    return daily_plan.save_plan(plan, path), []


# --- Quick plan: "how many tomorrow" per brand x category (pure) ----------------------
# Owner 2026-11-26: "i still dont get how to plan tomorrows new products make it easier".
# One box per category, the total is the sum, one Save writes the next run's day.

def quick_plan_rows(build_rows_out, day):
    """[{brand, category, available, planned}] for every category that has products to add
    or a number already planned; brand order M&S, H&M, then most available first."""
    out = []
    for r in build_rows_out or []:
        avail = r.get("pool") or 0
        planned = planned_offers(day, r["brand"], r["category"])
        if avail > 0 or planned > 0:
            out.append({"brand": r["brand"], "category": r["category"], "available": avail, "planned": planned})
    out.sort(key=lambda r: (0 if r["brand"] == MS else 1, -r["available"], r["category"]))
    return out


def parse_quick_value(text):
    """'' -> 0, '40' -> 40; None for anything that is not a whole number >= 0."""
    t = (text or "").strip()
    if not t:
        return 0
    if not t.isdigit():
        return None
    return int(t)


def quick_plan_day(values):
    """{(brand, label): n} -> (day dict, errors). Total = the sum; no fill-remainder."""
    errors, allocs = [], {}
    for (brand, label), n in values.items():
        if n is None:
            errors.append(f"{brand} {label}: not a whole number")
        elif n > 0:
            allocs.setdefault(brand, {})[label] = n
    total = sum(n for cats in allocs.values() for n in cats.values())
    if total > daily_plan.MAX_TOTAL:
        errors.append(f"total {total} is above Ozon's daily limit {daily_plan.MAX_TOTAL}")
    return {"total": total, "allocations": allocs, "fill_remainder": False}, errors


def last_planned_day(plan, before):
    """Most recent override (date < before) with a total > 0, as a day dict, or None."""
    overrides = plan.get("overrides") or {}
    for key in sorted((k for k in overrides if k < before), reverse=True):
        if (overrides[key] or {}).get("total"):
            return get_day(plan, key), key
    return None, None


def quick_plan_summary(values, quota):
    """One line: total, reserve, quota check."""
    n = sum(v for v in values.values() if isinstance(v, int))
    parts = [f"Total {n:,} offers"]
    if n:
        parts.append(f"+{daily_plan.reserve_for(n):,} reserve ({daily_plan.RESERVE_TEXT}, only used to reach the total)")
    if quota:
        left = quota["limit"] - quota["usage"]
        parts.append(f"Ozon quota now {left:,} / {quota['limit']:,} (resets before the run)")
    return "  ·  ".join(parts)


# --- New Product Adding table (pure) -------------------------------------------------

NP_PLAN_FILE = new_product_plan.PLAN_FILE
NP_COLUMNS = (("brand", "Brand"), ("category", "Sub category"), ("priority", "Priority"),
              ("total_urls", "Total URLs"), ("eligible_urls", "Eligible URLs"),
              ("planned", "Planned offers"), ("urls_to_add", "URLs to add"), ("actions", ""))
NP_CAPTION = ("Eligible = products on the M&S / H&M site that are not on Ozon yet (last site walk). URL targets "
              "and priorities are saved as notes; what the 03:00 job actually adds is the daily plan below "
              "(offers per brand x category).")
ALLOC_SECTION_TITLE = "Daily plan allocations (offers) -- what the 03:00 new-products job adds"
URLS_MAX_DIGITS = 7


def np_fmt(value):
    """'—' for a missing count, else a thousands-separated int."""
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    return DASH


def urls_entry_ok(proposed):
    """Tk validatecommand for 'URLs to add': digits only (or empty while typing)."""
    return proposed == "" or (proposed.isdigit() and len(proposed) <= URLS_MAX_DIGITS)


def parse_urls_to_add(text):
    """int >= 0 from the entry text; ValueError for anything else (incl. empty)."""
    t = (text or "").strip()
    if not t.isdigit() or len(t) > URLS_MAX_DIGITS:
        raise ValueError(f"URLs to add must be a whole number >= 0 (got {text!r})")
    return int(t)


def priority_from_label(label):
    """'Very high' -> 'very_high'; None for an unknown label."""
    return dict(zip(new_product_plan.PRIORITY_LABELS, new_product_plan.PRIORITIES)).get(label)


def np_is_dirty(plan, saved):
    """True when any brand/category's priority or urls_to_add differs from
    the saved plan (missing entries count as the defaults)."""
    def cats(p):
        c = p.get("categories") if isinstance(p, dict) else None
        return c if isinstance(c, dict) else {}
    for key in set(cats(plan)) | set(cats(saved)):
        brand, _, label = str(key).partition("/")
        if new_product_plan.get_entry(plan, brand, label) != new_product_plan.get_entry(saved, brand, label):
            return True
    return False


def np_save_state(plan, saved):
    """(errors, note) for the URL table's Save button and its note."""
    errors = new_product_plan.validate_plan(plan)
    if errors:
        return errors, "Can't save: " + "; ".join(errors)
    if np_is_dirty(plan, saved):
        return errors, "Unsaved changes."
    return errors, ""


# --- Background work (never on the UI thread) -------------------------------------

def ozon_read(path, payload=None):
    """The app's only door to Ozon, limited to READ_ONLY_ENDPOINTS."""
    if path not in READ_ONLY_ENDPOINTS:
        raise PermissionError(f"planner_ui may not call {path}")
    from ozon_client import call
    return call(path, payload or {}, retries=1)


def read_quota():
    """{limit, usage, reset_at} or None (network down, no credentials...)."""
    try:
        dc = (ozon_read(QUOTA_ENDPOINT) or {}).get("daily_create") or {}
        if isinstance(dc.get("limit"), int) and isinstance(dc.get("usage"), int):
            return {"limit": dc["limit"], "usage": dc["usage"], "reset_at": dc.get("reset_at")}
    except Exception as e:
        print(f"Quota read failed: {e}")
    return None


def python_exe():
    """python.exe next to the running interpreter (pythonw.exe has no stdout)."""
    exe = Path(sys.executable)
    cand = exe.with_name("python.exe")
    return str(cand if cand.exists() else exe)


def command_argv(action):
    return [python_exe(), "-u"] + list(COMMANDS[action])


def run_script(action, cwd=HERE):
    """(returncode, output) for one COMMANDS entry, hidden window."""
    argv = command_argv(action)
    if not (Path(cwd) / COMMANDS[action][0]).exists():
        return None, f"{COMMANDS[action][0]} not found in {cwd} -- skipped."
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    try:
        p = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=TIMEOUTS[action], env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode, (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return None, out + f"\nTimed out after {TIMEOUTS[action]}s."
    except Exception as e:
        return None, f"Could not start {' '.join(argv)}: {e}"


def tail(text, n=3):
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return " | ".join(lines[-n:])


# --- Daily tasks (pure) -----------------------------------------------------------
# Turns a task_status.collect_status() dict into rows + STATUS colour keys.
# No tkinter, no schtasks calls; every function takes any input without raising.

TASK_STALE_HOURS = 26
TASK_MISSED_GRACE = timedelta(minutes=10)
TASK_TIME_FORMATS = (
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %H:%M:%S",
    "%d.%m.%Y %H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
)
CODE_RUNNING, CODE_DISABLED, CODE_NEVER_RUN = 0x41301, 0x41302, 0x41303
RUNNING_WORDS = ("running", "çalışıyor")
DISABLED_WORDS = ("disabled", "devre dışı", "devre dişi")
NORMAL_TIMEOUT_STEPS = ("recheck_stockouts",)  # CLAUDE.md: under-provisioned, normal
WARNING_ONLY_STEPS = ("account_snapshot",)  # daily_run: never fails the run
DASH = "—"


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    """str(value).strip() for real values, '' for None or anything str() chokes on."""
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:
        return ""


def _fold(value):
    return _text(value).casefold()


def _code(task):
    code = _as_dict(task).get("last_result_code")
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def parse_task_time(s):
    """Best-effort parse of a schtasks (possibly localized) time -> datetime or None."""
    if not isinstance(s, str):
        return None
    s = " ".join(s.split())
    if not s:
        return None
    for fmt in TASK_TIME_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except (ValueError, TypeError):
            continue
    return None


def task_is_stale(task, now=None):
    """True when the trigger was missed (next_run > 10 min in the past) or, if
    next_run is missing/unparseable, the last run is older than TASK_STALE_HOURS.
    An unparseable last_run is never stale."""
    try:
        task = _as_dict(task)
        now = now if isinstance(now, datetime) else datetime.now()
        last = parse_task_time(task.get("last_run"))
        if last is None:
            return False
        nxt = parse_task_time(task.get("next_run"))
        if nxt is not None:
            return nxt < now - TASK_MISSED_GRACE
        return now - last > timedelta(hours=TASK_STALE_HOURS)
    except Exception:
        return False


def _task_running(task):
    status = _fold(task.get("status"))
    return status in RUNNING_WORDS or _code(task) == CODE_RUNNING


def _task_disabled(task):
    if _code(task) == CODE_DISABLED:
        return True
    text = _fold(task.get("state")) + " " + _fold(task.get("status"))
    return any(w in text for w in DISABLED_WORDS)


def task_result_level(task, now=None):
    """-> STATUS key: running / warning (never run, stale, disabled, unknown) / good / critical."""
    try:
        task = _as_dict(task)
        if _task_running(task):
            return "running"
        if task.get("last_run") is None or _code(task) == CODE_NEVER_RUN:
            return "warning"
        if task_is_stale(task, now) or _task_disabled(task):
            return "warning"
        if task.get("ok") is True:
            return "good"
        if task.get("ok") is False:
            return "critical"
    except Exception:
        pass
    return "warning"


# Display-only names for the Daily tasks tab (matched case-insensitively on the
# task's short name). The Task Scheduler tasks themselves are NOT renamed.
TASK_DISPLAY_NAMES = {
    "OzonSales_DailyStockUpdate": "MS stock update",
    "OzonSales_DailyHMStockUpdate": "H&M stock update",
    "OzonSales_DailyPriceUpdate": "Price update",
    "OzonSales_DailyNewProducts": "New products upload",
    "OzonSales_DailyFixProductErrors": "Fix product errors",
    "OzonSales_DailyContent": "Content development",
    "OzonSales_HMRollingStock": "H&M stock (every 30 min)",   # task #401
    "OzonSales_ProductDetails": "Product details (every 30 min)",   # task #438
    "OzonSales_WeeklyProductCheck": "Weekly product check",   # task #442
    "OzonSales_Oysho": "Oysho (nightly)",   # task #460
}
_TASK_DISPLAY_FOLDED = {k.casefold(): v for k, v in TASK_DISPLAY_NAMES.items()}


def task_display_name(name):
    """Friendly name for a scheduled task (short name or full path); unknown
    names come back unchanged."""
    raw = _text(name)
    if not raw:
        return raw
    short = raw.replace("/", "\\").rstrip("\\").split("\\")[-1].strip()
    return _TASK_DISPLAY_FOLDED.get(short.casefold(), raw)


def build_task_rows(status, now=None):
    """One row per status['tasks'] entry, sorted by next_run (parsed) then name."""
    try:
        tasks = _as_dict(status).get("tasks")
        tasks = tasks if isinstance(tasks, (list, tuple)) else []
        rows = []
        for t in tasks:
            t = _as_dict(t)
            level = task_result_level(t, now)
            result = _text(t.get("last_result_text")) or "unknown"
            if task_is_stale(t, now):
                result += " (stale)"
            if _task_disabled(t):
                result += " (disabled)"   # task #401: the retired 02:00 H&M stock job shows as disabled
            raw_name = _text(t.get("name"))
            rows.append({
                "name": task_display_name(raw_name) or "?",
                "task_name": raw_name,
                "next_run": _text(t.get("next_run")) or DASH,
                "last_run": _text(t.get("last_run")) or "never",
                "result": result,
                "status": _text(t.get("status")) or _text(t.get("state")),
                "level": level,
                "tag": level,
                "_next": parse_task_time(t.get("next_run")),
            })
        rows.sort(key=lambda r: (0, r["_next"], r["name"]) if r["_next"] else (1, datetime.min, r["name"]))
        for r in rows:
            r.pop("_next", None)
        return rows
    except Exception:
        return []


# Per-task section metrics: (label, task_status metric field), fixed order.
TASK_SECTION_METRICS = (
    ("URLs checked", "urls_checked"),
    ("Prices checked", "prices_checked"),
    ("SKU prices updated", "sku_price_updated"),
    ("Campaign limit prices updated", "campaign_limit_updated"),
    ("SKU stock checked", "sku_stock_checked"),
    ("SKU stock updated", "sku_stock_updated"),
)
# task_metrics key -> the fields that apply to it (everything else shows '—').
TASK_METRIC_APPLIES = {
    "ms_stock": ("urls_checked", "sku_stock_checked", "sku_stock_updated"),
    "hm_stock": ("urls_checked", "sku_stock_checked", "sku_stock_updated"),
    "hm_rolling": ("urls_checked", "sku_stock_checked", "sku_stock_updated"),   # task #401: today's runs summed
    "price": ("urls_checked", "prices_checked", "sku_price_updated", "campaign_limit_updated"),
}
# task_metrics key -> the only fields its card shows (in TASK_SECTION_METRICS order);
# keys not listed show all six. Decided by the task, not by whether data exists.
TASK_SECTION_FIELDS = {
    "ms_stock": ("urls_checked", "sku_stock_checked", "sku_stock_updated"),
    "hm_stock": ("urls_checked", "sku_stock_checked", "sku_stock_updated"),
    "hm_rolling": ("urls_checked", "sku_stock_checked", "sku_stock_updated"),
}


def _metric_date(key, entry):
    """Date ('YYYY-MM-DD') the counts are from; for 'price' the older of the
    refresh and update dates. None when unknown."""
    names = ("refresh_date", "update_date") if key == "price" else ("date",)
    dates = [d[:10] for d in (_text(entry.get(n)) for n in names) if d]
    return min(dates) if dates else None


def _metric_key(name):
    try:
        return task_status.metric_key_for_task(name)
    except Exception:
        return None


NEW_PRODUCTS_TASK = "ozonsales_dailynewproducts"
NEW_PRODUCTS_STATUS_FILE = "new_products_status.json"


def next_new_products_day(last_status, utc_now=None):
    """UTC plan date the next 03:00 Moscow (00:00 UTC) run will use: today while today's run
    hasn't happened yet (00:00-01:00 UTC, no status for today), otherwise tomorrow."""
    utc_now = utc_now or datetime.now(timezone.utc)
    today = utc_now.date()
    ran_today = _text(_as_dict(last_status).get("date")) == today.isoformat()
    if utc_now.hour < 1 and not ran_today:
        return today.isoformat()
    return (today + timedelta(days=1)).isoformat()


def collect_new_products_panel(utc_now=None, repo=HERE):
    """Worker thread: what the new-products card shows. Local files + one read-only quota call."""
    last = load_json(Path(repo) / NEW_PRODUCTS_STATUS_FILE, {}) or {}
    day_key = next_new_products_day(last, utc_now)
    rules_path = str(Path(repo) / product_rules.RULES_FILE)
    if product_rules.rules_exist(rules_path):
        day, _plan = product_rules.plan_day_from_rules(
            product_rules.load_rules(rules_path),
            product_rules.load_candidates(str(repo), str(Path(repo) / "products.csv")))
    else:
        day = daily_plan.plan_for_date(daily_plan.load_plan(str(Path(repo) / PLAN_FILE)), day_key)
    return {"last": last, "next_day": day_key, "next_plan": day,
            "reserve": daily_plan.reserve_for(day.get("total")), "quota": read_quota()}


def _plan_split_text(day):
    parts = [f"{b} {lbl} {n}" for b, cats in ((day or {}).get("allocations") or {}).items()
             for lbl, n in (cats or {}).items() if n]
    return " · ".join(parts)


def new_products_metrics(panel):
    """-> ([(label, value, level)] x6, note, note_level) for the new-products card. Pure."""
    p = _as_dict(panel)
    day = _as_dict(p.get("next_plan"))
    total = day.get("total") or 0
    nd = _text(p.get("next_day")) or "?"
    q = p.get("quota") if isinstance(p.get("quota"), dict) else None
    last = _as_dict(p.get("last"))
    created = sum(v for v in _as_dict(last.get("created")).values() if isinstance(v, int))
    last_plan = _as_dict(last.get("plan")).get("total")
    # task #441: "created N / the day's number" = what the plan left to create, or Ozon's quota at the upload
    # when lower (the new-products-day-filled check's rule); an older line without plan.left keeps plan.total
    lp = _as_dict(last.get("plan"))
    if _is_count(lp.get("left")):
        last_plan = lp["left"]
        if _is_count(lp.get("quota_left_at_upload")) and lp["quota_left_at_upload"] < last_plan:
            last_plan = lp["quota_left_at_upload"]
    rs = _as_dict(last.get("reserve"))
    metrics = [
        (f"Next run plan ({nd})", f"{total} offers" if total else "0 -- nothing planned",
         "good" if total else "warning"),
        (f"Reserve +{daily_plan.RESERVE_TEXT} (separate)", f"{p.get('reserve') or 0} offers" if total else DASH,
         "good" if total else "muted"),
        ("Today's Ozon quota left",
         f"{q['limit'] - q['usage']} / {q['limit']}" if q else "quota read failed",
         ("good" if q["limit"] - q["usage"] >= total else "warning") if q else "warning"),
        (f"Last run ({_text(last.get('date')) or '?'})",
         f"{_text(last.get('state')) or 'never'} · created {created}"
         + (f" / {last_plan}" if last_plan is not None else ""),
         "good" if _text(last.get("state")) == "completed" else ("muted" if not last else "warning")),
        ("Not imported", fmt_num(len(_as_dict(last.get("failed")))) if last else DASH,
         "good" if last and not last.get("failed") else ("muted" if not last else "warning")),
        ("Reserve used (short / failed)",
         f"{rs.get('used_for_shortfall', 0)} / {rs.get('used_for_failed_imports', 0)}" if rs else DASH,
         "good" if rs else "muted"),
    ]
    split = _plan_split_text(day)
    note = f"{nd}: {split}" if split else (f"{nd}: no categories set -- set the plan in New Product Adding"
                                           if not total else None)
    if last.get("error"):
        return metrics, f"last run error: {_text(last['error'])[:200]}", "critical"
    ran = new_products_ran_out_text(last)
    if ran:   # task #441: the categories whose ready products did not cover their share, before the plan split
        return metrics, f"{_text(last.get('date')) or 'last run'}: {ran}" + (f" · {note}" if note else ""), "warning"
    return metrics, note, ("muted" if split else "warning")


def new_products_ran_out_text(last):
    """'ran out: M&S/Pajama (wanted 120, ready 64), ...' from a product-database run's history line
    (db.ran_out / db.ran_out_detail, task #441), or "" (a site-read line, an older line, garbage). Pure."""
    try:
        db = _as_dict(_as_dict(last).get("db"))
        detail = _as_dict(db.get("ran_out_detail"))
        parts = []
        for key in db.get("ran_out") if isinstance(db.get("ran_out"), list) else []:
            d = _as_dict(detail.get(key))
            parts.append(f"{_text(key)} (wanted {d.get('wanted', '?')}, ready {d.get('ready', '?')})")
        return "ran out: " + ", ".join(parts) if parts else ""
    except Exception:
        return ""


# 'Fix product errors' card (task #241): label -> task_status 'fix_errors' field, fixed order.
# "Archived: other rules" is computed (archived - archived_old), see fix_errors_metrics().
FIX_ERRORS_METRICS = (
    ("Products with errors", "with_errors"),
    ("Not for sale", "not_for_sale"),
    ("Archived: older than 3 months", "archived_old"),
    ("Archived: other rules", None),
    ("Fixed (re-imported)", "imported"),
    ("Left for the owner", "reported"),
)
FIX_ERRORS_DRY_RUN_NOTE = "latest run was a dry run (nothing changed on Ozon)"


def _fix_errors_other_archived(entry):
    """archived - archived_old when both are counts (never below 0 -> DASH), archived when
    archived_old is unknown (lines from before task #240), else None."""
    archived, old = entry.get("archived"), entry.get("archived_old")
    if not _is_count(archived):
        return None
    if old is None:
        return archived
    if not _is_count(old) or archived < old:
        return None
    return archived - old


def fix_errors_metrics(entry, today):
    """task_status 'fix_errors' entry -> ([(label, value, level)] x6, note, note_level) for the
    'Fix product errors' card. Values through fmt_num ('good', or 'muted' for DASH). Note, first
    that applies: counts not from `today` (warning), a dry run (warning), archive / import
    failures (warning), else None. Pure, never raises."""
    try:
        e = _as_dict(entry)
        metrics = []
        for label, field in FIX_ERRORS_METRICS:
            value = e.get(field) if field else _fix_errors_other_archived(e)
            text = fmt_num(value)
            metrics.append((label, text, "muted" if text == DASH else "good"))
        today = _text(today)[:10]
        when = _metric_date("fix_errors", e)
        if when and today and when != today:
            return metrics, f"counts from {when} (latest run not recorded)", "warning"
        if e.get("apply") is False:
            return metrics, FIX_ERRORS_DRY_RUN_NOTE, "warning"
        af, imf = e.get("archive_failed"), e.get("import_failed")
        af, imf = (v if _is_count(v) else 0 for v in (af, imf))
        if af > 0 or imf > 0:
            return metrics, f"archive failed {af:,}, import failed {imf:,}", "warning"
        return metrics, None, None
    except Exception:
        return [(label, DASH, "muted") for label, _ in FIX_ERRORS_METRICS], None, None


# 'Oysho (nightly)' card (task #460): label -> task_status 'oysho' field, fixed order.
OYSHO_METRICS = (
    ("Catalogue colours", "catalogue_colours"),
    ("Stock: live offers", "stock_live"),
    ("Stock changed", "stock_changed"),
    ("New offers created", "new_created"),
    ("Not imported", "new_not_imported"),
    ("Candidates", "new_candidates"),
)
OYSHO_DRY_RUN_NOTE = "dry run (nothing pushed to Ozon)"
OYSHO_INCOMPLETE_NOTE = "catalogue read incomplete"


def oysho_metrics(entry, today):
    """task_status 'oysho' entry -> ([(label, value, level)] x6, note, note_level) for the 'Oysho (nightly)'
    card. 'Not imported' above 0 is a warning. Note parts, joined with ' · ': counts not from `today`
    (warning), the run's error (critical), 'catalogue read incomplete' (+ its error, warning), the stock
    note, a dry run (warning). No entry -> six dashes and no note. Pure, never raises."""
    try:
        e = _as_dict(entry)
        metrics = []
        for label, field in OYSHO_METRICS:
            text = fmt_num(e.get(field))
            level = "muted" if text == DASH else "good"
            if field == "new_not_imported" and _is_count(e.get(field)) and e.get(field) > 0:
                level = "warning"
            metrics.append((label, text, level))
        if not e:
            return metrics, None, None
        parts, level = [], None
        today = _text(today)[:10]
        when = _metric_date("oysho", e)
        if when and today and when != today:
            parts.append(f"counts from {when} (latest run not recorded)")
            level = "warning"
        if e.get("error"):
            parts.append(f"error: {_text(e['error'])[:200]}")
            level = "critical"
        if e.get("catalogue_complete") is False:
            err = _text(e.get("catalogue_error"))
            parts.append(OYSHO_INCOMPLETE_NOTE + (f" ({err[:120]})" if err else ""))
            level = level or "warning"
        if e.get("stock_note"):
            parts.append(_text(e["stock_note"])[:200])
            level = level or "warning"
        if e.get("apply") is False:
            parts.append(OYSHO_DRY_RUN_NOTE)
            level = level or "warning"
        return metrics, (" · ".join(parts) or None), level
    except Exception:
        return [(label, DASH, "muted") for label, _ in OYSHO_METRICS], None, None


def hm_rolling_note(entry):
    """The 'H&M stock (every 30 min)' card's note (task #401) -> (text, level): today's runs, skipped
    ones, and a warning while the job runs as a dry run (nothing pushed). Pure, never raises."""
    try:
        e = _as_dict(entry)
        runs, skipped = e.get("runs"), e.get("runs_skipped")
        text = f"today: {fmt_num(runs)} run(s), {fmt_num(skipped)} skipped"
        if e.get("apply") is False:
            return text + " · dry run (nothing pushed to Ozon)", "warning"
        return text, "muted"
    except Exception:
        return None, None


def hm_stock_age_metrics(age):
    """task_metrics["hm_stock_age"] (task_status.hm_stock_age) -> the five stock-age metrics on the
    'H&M stock (every 30 min)' card (owner 2026-12-16), counted in H&M offers (one per size) that Ozon shows
    on sale or ready to sell. The steps past the 72 h cycle (72-96 h, older than 96 h or never read) are a
    warning when above 0. Pure."""
    a = _as_dict(age)

    def val(key):
        v = a.get(key)
        return f"{v:,} offers" if _is_count(v) else DASH

    def level(key, late=False):
        if not a:
            return "muted"
        return "warning" if late and _is_count(a.get(key)) and a.get(key) > 0 else "good"
    return [
        ("Up to date (last 24 h)", val("up_to_date"), level("up_to_date")),
        ("Updated in 24-48 hours", val("hours_24_48"), level("hours_24_48")),
        ("Updated in 48-72 hours", val("hours_48_72"), level("hours_48_72")),
        ("Updated in 72-96 hours", val("hours_72_96"), level("hours_72_96", late=True)),
        ("Older than 96 h or never read", val("older_96"), level("older_96", late=True)),
    ]


def hm_stock_age_note(age):
    """What the stock-age counts cover -> (text, level) or (None, None): the offers on sale or ready to sell
    on Ozon and when that status was read; a warning when the status isn't known (every H&M offer counted). Pure."""
    a = _as_dict(age)
    if not a:
        return None, None
    if not a.get("for_sale_known"):
        return ("stock age counts every live H&M offer: Ozon's sale status not read yet "
                "(hm_sale_status.json)"), "warning"
    built = _text(a.get("sale_status_built"))
    when = f" (Ozon status {built[11:16]})" if len(built) >= 16 else ""
    return f"stock age: {fmt_num(a.get('offers'))} H&M offers on sale or ready to sell{when}", "muted"


AI_SPEND_TITLE = "AI spend (Anthropic API)"
AI_SPEND_COLUMNS = ("Day", "New products", "Content", "Lookalike", "Other", "Total")


def _usd(v):
    return f"${v:,.2f}" if isinstance(v, (int, float)) and not isinstance(v, bool) else DASH


def ai_spend_section(summary):
    """ai_usage.spend_summary() -> the first Daily tasks card (owner 2026-12-16: "add a log of daily/weekly
    spent"): metrics today / yesterday / last 7 days / last 30 days / this week / last week, a per-day table of
    the last 7 days by job, a note with the log's first day. None when there is no summary. Pure."""
    s = _as_dict(summary)
    if not s:
        return None
    weeks = s.get("weeks") or []

    def m(label, entry):
        e = _as_dict(entry)
        calls = e.get("calls")
        return (label, f"{_usd(e.get('usd'))} · {calls:,} calls" if _is_count(calls) else _usd(e.get("usd")),
                "good" if e else "muted")
    metrics = [m("Today", s.get("today")), m("Yesterday", s.get("yesterday")), m("Last 7 days", s.get("last_7")),
               m("Last 30 days", s.get("last_30")),
               m("This week (Mon-Sun)", weeks[0] if weeks else None),
               m("Last week", weeks[1] if len(weeks) > 1 else None)]
    rows = []
    for d in s.get("days") or []:
        by = _as_dict(d.get("by_job"))
        other = sum(v for j, v in by.items() if j not in ("new_products", "content", "lookalike")
                    and isinstance(v, (int, float)))
        rows.append([_text(d.get("date"))[5:] or "?", _usd(by.get("new_products", 0)), _usd(by.get("content", 0)),
                     _usd(by.get("lookalike", 0)), _usd(other), _usd(d.get("total"))])
    first = _text(s.get("first_date"))
    note = (f"spend logged since {first}" if first else "nothing logged yet: the first job run writes ai_usage.jsonl")
    if s.get("unpriced"):
        note += f" · {s['unpriced']} calls of a model without a price, not in the totals"
    return {"title": AI_SPEND_TITLE, "task_name": "", "subtitle": "Claude calls of the daily jobs, real token "
            "usage x list price (new products and content: Claude Haiku 5.5, effort low)",
            "next_run": DASH, "last_run": DASH, "result": "", "level": "good", "metrics": metrics,
            "note": note, "note_level": "muted", "examples": [], "examples_title": "",
            "table": {"title": "last 7 days", "headers": list(AI_SPEND_COLUMNS), "rows": rows}}


def collect_ai_spend(repo=HERE):
    """Worker thread: the spend summary from ai_usage.jsonl (local file only). -> (summary, error)."""
    try:
        import ai_usage
        path = os.path.join(str(repo), os.path.basename(ai_usage.LOG_FILE)) if repo != HERE else None
        lines = ai_usage.load(path, since=(_date.today() - timedelta(days=40)).isoformat())
        return ai_usage.spend_summary(lines), None
    except Exception as e:
        return None, f"AI spend: {type(e).__name__}: {e}"


# Retired tasks hidden from the Daily tasks tab while Task Scheduler has them disabled (owner
# 2026-12-16: only the 30 min H&M card should remain). Re-enabling the task shows its card again.
HIDDEN_WHEN_DISABLED = ("ozonsales_dailyhmstockupdate",)

# Cards hidden from the Daily tasks tab "for now" (owner 2026-12-18, task #428), whatever their state;
# the jobs themselves keep running and their health checks still report them. To show a card again,
# remove its task name from this tuple (lower case).
HIDDEN_TASKS = ("ozonsales_dailylookalikemerge", "ozonsales_dailycontent", "ozonsales_dailyfixproducterrors")

# Cards drawn side by side in one row (owner 2026-12-18, task #428): task_metrics key -> row group.
# A group with only one card shown is drawn full width.
ROW_GROUPS = {"ms_stock": "stock", "hm_rolling": "stock"}


def _hidden_row(row):
    short = _fold(row.get("task_name")).replace("/", "\\").split("\\")[-1]
    if short in HIDDEN_TASKS:
        return True
    return short in HIDDEN_WHEN_DISABLED and "(disabled)" in _text(row.get("result"))


# task_metrics keys whose cards show the "examples" side panel (task #201).
STOCK_EXAMPLE_KEYS = ("ms_stock", "hm_stock", "hm_rolling")
STOCK_EXAMPLES_TITLE = "3 random stock updates"
STOCK_EXAMPLES_EMPTY = "no stock changes recorded in the latest run"
STOCK_EXAMPLE_COLUMNS = ("Offer ID", "Size", "URL", "Last stock in Ozon", "Current stock in Ozon")
STOCK_EXAMPLES_COPY_HINT = "click an Offer ID to copy it"
STOCK_EXAMPLES_COPIED = "copied {offer_id}"
COPY_FEEDBACK_MS = 2000  # how long the "copied" hint stays before it reverts
URL_TEXT_MAX = 45


def _short_url(url):
    """Display text for a product URL: the path tail, at most URL_TEXT_MAX chars."""
    text = _text(url)
    if not text:
        return DASH
    body = text.split("://", 1)[-1].split("?", 1)[0].split("#", 1)[0].rstrip("/")
    parts = [p for p in body.split("/") if p]
    tail = parts[-1] if len(parts) > 1 else (parts[0] if parts else text)
    if len(tail) > URL_TEXT_MAX:
        tail = "…" + tail[-(URL_TEXT_MAX - 1):]
    return tail


def _offer_size_tail(offer_id):
    """Size fallback for older history lines without `size` (task #226): the offer_id's last
    hyphen segment, only when it has at least 2 hyphens; else ""."""
    text = _text(offer_id)
    if text.count("-") < 2:
        return ""
    return text.rsplit("-", 1)[-1].strip()


def build_stock_examples(entry):
    """task_metrics entry -> [{offer_text, offer_copy, size_text, url, url_text, last_text,
    current_text}] for the stock cards' examples panel (tasks #226, #233). offer_text is the
    offer_id (DASH when missing), offer_copy the same offer_id for click-to-copy, or None
    when there is none (a DASH is never copied); size_text the example's `size`, else the
    offer_id tail (older lines); missing values show DASH. The history lines still carry
    `sku`, but the panel no longer shows it (task #233). Pure, Tk-free, never raises."""
    try:
        items = _as_dict(entry).get("examples")
        if not isinstance(items, list):
            return []
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            offer = _text(item.get("offer_id"))
            size = _text(item.get("size")) or _offer_size_tail(offer)
            url = item.get("url")
            url = url.strip() if isinstance(url, str) and url.strip().lower().startswith(
                ("http://", "https://")) else None
            rows.append({
                "offer_text": offer or DASH,
                "offer_copy": offer if offer and offer != DASH else None,
                "size_text": size or DASH,
                "url": url,
                "url_text": _short_url(url) if url else DASH,
                "last_text": fmt_num(item.get("stock_before")),
                "current_text": fmt_num(item.get("stock_after")),
            })
        return rows
    except Exception:
        return []


def copy_to_clipboard(widget, text):
    """Puts `text` (stripped) on the clipboard through any object with Tk's
    clipboard_clear / clipboard_append (task #233). Returns True when copied; False,
    without touching the widget, for a non-str, empty/whitespace text or DASH, and
    False when the widget raises. Local only (no network, no process); never raises."""
    if not isinstance(text, str):
        return False
    text = text.strip()
    if not text or text == DASH:
        return False
    try:
        widget.clipboard_clear()
        widget.clipboard_append(text)
        return True
    except Exception:
        return False


def build_task_sections(status, now=None):
    """One section per status['tasks'] entry (build_task_rows order):
    {title, task_name, next_run, last_run, result, level,
     metrics: [(label, value_text, level)], note, examples, examples_title}. The
    MS / H&M stock cards get the three TASK_SECTION_FIELDS stock metrics, every
    other card six (the new-products card new_products_metrics(), the 'Fix
    product errors' card fix_errors_metrics()); only the stock cards get
    `examples` (build_stock_examples) and an examples_title, every other card
    [] / "". `row_group` (ROW_GROUPS, task #428): cards with the same group are
    drawn side by side in one row (the MS stock and H&M rolling stock cards),
    None for every other card. HIDDEN_TASKS / HIDDEN_WHEN_DISABLED cards are left
    out; there is no AI spend card any more (task #428).
    Pure, never raises."""
    try:
        st = _as_dict(status)
        all_metrics = _as_dict(st.get("task_metrics"))
        today = _text(st.get("today"))[:10]
        sections = []
        for row in build_task_rows(st, now):
            if _hidden_row(row):
                continue
            key = _metric_key(row.get("task_name"))
            entry = _as_dict(all_metrics.get(key)) if key in TASK_METRIC_APPLIES else {}
            applies = TASK_METRIC_APPLIES.get(key, ()) if entry else ()
            shown = TASK_SECTION_FIELDS.get(key) if isinstance(key, str) else None
            metrics = []
            for label, field in TASK_SECTION_METRICS:
                if shown is not None and field not in shown:
                    continue
                value = entry.get(field) if field in applies else None
                text = fmt_num(value)
                metrics.append((label, text, "muted" if text == DASH else "good"))
            if key == "hm_rolling":   # owner 2026-12-16: stock age, a second row of three
                metrics = metrics + hm_stock_age_metrics(all_metrics.get("hm_stock_age"))
            note, note_level = None, None
            if _fold(row.get("task_name")).replace("/", "\\").split("\\")[-1] == NEW_PRODUCTS_TASK:
                metrics, note, note_level = new_products_metrics(st.get("new_products"))
                ru_note = ru_size_rule_note()      # owner 2026-12-19: only once the size rules are live
                if ru_note:
                    note = f"{note}\n{ru_note}" if note else ru_note
                    note_level = note_level or "muted"
            elif key == "fix_errors":  # not in TASK_METRIC_APPLIES: its own six metrics
                metrics, note, note_level = fix_errors_metrics(
                    _as_dict(all_metrics.get("fix_errors")), today)
            elif key == "oysho":   # task #460: not in TASK_METRIC_APPLIES, its own six metrics
                metrics, note, note_level = oysho_metrics(_as_dict(all_metrics.get("oysho")), today)
            elif key == "hm_rolling" and entry:   # task #401: today's runs summed
                note, note_level = hm_rolling_note(entry)
            if key == "hm_rolling":   # owner 2026-12-16: what the stock-age counts cover
                age_note, age_level = hm_stock_age_note(all_metrics.get("hm_stock_age"))
                if age_note:
                    note = f"{note} · {age_note}" if note else age_note
                    note_level = "warning" if "warning" in (note_level, age_level) else (note_level or age_level)
            elif entry:
                when = _metric_date(key, entry)
                if when and today and when != today:
                    note = f"counts from {when} (latest run not recorded)"
                    note_level = "warning"
            if key == "ms_stock":   # owner 2026-12-22: the colour check rule on the M&S stock card
                note = f"{note}\n{MS_COLOUR_RULE_NOTE}" if note else MS_COLOUR_RULE_NOTE
                note_level = note_level or "muted"
            if key == "price":   # owner 2026-12-17: "put new logic in the daily tasks"
                note = f"{note}\n{PRICE_RULE_NOTE}" if note else PRICE_RULE_NOTE
                note_level = note_level or "muted"
            sections.append({
                "title": row.get("name") or "?",
                "task_name": row.get("task_name") or "",
                "next_run": row.get("next_run") or DASH,
                "last_run": row.get("last_run") or "never",
                "result": row.get("result") or "unknown",
                "level": row.get("level") or "warning",
                "metrics": metrics,
                "note": note,
                "note_level": note_level,
                "examples": build_stock_examples(entry) if key in STOCK_EXAMPLE_KEYS else [],
                "examples_title": (STOCK_EXAMPLES_TITLE + (f" ({_metric_date(key, entry)})"
                                                           if entry and _metric_date(key, entry) else "")
                                   if key in STOCK_EXAMPLE_KEYS else ""),
                "row_group": ROW_GROUPS.get(key) if isinstance(key, str) else None,
            })
        return sections
    except Exception:
        return []


def _step_is_normal_timeout(step):
    text = _fold(step.get("script")) + " " + _fold(step.get("name"))
    return any(k in text for k in NORMAL_TIMEOUT_STEPS)


def _step_is_warning_only(step):
    text = _fold(step.get("script")) + " " + _fold(step.get("name"))
    return any(k in text for k in WARNING_ONLY_STEPS)


def step_level(step):
    """daily_run step record -> STATUS key. A recheck_stockouts timeout, and any
    failure or timeout of a warning-only step (account_snapshot), is a warning."""
    try:
        step = _as_dict(step)
        status = _fold(step.get("status"))
        if status == "ok":
            return "good"
        if _step_is_warning_only(step) and (
                status in ("timeout", "timed out", "failed") or step.get("ok") is False
                or any(w in status for w in ("fail", "error", "crash"))):
            return "warning"
        if status in ("timeout", "timed out"):
            return "warning" if _step_is_normal_timeout(step) else "critical"
        if (status == "failed" or step.get("ok") is False
                or any(w in status for w in ("fail", "error", "crash"))):
            return "critical"
    except Exception:
        pass
    return "warning"


def fmt_seconds(value):
    """12m 03s / 1h 02m 03s / '—'."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        return DASH
    try:
        total = int(round(value))
    except (OverflowError, ValueError):
        return DASH
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s" if h else f"{m}m {s:02d}s"


def _step_result_text(step, level):
    status = _fold(step.get("status"))
    if status == "ok":
        return "ok"
    if status in ("timeout", "timed out"):
        return "TIMED OUT (normal for this step)" if level == "warning" else "TIMED OUT"
    if level == "critical":
        return "FAILED"
    return _text(step.get("status")) or "unknown"


def build_step_rows(daily_run):
    try:
        steps = _as_dict(daily_run).get("steps")
        steps = steps if isinstance(steps, (list, tuple)) else []
        rows = []
        for s in steps:
            s = _as_dict(s)
            level = step_level(s)
            rows.append({
                "name": _text(s.get("name")) or _text(s.get("script")) or "?",
                "script": _text(s.get("script")),
                "result": _step_result_text(s, level),
                "seconds": fmt_seconds(s.get("seconds")),
                "level": level,
            })
        return rows
    except Exception:
        return []


RUN_STATE_LEVELS = {"completed": "good", "failed": "critical", "blocked": "critical", "running": "running"}


def attention_items(daily_run):
    try:
        items = _as_dict(daily_run).get("attention")
        if not isinstance(items, (list, tuple)):
            return []
        return [t for t in (_text(i) for i in items) if t]
    except Exception:
        return []


def build_run_summary(daily_run):
    """-> [(label, value, level)] for the latest-run panel."""
    try:
        dr = _as_dict(daily_run)
        state = _text(dr.get("state")) or "unknown"
        running = state == "running"
        created, plan_total = dr.get("created_today"), dr.get("plan_total")
        plan_level = "warning" if created is None or plan_total is None else "good"
        plan_text = f"{_text(created) or '?'} / {_text(plan_total) or '?'}"
        content = _text(dr.get("content_summary"))
        upload = _text(dr.get("upload_totals"))
        n_att = len(attention_items(dr))
        return [
            ("State", state, RUN_STATE_LEVELS.get(state, "warning")),
            ("Date", _text(dr.get("date")) or DASH, "muted"),
            ("Started", _text(dr.get("started_at")) or DASH, "muted"),
            ("Finished", DASH if running else (_text(dr.get("finished_at")) or DASH), "muted"),
            ("Plan created/total", plan_text, plan_level),
            ("Content", content or "content status unknown", "good" if content else "warning"),
            ("Upload totals", upload or "upload status unknown", "good" if upload else "warning"),
            ("Attention", str(n_att), "warning" if n_att > 0 else "good"),
        ]
    except Exception:
        return [("State", "unknown", "warning")]


def stale_banner(status):
    """Banner text when the latest daily_run_status.json isn't today's, else None."""
    try:
        st = _as_dict(status)
        dr = _as_dict(st.get("daily_run"))
        if dr.get("is_today") or not dr.get("stale"):
            return None
        today = _text(st.get("today")) or "?"
        date = _text(dr.get("date"))
        if date:
            return f"Latest daily run is not from today (file date {date}, today {today})"
        return f"Latest daily run is not from today (file has no date, today {today})"
    except Exception:
        return None


def error_lines(status):
    """Deduplicated str() of status['errors'] + tasks_error, in order."""
    try:
        st = _as_dict(status)
        errors = st.get("errors")
        errors = list(errors) if isinstance(errors, (list, tuple)) else ([errors] if errors else [])
        out = []
        for e in errors + [st.get("tasks_error")]:
            t = _text(e)
            if t and t not in out:
                out.append(t)
        return out
    except Exception:
        return []


def collected_text(status):
    """'collected HH:MM:SS' from status['collected_at'] (ISO), or 'collected —'."""
    try:
        raw = _text(_as_dict(status).get("collected_at"))
        return f"collected {datetime.fromisoformat(raw):%H:%M:%S}" if raw else f"collected {DASH}"
    except Exception:
        return f"collected {DASH}"


def collect_daily_status():
    """task_status.collect_status(), or a fallback dict with an errors entry if it
    raises (or returns something that isn't a dict). Runs on a worker thread -- no Tk."""
    sale_error = None
    try:   # owner 2026-12-16: Ozon's H&M sale status for the stock age, re-read at most once an hour
        import hm_sale_status
        _doc, sale_error = hm_sale_status.refresh_if_old(str(HERE))
    except Exception as e:
        sale_error = f"H&M sale status: {type(e).__name__}: {e}"
    try:
        result = task_status.collect_status()
        if isinstance(result, dict):
            if sale_error:
                result.setdefault("errors", []).append(sale_error)
            try:
                result["new_products"] = collect_new_products_panel()
            except Exception as e:
                result.setdefault("errors", []).append(f"new products panel: {type(e).__name__}: {e}")
            return result
        error = f"collect_status returned {type(result).__name__}, not a dict"
    except Exception as e:
        error = f"collect_status failed: {type(e).__name__}: {e}"
    now = datetime.now()
    return {"collected_at": now.isoformat(timespec="seconds"), "today": now.strftime("%Y-%m-%d"),
            "tasks": [], "daily_run": {"state": "unknown"}, "last_runs": [], "errors": [error]}


def level_color(level):
    try:
        return STATUS.get(level, MUTED)
    except TypeError:  # unhashable garbage
        return MUTED


# --- Overview data shaping (pure; no Tk, never raises) ----------------------------

ACCOUNT_SNAPSHOT_FILE = "account_snapshot.json"
# Oysho (task #461): OYSH- / OYS- offers, counted by account_snapshot (daily_plan.overview_brand).
# An older snapshot without an Oysho entry shows '—'.
OVERVIEW_BRANDS = ("M&S", "H&M", "Oysho", "Other")
# Must match catalog_status.FRESH_HOURS (a test checks it). Not imported:
# catalog_status pulls in ozon_client at import and reconfigures stdout.
SNAPSHOT_STALE_HOURS = 26
# 'data as of' (task #238): green only within 24h and with no old input, red otherwise.
# SNAPSHOT_STALE_HOURS (26) still drives the auto-refresh, the metrics cards and old inputs.
DATA_AS_OF_FRESH_HOURS = 24
ASOF_FONT_SIZE = 12
NO_SNAPSHOT_TEXT = "No snapshot yet: click Refresh"
CORRUPT_SNAPSHOT_TEXT = "Snapshot unreadable (account_snapshot.json is corrupt): click Refresh"
NO_METRICS_TEXT = "No sales/campaign data yet: click Refresh"
NO_CAMPAIGN_DATA_TEXT = "No campaign data in the last refresh: click Refresh"
NO_SALES_DATA_TEXT = "No sales data in the last refresh: click Refresh"
SALES_CAPTION_PREFIX = "updated on Refresh · "  # no 10:00 report any more (retired 2026-11-30)
WAREHOUSE_FIXED = ("Small items", "Regular", "Unassigned")
WAREHOUSE_UNKNOWN_NOTE = "Unknown: no live offer_id list"
KPI_SPEC = (("offers", "Total SKUs"), ("for_sale", "For sale"),
            ("stock_up_to_date", "Stock up to date (72h)"),
            ("price_up_to_date", "Price up to date (24h)"))
CAMPAIGNS_TITLE = "Campaigns"
SALES_TITLE = "Sales last 48 hours"
# Lowest margin = the offer with the HIGHEST cost / sale price % per brand (task #237 data).
MARGIN_TITLE = "Lowest margin (cost / live price)"
CAMPAIGN_MARGIN_TITLE = "Lowest margin (cost / campaign price)"
NO_MARGIN_DATA_TEXT = "No margin data in the last refresh: click Refresh"
MARGIN_CAPTION = "highest cost ÷ live Ozon price per brand"
MARGIN_BRANDS = ("M&S", "H&M")  # Other has no cost source
MARGIN_COLUMNS = ("Brand", "Cost/price", "Offer ID", "Cost / price")


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return v == v and v not in (float("inf"), float("-inf"))


def _dict(v):
    return v if isinstance(v, dict) else {}


def load_snapshot(path):
    """(snapshot dict | None, 'ok' | 'missing' | 'corrupt')."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, "missing"
    except Exception:
        return None, "corrupt"
    if not isinstance(data, dict) or not isinstance(data.get("brands"), dict) \
            or not isinstance(data.get("total"), dict):
        return None, "corrupt"
    return data, "ok"


# Files account_snapshot.py reads: a newer mtime than the snapshot's built_at
# means the Overview should rebuild it (daily_run and the 10am report, which
# used to rebuild it, are retired since 2026-11-30).
SNAPSHOT_INPUT_FILES = ("price_update_history.jsonl", "stock_update_history.jsonl",
                        "hm_stock_last_run.json", "catalog_live_offer_ids.json",
                        "catalog_status.json", "catalog_live_prices.json",
                        "overview_metrics.json", "warehouse_assignments.json",
                        "oysho_history.jsonl")
SNAPSHOT_MAX_AGE_HOURS = 1
OVERVIEW_AUTO_FIRST_MS = 100
OVERVIEW_AUTO_EVERY_MS = 15 * 60_000


def snapshot_needs_rebuild(snapshot_path, input_paths, now=None, max_age_hours=SNAPSHOT_MAX_AGE_HOURS):
    """True when account_snapshot.json should be rebuilt: missing / corrupt /
    no readable built_at, built_at older than max_age_hours, or any existing
    input file modified after built_at. Missing inputs are ignored. Never raises
    (an unexpected error -> True, a rebuild is offline and harmless)."""
    try:
        snap, state = load_snapshot(snapshot_path)
        if state != "ok":
            return True
        built = parse_iso(snap.get("built_at"))
        if built is None:
            return True
        now = now if isinstance(now, datetime) else datetime.now()
        if now.tzinfo is not None:
            now = now.astimezone().replace(tzinfo=None)
        try:
            max_age = float(max_age_hours)
        except (TypeError, ValueError):
            max_age = SNAPSHOT_MAX_AGE_HOURS
        if now - built > timedelta(hours=max_age):
            return True
        for p in input_paths or ():
            # Only file paths: os.path.getmtime(<int>) would stat an open file
            # descriptor of this process, not an input file.
            if not isinstance(p, (str, os.PathLike)):
                continue
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(p))
            except (OSError, TypeError, ValueError, OverflowError):
                continue
            if mtime > built:
                return True
        return False
    except Exception:
        return True


# --- Old inputs and the full auto-refresh (task #232) ---------------------------
# A fresh built_at must not hide old inputs: each source's own stamp in
# snapshot["sources"] (source -> stamp field) is checked against
# SNAPSHOT_STALE_HOURS.
INPUT_STAMP_FIELDS = (("catalog_status", "built"), ("live_offer_ids", "built"),
                      ("live_prices", "built"), ("overview_metrics", "built"),
                      ("hm_last_run", "date"))
# The inputs overview_refresh.py rebuilds; an old one triggers the auto-refresh
# (hm_last_run comes from the 02:00 H&M stock job, a refresh can't renew it).
REFRESHED_INPUTS = ("catalog_status", "live_offer_ids", "live_prices", "overview_metrics")
OLD_INPUTS_PREFIX = f"Old inputs (over {SNAPSHOT_STALE_HOURS}h): "
OVERVIEW_REFRESH_ACTION = "overview_refresh"  # Refresh button + once-per-session auto-refresh
SNAPSHOT_REBUILD_ACTION = "account_snapshot"  # the offline 15-min rebuild (task #229)
OVERVIEW_FOOTNOTE = "Refresh reads Ozon (read-only) and rebuilds the snapshot."


def _stamp(value):
    """(naive local datetime | None, display text) for a source stamp. A
    date-only value counts as the end of that day (like account_snapshot)."""
    if not isinstance(value, str) or not value.strip():
        return None, "no date"
    v = value.strip()
    t = parse_iso(v)
    if t is None:
        return None, "no date"
    if len(v) == 10:
        return t + timedelta(hours=23, minutes=59, seconds=59), v
    return t, f"{t:%Y-%m-%d %H:%M}"


def stale_inputs(snap, now, names=None):
    """['catalog_status (2026-11-26 11:51)', ...]: the snapshot's sources with
    status 'ok' whose stamp (built; date for hm_last_run) is older than
    SNAPSHOT_STALE_HOURS, missing or unparsable ('<name> (no date)'). Sources
    that aren't ok are left to sources_warnings(). `names` limits the check
    to those sources. Never raises; [] when nothing is old."""
    try:
        sources = _dict(_dict(snap).get("sources"))
        now = now if isinstance(now, datetime) else datetime.now()
        if now.tzinfo is not None:
            now = now.astimezone().replace(tzinfo=None)
        out = []
        for name, field in INPUT_STAMP_FIELDS:
            if names is not None and name not in names:
                continue
            info = _dict(sources.get(name))
            if info.get("status") != "ok":
                continue
            t, text = _stamp(info.get(field))
            if t is None or now - t > timedelta(hours=SNAPSHOT_STALE_HOURS):
                out.append(f"{name} ({text})")
        return out
    except Exception:
        return []


def old_inputs_text(snap, now):
    """'Old inputs (over 26h): catalog_status (...), ...', or None when none is old."""
    old = stale_inputs(snap, now)
    return OLD_INPUTS_PREFIX + ", ".join(old) if old else None


def needs_auto_refresh(state, snap, now):
    """True when opening the Overview should start the full read-only refresh
    (overview_refresh.py): the snapshot is missing / corrupt (state != 'ok'),
    its built_at is older than SNAPSHOT_STALE_HOURS (or unreadable), or one of
    the inputs the refresh rebuilds is old (stale_inputs over
    REFRESHED_INPUTS), so a fresh built_at can't hide old Ozon data. The tab
    starts it at most once per app session. Never raises."""
    try:
        if state != "ok" or not isinstance(snap, dict):
            return True
        now = now if isinstance(now, datetime) else datetime.now()
        if is_stale(snap.get("built_at"), now):
            return True
        return bool(stale_inputs(snap, now, REFRESHED_INPUTS))
    except Exception:
        return True


def refresh_running_text(action, auto, when):
    """Status line while a refresh runs."""
    hhmm = f"{when:%H:%M}" if isinstance(when, datetime) else "?"
    if action == OVERVIEW_REFRESH_ACTION:
        text = f"from Ozon (catalog, campaigns, sales) since {hhmm}… (takes several minutes)"
        return ("Auto-refresh: refreshing " if auto else "Refreshing ") + text
    script = (COMMANDS.get(action) or [str(action)])[0]
    return f"{'Auto-refresh: running' if auto else 'Running'} {script} since {hhmm}…"


def refresh_failed_steps(out):
    """Step names overview_refresh.py printed with a non-zero / missing exit
    ('catalog_status: exit 1, 3.0s | ...'). [] when none or unreadable."""
    failed = []
    for line in (out if isinstance(out, str) else "").splitlines():
        name, sep, rest = line.strip().partition(": exit ")
        if sep and name.isidentifier() and not rest.startswith("0,"):
            failed.append(name)
    return failed


def refresh_done_text(action, rc, out, auto, when):
    """Status line after a refresh; a step that failed inside overview_refresh.py
    is named even when the snapshot step (and so the run) succeeded."""
    hhmm = f"{when:%H:%M}" if isinstance(when, datetime) else "?"
    script = (COMMANDS.get(action) or [str(action)])[0]
    ok = "ok" if rc == 0 else ("failed" if rc is not None else "not run")
    text = f"{'Auto-refreshed' if auto else 'Refreshed'} {hhmm}: {script} {ok}"
    if rc != 0:
        return text + f" ({tail(out, 1)})"
    if action == OVERVIEW_REFRESH_ACTION:
        failed = refresh_failed_steps(out)
        if failed:
            text += " (failed: " + ", ".join(failed) + ")"
    return text


def snapshot_placeholder(state):
    if state == "missing":
        return NO_SNAPSHOT_TEXT
    if state == "corrupt":
        return CORRUPT_SNAPSHOT_TEXT
    return None


def fmt_num(v):
    return f"{v:,}" if _is_count(v) else "—"


def fmt_usd(v):
    return f"${v:,.2f}" if _is_number(v) else "—"


def fmt_pct(v):
    """An already-computed percentage (e.g. 41.3) -> '41.3%'."""
    return f"{v:.1f}%" if _is_number(v) else "—"


def fmt_pct0(v):
    """An already-computed percentage rounded to a whole number: 41.6 -> '42%'; '—' when unknown."""
    try:
        return f"{int(round(v))}%" if _is_number(v) else "—"
    except Exception:
        return "—"


def share_pct(part, whole):
    """part / whole as '12.3%'; '—' when either is unknown or whole is 0."""
    if not _is_count(part) or not _is_count(whole) or whole <= 0:
        return "—"
    return f"{part / whole * 100:.1f}%"


# task #431: KPI value colours. Totals in the accent colour; up-to-date shares by STATUS.
KPI_ACCENT_KEYS = ("offers", "for_sale")
UP_TO_DATE_GOOD_PCT, UP_TO_DATE_WARN_PCT = 90.0, 70.0


def kpi_value_color(card):
    """Colour of a KPI card's value (pure, never raises): ACCENT for the totals, STATUS good /
    warning / critical for an up-to-date share (>= 90% / >= 70% / below), MUTED when unknown."""
    try:
        card = card if isinstance(card, dict) else {}
        if card.get("key") in KPI_ACCENT_KEYS:
            return ACCENT
        pct = float(str(card.get("share") or "").rstrip("%"))
    except (TypeError, ValueError):
        return MUTED
    if pct >= UP_TO_DATE_GOOD_PCT:
        return STATUS["good"]
    return STATUS["warning"] if pct >= UP_TO_DATE_WARN_PCT else STATUS["critical"]


def brand_tag(brand):
    """Treeview tag tuple for a brand's colour ('brand_M&S', ...); () for anything else."""
    return (f"brand_{brand}",) if brand in BRAND_COLORS else ()


def brand_tags(tree):
    """Configures the brand colour tags on a Treeview (UI thread)."""
    for b, color in BRAND_COLORS.items():
        tree.tag_configure(f"brand_{b}", foreground=color)


# the Daily tasks card whose title bar shows a brand colour (the stock cards); others: ACCENT
TASK_BRANDS = {"OzonSales_DailyStockUpdate": "M&S", "OzonSales_DailyHMStockUpdate": "H&M",
               "OzonSales_HMRollingStock": "H&M", "OzonSales_Oysho": "Oysho"}


def task_title_bar(task_name):
    """Left bar colour of a Daily tasks card title: the brand colour for the stock cards."""
    name = str(task_name or "").lower()
    brand = next((v for k, v in TASK_BRANDS.items() if k.lower() == name), None)
    return BRAND_COLORS.get(brand, ACCENT)


def _brand(snap, b):
    return _dict(_dict(_dict(snap).get("brands")).get(b))


def _total(snap):
    return _dict(_dict(snap).get("total"))


def _kpi_note(snap, key):
    notes = _dict(_dict(_dict(snap).get("notes")).get(key))
    parts = [f"{b}: {notes[b]}" for b in OVERVIEW_BRANDS if isinstance(notes.get(b), str)]
    return " · ".join(parts) or None


def kpi_cards(snap):
    """Four KPI cards: the total, the M&S / H&M / Other split and the share
    of total SKUs."""
    total_skus = _total(snap).get("offers")
    cards = []
    for key, title in KPI_SPEC:
        value = _total(snap).get(key)
        split = [(b, fmt_num(_brand(snap, b).get(key))) for b in OVERVIEW_BRANDS]
        share = share_pct(value, total_skus)
        cards.append({"key": key, "title": title, "value": fmt_num(value),
                      "split": split, "sub": " · ".join(f"{b} {v}" for b, v in split),
                      "share": share, "share_text": f"{share} of total SKUs",
                      "note": _kpi_note(snap, key)})
    return cards


BRAND_TABLE_COLUMNS = (("brand", "Brand", 90), ("skus", "SKUs", 90), ("for_sale", "For sale", 110))


def for_sale_text(for_sale, skus):
    """'12,345 (85%)': for-sale count plus its whole-number share of the brand's SKUs (task #427);
    '(—)' when the SKUs are 0 or unknown, '—' when the count is unknown. Pure, never raises."""
    try:
        if not _is_count(for_sale) or for_sale < 0:
            return "—"
        pct = (fmt_pct0(for_sale / skus * 100) if _is_count(skus) and skus > 0 else "—")
        return f"{for_sale:,} ({pct})"
    except Exception:
        return "—"


def brand_rows(snap):
    """One row per brand plus Total: {brand, skus, for_sale, for_sale_text}. Never raises."""
    rows = []
    for name, d in [(b, _brand(snap, b)) for b in OVERVIEW_BRANDS] + [("Total", _total(snap))]:
        skus, for_sale = d.get("offers"), d.get("for_sale")
        skus = skus if _is_count(skus) else None
        for_sale = for_sale if _is_count(for_sale) else None
        rows.append({"brand": name, "skus": skus, "for_sale": for_sale,
                     "for_sale_text": for_sale_text(for_sale, skus)})
    return rows


WAREHOUSE_TABLE_COLUMNS = (("warehouse", "Warehouse", 120), ("skus", "Live SKUs", 80),
                           ("avg", "Avg price", 80), ("min", "Min price", 80), ("max", "Max price", 80))


def warehouse_rows(snap):
    """(columns, rows); rows are [label, live SKUs, avg, min, max], already
    formatted (USD prices, '—' when null). Fixed labels first (when present),
    then the other labels sorted. [] when unknown."""
    columns = [c[1] for c in WAREHOUSE_TABLE_COLUMNS]
    wh = _dict(snap).get("warehouses")
    if not isinstance(wh, dict):
        return columns, []
    labels = [k for k in WAREHOUSE_FIXED if k in wh]
    labels += sorted(str(k) for k in wh if k not in WAREHOUSE_FIXED)
    rows = []
    for label in labels:
        d = _dict(wh.get(label))
        rows.append([label, fmt_num(d.get("skus")), fmt_usd(d.get("avg_price")),
                     fmt_usd(d.get("min_price")), fmt_usd(d.get("max_price"))])
    return columns, rows


def warehouse_note(snap):
    return None if isinstance(_dict(snap).get("warehouses"), dict) else WAREHOUSE_UNKNOWN_NOTE


def parse_iso(s):
    """Naive local datetime, or None. Aware strings are converted to local."""
    if not isinstance(s, str) or not s.strip():
        return None
    try:
        t = datetime.fromisoformat(s.strip())
    except ValueError:
        return None
    if t.tzinfo is not None:
        try:
            t = t.astimezone().replace(tzinfo=None)
        except Exception:
            return None
    return t


def is_stale(built_at, now, hours=SNAPSHOT_STALE_HOURS):
    """Older than `hours` (exactly `hours` is still fresh, like catalog_status.is_fresh)."""
    t = parse_iso(built_at)
    if t is None or not isinstance(now, datetime):
        return True
    return now - t > timedelta(hours=hours)


def fmt_when(s):
    t = parse_iso(s)
    return f"{t:%Y-%m-%d %H:%M}" if t else "—"


def data_as_of(snap, now):
    """(text, color_key) for the Overview header (task #238). color_key is 'good'
    (green) only when built_at parses, is at most DATA_AS_OF_FRESH_HOURS old
    (exactly 24h is still good) and no input is old (stale_inputs); otherwise
    'critical' (red). The text gets ' (older than 24h)' when built_at is older
    or missing ('—'). Never raises."""
    try:
        built = _dict(snap).get("built_at")
        text = f"data as of {fmt_when(built)}"
        if is_stale(built, now, DATA_AS_OF_FRESH_HOURS):
            return text + f" (older than {DATA_AS_OF_FRESH_HOURS}h)", "critical"
        if stale_inputs(snap, now):
            return text, "critical"
        return text, "good"
    except Exception:
        return f"data as of — (older than {DATA_AS_OF_FRESH_HOURS}h)", "critical"


def metrics_status(snap, now):
    """(text, color_key, stale) for overview_metrics' age (metrics_built_at).
    Null / unparsable -> NO_METRICS_TEXT, not stale. Older than
    SNAPSHOT_STALE_HOURS -> 'warning', stale."""
    built = _dict(snap).get("metrics_built_at")
    if parse_iso(built) is None:
        return NO_METRICS_TEXT, None, False
    text = f"report of {fmt_when(built)}"
    if is_stale(built, now if isinstance(now, datetime) else datetime.now()):
        return text + f" (stale: older than {SNAPSHOT_STALE_HOURS}h)", "warning", True
    return text, None, False


def _metrics_card(title, snap, now, key, empty_text):
    """(card, block | None). block is None when there's nothing to list."""
    status, color, stale = metrics_status(snap, now)
    card = {"title": title, "caption": None, "status": status, "status_color": color,
            "stale": stale, "message": None, "lines": [], "rows": [], "lowest": []}
    if status == NO_METRICS_TEXT:
        card["status"], card["message"] = None, NO_METRICS_TEXT
        return card, None
    block = _dict(snap).get(key)
    if not isinstance(block, dict):
        card["message"] = empty_text
        return card, None
    return card, block


def _empty_card(title, caption=None, message=NO_METRICS_TEXT):
    return {"title": title, "caption": caption, "status": None, "status_color": None,
            "stale": False, "message": message, "lines": [], "rows": [], "lowest": []}


def lowest_margin_rows(by_brand):
    """{'M&S': entry | None, 'H&M': ...} (task #237: entry = {offer_id, ratio_pct,
    cost_usd, price_usd}) -> one row per brand in MARGIN_BRANDS: {brand, ratio_text,
    offer_text, offer_copy, amounts_text}. offer_copy is the offer_id for
    click-to-copy, None when there is none; amounts_text '$cost / $price', '—' when
    either is missing. [] when by_brand isn't a dict. Pure, never raises."""
    try:
        if not isinstance(by_brand, dict):
            return []
        rows = []
        for brand in MARGIN_BRANDS:
            e = _dict(by_brand.get(brand))
            offer = e.get("offer_id")
            offer = offer.strip() if isinstance(offer, str) else ""
            cost, price = e.get("cost_usd"), e.get("price_usd")
            amounts = (f"{fmt_usd(cost)} / {fmt_usd(price)}"
                       if _is_number(cost) and _is_number(price) else "—")
            rows.append({"brand": brand, "ratio_text": fmt_pct(e.get("ratio_pct")),
                         "offer_text": offer or "—",
                         "offer_copy": offer if offer and offer != "—" else None,
                         "amounts_text": amounts})
        return rows
    except Exception:
        return []


def campaign_card(snap, now=None):
    """Campaigns card: live SKUs in campaigns, avg / min cost/sale %, plus the
    lowest-margin offer per brand at its campaign price (card['lowest'])."""
    try:
        card, c = _metrics_card(CAMPAIGNS_TITLE, snap, now, "campaigns", NO_CAMPAIGN_DATA_TEXT)
        card["lowest_title"] = CAMPAIGN_MARGIN_TITLE
        if c is None:
            return card
        card["lines"] = [("Live SKUs in campaigns", fmt_num(c.get("live_skus"))),
                         ("Avg cost/sale", fmt_pct(c.get("avg_ratio_pct"))),
                         ("Min cost/sale", fmt_pct(c.get("min_ratio_pct")))]
        n = c.get("ratio_count")
        if _is_count(n):
            card["caption"] = f"cost/sale over {n:,} SKUs with an M&S cost"
        card["lowest"] = lowest_margin_rows(c.get("lowest_margin"))
        return card
    except Exception:
        return _empty_card(CAMPAIGNS_TITLE)


def _margin_caption(block):
    """'highest cost ÷ live Ozon price per brand · 12,974 M&S / 5,000 H&M SKUs with a cost'."""
    counts = _dict(block.get("ratio_count"))
    if not any(_is_count(counts.get(b)) for b in MARGIN_BRANDS):
        return MARGIN_CAPTION
    cover = " / ".join(f"{fmt_num(counts.get(b))} {b}" for b in MARGIN_BRANDS)
    return f"{MARGIN_CAPTION} · {cover} SKUs with a cost"


def catalog_margin_card(snap, now=None):
    """'Lowest margin (cost / live price)' card (task #238): per brand the live offer
    with the highest cost ÷ live Ozon price (snapshot lowest_margin, task #237) as
    rows (lowest_margin_rows) and a caption naming the coverage. Same stale handling
    as the other metrics cards (like Sales, the age line only when stale);
    NO_MARGIN_DATA_TEXT when the block or its brands are missing. Pure, never raises."""
    try:
        card, block = _metrics_card(MARGIN_TITLE, snap, now, "lowest_margin", NO_MARGIN_DATA_TEXT)
        if not card["stale"]:
            card["status"] = None  # like Sales: only a stale age is shown (Campaigns dates the refresh)
        if block is None:
            return card
        card["caption"] = _margin_caption(block)
        card["rows"] = lowest_margin_rows(block.get("brands"))
        if not card["rows"]:
            card["message"] = NO_MARGIN_DATA_TEXT
        return card
    except Exception:
        return _empty_card(MARGIN_TITLE, message=NO_MARGIN_DATA_TEXT)


def _max_cost_text(entry):
    """{pct, offer_id, brand} -> '58% (MS-...)', just the % without an offer_id, '—' when unknown."""
    e = _dict(entry)
    pct = fmt_pct0(e.get("pct"))
    offer = e.get("offer_id")
    if pct != "—" and isinstance(offer, str) and offer.strip():
        return f"{pct} ({offer.strip()})"
    return pct


def sales_card(snap, now=None):
    """'Sales last 48 hours' card: revenue, orders, SKUs (units), avg
    cost/sale, warehouse small / regular %, brand sale % (whole numbers),
    max cost/sale of what sold, % of units sold from campaigns, top sold category."""
    try:
        card, s = _metrics_card(SALES_TITLE, snap, now, "sales", NO_SALES_DATA_TEXT)
        win = s if isinstance(s, dict) else {}
        card["caption"] = (f"{SALES_CAPTION_PREFIX}{fmt_when(win.get('window_from'))}"
                           f" → {fmt_when(win.get('window_to'))}")
        if not card["stale"]:
            card["status"] = None  # the caption already dates it; only a stale age is shown
        if s is None:
            return card
        units = s.get("units")
        skus_text = fmt_num(s.get("skus")) + (f" ({units:,} units)" if _is_count(units) else "")
        wh = _dict(s.get("warehouse_pct"))
        wh_text = f"{fmt_pct0(wh.get('small'))} / {fmt_pct0(wh.get('regular'))}"
        unknown = wh.get("unknown")
        if _is_number(unknown) and unknown > 0:
            wh_text += f" (unknown {fmt_pct0(unknown)})"
        bp = _dict(s.get("brand_pct"))
        # the sales split comes from daily_report (M&S / H&M / Other); Oysho only when it has a value
        brand_text = " · ".join(f"{b} {fmt_pct0(bp.get(b))}" for b in OVERVIEW_BRANDS
                                if b != "Oysho" or b in bp)
        top = s.get("top_category")
        top_text = "—"
        if isinstance(top, dict) and isinstance(top.get("label"), str) and top["label"]:
            top_text = top["label"]
            if _is_count(top.get("units")):
                top_text += f" ({top['units']:,} units)"
        card["lines"] = [("Revenue", fmt_usd(s.get("revenue_usd"))),
                         ("Orders", fmt_num(s.get("orders"))),
                         ("SKUs", skus_text),
                         ("Avg cost/sale", fmt_pct(s.get("avg_ms_cost_pct"))),
                         ("Warehouse small / regular", wh_text),
                         ("Brand sale %", brand_text),
                         ("Max cost/sale (sold)", _max_cost_text(s.get("max_cost_pct"))),
                         ("Sold from campaigns", fmt_pct0(s.get("campaign_units_pct"))),
                         ("Top sold category", top_text)]
        return card
    except Exception:
        return _empty_card(SALES_TITLE, SALES_CAPTION_PREFIX + "— → —")


OVERVIEW_AI_SPEND_EMPTY = "nothing logged yet: the first job run writes ai_usage.jsonl"


def overview_ai_spend_card(summary):
    """The Overview's 'AI spend (Anthropic API)' card (task #427) from ai_usage.spend_summary():
    exactly two lines, 'Last day' (yesterday's $ and calls) and '7-day average' (last_7 usd / 7 per
    day). A missing / empty summary gives no lines and the 'nothing logged yet' message. Pure, never raises."""
    card = _empty_card(AI_SPEND_TITLE, "Claude calls of the daily jobs (ai_usage.jsonl)",
                       OVERVIEW_AI_SPEND_EMPTY)
    try:
        s = _as_dict(summary)
        if not s or not s.get("first_date"):
            return card
        y = _as_dict(s.get("yesterday"))
        calls = y.get("calls")
        last_day = _usd(y.get("usd")) + (f" · {calls:,} calls" if _is_count(calls) else "")
        usd7 = _as_dict(s.get("last_7")).get("usd")
        avg = f"{_usd(usd7 / 7)} / day" if _is_number(usd7) else "—"
        card["lines"] = [("Last day", last_day), ("7-day average", avg)]
        card["message"] = None
        return card
    except Exception:
        return card


def sources_warnings(snap):
    out = []
    for name, info in sorted(_dict(_dict(snap).get("sources")).items()):
        st = _dict(info).get("status")
        if st != "ok":
            out.append(f"{name} {st or 'unknown'}")
    return out


# --- Products tab (pure; task #400) -----------------------------------------------------
# The list itself and its filters live in product_register.py (stdlib, also used by the
# products-list health check); the tab only shows them. No Ozon, M&S or H&M call.

PRODUCTS_BRANDS = ("All", MS, HM)
PRODUCTS_SORTS = (("Next due", "next_due"), ("Last check", "last_check"), ("Code", "code"))
PRODUCTS_TABLE_COLUMNS = (  # (key, heading, width)
    ("brand", "Brand", 50), ("code", "Code", 95), ("name", "Name", 230), ("category", "Category", 95),
    ("sizes", "Sizes", 45), ("stock", "Stock on Ozon", 140), ("last_check", "Last check", 115),
    ("result", "Result", 110), ("via", "Read via", 95), ("next_due", "Next due", 115),
    ("cost", "Cost", 150))
PRODUCTS_FOOTNOTE = "View only. The stock jobs update this list; the app never calls Ozon for it."
PRODUCTS_HINT = "Double-click a product to open its page on the M&S / H&M site."
PRODUCTS_STALE_HOURS = product_register.STALE_HOURS
PRODUCTS_NO_LIST_TEXT = "No products list yet: click Refresh (or wait for tonight's stock jobs)"
PRODUCTS_CORRUPT_TEXT = "product_register.json is unreadable: click Refresh"
PRODUCTS_SEARCH_DELAY_MS = 250
# On open and every 15 min the tab reloads the list and first rebuilds it from the local job files when
# product_register.needs_rebuild sees one modified after its built_at (the 02:00 H&M job writes its files
# after the 01:00 rebuild; like the Overview's offline snapshot rebuild).
PRODUCTS_AUTO_FIRST_MS = 100
PRODUCTS_AUTO_EVERY_MS = 15 * 60_000

products_summary = product_register.products_summary   # (reg, brand, now, cfg) -> counts for one brand
products_rows = product_register.products_rows         # (reg, brand, search, overdue_only, sort, now, cfg)
summary_text = product_register.summary_text           # (summary) -> one line per brand


def products_sort_key(label):
    """'Next due' -> 'next_due' (unknown labels -> 'next_due'). Pure."""
    return dict(PRODUCTS_SORTS).get(label, "next_due")


def products_list_asof(reg, status="ok", now=None):
    """(text, stale) for the header: 'list as of 2026-12-14 02:36', stale past PRODUCTS_STALE_HOURS or
    without a built_at; a missing / corrupt file gives its own text (stale). Pure, never raises."""
    try:
        if status == "missing" or (reg is None and status != "corrupt"):
            return PRODUCTS_NO_LIST_TEXT, True
        if status == "corrupt":
            return PRODUCTS_CORRUPT_TEXT, True
        built = product_register.parse_time((reg or {}).get("built_at"))
        if built is None:
            return "list as of ?", True
        age = product_register.built_age_hours(reg, now)
        text = f"list as of {built:%Y-%m-%d %H:%M}"
        stale = age is None or age > PRODUCTS_STALE_HOURS
        return (text + f" (older than {PRODUCTS_STALE_HOURS}h)" if stale else text), stale
    except Exception:
        return "list as of ?", True


def products_load(repo, auto=False, on_rebuild=None):
    """The Products tab's worker-thread work (Tk-free, never raises): reads product_register.json; with
    auto (on open / every 15 min) it then rebuilds the list from the local job files
    (product_register.refresh_from_local: no Ozon, M&S or H&M call) when product_register.needs_rebuild
    says the list is missing / corrupt or an input file changed after its built_at. on_rebuild(reg,
    status, cfg) gets the list on disk just before such a rebuild (the tab draws it and shows
    'rebuilding…'). -> (reg, status, cfg, res): res is refresh_from_local's result when it rebuilt, else
    None; a failed rebuild keeps the list on disk."""
    reg, status, cfg, res = None, "corrupt", None, None
    try:
        reg, status = product_register.load_with_status(repo)
        cfg = product_register.settings(repo)
        if auto and product_register.needs_rebuild(reg, repo):
            if callable(on_rebuild):
                try:
                    on_rebuild(reg, status, cfg)
                except Exception:
                    pass
            res = product_register.refresh_from_local(repo=repo)
            if res.get("ok") and product_register.is_register(res.get("register")):
                reg, status = res["register"], "ok"
    except Exception as e:
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return reg, status, cfg, res


def products_message(res, auto, now=None):
    """(text, level) for the line under the table after a load: None when there is nothing to say (a plain
    load). level is a STATUS key. Manual Refresh: 'Refreshed HH:MM: <result line>' / 'Refresh failed HH:MM:
    ...'; automatic rebuild: 'Rebuilt automatically HH:MM (a job file changed): ...' / 'Automatic rebuild
    failed HH:MM: ... (tries again in 15 min)'. Pure, never raises."""
    try:
        if res is None:
            return None
        now = now if isinstance(now, datetime) else datetime.now()
        line = product_register.result_line(res)
        if res.get("ok"):
            notes = "; ".join(res.get("notes") or [])
            head = (f"Rebuilt automatically {now:%H:%M} (a job file changed since the last build)" if auto
                    else f"Refreshed {now:%H:%M}")
            return f"{head}: {line}" + (f" · {notes}" if notes else ""), "good"
        if auto:
            return (f"Automatic rebuild failed {now:%H:%M}: {line} "
                    f"(tries again in {PRODUCTS_AUTO_EVERY_MS // 60_000} min)"), "warning"
        return f"Refresh failed {now:%H:%M}: {line}", "critical"
    except Exception as e:
        return f"Products list: {e}", "warning"


def products_count_text(shown, total):
    """'4,211 products' or '12 of 4,211 products shown'. Pure."""
    try:
        return f"{total:,} products" if shown == total else f"{shown:,} of {total:,} products shown"
    except Exception:
        return ""


# --- Product DB tab (task #437, epic #435 phase 2): the product database, view only -----------------------
# Every number and row comes from product_db's pure helpers (also called by the product-db health check).

PRODUCT_DB_TABLE_COLUMNS = (  # (key, heading, width)
    ("brand", "Brand", 50), ("code", "Code", 100), ("name", "Name", 250), ("category", "Category", 110),
    ("status", "Status", 100), ("category_map", "Category map", 90), ("size_map", "Size map", 65),
    ("colour_map", "Colour map", 75),
    ("price", "Price (TRY)", 85), ("details_read", "Last details read", 120), ("link", "Link", 150),
)
# the Mapping worklist view (task #439): one row per group of unmapped sizes / categories / colours
PRODUCT_DB_WORKLIST_COLUMNS = (  # (key, heading, width); the cells come from product_mapping.worklist_cells
    ("brand", "Brand", 50), ("kind", "Kind", 70), ("group", "Group", 330), ("products", "Products", 70),
    ("labels", "Labels", 330), ("examples", "Examples", 330),
)
PRODUCT_DB_VIEW_PRODUCTS = "Product table"
PRODUCT_DB_VIEW_WORKLIST = "Mapping worklist"
PRODUCT_DB_VIEWS = (PRODUCT_DB_VIEW_PRODUCTS, PRODUCT_DB_VIEW_WORKLIST)
PRODUCT_DB_WORKLIST_EMPTY = ("Mapping worklist: nothing to map yet (no product has a map status, or everything "
                             "is mapped).")
PRODUCT_DB_WORKLIST_HINT = ("Mapping worklist: what still has to be mapped before these products can be added, "
                            "most products first; 'size (now added)' rows at the end are the petite / leg-length "
                            "sizes that map now. Double-click a group to open its first example.")
PRODUCT_DB_BARS = product_db.PROGRESS_BARS          # (key, title) of the progress card's six bars
PRODUCT_DB_BRANDS = ("All", MS, HM)
PRODUCT_DB_SORTS = product_db.DB_SORTS
PRODUCT_DB_FOOTNOTE = ("View only. The nightly product list and the detail reader fill this database; the app "
                       "never calls Ozon or the sites for it.")
PRODUCT_DB_HINT = "Double-click a product to open its page on the M&S / H&M site."
PRODUCT_DB_NO_DB_TEXT = product_db.NO_DB_TEXT       # 'No product database yet'
PRODUCT_DB_SEARCH_DELAY_MS = 250
PRODUCT_DB_AUTO_FIRST_MS = 100
PRODUCT_DB_AUTO_EVERY_MS = 15 * 60_000
PRODUCT_DB_INSERT_CHUNK = 2000                      # table rows drawn per UI tick (the window never freezes)

progress_summary = product_db.progress_summary      # (db) -> {brands, total, gone}: the card's numbers and %
db_rows = product_db.db_rows                        # (db, filters, search, sort) -> the table's rows
progress_text = product_db.progress_text            # (bar) -> '1,204 of 5,100 · 24%'
db_asof = product_db.db_asof                        # (db, now) -> (text, stale)
product_db_count_text = product_db.count_text       # (shown, total) -> 'N of M products'
mapping_worklist = product_mapping.mapping_worklist  # (db path) -> the worklist groups, most products first
worklist_cells = product_mapping.worklist_cells     # (group) -> Brand | Kind | Group | Products | Labels | Examples
weekly_report_card = product_weekly_check.weekly_report_card  # (doc, now) -> the Product DB tab's Weekly check card
load_weekly_report = product_weekly_check.load_weekly_report  # (repo) -> product_weekly_report.json or None
mapping_progress = product_mapping.mapping_progress  # (db path) -> {brand: {with_details, category_ok, ...}}


def product_db_worklist_rows(worklist, brand=None):
    """The Mapping worklist view's rows: [(cells, first example url or None)] for the brand filter ('All' /
    None = both). Pure, never raises ([] on any problem)."""
    try:
        out = []
        for g in worklist or []:
            if brand and brand != "All" and g.get("brand") != brand:
                continue
            url = next((e.get("url") for e in g.get("examples") or [] if e.get("url")), None)
            out.append((worklist_cells(g), url))
        return out
    except Exception:
        return []


def product_db_worklist_count(worklist_rows):
    """'12 groups · 1,204 products' for the rows shown (a product with two kinds of unmapped label counts in
    each of its groups). Pure, never raises."""
    try:
        total = sum(int(str(cells[3]).replace(",", "") or 0) for cells, _url in worklist_rows)
        return f"{len(worklist_rows):,} group{'' if len(worklist_rows) == 1 else 's'} · {total:,} products"
    except Exception:
        return ""


def product_db_gone_text(summary):
    """'No longer on the site (left out of the bars): M&S 12, H&M 3.' or '' when none. Pure, never raises."""
    try:
        gone = {b: int(n) for b, n in (summary.get("gone") or {}).items() if n}
        if not gone:
            return ""
        return ("No longer on the site (left out of the bars): "
                + ", ".join(f"{b} {n:,}" for b, n in gone.items()) + ".")
    except Exception:
        return ""


# --- Tabs (pure registration hook; no tkinter at module level) --------------------

APP_TITLE = "Ozon Sales"
# Ozon's own favicon, committed under assets/ (never fetched at runtime).
APP_ICON_ICO = HERE / "assets" / "ozon.ico"
APP_ICON_PNG = HERE / "assets" / "ozon.png"
APP_USER_MODEL_ID = "OzonSales.App"  # own taskbar group, so Windows shows our icon, not pythonw's
TAB_OVERVIEW = "Overview"
TAB_DAILY = "Daily tasks"
TAB_PRIORITIZATION = "New Product Adding"
TAB_NEW_PRODUCT_ADDING = TAB_PRIORITIZATION
TAB_PRODUCTS = "Products"  # task #400
TAB_PRODUCT_DB = "Product DB"  # task #437
TAB_PRICE_MANAGEMENT = "Price Management"  # owner 2026-12-15
TAB_SIZE_CHARTS = "Size Charts"  # owner 2026-12-18
TAB_NAMES = (TAB_OVERVIEW, TAB_DAILY, TAB_PRIORITIZATION, TAB_PRODUCTS, TAB_PRODUCT_DB, TAB_PRICE_MANAGEMENT,
             TAB_SIZE_CHARTS)
DEFAULT_TAB = TAB_PRIORITIZATION  # New Product Adding opens first
DAILY_REFRESH_MS = 60_000  # Daily tasks auto-refresh interval
DAILY_FIRST_REFRESH_MS = 100

TAB_BUILDERS = {}  # name -> builder(app, parent) -> object; insertion order = tab order


def register_tab(name, builder=None):
    """Registers builder(app, parent) -> object as the tab `name`. Works as a
    plain call or as a decorator (@register_tab("X")). Re-registering a name
    replaces its builder but keeps its position. Returns the builder."""
    if builder is None:
        def deco(fn):
            return register_tab(name, fn)
        return deco
    TAB_BUILDERS[name] = builder
    return builder


def tab_names():
    return list(TAB_BUILDERS)


# --- UI --------------------------------------------------------------------------

INFO_ICON = "ⓘ"            # task #429: click to read the explanation (_WidgetHelpers.info_icon)
INFO_POPUP_WIDTH_PX = 440

class _WidgetHelpers:
    """Shared widget helpers; needs self.tk and self.dpi (_copy_offer also self.app.root).
    _copy_offer is shared by the Daily tasks and Overview tabs (click-to-copy Offer IDs)."""

    def px(self, n):
        return int(round(n * self.dpi))

    def label(self, parent, text, size=10, color=FG, bold=False, anchor="w", **kw):
        return self.tk.Label(parent, text=text, bg=parent["bg"], fg=color,
                             font=(FONT, size, "bold" if bold else "normal"), anchor=anchor,
                             justify="left", **kw)

    def tab_title(self, head, text):
        """The tab's title (task #431): 16pt bold in the accent colour, packed on the left of `head`,
        with a thin accent underline bar right under `head` (head must already be packed)."""
        lbl = self.label(head, text, TAB_TITLE_SIZE, ACCENT, True)
        lbl.pack(side="left")
        try:
            bar = self.tk.Frame(head.master, bg=ACCENT, height=2)
            bar.pack(fill="x", after=head, pady=(3, 0))
        except Exception:
            pass
        return lbl

    def card_title(self, parent, text, color=FG, bar=ACCENT, size=CARD_TITLE_SIZE, pady=(0, 4)):
        """A card / section title (task #431): bold text on a slightly lighter strip with a 3 px
        accent bar on the left (`bar`, e.g. a brand colour). Packs the strip (fill x) and returns the
        label, so callers can still configure its text."""
        # the label is the strip itself (a direct child of parent, so card layouts keep their first child);
        # the bar is a 3 px frame placed over its left edge
        lbl = self.tk.Label(parent, text=text, bg=ACCENT_SOFT, fg=color, font=(FONT, size, "bold"),
                            anchor="w", justify="left", padx=9, pady=2)
        lbl.pack(fill="x", anchor="w", pady=pady)
        try:
            self.tk.Frame(parent, bg=bar, width=3).place(in_=lbl, x=0, y=0, width=3, relheight=1.0)
        except Exception:
            pass
        return lbl

    def button(self, parent, text, command, accent=False):
        return self.tk.Button(parent, text=text, command=command, bg=OZON_BLUE if accent else LINE,
                              fg=ON_ACCENT if accent else FG,
                              activebackground=ACCENT_ACTIVE if accent else "#4a4a46",
                              activeforeground=ON_ACCENT if accent else FG, relief="flat",
                              font=(FONT, 9, "bold" if accent else "normal"), padx=10, pady=4,
                              bd=0, cursor="hand2", disabledforeground=DIM)

    def info_icon(self, parent, text, size=10):
        """A small 'ⓘ' label (hand cursor, accent colour) that shows `text` in a popup under it when clicked
        (task #429: the tab's long explanations live behind these). A second click, Escape or a click on the
        popup closes it. UI thread only. The text can be changed later with set_info_text(icon, text)."""
        icon = self.tk.Label(parent, text=INFO_ICON, bg=parent["bg"], fg=STATUS["running"],
                             font=(FONT, size, "bold"), cursor="hand2")
        icon._info_text = text
        icon._info_popup = None

        def close(_e=None):
            pop = icon._info_popup
            icon._info_popup = None
            if pop is not None:
                try:
                    pop.destroy()
                except Exception:
                    pass

        def toggle(_e=None):
            if icon._info_popup is not None:
                close()
                return
            body = _text(getattr(icon, "_info_text", ""))
            if not body:
                return
            try:
                pop = self.tk.Toplevel(icon)
                pop.wm_overrideredirect(True)
                pop.configure(bg=LINE)
                lab = self.tk.Label(pop, text=body, bg=CARD, fg=FG, font=(FONT, 9), justify="left",
                                    anchor="w", wraplength=self.px(INFO_POPUP_WIDTH_PX), padx=10, pady=8)
                lab.pack(padx=1, pady=1)
                pop.update_idletasks()
                x, y = icon.winfo_rootx(), icon.winfo_rooty() + icon.winfo_height() + 2
                screen_w = pop.winfo_screenwidth()
                x = max(0, min(x, screen_w - pop.winfo_reqwidth() - 8))
                pop.geometry(f"+{x}+{y}")
                for w in (pop, lab):
                    w.bind("<Button-1>", close)
                    w.bind("<Escape>", close)
                pop.bind("<FocusOut>", close)
                icon._info_popup = pop
                try:
                    pop.focus_force()
                except Exception:
                    pass
            except Exception:
                close()

        icon.bind("<Button-1>", toggle)
        icon.bind("<Escape>", close)
        icon.bind("<Destroy>", lambda _e: close(), add="+")
        return icon

    @staticmethod
    def set_info_text(icon, text):
        """Changes what an info_icon shows next time it is opened."""
        try:
            icon._info_text = text
        except Exception:
            pass

    def _copy_offer(self, text, hint):
        """Click on an Offer ID (UI thread): copy it to the clipboard and show "copied <id>"
        on the hint for COPY_FEEDBACK_MS. The 60 s re-render may destroy the hint before the
        restore runs; that is ignored. No network, no process."""
        if not copy_to_clipboard(self.app.root, text):
            return
        try:
            hint.configure(text=STOCK_EXAMPLES_COPIED.format(offer_id=text.strip()),
                           fg=STATUS["good"])
        except Exception:
            return
        pending = getattr(self, "_copy_after_id", None)
        if pending is not None:  # a second click restarts the feedback time
            try:
                self.app.root.after_cancel(pending)
            except Exception:
                pass
            self._copy_after_id = None

        def restore():
            self._copy_after_id = None
            try:
                if hint.winfo_exists():
                    hint.configure(text=STOCK_EXAMPLES_COPY_HINT, fg=MUTED)
            except Exception:
                pass

        try:
            self._copy_after_id = self.app.root.after(COPY_FEEDBACK_MS, restore)
        except Exception:
            self._copy_after_id = None


DAILY_FOOTNOTE = "View only — scheduled tasks are managed in Windows Task Scheduler."


class DailyTasksTab(_WidgetHelpers):
    """View-only status of the scheduled tasks: header (title, collected
    time, Refresh), one scrollable card per task, collect errors (only when
    there are any) and a footnote. No latest-daily_run panel or stale banner.

    task_status.collect_status() runs on a daemon thread and its result comes
    back through app.post; collects never overlap (self.busy) and only one
    auto-refresh timer is ever pending. Refresh is the tab's only button."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        self.busy = False
        self._after_id = None
        self._copy_after_id = None  # pending restore of the "copied" hint (task #233)
        self.status = None
        tk = self.tk

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_DAILY)
        self.refresh_btn = self.button(head, "Refresh", self.refresh)
        self.refresh_btn.pack(side="right")
        self.collected_label = self.label(head, f"collected {DASH}", 9, MUTED)
        self.collected_label.pack(side="right", padx=(0, 10))

        # one card per scheduled task (build_task_sections), vertically scrollable
        self.sections_wrap = tk.Frame(outer, bg=BG)
        self.sections_wrap.pack(fill="both", expand=True, pady=(10, 0))
        self.sections_canvas = tk.Canvas(self.sections_wrap, bg=BG, highlightthickness=0, bd=0,
                                         height=self.px(300))
        sb = self.ttk.Scrollbar(self.sections_wrap, orient="vertical",
                                command=self.sections_canvas.yview)
        self.sections_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.sections_canvas.pack(side="left", fill="both", expand=True)
        self.sections = tk.Frame(self.sections_canvas, bg=BG)
        self._sections_win = self.sections_canvas.create_window((0, 0), window=self.sections,
                                                                anchor="nw")
        self.sections.bind("<Configure>", lambda e: self.sections_canvas.configure(
            scrollregion=self.sections_canvas.bbox("all")))
        self.sections_canvas.bind("<Configure>", lambda e: self.sections_canvas.itemconfigure(
            self._sections_win, width=e.width))
        self.sections_canvas.bind("<Enter>", lambda e: self.sections_canvas.bind_all(
            "<MouseWheel>", self._on_wheel))
        self.sections_canvas.bind("<Leave>", lambda e: self.sections_canvas.unbind_all("<MouseWheel>"))

        # packed (before the footnote) only while there are errors
        self.errors = self.label(outer, "", 9, STATUS["critical"], wraplength=self.px(1000))
        self.footnote = self.label(outer, DAILY_FOOTNOTE, 8, MUTED)
        self.footnote.pack(anchor="w", pady=(6, 0))

        self._schedule(DAILY_FIRST_REFRESH_MS)

    def _on_wheel(self, event):
        try:
            self.sections_canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1),
                                              "units")
        except Exception:
            pass

    def _render_sections(self, status):
        for w in self.sections.winfo_children():
            w.destroy()
        sections = build_task_sections(status)
        counts = {}
        for sec in sections:
            if sec.get("row_group"):
                counts[sec["row_group"]] = counts.get(sec["row_group"], 0) + 1
        rows = {}   # row_group -> [row frame, next column]  (task #428: cards side by side)
        for sec in sections:
            group = sec.get("row_group")
            if group and counts.get(group, 0) >= 2:
                if group not in rows:
                    frame = self.tk.Frame(self.sections, bg=BG)
                    frame.pack(fill="x", pady=(0, 8))
                    for c in range(counts[group]):
                        frame.grid_columnconfigure(c, weight=1, uniform=f"row_{group}")
                    rows[group] = [frame, 0]
                frame, col = rows[group]
                card = self._render_card(frame, sec, stacked=True)
                card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 4, 4 if col == 0 else 0))
                rows[group][1] = col + 1
            else:
                card = self._render_card(self.sections, sec)
                card.pack(fill="x", pady=(0, 8))
        self.sections_canvas.yview_moveto(0)

    def _render_card(self, parent, sec, stacked=False):
        """One task card (UI thread only). stacked: the examples panel goes under the metrics instead of to the
        right (side-by-side cards, task #428). The caller places the returned frame."""
        card = self.tk.Frame(parent, bg=CARD, padx=10, pady=8)
        wrap = {"wraplength": self.px(540)} if stacked else {}
        self.card_title(card, sec["title"], color=level_color(sec["level"]), size=11,
                        bar=task_title_bar(sec.get("task_name")), pady=(0, 0))
        subtitle = sec.get("subtitle") or (f"next run {sec['next_run']} · last run {sec['last_run']} · "
                                           f"result {sec['result']}")
        self.label(card, subtitle, 9, MUTED, **wrap).pack(
            anchor="w", pady=(2, 0))
        body = self.tk.Frame(card, bg=CARD)
        body.pack(fill="x", pady=(4, 0))
        grid = self.tk.Frame(body, bg=CARD)
        grid.pack(side="top" if stacked else "left", anchor="nw")
        if sec.get("examples_title"):
            self._render_examples(body, sec, stacked=stacked)
        if sec.get("table"):   # a card's small table on the right (the AI spend card had one)
            self._render_table(body, sec["table"])
        for i, (lbl, value, level) in enumerate(sec["metrics"]):
            r, c = divmod(i, 3)
            self.label(grid, lbl, 8, MUTED).grid(row=r * 2, column=c, sticky="w", padx=(0, 24))
            self.label(grid, value, 10, level_color(level), True).grid(
                row=r * 2 + 1, column=c, sticky="w", padx=(0, 24))
        if sec.get("note"):
            self.label(card, sec["note"], 9, level_color(sec.get("note_level") or "warning"),
                       **wrap).pack(anchor="w", pady=(4, 0))
        return card

    def _render_table(self, parent, table):
        """A small read-only table on the right of a card: {"title", "headers", "rows"} (UI thread only)."""
        box = self.tk.Frame(parent, bg=CARD)
        box.pack(side="right", anchor="ne", padx=(16, 0))
        headers = table.get("headers") or []
        self.label(box, table.get("title") or "", 8, MUTED).grid(row=0, column=0, columnspan=len(headers),
                                                                 sticky="w")
        for c, head in enumerate(headers):
            self.label(box, head, 8, MUTED, True).grid(row=1, column=c, sticky="e" if c else "w", padx=(0, 12))
        for r, row in enumerate(table.get("rows") or [], start=2):
            for c, cell in enumerate(row):
                self.label(box, cell, 9, FG, c == len(row) - 1).grid(row=r, column=c, sticky="e" if c else "w",
                                                                    padx=(0, 12))

    def _render_examples(self, parent, sec, stacked=False):
        """Stock cards' examples: up to 3 rows (UI thread only, no network), on the right of the
        metrics, or under them when stacked (side-by-side cards, task #428)."""
        box = self.tk.Frame(parent, bg=CARD)
        if stacked:
            box.pack(side="top", anchor="nw", pady=(8, 0))
        else:
            box.pack(side="right", anchor="ne", padx=(16, 0))
        self.label(box, sec["examples_title"], 8, MUTED).grid(
            row=0, column=0, columnspan=len(STOCK_EXAMPLE_COLUMNS), sticky="w")
        rows = sec.get("examples") or []
        if not rows:
            self.label(box, STOCK_EXAMPLES_EMPTY, 9, MUTED).grid(
                row=1, column=0, columnspan=len(STOCK_EXAMPLE_COLUMNS), sticky="w", pady=(2, 0))
            return
        for c, head in enumerate(STOCK_EXAMPLE_COLUMNS):
            self.label(box, head, 8, MUTED, True).grid(row=1, column=c, sticky="w", padx=(0, 12))
        # under the rows: "click an Offer ID to copy it", briefly "copied <id>" after a click
        hint = self.label(box, STOCK_EXAMPLES_COPY_HINT, 8, MUTED)
        hint.grid(row=2 + len(rows), column=0, columnspan=len(STOCK_EXAMPLE_COLUMNS), sticky="w",
                  pady=(2, 0))
        for r, ex in enumerate(rows, start=2):
            if ex.get("offer_copy"):  # a Label with a click binding, not a Button (one-button tab)
                offer = self.tk.Label(box, text=ex["offer_text"], bg=CARD, fg=FG, font=(FONT, 9),
                                      cursor="hand2", anchor="w")
                offer.bind("<Button-1>", lambda e, t=ex["offer_copy"]: self._copy_offer(t, hint))
            else:
                offer = self.label(box, ex["offer_text"], 9, MUTED)
            offer.grid(row=r, column=0, sticky="w", padx=(0, 12))
            self.label(box, ex["size_text"], 9).grid(row=r, column=1, sticky="w", padx=(0, 12))
            if ex.get("url"):
                link = self.tk.Label(box, text=ex["url_text"], bg=CARD, fg=STATUS["running"],
                                     font=(FONT, 9, "underline"), cursor="hand2", anchor="w")
                link.bind("<Button-1>", lambda e, u=ex["url"]: self._open_url(u))
            else:
                link = self.label(box, ex["url_text"], 9, MUTED)
            link.grid(row=r, column=2, sticky="w", padx=(0, 12))
            self.label(box, ex["last_text"], 9).grid(row=r, column=3, sticky="w", padx=(0, 12))
            self.label(box, ex["current_text"], 9).grid(row=r, column=4, sticky="w", padx=(0, 12))

    @staticmethod
    def _open_url(url):
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception as e:
            print(f"could not open {url}: {e}")

    # ---------- refresh (worker thread -> app.post -> UI thread) ----------
    def _cancel_timer(self):
        if self._after_id is not None:
            try:
                self.app.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _schedule(self, ms):
        self._cancel_timer()
        self._after_id = self.app.root.after(ms, self.refresh)

    def refresh(self):
        """Button + timer entry point. Does nothing while a collect is in flight."""
        if self.busy:
            return  # the in-flight collect's _apply reschedules the timer
        self._cancel_timer()
        self.busy = True
        self.refresh_btn.configure(state="disabled")
        self.collected_label.configure(text="collecting…")

        def work():  # worker thread: no Tk calls here
            self.app.post(self._apply, collect_daily_status())

        threading.Thread(target=work, daemon=True).start()

    def _apply(self, result):
        try:
            self.status = result
            self.render(result)
        except Exception as e:
            print(f"Daily tasks render failed: {e}")
        finally:
            self.busy = False
            self.refresh_btn.configure(state="normal")
            self._schedule(DAILY_REFRESH_MS)

    # ---------- drawing (UI thread only) ----------
    def render(self, status):
        self.collected_label.configure(text=collected_text(status))

        self._render_sections(status)

        lines = error_lines(status)
        if lines:
            self.errors.configure(text="\n".join(lines))
            self.errors.pack(anchor="w", pady=(6, 0), before=self.footnote)
        else:
            self.errors.pack_forget()


build_daily_tasks_tab = DailyTasksTab  # backward-compatible name


class OverviewTab(_WidgetHelpers):
    """Account status from account_snapshot.json (snapshot v2)."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        tk = self.tk
        self.busy = False
        self.auto_full_pending = True  # the full auto-refresh is considered once, on open
        self.snap, self.state = None, "missing"
        self._copy_after_id = None  # pending restore of the "copied" hint (task #238)
        self.status_var = tk.StringVar(value="Loaded cached snapshot.")

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, "Overview")
        self.asof_label = self.label(head, "", ASOF_FONT_SIZE, MUTED, True)
        self.asof_label.pack(side="right")

        act = tk.Frame(outer, bg=BG)
        act.pack(side="bottom", fill="x", pady=(6, 0))
        self.refresh_btn = self.button(act, "Refresh", self.on_refresh)
        self.refresh_btn.pack(side="left")
        tk.Label(act, textvariable=self.status_var, bg=BG, fg=MUTED, font=(FONT, 8),
                 anchor="w").pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.label(act, OVERVIEW_FOOTNOTE, 8, MUTED).pack(side="right")

        # The cards scroll vertically when the window is too short for them (task #238): the
        # scrollbar only shows then, so at the default size the tab looks as before.
        wrap = tk.Frame(outer, bg=BG)
        wrap.pack(fill="both", expand=True)
        self.body_canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        self.body_scroll = self.ttk.Scrollbar(wrap, orient="vertical", command=self.body_canvas.yview)
        self.body_canvas.configure(yscrollcommand=self.body_scroll.set)
        self.body_canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.body_canvas, bg=BG)
        self._body_win = self.body_canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda e: self._update_body_scroll())
        self.body_canvas.bind("<Configure>", self._on_body_canvas_configure)
        self.body_canvas.bind("<Enter>", lambda e: self.body_canvas.bind_all("<MouseWheel>", self._on_wheel))
        self.body_canvas.bind("<Leave>", lambda e: self.body_canvas.unbind_all("<MouseWheel>"))

        self.load_local()
        self.app.root.after(OVERVIEW_AUTO_FIRST_MS, self._auto_check)

    # ---------- scrolling ----------
    def _on_body_canvas_configure(self, event):
        try:
            self.body_canvas.itemconfigure(self._body_win, width=event.width)
        except Exception:
            pass
        self._update_body_scroll()

    def _body_overflows(self):
        """True when the cards are taller than the visible area."""
        try:
            return self.body.winfo_reqheight() > self.body_canvas.winfo_height() > 1
        except Exception:
            return False

    def _update_body_scroll(self):
        """Scroll region = the cards; the scrollbar is shown only while they don't fit."""
        try:
            self.body_canvas.configure(scrollregion=(0, 0, self.body.winfo_reqwidth(),
                                                     self.body.winfo_reqheight()))
            shown = self.body_scroll.winfo_manager() == "pack"
            if self._body_overflows() and not shown:
                self.body_scroll.pack(side="right", fill="y", before=self.body_canvas)
            elif not self._body_overflows() and shown:
                self.body_scroll.pack_forget()
                self.body_canvas.yview_moveto(0)
        except Exception:
            pass

    def _on_wheel(self, event):
        if not self._body_overflows():
            return
        try:
            self.body_canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1),
                                          "units")
        except Exception:
            pass

    # ---------- data ----------
    def load_local(self):
        """Re-reads the local snapshot and the AI spend log (small local reads) and redraws."""
        self.snap, self.state = load_snapshot(HERE / ACCOUNT_SNAPSHOT_FILE)
        try:
            self.ai_spend, _err = collect_ai_spend(HERE)
        except Exception:
            self.ai_spend = None
        self.render()

    # ---------- drawing ----------
    def _tree(self, parent, columns, height):
        """columns: [(key, heading, width)]; returns a Treeview packed in parent."""
        tree = self.ttk.Treeview(parent, columns=[c[0] for c in columns], show="headings",
                                 selectmode="none", height=height)
        for i, (key, heading, width) in enumerate(columns):
            tree.heading(key, text=heading)
            tree.column(key, width=self.px(width), anchor="w" if i == 0 else "e", stretch=True)
        tree.tag_configure("total", font=(FONT, 9, "bold"))
        tree.pack(fill="both", expand=True)
        return tree

    def _section(self, parent, title, row, col, colspan=1, rowspan=1):
        f = self.tk.Frame(parent, bg=CARD, padx=8, pady=6)
        f.grid(row=row, column=col, columnspan=colspan, rowspan=rowspan, sticky="nsew",
               padx=(0 if col == 0 else 6, 0), pady=(8, 0))
        self.card_title(f, title)
        return f

    def render(self):
        """Tears the body down and rebuilds it from self.snap."""
        for w in self.body.winfo_children():
            w.destroy()
        now = datetime.now()
        if self.state == "ok":
            text, color = data_as_of(self.snap, now)  # green within 24h, else red (task #238)
            self.asof_label.configure(text=text, fg=STATUS.get(color, MUTED))
        else:
            self.asof_label.configure(text="", fg=MUTED)

        grid = self.tk.Frame(self.body, bg=BG)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=3)
        grid.columnconfigure(1, weight=2)

        if self.state != "ok":
            self.label(grid, snapshot_placeholder(self.state), 11, STATUS["warning"]).grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(10, 0))
            return
        warn = sources_warnings(self.snap)
        old = old_inputs_text(self.snap, now)
        if warn or old:
            box = self.tk.Frame(grid, bg=BG)
            box.grid(row=0, column=0, columnspan=2, sticky="w", pady=(6, 0))
            if warn:
                self.label(box, "Sources not ok: " + ", ".join(warn), 9, STATUS["warning"]).pack(anchor="w")
            if old:  # under 'Sources not ok': a fresh built_at must not hide old inputs
                self.label(box, old, 9, STATUS["warning"], wraplength=self.px(900)).pack(anchor="w")
        self._render_cards(grid)
        # Two independent column stacks under the KPI cards (task #238), so neither column
        # waits on the other's row heights: left Brands, Warehouses, Lowest margin; right
        # Sales, AI spend (task #427: the Campaigns card is gone). The last card of each
        # column stretches, so the bottoms line up.
        left, right = self.tk.Frame(grid, bg=BG), self.tk.Frame(grid, bg=BG)
        left.grid(row=2, column=0, sticky="nsew")
        right.grid(row=2, column=1, sticky="nsew", padx=(6, 0))
        for col, last in ((left, 2), (right, 1)):
            col.columnconfigure(0, weight=1)
            col.rowconfigure(last, weight=1)
        self._render_brands(left, 0)
        self._render_warehouses(left, 1)
        self._render_margin_card(left, catalog_margin_card(self.snap, now), 2)
        self._render_metrics_card(right, sales_card(self.snap, now), 0)
        self._render_metrics_card(right, overview_ai_spend_card(getattr(self, "ai_spend", None)), 1)

    def _render_cards(self, grid):
        cards = self.tk.Frame(grid, bg=BG)
        cards.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        for i, c in enumerate(kpi_cards(self.snap)):
            f = self.tk.Frame(cards, bg=CARD, padx=10, pady=8)
            f.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            cards.columnconfigure(i, weight=1, uniform="k")
            self.label(f, c["title"], 8, MUTED).pack(anchor="w")
            self.label(f, c["value"], 15, kpi_value_color(c), True).pack(anchor="w")
            self.label(f, c["sub"], 8, MUTED, wraplength=self.px(300)).pack(anchor="w")
            self.label(f, c["share_text"], 8, MUTED).pack(anchor="w")
            if c["note"]:
                self.label(f, c["note"], 7, DIM, wraplength=self.px(300)).pack(anchor="w")

    def _render_brands(self, column, at_row):
        f = self._section(column, "Brands", at_row, 0)
        tree = self._tree(f, BRAND_TABLE_COLUMNS, len(OVERVIEW_BRANDS) + 1)
        brand_tags(tree)
        for row in brand_rows(self.snap):
            tree.insert("", "end", values=[row["brand"], fmt_num(row["skus"]), row["for_sale_text"]],
                        tags=("total",) if row["brand"] == "Total" else brand_tag(row["brand"]))

    def _render_warehouses(self, column, row):
        f = self._section(column, "Warehouses (prices in USD)", row, 0)
        note = warehouse_note(self.snap)
        if note:
            self.label(f, note, 9, STATUS["warning"]).pack(anchor="w")
            return
        _, rows = warehouse_rows(self.snap)
        tree = self._tree(f, WAREHOUSE_TABLE_COLUMNS, max(3, min(len(rows), 6)))
        for r in rows:
            tree.insert("", "end", values=r)

    def _render_card_head(self, f, card, wrap=320):
        """Caption, status (age) and message of a metrics card."""
        if card.get("caption"):
            self.label(f, card["caption"], 8, MUTED, wraplength=self.px(wrap)).pack(anchor="w")
        if card.get("status"):
            color = card.get("status_color")
            self.label(f, card["status"], 8, STATUS.get(color, MUTED) if color else MUTED,
                       wraplength=self.px(wrap)).pack(anchor="w")
        if card.get("message"):
            self.label(f, card["message"], 9, MUTED, wraplength=self.px(wrap)).pack(anchor="w", pady=(4, 0))

    def _render_metrics_card(self, column, card, row):
        f = self._section(column, card["title"], row, 0)
        self._render_card_head(f, card)
        if card["lines"]:
            table = self.tk.Frame(f, bg=CARD)
            table.pack(fill="x", pady=(4, 0))
            table.columnconfigure(1, weight=1)
            for i, (name, value) in enumerate(card["lines"]):
                self.label(table, name, 9, MUTED).grid(row=i, column=0, sticky="w")
                self.label(table, value, 9, FG, True, anchor="e",
                           wraplength=self.px(300)).grid(row=i, column=1, sticky="e", padx=(10, 0))
        if card.get("lowest"):  # the Campaigns card's lowest margin at campaign price
            self._render_margin_rows(f, card.get("lowest_title") or CAMPAIGN_MARGIN_TITLE,
                                     card["lowest"])

    def _render_margin_card(self, column, card, row):
        """The catalog-wide lowest-margin card: in the left column, under Warehouses."""
        f = self._section(column, card["title"], row, 0)
        self._render_card_head(f, card, wrap=640)  # the wide column: the caption fits on one line
        if card.get("rows"):
            self._render_margin_rows(f, None, card["rows"])

    def _render_margin_rows(self, parent, title, rows):
        """Brand | Cost/price | Offer ID | Cost / price (lowest_margin_rows), optional title
        above, and under the rows the 'click an Offer ID to copy it' hint. An Offer ID with
        offer_copy is a Label with a click binding (not a Button: Refresh stays the
        Overview's only button). Labels get pady=0 so the Overview fits the default window.
        UI thread only; no network, no process."""
        box = self.tk.Frame(parent, bg=CARD)
        box.pack(fill="x", anchor="w", pady=(4 if title else 2, 0))
        r = 0
        if title:
            self.label(box, title, 8, MUTED, True, pady=0).grid(
                row=r, column=0, columnspan=len(MARGIN_COLUMNS), sticky="w")
            r += 1
        for c, head in enumerate(MARGIN_COLUMNS):
            self.label(box, head, 8, MUTED, True, pady=0).grid(row=r, column=c, sticky="w", padx=(0, 12))
        hint = None  # "click an Offer ID to copy it", briefly "copied <id>"; only with a clickable id
        if any(row.get("offer_copy") for row in rows):
            hint = self.label(box, STOCK_EXAMPLES_COPY_HINT, 8, MUTED, pady=0)
            hint.grid(row=r + 1 + len(rows), column=0, columnspan=len(MARGIN_COLUMNS), sticky="w")
        for i, row in enumerate(rows, start=r + 1):
            self.label(box, row["brand"], 9, BRAND_COLORS.get(row["brand"], MUTED), True,
                       pady=0).grid(row=i, column=0, sticky="w", padx=(0, 12))
            self.label(box, row["ratio_text"], 9, FG, True, pady=0).grid(row=i, column=1, sticky="w",
                                                                         padx=(0, 12))
            if row.get("offer_copy"):
                offer = self.tk.Label(box, text=row["offer_text"], bg=CARD, fg=FG, font=(FONT, 9),
                                      cursor="hand2", anchor="w", pady=0)
                offer.bind("<Button-1>", lambda e, t=row["offer_copy"]: self._copy_offer(t, hint))
            else:
                offer = self.label(box, row["offer_text"], 9, MUTED, pady=0)
            offer.grid(row=i, column=2, sticky="w", padx=(0, 12))
            self.label(box, row["amounts_text"], 9, pady=0).grid(row=i, column=3, sticky="w",
                                                                 padx=(0, 12))

    # ---------- actions (the subprocess runs in a thread) ----------
    def on_refresh(self, auto=False):
        """Refresh button (and the once-per-session auto-refresh): the full
        read-only chain, overview_refresh.py."""
        return self._start(OVERVIEW_REFRESH_ACTION, auto)

    def _start(self, action, auto=False):
        """Runs one COMMANDS entry on a worker thread; the result comes back
        through app.post. False (nothing started) while another run is busy."""
        if self.busy:
            return False
        self.busy = True
        self.refresh_btn.configure(state="disabled")
        self.status_var.set(refresh_running_text(action, auto, datetime.now()))

        def work():
            rc, out = run_script(action)
            self.app.post(self._refresh_done, rc, out, auto, action)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _refresh_done(self, rc, out, auto=False, action=OVERVIEW_REFRESH_ACTION):
        self.busy = False
        self.refresh_btn.configure(state="normal")
        self.status_var.set(refresh_done_text(action, rc, out, auto, datetime.now()))
        self.load_local()

    def _auto_check(self):
        """On open and every 15 min (UI thread, local reads only). The first
        call (on open, after the cached snapshot is drawn) starts the full
        refresh once per app session when needs_auto_refresh says so; otherwise
        it rebuilds just the snapshot (offline) when snapshot_needs_rebuild says so."""
        try:
            first = getattr(self, "auto_full_pending", True)
            self.auto_full_pending = False  # also when busy: a manual Refresh is already running
            if not self.busy:
                path = HERE / ACCOUNT_SNAPSHOT_FILE
                snap, state = load_snapshot(path)
                if first and needs_auto_refresh(state, snap, datetime.now()):
                    self.on_refresh(auto=True)
                elif snapshot_needs_rebuild(path, [HERE / n for n in SNAPSHOT_INPUT_FILES]):
                    self._start(SNAPSHOT_REBUILD_ACTION, auto=True)
        finally:
            self.app.root.after(OVERVIEW_AUTO_EVERY_MS, self._auto_check)


build_overview_tab = OverviewTab  # backward-compatible name


class PrioritizationTab(_WidgetHelpers):
    """New Product Adding: quota cards, the URL-target table (priority, URLs
    to add, Add all / Add half, Save, Add a new website), the daily-plan
    editor, the collapsible offer-allocation table, actions."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        tk = self.tk
        self.today = daily_plan.utc_today()
        self.plan = daily_plan.load_plan(str(HERE / PLAN_FILE))
        self.day_key = first_planned_day(self.plan, self.today)
        self.day = get_day(self.plan, self.day_key)
        self.dirty = False
        self.quota = None
        self.quota_state = "checking"
        self.created_by_cat = None
        self.busy = set()
        self.rows = []
        self.editor = None
        self.np_plan = new_product_plan.load_plan(str(HERE / NP_PLAN_FILE))
        self.np_saved = copy.deepcopy(self.np_plan)
        self.np_rows = []
        self.np_vars = {}  # (brand, category) -> (StringVar, Entry, eligible)
        self._np_render_pending = False
        self.alloc_open = True  # the table the 03:00 new-products job follows -- shown by default
        self.hm_inventory = None
        self.website_win = None

        self.total_var = tk.StringVar(value=str(self.day["total"]))
        self.fill_var = tk.BooleanVar(value=self.day["fill_remainder"])
        self.day_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Loaded cached numbers.")
        self.walk_var = tk.StringVar(value="")

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_NEW_PRODUCT_ADDING)
        self.built_label = self.label(head, "", 9, MUTED)
        self.built_label.pack(side="right")
        self.qp_vars = {}        # (brand, label) -> (StringVar, Entry)
        self.qp_dirty = False
        self.qp_date = None
        self._qp_loading = False
        self._build_quick_plan(outer)

        # Everything else (cards, URL notes, per-day editor, allocation table) -- collapsed.
        self.adv_open = False
        self.adv_toggle = tk.Button(outer, text="", command=self.toggle_adv, bg=BG, fg=MUTED,
                                    activebackground=BG, activeforeground=FG, relief="flat", bd=0,
                                    font=(FONT, 9, "bold"), anchor="w", cursor="hand2")
        self.adv_toggle.pack(fill="x", pady=(10, 0))
        self.adv_body = tk.Frame(outer, bg=BG)
        self.cards = tk.Frame(self.adv_body, bg=BG)
        self.cards.pack(fill="x", pady=(10, 0))
        self._build_np_table(self.adv_body)
        self._build_editor(self.adv_body)
        self._build_alloc_section(self.adv_body)
        self._update_adv_toggle()
        self._build_actions(outer)

        self.load_local()
        self.app.root.after(50, self.start_background_reads)
        self.app.root.after(60_000, self._watch_day)

    # ---------- thread hand-off ----------
    def post(self, fn, *args):
        """Called from worker threads: hands fn(*args) to the shell's queue."""
        self.app.post(fn, *args)

    # ---------- helpers ----------
    def card(self, col, title, value, sub, sub_color=MUTED):
        f = self.tk.Frame(self.cards, bg=CARD, padx=10, pady=8)
        f.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 6, 0))
        self.cards.columnconfigure(col, weight=1, uniform="c")
        self.label(f, title, 8, MUTED).pack(anchor="w")
        self.label(f, value, 15, ACCENT, True).pack(anchor="w")
        self.label(f, sub, 8, sub_color, wraplength=self.px(220)).pack(anchor="w")

    # ---------- quick plan (the simple way to plan the next run) ----------
    def _build_quick_plan(self, parent):
        tk = self.tk
        f = tk.Frame(parent, bg=CARD, padx=12, pady=10)
        f.pack(fill="both", expand=True, pady=(10, 0))
        self.qp_title = self.card_title(f, "", size=12, pady=(0, 0))
        self.label(f, "1. Type how many offers to add in each category (leave empty for none).   "
                      "2. Press Save.   The 03:00 job adds exactly these -- the total is the sum.",
                   9, MUTED, wraplength=self.px(1100)).pack(anchor="w", pady=(2, 6))
        wrap = tk.Frame(f, bg=CARD)
        bottom = tk.Frame(f, bg=CARD)
        self.qp_msg = self.label(f, "", 9, MUTED, wraplength=self.px(1100))
        self.qp_msg.pack(side="bottom", anchor="w", pady=(6, 0))
        bottom.pack(side="bottom", fill="x", pady=(8, 0))
        wrap.pack(fill="both", expand=True)
        self.qp_canvas = tk.Canvas(wrap, bg=CARD, highlightthickness=0, bd=0, height=self.px(240))
        sb = self.ttk.Scrollbar(wrap, orient="vertical", command=self.qp_canvas.yview)
        self.qp_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.qp_canvas.pack(side="left", fill="both", expand=True)
        self.qp_grid = tk.Frame(self.qp_canvas, bg=CARD)
        self._qp_win = self.qp_canvas.create_window((0, 0), window=self.qp_grid, anchor="nw")
        self.qp_grid.bind("<Configure>", lambda e: self.qp_canvas.configure(scrollregion=self.qp_canvas.bbox("all")))
        self.qp_canvas.bind("<Enter>", lambda e: self.qp_canvas.bind_all("<MouseWheel>", self._on_qp_wheel))
        self.qp_canvas.bind("<Leave>", lambda e: self.qp_canvas.unbind_all("<MouseWheel>"))
        self.qp_sum = self.label(bottom, "", 11, FG, True)
        self.qp_sum.pack(side="left")
        self.qp_save_btn = self.button(bottom, "Save plan", self.on_qp_save, accent=True)
        self.qp_save_btn.pack(side="right")
        self.button(bottom, "Clear all", self.on_qp_clear).pack(side="right", padx=(0, 6))
        self.button(bottom, "Copy last plan", self.on_qp_copy).pack(side="right", padx=(0, 6))

    def _on_qp_wheel(self, event):
        try:
            self.qp_canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")
        except Exception:
            pass

    def _qp_target_date(self):
        return next_new_products_day(load_json(HERE / NEW_PRODUCTS_STATUS_FILE, {}) or {})

    def _qp_render(self, force=False):
        """(Re)builds the boxes for the next run's date, prefilled from its saved plan. Keeps the
        owner's unsaved typing unless force or the date moved."""
        date = self._qp_target_date()
        if self.qp_dirty and not force and date == self.qp_date:
            self._qp_update()
            return
        self.qp_date = date
        tomorrow = (_date.fromisoformat(self.today) + timedelta(days=1)).isoformat()
        when = "tomorrow" if date == tomorrow else ("today" if date == self.today else date)
        self.qp_title.configure(text=f"Plan the next run: {when}, {date} -- starts 03:00 Moscow")
        day = get_day(self.plan, date) if has_override(self.plan, date) else \
            {"total": 0, "allocations": {}, "fill_remainder": False}
        rows = quick_plan_rows(build_rows(self.inventory, self.catalog, day, {}, self.hm_inventory, {}), day)
        for w in self.qp_grid.winfo_children():
            w.destroy()
        self.qp_vars = {}
        tk = self.tk
        for c, (text, width) in enumerate((("Brand", 8), ("Category", 16), ("Available to add", 16),
                                           ("How many", 10))):
            tk.Label(self.qp_grid, text=text, bg=CARD, fg=MUTED, font=(FONT, 9, "bold"), width=width,
                     anchor="w").grid(row=0, column=c, sticky="w", padx=(0, 8), pady=(0, 4))
        self._qp_loading = True
        for i, r in enumerate(rows, start=1):
            tk.Label(self.qp_grid, text=r["brand"], bg=CARD, fg=FG, font=(FONT, 10), anchor="w").grid(
                row=i, column=0, sticky="w", padx=(0, 8))
            tk.Label(self.qp_grid, text=r["category"], bg=CARD, fg=FG, font=(FONT, 10), anchor="w").grid(
                row=i, column=1, sticky="w", padx=(0, 8))
            tk.Label(self.qp_grid, text=f"{r['available']:,}" if r["available"] else "--", bg=CARD, fg=MUTED,
                     font=(FONT, 10), anchor="w").grid(row=i, column=2, sticky="w", padx=(0, 8))
            var = tk.StringVar(value=str(r["planned"]) if r["planned"] else "")
            ent = tk.Entry(self.qp_grid, textvariable=var, width=8, bg="#3f3f3b", fg=FG, insertbackground=FG,
                           relief="solid", bd=1, highlightthickness=0, font=(FONT, 10), justify="right")
            ent.grid(row=i, column=3, sticky="w", pady=1)
            var.trace_add("write", lambda *a: self._qp_changed())
            self.qp_vars[(r["brand"], r["category"])] = (var, ent, r["available"])
        self._qp_loading = False
        self.qp_dirty = False
        saved = has_override(self.plan, date)
        self.qp_msg.configure(text=(f"Saved plan for {date} loaded." if saved else
                                    f"Nothing planned for {date} yet -- the job will add nothing until you save."),
                              fg=MUTED if saved else STATUS["warning"])
        self._qp_update()

    def _qp_values(self):
        return {k: parse_quick_value(var.get()) for k, (var, _e, _a) in self.qp_vars.items()}

    def _qp_changed(self):
        if self._qp_loading:
            return
        self.qp_dirty = True
        self.qp_msg.configure(text="Not saved yet -- press Save plan.", fg=STATUS["warning"])
        self._qp_update()

    def _qp_update(self):
        values = self._qp_values()
        for k, (var, ent, avail) in self.qp_vars.items():
            v = values[k]
            ent.configure(bg=STATUS["critical"] if v is None else ("#6a5626" if v and v > avail else
                                                                   ("#2f4a36" if v else "#3f3f3b")))
        _day, errors = quick_plan_day(values)
        self.qp_sum.configure(text=quick_plan_summary(values, self.quota),
                              fg=STATUS["critical"] if errors else FG)
        self.qp_save_btn.configure(state="disabled" if errors else "normal")

    def on_qp_save(self):
        date = self.qp_date
        day, errors = quick_plan_day(self._qp_values())
        if errors:
            self.qp_msg.configure(text="Not saved: " + "; ".join(errors), fg=STATUS["critical"])
            return
        saved, errs = save_plan_from_ui(set_day(self.plan, date, day), str(HERE / PLAN_FILE))
        if errs:
            self.qp_msg.configure(text="Not saved: " + "; ".join(errs), fg=STATUS["critical"])
            return
        self.plan = saved
        if self.day_key == date or not self.dirty:
            self.day_key = date
            self.day = get_day(self.plan, date)
            self.dirty = False
            self.total_var.set(str(self.day["total"]))
            self.fill_var.set(self.day["fill_remainder"])
            self.day_var.set(day_label(self.day_key, self.today))
        self.qp_dirty = False
        split = _plan_split_text(day)
        over = [f"{b} {l}" for (b, l), (_v, _e, a) in self.qp_vars.items()
                if (self._qp_values().get((b, l)) or 0) > a]
        msg = (f"Saved ({datetime.now():%H:%M}). On {date} at 03:00 the job adds {day['total']} offers"
               + (f": {split}" if split else " (nothing)") + ".")
        if over:
            msg += f"  Note: more than available in {', '.join(over)} -- the job adds what it finds."
        self.qp_msg.configure(text=msg, fg=STATUS["good"])
        self.render()

    def on_qp_clear(self):
        for var, _e, _a in self.qp_vars.values():
            var.set("")

    def on_qp_copy(self):
        day, key = last_planned_day(self.plan, self.qp_date or self.today)
        if not day:
            self.qp_msg.configure(text="No earlier plan to copy.", fg=STATUS["warning"])
            return
        missing = []
        for var, _e, _a in self.qp_vars.values():
            var.set("")
        for brand, cats in day["allocations"].items():
            for label, n in cats.items():
                if (brand, label) in self.qp_vars:
                    self.qp_vars[(brand, label)][0].set(str(n))
                else:
                    missing.append(f"{brand} {label}")
        self.qp_msg.configure(text=f"Copied the plan of {key}. Press Save plan to use it."
                              + (f"  Not copied (nothing available now): {', '.join(missing)}" if missing else ""),
                              fg=STATUS["warning"])

    def _update_adv_toggle(self):
        self.adv_toggle.configure(text=("▾ " if self.adv_open else "▸ ") +
                                  "Advanced: other days, default plan, URL notes, details per category")

    def toggle_adv(self):
        self.adv_open = not self.adv_open
        if self.adv_open:
            self.adv_body.pack(fill="both", expand=True, after=self.adv_toggle)
        else:
            self._close_editor()
            self.adv_body.pack_forget()
        self._update_adv_toggle()

    # ---------- layout ----------
    def _build_np_table(self, parent):
        """Scrollable grid (Canvas + Frame, mouse wheel like DailyTasksTab)."""
        tk = self.tk
        bar = tk.Frame(parent, bg=BG)
        bar.pack(fill="x", pady=(10, 0))
        self.label(bar, "URLs to add per sub category", 11, FG, True).pack(side="left")
        self.website_btn = self.button(bar, "Add a new website", self.open_website_form)
        self.website_btn.pack(side="right")
        self.np_save_btn = self.button(bar, "Save", self.on_np_save, accent=True)
        self.np_save_btn.pack(side="right", padx=(0, 6))
        self.np_note = self.label(bar, "", 9, MUTED)
        self.np_note.pack(side="right", padx=(0, 10))

        wrap = tk.Frame(parent, bg=BG)
        wrap.pack(fill="both", expand=True, pady=(6, 0))
        self.np_canvas = tk.Canvas(wrap, bg=CARD, highlightthickness=0, bd=0, height=self.px(220))
        sb = self.ttk.Scrollbar(wrap, orient="vertical", command=self.np_canvas.yview)
        self.np_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.np_canvas.pack(side="left", fill="both", expand=True)
        self.np_grid = tk.Frame(self.np_canvas, bg=CARD, padx=8, pady=6)
        self._np_win = self.np_canvas.create_window((0, 0), window=self.np_grid, anchor="nw")
        self.np_grid.bind("<Configure>", lambda e: self.np_canvas.configure(
            scrollregion=self.np_canvas.bbox("all")))
        self.np_canvas.bind("<Configure>", lambda e: self.np_canvas.itemconfigure(
            self._np_win, width=e.width))
        self.np_canvas.bind("<Enter>", lambda e: self.np_canvas.bind_all("<MouseWheel>", self._on_np_wheel))
        self.np_canvas.bind("<Leave>", lambda e: self.np_canvas.unbind_all("<MouseWheel>"))
        self._np_vcmd = (self.app.root.register(urls_entry_ok), "%P")
        self.label(parent, NP_CAPTION, 8, MUTED, wraplength=self.px(1100)).pack(anchor="w", pady=(4, 0))

    def _on_np_wheel(self, event):
        try:
            self.np_canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")
        except Exception:
            pass

    def _build_alloc_section(self, parent):
        """The old offer-allocation table + Spread evenly / By pool size, in a
        section that is collapsed by default."""
        tk = self.tk
        self.alloc_toggle = tk.Button(parent, text="", command=self.toggle_alloc, bg=BG, fg=FG,
                                      activebackground=BG, activeforeground=FG, relief="flat", bd=0,
                                      font=(FONT, 9, "bold"), anchor="w", cursor="hand2")
        self.alloc_toggle.pack(fill="x", pady=(8, 0))
        self.alloc_body = tk.Frame(parent, bg=BG)  # packed only while open
        helpers = tk.Frame(self.alloc_body, bg=BG)
        helpers.pack(fill="x", pady=(4, 0))
        self.button(helpers, "Spread evenly", self.on_spread_evenly).pack(side="left")
        self.button(helpers, "By pool size", self.on_by_pool).pack(side="left", padx=(6, 0))
        self.label(helpers, "Changes the selected day's offer allocations; Save in the plan editor above.",
                   8, MUTED).pack(side="left", padx=(10, 0))
        self._build_table(self.alloc_body)
        self._update_alloc_toggle()
        if self.alloc_open:
            self.alloc_body.pack(fill="both", expand=True, after=self.alloc_toggle)

    def _update_alloc_toggle(self):
        self.alloc_toggle.configure(text=("▾ " if self.alloc_open else "▸ ") + ALLOC_SECTION_TITLE)

    def toggle_alloc(self):
        self.alloc_open = not self.alloc_open
        if self.alloc_open:
            self.alloc_body.pack(fill="both", expand=True, after=self.alloc_toggle)
        else:
            self._close_editor()
            self.alloc_body.pack_forget()
        self._update_alloc_toggle()

    def _build_table(self, parent):
        tk, ttk = self.tk, self.ttk
        wrap = tk.Frame(parent, bg=BG)
        wrap.pack(fill="both", expand=True, pady=(6, 0))
        self.tree = ttk.Treeview(wrap, columns=[c[0] for c in COLUMNS], show="headings",
                                 selectmode="browse", height=8)
        for key, heading, width in COLUMNS:
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=self.px(width), anchor="w" if key in ("brand", "category") else "e",
                             stretch=True)
        self.tree.tag_configure("readonly", foreground=DIM)
        self.tree.tag_configure("odd", background="#2a2a28")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self.on_double_click)
        self.tree.bind("<Return>", lambda e: self.edit_selected())
        self.label(parent, "Double-click an Allocation cell to edit it. Pool = crawled + deferred + "
                           "discovered; days of supply = pool ÷ allocation.", 8, MUTED).pack(anchor="w", pady=(4, 0))

    def _build_editor(self, parent):
        tk, ttk = self.tk, self.ttk
        f = tk.Frame(parent, bg=CARD, padx=10, pady=8)
        f.pack(fill="x", pady=(8, 0))
        self.label(f, "Plan for", 9, MUTED).grid(row=0, column=0, sticky="w")
        self.day_combo = ttk.Combobox(f, textvariable=self.day_var, state="readonly", width=22,
                                      values=[day_label(k, self.today) for k in day_keys(self.today)])
        self.day_combo.grid(row=0, column=1, padx=(6, 14))
        self.day_combo.bind("<<ComboboxSelected>>", self.on_day_selected)
        self.label(f, "Daily total", 9, MUTED).grid(row=0, column=2, sticky="w")
        self.total_spin = tk.Spinbox(f, from_=0, to=daily_plan.MAX_TOTAL, increment=50, width=7,
                                     textvariable=self.total_var, command=self.on_total_changed,
                                     bg=BG, fg=FG, insertbackground=FG, buttonbackground=LINE,
                                     relief="flat", font=(FONT, 10))
        self.total_spin.grid(row=0, column=3, padx=(6, 14))
        self.total_spin.bind("<KeyRelease>", lambda e: self.on_total_changed())
        tk.Checkbutton(f, text="Fill remainder in priority order", variable=self.fill_var,
                       command=self.on_fill_changed, bg=CARD, fg=FG, selectcolor=BG,
                       activebackground=CARD, activeforeground=FG, font=(FONT, 9)).grid(row=0, column=4, padx=(0, 14))
        self.sum_label = self.label(f, "", 10, FG, True)
        self.sum_label.grid(row=0, column=7, sticky="w")
        f.columnconfigure(8, weight=1)
        self.clear_btn = self.button(f, "Clear override", self.on_clear_override)
        self.clear_btn.grid(row=0, column=9, padx=(6, 6))
        self.save_btn = self.button(f, "Save", self.on_save, accent=True)
        self.save_btn.grid(row=0, column=10)
        self.override_label = self.label(f, "", 8, MUTED)
        self.override_label.grid(row=1, column=0, columnspan=11, sticky="w", pady=(4, 0))
        self.day_var.set(day_label(self.day_key, self.today))

    def _build_actions(self, parent):
        tk = self.tk
        f = tk.Frame(parent, bg=BG)
        f.pack(fill="x", pady=(10, 0))
        self.refresh_btn = self.button(f, "Refresh numbers", self.on_refresh)
        self.refresh_btn.pack(side="left")
        self.walk_btn = self.button(f, "Full site walk (slow)", self.on_walk)
        self.walk_btn.pack(side="left", padx=(6, 0))
        self.preview_btn = self.button(f, "Preview today's split", self.on_preview)
        self.preview_btn.pack(side="left", padx=(6, 0))
        self.label(f, "Uploads happen in the scheduled runs only.", 8, MUTED).pack(side="right")
        st = tk.Frame(parent, bg=BG)
        st.pack(fill="x", pady=(6, 0))
        tk.Label(st, textvariable=self.status_var, bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x")
        tk.Label(st, textvariable=self.walk_var, bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x")

    # ---------- data ----------
    def load_local(self):
        """Re-reads every cached JSON file (cheap, local) and redraws."""
        self._roll_day()
        self.inventory = load_json(HERE / INVENTORY_FILE, {}) or {}
        self.hm_inventory = load_json(HERE / HM_INVENTORY_FILE, None)
        self.catalog = load_json(HERE / CATALOG_STATUS_FILE, {}) or {}
        self.deferred = deferred_count(load_json(HERE / DEFERRED_FILE, []))
        self.new_items = load_json(HERE / NEW_ITEMS_LOG, None)
        self.created = created_from_history(self.inventory, self.today)
        if self.created_by_cat is not None:
            self.created = merge_created_today(self.created, self.created_by_cat)
        if np_is_dirty(self.np_plan, self.np_saved):
            self.status_var.set(f"Kept your unsaved URL targets ({NP_PLAN_FILE} not reloaded).")
        else:
            self.np_plan = new_product_plan.load_plan(str(HERE / NP_PLAN_FILE))
            self.np_saved = copy.deepcopy(self.np_plan)
        self.render()
        self._qp_render()

    def _roll_day(self):
        """The app can stay open past midnight UTC (03:00 Moscow, when the new-products job
        runs): move 'today' forward so 'Created today' counts the new day. True if it moved."""
        now = daily_plan.utc_today()
        if now == self.today:
            return False
        old = self.today
        self.today = now
        self.created_by_cat = None
        if not self.dirty and self.day_key <= old:
            self.day_key = first_planned_day(self.plan, now)
            self.day = get_day(self.plan, self.day_key)
        if getattr(self, "day_combo", None) is not None:
            self.day_combo.configure(values=[day_label(k, now) for k in day_keys(now)])
            self.day_var.set(day_label(self.day_key, now))
        return True

    def _watch_day(self):
        try:
            if self._roll_day():
                self.load_local()
                self.start_background_reads()
        finally:
            self.app.root.after(60_000, self._watch_day)

    def start_background_reads(self):
        def quota_work():
            q = read_quota()
            self.post(self._set_quota, q)

        def created_work():
            try:
                _, by_cat = daily_plan.created_today(str(HERE / NEW_ITEMS_LOG), self.today,
                                                     str(HERE / daily_plan.PRODUCTS_CSV))
            except Exception as e:
                print(f"created_today failed: {e}")
                return
            self.post(self._set_created, by_cat)

        threading.Thread(target=quota_work, daemon=True).start()
        threading.Thread(target=created_work, daemon=True).start()

    def _set_quota(self, q):
        self.quota = q
        self.quota_state = "ok" if q else "failed"
        self.render_cards()
        self._qp_update()

    def _set_created(self, by_cat):
        self.created_by_cat = by_cat
        self.created = merge_created_today(created_from_history(self.inventory, self.today), by_cat)
        self.render_table()

    # ---------- drawing ----------
    def render(self):
        self.render_cards()
        self.render_np_table()
        self.render_table()
        self.render_editor()

    # ---------- New Product Adding table ----------
    def render_np_table(self):
        """Rebuilds the grid from new_product_plan.build_rows (sorted by priority)."""
        self._np_render_pending = False
        tk, ttk = self.tk, self.ttk
        for w in self.np_grid.winfo_children():
            w.destroy()
        self.np_vars = {}
        self.np_rows = new_product_plan.build_rows(self.inventory, self.np_plan, self.hm_inventory)
        g = self.np_grid
        planned_head = f"Planned offers ({day_label(self.day_key, self.today).split('  ')[-1]})"
        for col, (key, heading) in enumerate(NP_COLUMNS):
            self.label(g, planned_head if key == "planned" else heading, 9, MUTED, True).grid(
                row=0, column=col, sticky="w", padx=(0, 14), pady=(0, 4))
        g.columnconfigure(len(NP_COLUMNS), weight=1)
        for i, row in enumerate(self.np_rows, start=1):
            editable = bool(row.get("editable"))
            color = FG if editable else DIM
            brand, cat = row["brand"], row["category"]
            self.label(g, brand, 9, color).grid(row=i, column=0, sticky="w", padx=(0, 14), pady=2)
            self.label(g, cat, 9, color).grid(row=i, column=1, sticky="w", padx=(0, 14), pady=2)
            pvar = tk.StringVar(value=row.get("priority_label") or DASH)
            combo = ttk.Combobox(g, textvariable=pvar, state="readonly" if editable else "disabled",
                                 values=list(new_product_plan.PRIORITY_LABELS), width=10)
            combo.grid(row=i, column=2, sticky="w", padx=(0, 14), pady=2)
            # the wheel scrolls the table; it must never cycle a priority by accident
            combo.bind("<MouseWheel>", lambda e: (self._on_np_wheel(e), "break")[1])
            if editable:
                combo.bind("<<ComboboxSelected>>",
                           lambda e, b=brand, c=cat, v=pvar: self.on_np_priority(b, c, v.get()))
            self.label(g, np_fmt(row.get("total_urls")), 9, color, anchor="e").grid(
                row=i, column=3, sticky="e", padx=(0, 14), pady=2)
            self.label(g, np_fmt(row.get("eligible_urls")), 9, color, anchor="e").grid(
                row=i, column=4, sticky="e", padx=(0, 14), pady=2)
            n_planned = planned_offers(self.day, brand, cat)
            self.label(g, f"{n_planned:,}" if n_planned else DASH, 9, FG if n_planned else DIM,
                       bold=bool(n_planned), anchor="e").grid(row=i, column=5, sticky="e", padx=(0, 14), pady=2)
            uvar = tk.StringVar(value=str(row["urls_to_add"]) if editable else DASH)
            ent = tk.Entry(g, textvariable=uvar, width=8, justify="right", bg=BG, fg=FG,
                           insertbackground=FG, relief="flat", font=(FONT, 9), disabledbackground=CARD,
                           disabledforeground=DIM)
            ent.grid(row=i, column=6, sticky="w", padx=(0, 14), pady=2)
            btns = tk.Frame(g, bg=CARD)
            btns.grid(row=i, column=7, sticky="w", pady=2)
            all_btn = self.button(btns, "Add all", lambda b=brand, c=cat: self.on_np_fill(b, c, "all"))
            half_btn = self.button(btns, "Add half", lambda b=brand, c=cat: self.on_np_fill(b, c, "half"))
            all_btn.pack(side="left")
            half_btn.pack(side="left", padx=(6, 0))
            if editable:
                ent.configure(validate="key", validatecommand=self._np_vcmd)
                ent.bind("<Return>", lambda e, b=brand, c=cat: self.on_np_urls_commit(b, c))
                ent.bind("<FocusOut>", lambda e, b=brand, c=cat: self.on_np_urls_commit(b, c))
                ent.bind("<KeyRelease>", lambda e, b=brand, c=cat: self.on_np_urls_live(b, c))
                ent.bind("<Escape>", lambda e, b=brand, c=cat: self._np_revert(b, c, None))
                self.np_vars[(brand, cat)] = (uvar, ent, row.get("eligible_urls") or 0)
                self._np_color(brand, cat)
            else:
                ent.configure(state="disabled")
                all_btn.configure(state="disabled")
                half_btn.configure(state="disabled")
            if row.get("note"):
                self.label(g, row["note"], 8, MUTED).grid(row=i, column=8, sticky="w", padx=(6, 0), pady=2)
        self.render_np_state()

    def render_np_state(self):
        errors, note = np_save_state(self.np_plan, self.np_saved)
        self.np_save_btn.configure(state="disabled" if errors else "normal")
        self.np_note.configure(text=note, fg=STATUS["critical"] if errors else
                               (STATUS["warning"] if note else MUTED))

    def _np_color(self, brand, cat):
        item = self.np_vars.get((brand, cat))
        if not item:
            return
        var, ent, eligible = item
        try:
            over = parse_urls_to_add(var.get()) > eligible
        except ValueError:
            over = False
        ent.configure(fg=STATUS["warning"] if over else FG)

    def _np_revert(self, brand, cat, message):
        item = self.np_vars.get((brand, cat))
        if item:
            item[0].set(str(new_product_plan.get_entry(self.np_plan, brand, cat)["urls_to_add"]))
            self._np_color(brand, cat)
        if message:
            self.status_var.set(message)

    def _schedule_np_render(self):
        """Re-sort after the current event finishes (never destroy the widget
        whose event handler is still running)."""
        if not self._np_render_pending:
            self._np_render_pending = True
            self.app.root.after_idle(self.render_np_table)

    def on_np_priority(self, brand, cat, label):
        prio = priority_from_label(label)
        try:
            self.np_plan = new_product_plan.set_entry(self.np_plan, brand, cat, priority=prio)
        except ValueError as err:
            self.status_var.set(f"Priority not changed: {err}")
            self._schedule_np_render()
            return
        self.status_var.set(f"{brand} {cat}: priority {label}. Rows re-sorted.")
        self._schedule_np_render()

    def _np_set_urls(self, brand, cat, n):
        try:
            self.np_plan = new_product_plan.set_entry(self.np_plan, brand, cat, urls_to_add=n)
        except ValueError as err:
            self._np_revert(brand, cat, f"URLs to add not changed: {err}")
            return
        self._np_color(brand, cat)
        self.render_np_state()

    def on_np_urls_live(self, brand, cat):
        """While typing: apply a parseable value at once, so the warning colour
        and the unsaved-changes note are live. Never reverts mid-typing (an
        empty or invalid value is left for the commit to revert)."""
        item = self.np_vars.get((brand, cat))
        if not item:
            return
        try:
            n = parse_urls_to_add(item[0].get())
            if n != new_product_plan.get_entry(self.np_plan, brand, cat)["urls_to_add"]:
                self.np_plan = new_product_plan.set_entry(self.np_plan, brand, cat, urls_to_add=n)
        except ValueError:
            pass
        self._np_color(brand, cat)
        self.render_np_state()

    def on_np_urls_commit(self, brand, cat):
        """Commits the entry's text. Returns False if it was invalid and reverted."""
        item = self.np_vars.get((brand, cat))
        if not item:
            return True
        text = item[0].get()
        try:
            n = parse_urls_to_add(text)
        except ValueError as err:
            self._np_revert(brand, cat, f"{brand} {cat}: {err}; reverted.")
            return False
        if n != new_product_plan.get_entry(self.np_plan, brand, cat)["urls_to_add"]:
            self._np_set_urls(brand, cat, n)
            if new_product_plan.get_entry(self.np_plan, brand, cat)["urls_to_add"] != n:
                return False  # _np_set_urls refused and reverted
        item[0].set(str(n))  # normalises e.g. '007' -> '7'
        return True

    def on_np_fill(self, brand, cat, mode):
        row = next((r for r in self.np_rows if r["brand"] == brand and r["category"] == cat), None)
        item = self.np_vars.get((brand, cat))
        if row is None or item is None:
            return
        n = new_product_plan.add_all(row) if mode == "all" else new_product_plan.add_half(row)
        item[0].set(str(n))
        self._np_set_urls(brand, cat, n)

    def on_np_save(self):
        # tk.Button never takes focus, so a typed value may not be committed yet
        ok = True
        for brand, cat in list(self.np_vars):
            if not self.on_np_urls_commit(brand, cat):
                ok = False
        if not ok:
            self.render_np_state()
            self.status_var.set("Not saved: an invalid 'URLs to add' value was reverted; check and save again.")
            return
        try:
            saved = new_product_plan.save_plan(self.np_plan, str(HERE / NP_PLAN_FILE))
        except (ValueError, OSError) as err:
            self.status_var.set(f"Not saved: {err}")
            self.render_np_state()
            return
        self.np_plan = saved
        self.np_saved = copy.deepcopy(saved)
        self.status_var.set(f"Saved {NP_PLAN_FILE} ({datetime.now():%H:%M:%S}).")
        self.render_np_state()

    # ---------- Add a new website (local file writes only; UI thread) ----------
    def open_website_form(self):
        tk = self.tk
        if self.website_win is not None:
            try:
                self.website_win.lift()
                self.website_win.focus_set()
                return
            except Exception:
                self.website_win = None
        win = tk.Toplevel(self.app.root)
        self.website_win = win
        win.title("Add a new website")
        win.configure(bg=BG, padx=self.px(14), pady=self.px(12))
        win.transient(self.app.root)
        win.resizable(True, False)
        self.label(win, "Add a new website", 12, FG, True).pack(anchor="w")
        self.label(win, "Records a request and writes an EPIC under '## Todo' in TASKS.md. "
                        "The website is not fetched.", 8, MUTED, wraplength=self.px(480)).pack(anchor="w", pady=(2, 8))
        self.label(win, "Website URL", 9, MUTED).pack(anchor="w")
        url_var = tk.StringVar()
        url_ent = tk.Entry(win, textvariable=url_var, width=60, bg=CARD, fg=FG, insertbackground=FG,
                           relief="flat", font=(FONT, 10))
        url_ent.pack(fill="x", pady=(2, 8))
        self.label(win, f"Description (what to sell from it, up to {new_sources.MAX_DESCRIPTION} characters)",
                   9, MUTED).pack(anchor="w")
        desc = tk.Text(win, height=6, width=60, bg=CARD, fg=FG, insertbackground=FG, relief="flat",
                       font=(FONT, 10), wrap="word")
        desc.pack(fill="x", pady=(2, 8))
        err = self.label(win, "", 9, STATUS["critical"], wraplength=self.px(480))
        err.pack(anchor="w")
        btns = tk.Frame(win, bg=BG)
        btns.pack(fill="x", pady=(8, 0))

        def close():
            self.website_win = None
            win.destroy()

        def create():
            try:
                rec = new_sources.create_request(
                    url_var.get(), desc.get("1.0", "end-1c"),
                    requests_path=str(HERE / new_sources.REQUESTS_FILE),
                    tasks_path=str(HERE / new_sources.TASKS_FILE))
            except (ValueError, OSError) as e:
                err.configure(text=str(e))
                return
            close()
            self.status_var.set(f"Epic created for {rec['url']} (request #{rec['id']}) in "
                                f"{new_sources.TASKS_FILE}; saved to {new_sources.REQUESTS_FILE}.")

        self.button(btns, "Cancel", close).pack(side="right")
        self.button(btns, "Create epic", create, accent=True).pack(side="right", padx=(0, 6))
        win.protocol("WM_DELETE_WINDOW", close)
        url_ent.focus_set()

    def render_cards(self):
        for w in self.cards.winfo_children():
            w.destroy()
        value, sub = quota_text(self.quota)
        if self.quota_state == "checking":
            sub = "checking Ozon…"
        elif self.quota_state == "failed":
            cached = self.inventory.get("quota") if isinstance(self.inventory, dict) else None
            if isinstance(cached, dict) and isinstance(cached.get("usage"), int):
                sub = f"offline · last seen {cached['usage']:,}/{cached.get('limit')} at {self.inventory.get('built', '?')}"
        self.card(0, "Ozon daily_create quota", value, sub,
                  STATUS["warning"] if value == "unknown" and self.quota_state == "failed" else MUTED)
        today_plan = daily_plan.plan_for_date(self.plan, self.today)
        made = created_today_total(self.new_items, self.today)
        over = made > today_plan["total"]
        self.card(1, "Today's plan", f"{made:,} / {today_plan['total']:,}",
                  f"created / planned · {self.today} UTC" + (" · over plan" if over else ""),
                  STATUS["critical"] if over else MUTED)
        self.card(2, "Deferred queue", f"{self.deferred:,}", "offers waiting in deferred_items.json")
        col = 3
        for brand, val, sub in brand_cards(self.catalog):
            self.card(col, brand, val, sub)
            col += 1
        built = self.catalog.get("built") if isinstance(self.catalog, dict) else None
        inv_built = self.inventory.get("built") if isinstance(self.inventory, dict) else None
        self.built_label.configure(text=f"catalog_status built {built or '—'} · inventory built {inv_built or '—'}")

    def render_table(self):
        self._close_editor()
        sel = self.tree.selection()
        hm_created = {lbl: n for (b, lbl), n in (self.created_by_cat or {}).items() if b == HM}
        self.rows = build_rows(self.inventory, self.catalog, self.day, self.created,
                               self.hm_inventory, hm_created)
        self.tree.delete(*self.tree.get_children())
        for i, row in enumerate(self.rows):
            tags = ("readonly",) if not is_editable(row) else (("odd",) if i % 2 else ())
            self.tree.insert("", "end", iid=str(i), values=[fmt_cell(k, row) for k, _, _ in COLUMNS], tags=tags)
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def render_editor(self):
        s = allocation_sum(self.day)
        total = self.day["total"]
        reserve = daily_plan.reserve_for(total)
        self.sum_label.configure(text=f"Allocated {s:,} / {total:,}"
                                      + (f"  ·  +{reserve:,} reserve ({daily_plan.RESERVE_TEXT}, only to complete the target)"
                                         if reserve else ""),
                                 fg=STATUS["critical"] if s > total else FG)
        errors = plan_errors(set_day(self.plan, self.day_key, self.day))
        self.save_btn.configure(state="disabled" if errors else "normal")
        self.clear_btn.configure(state="normal" if has_override(self.plan, self.day_key) else "disabled")
        if self.day_key == DEFAULT_KEY:
            note = "Editing the default plan (applies to every day without an override)."
        elif has_override(self.plan, self.day_key):
            note = f"Editing the override for {self.day_key}."
        else:
            note = f"{self.day_key} has no override yet -- showing the default; Save creates one."
        if self.dirty:
            note += "  Unsaved changes."
        if errors:
            note += "  Can't save: " + "; ".join(errors)
        self.override_label.configure(text=note, fg=STATUS["critical"] if errors else MUTED)

    # ---------- editing ----------
    def _changed(self):
        self.dirty = True
        self.render_table()
        self.render_editor()
        self._schedule_np_render()  # keep 'Planned offers' in step with the allocation table

    def on_day_selected(self, _e=None):
        idx = self.day_combo.current()
        key = day_keys(self.today)[idx] if idx >= 0 else DEFAULT_KEY
        if key == self.day_key:
            return
        if self.dirty:
            from tkinter import messagebox
            if not messagebox.askyesno("Unsaved changes", "Discard unsaved changes to this day?",
                                       parent=self.app.root):
                self.day_var.set(day_label(self.day_key, self.today))
                return
        self.day_key = key
        self.day = get_day(self.plan, key)
        self.dirty = False
        self.total_var.set(str(self.day["total"]))
        self.fill_var.set(self.day["fill_remainder"])
        self.render_table()
        self.render_editor()
        self._schedule_np_render()

    def on_total_changed(self):
        try:
            n = int(self.total_var.get())
        except ValueError:
            return
        n = max(0, min(daily_plan.MAX_TOTAL, n))
        if n != self.day["total"]:
            self.day["total"] = n
            self._changed()

    def on_fill_changed(self):
        self.day["fill_remainder"] = bool(self.fill_var.get())
        self._changed()

    def _ms_pools(self):
        return {(r["brand"], r["category"]): r["pool"] for r in self.rows if is_editable(r)}

    def on_spread_evenly(self):
        pools = self._ms_pools()
        labels = [lbl for lbl, p in pools.items() if p] or list(pools)
        allocs = {lbl: 0 for lbl in pools}
        allocs.update(spread_evenly(self.day["total"], labels))
        self.day = apply_helper(self.day, allocs)
        self._changed()

    def on_by_pool(self):
        self.day = apply_helper(self.day, by_pool_size(self.day["total"], self._ms_pools()))
        self._changed()

    def on_save(self):
        new_plan = set_day(self.plan, self.day_key, self.day)
        saved, errors = save_plan_from_ui(new_plan, str(HERE / PLAN_FILE))
        if errors:
            self.status_var.set("Not saved: " + "; ".join(errors))
            self.render_editor()
            return
        self.plan = saved
        self.day = get_day(self.plan, self.day_key)
        self.dirty = False
        self.status_var.set(f"Saved {PLAN_FILE} ({datetime.now():%H:%M:%S}).")
        self.render()
        self._qp_render()

    def on_clear_override(self):
        if not has_override(self.plan, self.day_key):
            return
        new_plan = clear_override(self.plan, self.day_key)
        saved, errors = save_plan_from_ui(new_plan, str(HERE / PLAN_FILE))
        if errors:
            self.status_var.set("Not saved: " + "; ".join(errors))
            return
        self.plan = saved
        self.day = get_day(self.plan, self.day_key)
        self.dirty = False
        self.total_var.set(str(self.day["total"]))
        self.fill_var.set(self.day["fill_remainder"])
        self.status_var.set(f"Cleared the override for {self.day_key}.")
        self.render()

    def on_double_click(self, e):
        if self.tree.identify_region(e.x, e.y) != "cell":
            return
        iid = self.tree.identify_row(e.y)
        col = self.tree.identify_column(e.x)
        alloc_col = f"#{[c[0] for c in COLUMNS].index('allocation') + 1}"
        if iid and col == alloc_col:
            self.edit_cell(iid)

    def edit_selected(self):
        sel = self.tree.selection()
        if sel:
            self.edit_cell(sel[0])

    def edit_cell(self, iid):
        row = self.rows[int(iid)]
        if not is_editable(row):
            self.status_var.set(f"{row['brand']}: {HM_NOTE} -- allocation can't be edited.")
            return
        self._close_editor()
        bbox = self.tree.bbox(iid, "allocation")
        if not bbox:
            return
        x, y, w, h = bbox
        var = self.tk.StringVar(value=str(row["allocation"] or 0))
        ent = self.tk.Entry(self.tree, textvariable=var, justify="right", bg=BG, fg=FG,
                            insertbackground=FG, relief="flat", font=(FONT, 9))
        ent.place(x=x, y=y, width=w, height=h)
        ent.select_range(0, "end")
        ent.focus_set()

        def commit(_e=None):
            try:
                n = int(var.get().strip() or 0)
                self.day = set_allocation(self.day, row["brand"], row["category"], n)
            except ValueError as err:
                self.status_var.set(f"Allocation not changed: {err}")
                self._close_editor()
                return
            self._close_editor()
            self._changed()

        ent.bind("<Return>", commit)
        ent.bind("<FocusOut>", commit)
        ent.bind("<Escape>", lambda _e: self._close_editor())
        self.editor = ent

    def _close_editor(self):
        if self.editor is not None:
            ed, self.editor = self.editor, None
            try:
                ed.destroy()
            except Exception:
                pass

    # ---------- actions (all subprocesses in threads) ----------
    def _run_bg(self, name, actions, on_done):
        if name in self.busy:
            return
        self.busy.add(name)
        self._update_buttons()

        def work():
            results = [(a, *run_script(a)) for a in actions]
            self.post(self._bg_done, name, results, on_done)

        threading.Thread(target=work, daemon=True).start()

    def _bg_done(self, name, results, on_done):
        self.busy.discard(name)
        self._update_buttons()
        on_done(results)

    def _update_buttons(self):
        for btn, name in ((self.refresh_btn, "refresh"), (self.walk_btn, "walk"), (self.preview_btn, "preview")):
            btn.configure(state="disabled" if name in self.busy else "normal")

    @staticmethod
    def _summary(results):
        parts = []
        for action, rc, out in results:
            ok = "ok" if rc == 0 else ("failed" if rc is not None else "not run")
            parts.append(f"{' '.join(COMMANDS[action])}: {ok}" + ("" if rc == 0 else f" ({tail(out, 1)})"))
        return " · ".join(parts)

    def on_refresh(self):
        self.status_var.set(f"Refreshing numbers (catalog_status.py, category_inventory.py) since "
                            f"{datetime.now():%H:%M}…")

        def done(results):
            self.status_var.set(f"Refreshed {datetime.now():%H:%M}: " + self._summary(results))
            self.load_local()
            self.quota_state = "checking"
            self.render_cards()
            self.start_background_reads()

        self._run_bg("refresh", ["catalog_status", "inventory"], done)

    def on_walk(self):
        from tkinter import messagebox
        if not messagebox.askokcancel(
                "Full site walk",
                "This fetches every product page in every supported M&S category and can take "
                "hours. It only counts -- nothing is queued or uploaded. Start it?",
                parent=self.app.root):
            return
        self.walk_var.set(f"Full site walk running since {datetime.now():%H:%M} "
                          "(category_inventory.py --walk)…")

        def done(results):
            self.walk_var.set(f"Full site walk finished {datetime.now():%H:%M}: " + self._summary(results))
            self.load_local()

        self._run_bg("walk", ["walk"], done)

    def on_preview(self):
        self.status_var.set(f"Running upload_to_ozon.py --dry-run since {datetime.now():%H:%M} "
                            "(nothing is submitted)…")

        def done(results):
            _, rc, out = results[0]
            self.status_var.set(f"Preview finished {datetime.now():%H:%M} (exit {rc}).")
            self.show_text("Preview today's split (dry run)", out)

        self._run_bg("preview", ["preview"], done)

    def show_text(self, title, text):
        tk = self.tk
        win = tk.Toplevel(self.app.root)
        win.title(title)
        win.configure(bg=BG)
        win.geometry("1000x600")
        txt = tk.Text(win, bg=CARD, fg=FG, insertbackground=FG, font=("Consolas", 9), relief="flat",
                      wrap="none", padx=8, pady=6)
        sb = self.ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", text or "(no output)")
        txt.see("end")
        txt.configure(state="disabled")


NewProductAddingTab = PrioritizationTab  # the tab's current name


register_tab(TAB_OVERVIEW, OverviewTab)
register_tab(TAB_DAILY, DailyTasksTab)
def rules_category_rows(plan, labels=None):
    """Category rows for the rules tab: every brand x category (also ones with nothing cached,
    so a priority can be set ahead), M&S first, then by name -- a stable order, rows don't jump
    when a priority changes. Pure."""
    by = {(c["brand"], c["label"]): c for c in (plan or {}).get("categories") or []}
    labels = labels or sorted(set(daily_plan.CATEGORY_LABELS.values()))
    rows = []
    for brand in (MS, HM):
        for lbl in labels:
            c = by.get((brand, lbl)) or {"brand": brand, "label": lbl, "available": 0, "planned": 0,
                                         "planned_products": 0, "products_available": 0}
            rows.append(c)
    return rows


CATEGORY_LEGEND = ("Priority: urgent = all of it first · medium = shares what is left · never = nothing.  Women's "
                   "clothing (M&S, H&M) and H&M men's clothing can be added; kids, shoes, accessories, home and beauty "
                   "say \"not yet\".  Click a Priority cell to change it (select several rows to set them together); click a heading to sort.  "
                   "Ready in DB = products / offers the product database has ready to add (details read, category, "
                   "colour and a size in stock mapped); Tonight = what the next run would add by these priorities "
                   "and the day's number; Reserve = the next ready products kept as spares; Waiting for details / "
                   "mapping = products not ready yet.  An amber row runs out: it has fewer ready offers than its "
                   "share (Tonight reads \"120 of 250\").")
# task #429: the New Product Adding tab's explanations, shown only behind an 'ⓘ' (info_icon)
NEW_PRODUCTS_FOOTNOTE = ("Double-click a product to open its page. Every change is saved at once and the next run "
                         "uses the last saved settings. The list above is a preview: the run reads the product list "
                         "again when it starts, reads H&M slowly (about 45 pages an hour), and M&S makes up what "
                         "H&M does not deliver. The numbers here come from the product database; the run "
                         "itself still reads the site list until it is switched to the database. "
                         + colour_on_ozon.RULE_TEXT)
RULES_FIELD_HINTS = {"hm_daily_offers": "Of the offers per day, at most this many are H&M. Empty = no limit.",
                     "oysho_daily_offers": "Oysho's own nightly job (00:30) adds at most this many new Oysho "
                                           "offers; they come out of Ozon's 2,000 a day.",
                     "min_sale_usd": "A product whose first sale price (cost x the fixed rate) is below this is "
                                     "not added. Empty = no limit.",
                     "max_sale_usd": "A product whose first sale price (cost x the fixed rate) is above this is "
                                     "not added. Empty = no limit."}
RESERVE_INFO = ("The reserve: the run prepares this many spare offers on top of the day's number. They are only "
                "used to complete short categories and to replace offers Ozon did not import; the upload never "
                "goes above the day's number.")
OZON_LIMIT_INFO = ("Ozon's daily limit of new offers is full again at 03:00; the run uploads after that, so what "
                   "is left today does not limit the next run. If offers per day is above the limit, the run stops "
                   "at the limit.")
# owner 2026-12-15: the New Product Adding categories are the Excel list -- (key, heading, width in chars)
CATEGORY_TABLE_COLUMNS = (("department", "Department", 11), ("category", "Category", 20), ("brand", "Brand", 5),
                          ("ozon_type", "Ozon category", 20), ("products", "Products", 8), ("offers", "Offers", 7),
                          ("offers_in_stock", "Offers w stock>0", 9), ("live", "Ozon live", 8),
                          ("live_in_stock", "Ozon live in stock", 9), ("priority", "Priority", 9),
                          ("ready", "Ready in DB", 11), ("planned", "Tonight", 10), ("reserve", "Reserve", 7),
                          ("wait_details", "Waiting for details", 9), ("wait_mapping", "Waiting for mapping", 9),
                          ("url", "Category URL", 26), ("examples", "Examples", 60))
CATEGORY_NUM_KEYS = ("products", "offers", "offers_in_stock", "live", "live_in_stock")
# task #440: the columns filled from the product database's plan (product_rules.db_plan); "planned" keeps its
# key (heading Tonight) and shows the site-list plan while the database is not usable
CATEGORY_DB_KEYS = product_rules.DB_COLUMNS
PLAN_FALLBACK_NOTE = product_rules.PLAN_FALLBACK_NOTE   # 'Plan from the site list (product database not ready)'
db_candidates = product_rules.db_candidates             # (db rows, rules) -> ready products per plan key
db_plan = product_rules.db_plan                         # (db rows, rules, daily) -> tonight, reserve, waiting
db_cell_text = product_rules.db_cell_text               # (stats, column, supported, level) -> the cell
db_ready_text = product_rules.db_ready_text             # (totals) -> 'Ready in the database: ...'
db_asof_text = product_rules.db_asof_text               # (last sync) -> 'database as of 2026-12-20 01:42'
plan_fallback_text = product_rules.plan_fallback_text   # (reason) -> the note while the site list is used


# column widths of the category table, px at 96 dpi
CATEGORY_COLUMN_PX = {"department": 85, "category": 150, "brand": 55, "ozon_type": 150, "products": 75, "offers": 70,
                      "offers_in_stock": 110, "live": 80, "live_in_stock": 115, "priority": 95, "planned": 115,
                      "ready": 115, "reserve": 75, "wait_details": 130, "wait_mapping": 135,
                      "url": 250, "examples": 620}


def planned_cell_text(planned, supported, level):
    """Planned offers cell: the number; 'not yet' for a row the job can't build; '' for never; 0 for a
    switched-on row that gets nothing today (the urgent ones took the day). Pure."""
    if planned:
        return f"{planned:,}"
    return "not yet" if not supported else "" if level == "never" else "0"


def category_table_rows(table, labels=None):
    """The rows of the category table: the local product list's table (site_products.json, one row per
    department x category x brand), plus a Women row for every brand x job category it lacks, so every
    priority the job uses can always be set. Missing / broken table -> just those rows. Pure, never raises."""
    import site_categories
    rows = [dict(r) for r in (table or []) if isinstance(r, dict) and r.get("key")]
    have = {r["key"] for r in rows}
    labels = labels or sorted(set(daily_plan.CATEGORY_LABELS.values()))
    for brand in (MS, HM):
        for lbl in labels:
            key = product_rules.cat_key(brand, lbl)
            if key not in have:
                rows.append({"department": site_categories.WOMEN, "category": lbl, "brand": brand,
                             "ozon_type": lbl, "supported": True, "key": key, "products": 0, "offers": 0,
                             "offers_in_stock": 0, "live": 0, "live_in_stock": 0, "url": "", "examples": []})
    return rows


def filter_sort_category_rows(rows, levels, planned=None, dep="All", brand="All", prio="All", text="",
                              addable=False, sort_col=None, reverse=False, stats=None):
    """rows {key: row} (in the list's own order) -> the keys to show. Filters: department, brand, priority
    (levels {key: level}), text (in category / Ozon category / examples / department, case-insensitive),
    addable (supported rows only). sort_col: a CATEGORY_TABLE_COLUMNS key ("priority" urgent first,
    "planned" from planned {key: n}), numbers numerically, text case-insensitively; None = the list's order.
    stats {key: db_plan by_key entry} (task #440): what the database columns sort by (ready = ready offers).
    Pure, never raises."""
    t = (text or "").strip().casefold()
    planned = planned or {}
    keys = []
    for k, r in (rows or {}).items():
        if dep not in ("All", "", None) and r.get("department") != dep:
            continue
        if brand not in ("All", "", None) and r.get("brand") != brand:
            continue
        if prio not in ("All", "", None) and levels.get(k) != prio:
            continue
        if addable and not r.get("supported"):
            continue
        if t and t not in " ".join([_text(r.get("category")), _text(r.get("ozon_type")), _text(r.get("department")),
                                     category_cell_text(r, "examples")]).casefold():
            continue
        keys.append(k)
    if sort_col:
        def val(k):
            r = rows[k]
            if sort_col == "priority":
                return -product_rules.WEIGHTS.get(levels.get(k), 0)
            if sort_col == "planned":
                return planned.get(k) or 0
            if sort_col in CATEGORY_DB_KEYS:
                return product_rules.db_sort_value((stats or {}).get(k), sort_col)
            v = r.get(sort_col)
            if sort_col in CATEGORY_NUM_KEYS:
                return v if isinstance(v, (int, float)) else 0
            return category_cell_text(r, sort_col).casefold()
        try:
            keys.sort(key=val, reverse=reverse)
        except Exception:
            pass
    return keys


def category_cell_text(row, key):
    """Display text of one cell (numbers with thousands separators, URL without https://www.)."""
    v = row.get(key)
    if key in CATEGORY_NUM_KEYS:
        return f"{v:,}" if isinstance(v, int) and v else ("0" if v == 0 else "")
    if key == "url":
        return _text(v).replace("https://", "").replace("www.", "").replace("www2.", "")
    if key == "examples":
        return " | ".join(v) if isinstance(v, list) else _text(v)
    return _text(v)


def parse_rules_inputs(daily, min_sale, max_sale, hm_max=None):
    """Entry texts -> (partial rules dict, errors). Empty = 0 (= no limit for the prices).
    hm_max (owner 2026-12-16, "H&M max per day"): None = the field isn't there (key left out); empty text =
    no H&M limit (None); else a whole number."""
    out, errs = {}, []
    if hm_max is not None:
        t = hm_max.strip()
        if not t:
            out["hm_daily_offers"] = None
        else:
            try:
                v = int(t)
            except ValueError:
                v = None
                errs.append("H&M max per day: not a whole number")
            if v is not None and v < 0:
                errs.append("H&M max per day: must be 0 or more")
            elif v is not None:
                out["hm_daily_offers"] = v
    for key, text, kind, label in (("daily_offers", daily, int, "Offers per day"),
                                   ("min_sale_usd", min_sale, float, "Min sale price"),
                                   ("max_sale_usd", max_sale, float, "Max sale price")):
        t = (text or "").strip().replace(",", ".")
        if not t:
            out[key] = 0
            continue
        try:
            v = kind(t)
        except ValueError:
            errs.append(f"{label}: not a {'whole ' if kind is int else ''}number")
            continue
        if v < 0:
            errs.append(f"{label}: must be 0 or more")
            continue
        out[key] = int(v) if kind is float and v == int(v) else v
    return out, errs


PRODUCT_COLUMNS = (("level", "Priority", 70), ("brand", "Brand", 55), ("category", "Category", 100),
                   ("name", "Product", 260), ("cost", "Cost ₺", 75), ("sale", "Sale $", 70),
                   ("offers", "Offers", 55))


NEW_PRODUCTS_RUN_AT = (0, 10)   # its daily start, local time (owner 2026-12-16: 00:10, was 03:00)


def parse_next_run(text, now):
    """Task Scheduler's 'next run' text ("16/12/2026 03:00:00", "12/16/2026 3:00:00 AM", ...) -> local datetime,
    or None. Day/month order is not known, so the reading that lies within the next 8 days wins. Pure."""
    t = _text(text).strip()
    out = []
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        if timedelta(0) <= dt - now <= timedelta(days=8):
            out.append(dt)
    return min(out) if out else None


def next_run_at(now=None, scheduled=None):
    """When the new-products job starts next, local time: Task Scheduler's own next run when it is known
    (`scheduled`, its text), else the next NEW_PRODUCTS_RUN_AT (00:10). Pure, never raises."""
    now = now or datetime.now()
    try:
        dt = parse_next_run(scheduled, now) if scheduled else None
    except Exception:
        dt = None
    if dt:
        return dt
    run = now.replace(hour=NEW_PRODUCTS_RUN_AT[0], minute=NEW_PRODUCTS_RUN_AT[1], second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


def next_run_label(when, now=None):
    """'Wed 16 Dec 03:00 · in 9 h 20 min' (in 12 min / starting now). Pure."""
    now = now or datetime.now()
    mins = int((when - now).total_seconds() // 60)
    if mins < 1:
        left = "starting now"
    elif mins < 60:
        left = f"in {mins} min"
    else:
        left = f"in {mins // 60} h {mins % 60:02d} min"
    return f"{when:%a %d %b %H:%M} · {left}"


def planned_totals_text(plan):
    """'2,000 offers · 360 products (H&M 1,772 · M&S 228)' for the plan the tab shows; '' without a plan. Pure."""
    if not isinstance(plan, dict):
        return ""
    products = plan.get("products") or []
    total = sum(int(p.get("offers") or 0) for p in products)
    by = {}
    for p in products:
        by[p.get("brand")] = by.get(p.get("brand"), 0) + int(p.get("offers") or 0)
    split = " · ".join(f"{b} {n:,}" for b, n in sorted(by.items(), key=lambda kv: -kv[1]) if b)
    return f"{total:,} offers · {len(products):,} products" + (f" ({split})" if len(by) > 1 else "")


def reserve_text(daily):
    """'+ 2,000 reserve (100%)' for the day's offers (daily_plan.reserve_for / RESERVE_TEXT); '' for 0. Pure."""
    try:
        n = daily_plan.reserve_for(int(daily or 0))
    except Exception:
        return ""
    return f"+ {n:,} reserve ({daily_plan.RESERVE_TEXT})" if n else ""


def planned_summary_text(total, products, daily, reserve=None):
    """The tab's 'Planned: 2,000 offers from 360 products · + 2,000 reserve (100%)' line -> (text, status key).
    reserve (task #440): the reserve really found in the product database (also when it is 0); None = the
    day's nominal reserve. Pure."""
    text = f"Planned: {total:,} offers from {products:,} products"
    res = reserve_text(daily)
    if reserve is not None and daily:
        res = f"+ {int(reserve):,} reserve ({daily_plan.RESERVE_TEXT})"
    if res:
        text += f" · {res}"
    if total < daily:
        return text + f" -- only {total:,} of {daily:,} fit the settings", "warning"
    return text, "good"


def planned_title_text(plan, daily, reserve=None):
    """'Planned for the next run: 2,000 offers · 360 products (...) · reserve +2,000'. reserve (task #440): the
    reserve found in the product database; None = the day's nominal reserve. Pure."""
    totals = planned_totals_text(plan)
    if not totals:
        return "Planned for the next run"
    try:
        n = daily_plan.reserve_for(int(daily or 0)) if reserve is None else int(reserve)
    except Exception:
        n = 0
    return f"Planned for the next run: {totals}" + (f" · reserve +{n:,}" if n else "")


def ozon_limit_text(quota, daily):
    """The short Ozon-limit fact for the summary ('Ozon limit 2,000 new offers a day · 1,500 left today'),
    '' without a quota. The long explanation is OZON_LIMIT_INFO, behind an 'ⓘ'. Pure."""
    if not isinstance(quota, dict):
        return ""
    try:
        limit, left = int(quota["limit"]), int(quota["limit"]) - int(quota["usage"])
    except (KeyError, TypeError, ValueError):
        return ""
    text = f"Ozon limit {limit:,} new offers a day · {left:,} left today"
    if (daily or 0) > limit:
        text += f" · the run stops at {limit:,}"
    return text


def last_run_text(status):
    """'Last run Tue 15 Dec 03:00: 1,581 offers created' from new_products_status.json; '' when unknown. Pure."""
    st = _as_dict(status)
    try:
        started = datetime.fromisoformat(_text(st.get("started_at")))
    except ValueError:
        return ""
    if st.get("dry_run"):
        return ""
    created = st.get("created")
    n = sum(v for v in created.values() if isinstance(v, int)) if isinstance(created, dict) else None
    state = _text(st.get("state"))
    if state == "running":
        return f"A run started {started:%a %d %b %H:%M} and is still going"
    tail = f"{n:,} offers created" if n is not None else (state or "no result recorded")
    return f"Last run {started:%a %d %b %H:%M}: {tail}"


def candidates_source_text(listing, n_ms, n_hm, ms_when="?", hm_when="?"):
    """Where the tab's products come from, per brand (2026-12-14): the 03:00 job's last read of the brand's
    all-products page (product_rules.listing_info) -- "· not complete" when it stopped early -- else the
    older cached data (M&S crawl / H&M site read). Pure, never raises."""
    parts = []
    for brand, n, old in ((MS, n_ms, f"crawl {ms_when}"), (HM, n_hm, f"site read {hm_when}")):
        info = (listing or {}).get(brand) if isinstance(listing, dict) else None
        if isinstance(info, dict) and info.get("read_at"):
            when = _text(info.get("read_at"))[:16].replace("T", " ")
            src = f"all products read {when}" + ("" if info.get("complete") else " · not complete")
        else:
            src = old
        parts.append(f"{n:,} {brand} ({src})")
    return " · ".join(parts)


def live_list_text(built, count, err=None, now=None, stale_hours=26):
    """Task #202: data-label text + colour for the 'already on Ozon' list. Pure, never raises."""
    now = now or datetime.now()
    try:
        dt = product_rules._parse_built(built)
    except Exception:
        dt = None
    when = dt.strftime("%Y-%m-%d %H:%M") if dt else "?"
    n = f"{count:,}" if isinstance(count, int) else "?"
    text = f"on Ozon: {n} offers (list {when})"
    old = dt is None or (now - dt).total_seconds() > stale_hours * 3600
    if err and old:
        return f"{text} · on Ozon list not refreshed: {err}", STATUS["warning"]
    return text, (STATUS["warning"] if old else MUTED)


def parse_oysho_max(text):
    """'Oysho max per day' entry text -> (int or None, errors). A whole number 0-2000 (task #459). Pure."""
    t = _text(text).strip()
    if not t:
        return None, ["Oysho max per day: enter a number (0 = no new Oysho offers)"]
    try:
        v = int(t)
    except ValueError:
        return None, ["Oysho max per day: not a whole number"]
    if not 0 <= v <= oysho_rules.MAX_DAILY_OFFERS:
        return None, [f"Oysho max per day: must be 0 to {oysho_rules.MAX_DAILY_OFFERS:,}"]
    return v, []


def oysho_cell_text(row, col, level, planned):
    """A cell of an Oysho row in the category table (task #459): the DB columns '—', Priority 'not added' on a
    grey skip row, Tonight = the Oysho plan. None = the shared cell text. Pure."""
    if col == "priority":
        return "not added" if row.get("locked") else f"{level}  ▾"
    if col == "planned":
        if row.get("locked"):
            return "not added"
        return "" if level == "never" else f"{int(planned or 0):,}"
    if col in CATEGORY_DB_KEYS:
        return "—"
    return None


class NewProductRulesTab(_WidgetHelpers):
    """New Product Adding (owner design 2026-11-26): offers per day, min sale price, max cost
    price, a priority per category -> the products the 03:00 job would add with these rules
    right now. Every change re-plans at once and is saved (new_product_rules.json) -- the job
    reads the last saved rules. Cached data only; never calls Ozon except the quota read."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        tk, ttk = self.tk, self.ttk
        self.rules_path = str(HERE / product_rules.RULES_FILE)
        self.rules = product_rules.load_rules(self.rules_path)
        self.saved_exists = product_rules.rules_exist(self.rules_path)
        self.candidates = None
        self.plan = None
        self.quota = None
        self.levels = {}           # row key -> priority shown in the table
        self._save_after = None
        # task #459: Oysho's rows and number go to oysho_rules.json (the 00:30 Oysho job), never new_product_rules
        self.oysho_path = str(HERE / oysho_rules.RULES_FILE.name)
        self.oysho_rules = oysho_rules.load(self.oysho_path)
        self.oysho_rows, self.oysho_plan, self.oysho_info = [], None, {}
        self._oysho_save_after = None
        self._loading = False

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_NEW_PRODUCT_ADDING)
        self.data_label = self.label(head, "loading product data…", 9, MUTED)
        self.data_label.pack(side="right")

        # settings
        s = tk.Frame(outer, bg=CARD, padx=12, pady=10)
        s.pack(fill="x", pady=(10, 0))
        self.daily_var = tk.StringVar(value=str(self.rules["daily_offers"] or ""))
        hm_max = self.rules.get("hm_daily_offers")
        self.hm_max_var = tk.StringVar(value="" if hm_max is None else str(hm_max))
        self.min_var = tk.StringVar(value=self._fmt(self.rules["min_sale_usd"]))
        self.max_var = tk.StringVar(value=self._fmt(product_rules.max_sale_limit(self.rules)))
        self.oysho_max_var = tk.StringVar(value=str(self.oysho_rules["daily_offers"]))
        for col, (text, var, hint) in enumerate((("Offers to add per day", self.daily_var, ""),
                                                 ("H&M max per day", self.hm_max_var,
                                                  RULES_FIELD_HINTS["hm_daily_offers"]),
                                                 ("Min sale price ($)", self.min_var, RULES_FIELD_HINTS["min_sale_usd"]),
                                                 ("Max sale price ($)", self.max_var,
                                                  RULES_FIELD_HINTS["max_sale_usd"]),
                                                 ("Oysho max per day", self.oysho_max_var,
                                                  RULES_FIELD_HINTS["oysho_daily_offers"]))):
            box = tk.Frame(s, bg=CARD)
            box.grid(row=0, column=col, sticky="w", padx=(0, 28))
            top = tk.Frame(box, bg=CARD)
            top.pack(anchor="w")
            self.label(top, text, 9, MUTED).pack(side="left")
            if hint:   # task #429: the hint behind an 'ⓘ'
                self.info_icon(top, hint, 9).pack(side="left", padx=(4, 0))
            e = tk.Entry(box, textvariable=var, width=10, bg="#3f3f3b", fg=FG, insertbackground=FG,
                         relief="solid", bd=1, font=(FONT, 13), justify="right")
            e.pack(anchor="w", pady=(2, 0))
            var.trace_add("write", lambda *a, v=var: self._oysho_changed() if v is self.oysho_max_var
                          else self._changed())
        s.columnconfigure(5, weight=1)
        # the next run, in plain lines (owner 2026-12-15): when, how many offers, Ozon's limit, the last run
        sbox = tk.Frame(s, bg=CARD)
        sbox.grid(row=0, column=5, sticky="e")
        self.summary = self.label(sbox, "", 12, FG, True, wraplength=self.px(560))
        self.summary.pack(anchor="e")
        prow = tk.Frame(sbox, bg=CARD)
        prow.pack(anchor="e")
        self.summary_plan = self.label(prow, "", 12, FG, True, wraplength=self.px(560))
        self.summary_plan.pack(side="left")
        self.info_icon(prow, RESERVE_INFO).pack(side="left", padx=(4, 0))
        # task #459: 'Oysho: planned N offers for the 00:30 run (max M)'
        self.summary_oysho = self.label(sbox, "", 10, BRAND_COLORS["Oysho"], True, wraplength=self.px(560))
        self.summary_oysho.pack(anchor="e")
        nrow = tk.Frame(sbox, bg=CARD)
        nrow.pack(anchor="e", pady=(2, 0))
        self.summary_note = self.label(nrow, "", 9, MUTED, wraplength=self.px(560), anchor="e")
        self.summary_note.configure(justify="right")
        self.summary_note.pack(side="left")
        self.info_icon(nrow, OZON_LIMIT_INFO, 9).pack(side="left", padx=(4, 0), anchor="n")
        # task #440: 'Ready in the database: ...' + 'database as of ...', or the site-list fallback note
        self.summary_db = self.label(sbox, "", 9, MUTED, wraplength=self.px(560), anchor="e")
        self.summary_db.configure(justify="right")
        self.summary_db.pack(anchor="e", pady=(2, 0))
        self.db_rows = None        # product_db.plan_rows, cached: a priority change re-plans without a file read
        self.db_state = None       # product_db.load_plan's {ok, reason, info} (None until loaded)
        self._db_stats = None      # db_plan's by_key while the plan comes from the database, else None
        self.scheduled = None      # Task Scheduler's (next run text, state) for the job, read on the worker thread
        self.msg = self.label(outer, "", 9, MUTED, wraplength=self.px(1100))
        self.msg.pack(fill="x", pady=(6, 0))

        # packed before the tables, at the bottom, so a small window never pushes it out of sight
        foot = tk.Frame(outer, bg=BG)
        foot.pack(side="bottom", anchor="w", pady=(6, 0))
        self.label(foot, "How the list is used", 8, MUTED).pack(side="left")
        self.info_icon(foot, NEW_PRODUCTS_FOOTNOTE, 9).pack(side="left", padx=(4, 0))
        body = tk.Frame(outer, bg=BG)
        body.pack(fill="both", expand=True, pady=(8, 0))
        # owner 2026-12-15: the category table is the Excel list (every department x category x brand of the
        # local product list, site_products.json) on the full width, the planned products under it
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=3)
        body.rowconfigure(3, weight=2)
        chead = tk.Frame(body, bg=BG)
        chead.grid(row=0, column=0, sticky="ew")
        self.info_icon(chead, CATEGORY_LEGEND).pack(side="right", padx=(4, 0))   # task #429
        self.cat_title = self.card_title(chead, "Categories", size=11, pady=(0, 0))
        ptitle = tk.Frame(body, bg=BG)  # card_title packs; the body uses grid
        ptitle.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.products_title = self.card_title(ptitle, "Planned for the next run", size=11, pady=(0, 0))
        self.table = None          # site_products.json's table (None until loaded)
        self.table_built = None

        # categories (one Treeview: the CATEGORY_TABLE_COLUMNS; a click on a Priority cell opens the urgent / medium / never menu)
        left = tk.Frame(body, bg=CARD)
        left.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        # filters (owner 2026-12-15: "sortable and filterable"); a header click sorts, again reverses
        fb = tk.Frame(left, bg=CARD, padx=8, pady=4)
        fb.pack(side="top", fill="x")
        self.f_dep = tk.StringVar(value="All")
        self.f_brand = tk.StringVar(value="All")
        self.f_prio = tk.StringVar(value="All")
        self.f_text = tk.StringVar(value="")
        self.f_addable = tk.BooleanVar(value=False)
        import site_categories
        for text, var, values in (("Department", self.f_dep, ("All",) + site_categories.DEPARTMENTS),
                                  ("Brand", self.f_brand, ("All", MS, HM, oysho_rules.BRAND)),
                                  ("Priority", self.f_prio, ("All",) + tuple(product_rules.LEVELS))):
            tk.Label(fb, text=text, bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="left", padx=(0, 4))
            cb = ttk.Combobox(fb, textvariable=var, values=list(values), state="readonly", width=12)
            cb.pack(side="left", padx=(0, 12))
            var.trace_add("write", lambda *a: self._regrid_categories())
        tk.Label(fb, text="Search", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="left", padx=(0, 4))
        tk.Entry(fb, textvariable=self.f_text, width=22, bg="#3f3f3b", fg=FG, insertbackground=FG, relief="solid",
                 bd=1).pack(side="left", padx=(0, 12))
        self.f_text.trace_add("write", lambda *a: self._regrid_categories())
        tk.Checkbutton(fb, text="Can be added now", variable=self.f_addable, bg=CARD, fg=FG, selectcolor=CARD,
                       activebackground=CARD, activeforeground=FG,
                       command=self._regrid_categories).pack(side="left")
        self.f_count = tk.Label(fb, text="", bg=CARD, fg=MUTED, font=(FONT, 9))
        self.f_count.pack(side="right")
        self.sort_col, self.sort_rev = None, False
        # one Treeview (2026-12-15): the earlier grid of ~3,500 labels and dropdowns took 20 s to open and
        # seconds per filter keystroke. A click on a Priority cell (or a right-click / the keys U, M, N on the
        # selected rows) sets the priority; a click on a Category URL opens the page.
        st = ttk.Style(self.app.root)
        st.configure("Cat.Treeview", background=CARD, fieldbackground=CARD, foreground=FG, bordercolor=LINE,
                     rowheight=self.px(26), font=(FONT, 10))
        st.configure("Cat.Treeview.Heading", background=OZON_BLUE, foreground=ON_ACCENT, font=(FONT, 9, "bold"),
                     bordercolor=LINE, lightcolor=OZON_BLUE, darkcolor=OZON_BLUE, relief="flat")
        st.map("Cat.Treeview", background=[("selected", "#3a4a66")], foreground=[("selected", FG)])
        st.map("Cat.Treeview.Heading", background=[("active", ACCENT_ACTIVE)], foreground=[("active", ON_ACCENT)])
        self.cat_cols = [c[0] for c in CATEGORY_TABLE_COLUMNS]
        self.cat_tree = ttk.Treeview(left, columns=self.cat_cols, show="headings", selectmode="extended",
                                     style="Cat.Treeview", height=8)
        for key, text, _chars in CATEGORY_TABLE_COLUMNS:
            num = key in CATEGORY_NUM_KEYS or key in CATEGORY_DB_KEYS
            self.cat_tree.heading(key, text=text, anchor="e" if num else "w", command=lambda k=key: self._sort_by(k))
            self.cat_tree.column(key, width=self.px(CATEGORY_COLUMN_PX[key]), minwidth=self.px(40),
                                 anchor="e" if num else "w", stretch=False)
        self.cat_tree.tag_configure("off", foreground=DIM)
        self.cat_tree.tag_configure("short", foreground=STATUS["warning"])   # task #440: the category runs out
        sb = ttk.Scrollbar(left, orient="vertical", command=self.cat_tree.yview)
        hsb = ttk.Scrollbar(left, orient="horizontal", command=self.cat_tree.xview)
        self.cat_tree.configure(yscrollcommand=sb.set, xscrollcommand=hsb.set)
        sb.pack(side="right", fill="y")
        hsb.pack(side="bottom", fill="x")
        self.cat_tree.pack(side="left", fill="both", expand=True)
        self.cat_tree.bind("<Button-1>", self._cat_click)
        self.cat_tree.bind("<Button-3>", self._cat_menu_click)
        self.cat_tree.bind("<Motion>", self._cat_motion)
        for ch, lvl in (("u", "urgent"), ("m", "medium"), ("n", "never")):
            for k in (ch, ch.upper()):
                self.cat_tree.bind(f"<KeyPress-{k}>", lambda e, lv=lvl: self._set_level(self.cat_tree.selection(), lv))
        self.cat_rows, self._planned, self._cat_shown = {}, {}, {}

        # planned products
        right = tk.Frame(body, bg=BG)
        right.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
        self.tree = ttk.Treeview(right, columns=[c[0] for c in PRODUCT_COLUMNS], show="headings",
                                 selectmode="browse", height=6)   # the category table gets the spare height
        for key, heading, width in PRODUCT_COLUMNS:
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=self.px(width), anchor="e" if key in ("cost", "sale", "offers") else "w",
                             stretch=key == "name")
        self.tree.tag_configure("urgent", foreground=STATUS["critical"])   # urgent / medium / never since 2026-12-14
        psb = ttk.Scrollbar(right, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=psb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        psb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._open_product)

        self._build_category_rows()
        self._render_summary()
        self.app.root.after(60_000, self._tick_summary)
        self.app.root.after(50, self._load_data)
        self.app.root.after(15 * 60_000, self._periodic_reload)

    # ---------- helpers ----------
    @staticmethod
    def _fmt(v):
        return "" if not v else (str(int(v)) if float(v) == int(v) else str(v))

    def _next_day(self):
        return next_new_products_day(load_json(HERE / NEW_PRODUCTS_STATUS_FILE, {}) or {})

    # ---------- data (worker threads) ----------
    def _load_data(self):
        def work():
            # task #202: the 'on Ozon' list behind Available is refreshed here (read-only
            # product list via catalog_status, only when older than 6h), never on the Tk thread
            try:
                ids, built, live_err = product_rules.refresh_live_snapshot(str(HERE))
            except Exception as e:
                ids, built, live_err = None, None, f"{type(e).__name__}: {e}"
            live = (built, None if ids is None else len(ids), live_err)
            try:
                cands = product_rules.load_candidates(str(HERE), str(HERE / "products.csv"))
            except Exception as e:
                cands, err = [], f"{type(e).__name__}: {e}"
            else:
                err = None
            q = read_quota()
            try:   # the job's real next start (read-only schtasks query, never changes a task)
                tasks = task_status.collect_status().get("tasks") or []
                me = next((t for t in tasks if _text(t.get("name")).lower() == NEW_PRODUCTS_TASK), None)
                self.scheduled = (me.get("next_run"), me.get("state")) if me else None
            except Exception:
                self.scheduled = None
            try:   # owner 2026-12-15: the Excel-style category table from the local product list
                import site_products
                saved = site_products.load(str(HERE))
                table = (saved.get("table"), saved.get("built_at"))
            except Exception:
                table = (None, None)
            try:   # task #440: the product database's plan rows (read-only, one read; None = not usable)
                db = product_db.load_plan(product_db.db_path(str(HERE)), datetime.now())
            except Exception as e:
                db = {"ok": False, "reason": f"{type(e).__name__}: {e}", "info": {}, "rows": []}
            self.app.post(self._data_loaded, cands, q, err, table, db, live)
            try:   # task #459: Oysho's rows from the last oysho_catalog.json (local files only)
                oysho = oysho_rules.tab_data(str(HERE))
            except Exception as e:
                oysho = {"rows": [], "error": f"{type(e).__name__}: {e}"}
            self.app.post(self._oysho_loaded, oysho)
        threading.Thread(target=work, daemon=True).start()

    def _periodic_reload(self):
        self._load_data()
        self.app.root.after(15 * 60_000, self._periodic_reload)

    def _data_loaded(self, cands, quota, err, table=(None, None), db=None, live=None):
        self.candidates, self.quota = cands, quota
        db = db if isinstance(db, dict) else {}
        self.db_state = {"ok": bool(db.get("ok")), "reason": _text(db.get("reason")), "info": db.get("info") or {}}
        self.db_rows = db.get("rows") if db.get("ok") else None
        if table[0] and table[1] != self.table_built:
            self.table, self.table_built = table
            self._build_category_rows()
            self.cat_title.configure(text=f"Categories ({len(self.cat_rows)} rows · product list read "
                                          f"{table[1][:16].replace('T', ' ')})")
        inv = load_json(HERE / HM_INVENTORY_FILE, {}) or {}
        hm_when = _text(inv.get("walked_at"))[:16].replace("T", " ") or "?"
        try:
            ms_when = datetime.fromtimestamp((HERE / "products.csv").stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            ms_when = "?"
        try:
            listing = product_rules.listing_info(str(HERE))
        except Exception:
            listing = {}
        n_ms = sum(1 for c in cands if c["brand"] == MS)
        text, fg = live_list_text(*(live or (None, None, None)))
        self.data_label.configure(text=(f"product data: {candidates_source_text(listing, n_ms, len(cands) - n_ms, ms_when, hm_when)}"
                                        f" · {text}") if not err
                                  else f"product data failed: {err}", fg=fg if not err else STATUS["critical"])
        self.replan()

    def _oysho_loaded(self, data):
        """Task #459: the Oysho rows (oysho_rules.tab_data) into the category table, after the H&M rows."""
        data = data if isinstance(data, dict) else {}
        rows = [r for r in data.get("rows") or [] if isinstance(r, dict) and r.get("key")]
        self.oysho_info = {k: data.get(k) for k in ("catalog", "catalog_read_at", "error", "dictionaries")}
        if rows != self.oysho_rows:
            self.oysho_rows = rows
            self._build_category_rows()
        self.replan()

    # ---------- plan ----------
    def _current_rules(self):
        vals, errs = parse_rules_inputs(self.daily_var.get(), self.min_var.get(), self.max_var.get(),
                                        self.hm_max_var.get())
        rules = dict(self.rules, **vals)
        # rows not drawn (yet) keep their saved priority; Oysho's rows belong to oysho_rules.json (task #459)
        rules["priorities"] = dict(self.rules.get("priorities") or {},
                                   **{k: v for k, v in self.levels.items() if not oysho_rules.is_oysho_key(k)})
        return rules, errs + (product_rules.validate(rules) if not errs else [])

    def _oysho_current(self):
        """The Oysho rules the tab shows (task #459): the entry's number and the Oysho rows' priorities over the
        saved oysho_rules.json. -> (rules, errors)."""
        daily, errs = parse_oysho_max(self.oysho_max_var.get()) if hasattr(self, "oysho_max_var") else \
            (self.oysho_rules.get("daily_offers"), [])
        prios = dict(self.oysho_rules.get("priorities") or {})
        for k, v in self.levels.items():
            row = (getattr(self, "cat_rows", None) or {}).get(k) or {}
            if oysho_rules.is_oysho_key(k) and not row.get("locked"):
                prios[k] = v
        rules = {"daily_offers": daily, "priorities": prios}
        return rules, errs or oysho_rules.validate(rules)

    def _replan_oysho(self):
        rules, errs = self._oysho_current()
        if not errs:
            self.oysho_plan = oysho_rules.plan(self.oysho_rows, rules)
        return errs

    def _oysho_changed(self):
        if self._loading:
            return
        errs = self._replan_oysho()
        self._render_categories()
        self._render_summary()
        if errs:
            self.msg.configure(text="Not saved: " + "; ".join(errs), fg=STATUS["critical"])
            return
        self.msg.configure(text="Saving…", fg=MUTED)
        if self._oysho_save_after:
            self.app.root.after_cancel(self._oysho_save_after)
        self._oysho_save_after = self.app.root.after(700, self._save_oysho)

    def _save_oysho(self):
        """Oysho's priorities and number -> oysho_rules.json (oysho_rules.save), never new_product_rules.json."""
        self._oysho_save_after = None
        rules, errs = self._oysho_current()
        if not errs:
            _saved, errs = oysho_rules.save(rules, self.oysho_path)
        if errs:
            self.msg.configure(text="Oysho not saved: " + "; ".join(errs), fg=STATUS["critical"])
            return False
        self.oysho_rules = oysho_rules.load(self.oysho_path)
        self.msg.configure(text=f"Saved {datetime.now():%H:%M:%S} -- the next Oysho run (00:30) uses these "
                                "settings.", fg=STATUS["good"])
        return True

    def replan(self):
        self._replan_oysho()
        rules, errs = self._current_rules()
        if errs:
            self.msg.configure(text="Not saved: " + "; ".join(errs), fg=STATUS["critical"])
            return
        if self.candidates is not None:
            self.plan = self._plan_for(rules)
            self._render_categories()
            self._render_products()
        self._render_summary()

    def _plan_for(self, rules):
        """The plan from the product database's cached rows (product_rules.db_plan: pure, no file read) while
        the database is usable; else today's plan from the site list (build_plan over load_candidates)."""
        self._db_stats = None
        if self.db_rows is not None:
            plan = product_rules.db_plan(self.db_rows, rules)
            if plan.get("source") == "db" and not plan.get("error"):
                self._db_stats = plan.get("by_key") or {}
                return plan
            self.db_state = dict(self.db_state or {}, ok=False, reason=_text(plan.get("error")) or "plan failed")
        return product_rules.build_plan(rules, self.candidates)

    def _changed(self):
        if self._loading:
            return
        self.replan()
        rules, errs = self._current_rules()
        if errs:
            return
        self.msg.configure(text="Saving…", fg=MUTED)
        if self._save_after:
            self.app.root.after_cancel(self._save_after)
        self._save_after = self.app.root.after(700, self._save)

    def _save(self):
        self._save_after = None
        rules, errs = self._current_rules()
        if errs:
            return
        saved, errs = product_rules.save_rules(rules, self.rules_path)
        if errs:
            self.msg.configure(text="Not saved: " + "; ".join(errs), fg=STATUS["critical"])
            return
        self.rules = product_rules.load_rules(self.rules_path)
        self.saved_exists = True
        sched_text, sched_state = self.scheduled or (None, None)
        when = next_run_at(datetime.now(), None if _text(sched_state).lower() == "disabled" else sched_text)
        self.msg.configure(text=f"Saved {datetime.now():%H:%M:%S} -- the next run ({when:%a %d %b %H:%M}) uses "
                                "these settings.", fg=STATUS["good"])
        self._render_summary()

    # ---------- drawing ----------
    def _build_category_rows(self):
        """The table's rows from the saved list (category_table_rows), priorities from the saved rules."""
        self._loading = True
        self.cat_rows, self.levels, self._cat_shown = {}, {}, {}
        for r in category_table_rows(self.table):
            if r["key"] not in self.cat_rows:
                self.cat_rows[r["key"]] = r
                self.levels[r["key"]] = product_rules.priority_of_key(self.rules, r["key"])
        for r in getattr(self, "oysho_rows", None) or []:      # task #459: after the M&S / H&M rows
            if r["key"] not in self.cat_rows:
                self.cat_rows[r["key"]] = r
                self.levels[r["key"]] = "never" if r.get("locked") else \
                    oysho_rules.level_of(r["label"], self.oysho_rules)
        tree = self.cat_tree
        tree.delete(*tree.get_children(""))
        tree.delete(*[k for k in getattr(self, "_cat_detached", ()) if tree.exists(k)])
        self._cat_detached = set()
        for key in self.cat_rows:
            tree.insert("", "end", iid=key)
        self._draw_rows()
        self._regrid_categories()
        self._loading = False

    def _draw_rows(self, keys=None):
        """Cell texts and the dim tag of the given rows (default all); only rows whose text changed are touched."""
        stats = getattr(self, "_db_stats", None)
        for key in (keys if keys is not None else self.cat_rows):
            row, level = self.cat_rows[key], self.levels[key]
            values = []
            oysho = oysho_rules.is_oysho_key(key)
            for col in self.cat_cols:
                cell = oysho_cell_text(row, col, level, self._planned.get(key)) if oysho else None
                if cell is not None:
                    values.append(cell)
                elif col == "priority":
                    values.append(f"{level}  ▾")
                elif col in CATEGORY_DB_KEYS and stats is not None:
                    values.append(db_cell_text(stats.get(key), col, row.get("supported"), level))
                elif col == "planned":
                    values.append(planned_cell_text(self._planned.get(key), row.get("supported"), level))
                elif col in CATEGORY_DB_KEYS:
                    values.append("")
                else:
                    values.append(category_cell_text(row, col))
            off = level == "never" or not row.get("supported")
            short = not off and stats is not None and bool((stats.get(key) or {}).get("short"))
            shown = (tuple(values), "off" if off else "short" if short else "")
            if self._cat_shown.get(key) != shown:
                self._cat_shown[key] = shown
                self.cat_tree.item(key, values=values, tags=(shown[1],) if shown[1] else ())

    def _sort_by(self, col):
        """Header click: sort by that column; the same header again reverses; a third time back to the list's
        own order."""
        if self.sort_col == col and self.sort_rev:
            self.sort_col, self.sort_rev = None, False
        elif self.sort_col == col:
            self.sort_rev = True
        else:
            self.sort_col, self.sort_rev = col, col in CATEGORY_NUM_KEYS or col in CATEGORY_DB_KEYS
        for key, text, _chars in CATEGORY_TABLE_COLUMNS:
            self.cat_tree.heading(key, text=text + ((" ▼" if self.sort_rev else " ▲") if key == self.sort_col else ""))
        self._regrid_categories()

    def _regrid_categories(self):
        """The rows the filters keep, sorted by the clicked header (else the list's own order: Women, Men,
        Kids, ... like the Excel); the others are detached. A priority change doesn't move rows unless the
        table is sorted or filtered by priority."""
        if not getattr(self, "cat_rows", None) or not hasattr(self, "f_dep"):
            return
        keys = filter_sort_category_rows(
            self.cat_rows, self.levels, self._planned, dep=self.f_dep.get(), brand=self.f_brand.get(),
            prio=self.f_prio.get(), text=self.f_text.get(), addable=self.f_addable.get(),
            sort_col=self.sort_col, reverse=self.sort_rev, stats=getattr(self, "_db_stats", None))
        tree, shown = self.cat_tree, set(keys)
        hidden = [k for k in self.cat_rows if k not in shown]
        if hidden:
            tree.detach(*hidden)
        self._cat_detached = set(hidden)
        for i, key in enumerate(keys):
            tree.move(key, "", i)
        self.f_count.configure(text=f"{len(keys)} of {len(self.cat_rows)} rows")
        tree.yview_moveto(0)

    # ---------- priority editing ----------
    def _cat_cell(self, event):
        """(row key, column key) under the mouse, or (None, None)."""
        tree = self.cat_tree
        if tree.identify_region(event.x, event.y) != "cell":
            return None, None
        key = tree.identify_row(event.y)
        try:
            col = self.cat_cols[int(tree.identify_column(event.x).lstrip("#")) - 1]
        except (ValueError, IndexError):
            return None, None
        return (key, col) if key in self.cat_rows else (None, None)

    def _cat_motion(self, event):
        key, col = self._cat_cell(event)
        hand = key and ((col == "priority" and not self.cat_rows[key].get("locked"))
                        or (col == "url" and self.cat_rows[key].get("url")))
        want = "hand2" if hand else ""
        if self.cat_tree.cget("cursor") != want:
            self.cat_tree.configure(cursor=want)

    def _cat_click(self, event):
        key, col = self._cat_cell(event)
        if col == "priority":
            return self._cat_menu_click(event)
        if col == "url" and self.cat_rows[key].get("url"):
            import webbrowser
            webbrowser.open(self.cat_rows[key]["url"])
        return None

    def _cat_menu_click(self, event):
        """Priority menu for the clicked row -- or for every selected row when the click is inside a selection
        of several (select with Shift / Ctrl, then one click sets them all)."""
        key, _col = self._cat_cell(event)
        if not key or self.cat_rows[key].get("locked"):    # an Oysho 'not added' row: no priority
            return None
        sel = self.cat_tree.selection()
        keys = list(sel) if key in sel and len(sel) > 1 else [key]
        if key not in sel:
            self.cat_tree.selection_set(key)
        menu = self.tk.Menu(self.cat_tree, tearoff=0, bg=CARD, fg=FG, activebackground="#3a4a66",
                            activeforeground=FG, font=(FONT, 10))
        if len(keys) > 1:
            menu.add_command(label=f"Set {len(keys)} rows to:", state="disabled")
        for lvl, what in (("urgent", "all of it first"), ("medium", "shares what is left"), ("never", "nothing")):
            mark = "●  " if len(keys) == 1 and self.levels.get(key) == lvl else "     "
            menu.add_command(label=f"{mark}{lvl}  --  {what}", command=lambda lv=lvl: self._set_level(keys, lv))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _set_level(self, keys, level):
        rows = getattr(self, "cat_rows", None) or {}
        changed = [k for k in keys if k in self.levels and self.levels[k] != level
                   and not (rows.get(k) or {}).get("locked")]
        if not changed or self._loading:
            return
        for k in changed:
            self.levels[k] = level
        self._draw_rows(changed)
        # task #459: Oysho keys go to oysho_rules.json, the M&S / H&M ones to new_product_rules.json
        if any(oysho_rules.is_oysho_key(k) for k in changed):
            self._oysho_changed()
        if any(not oysho_rules.is_oysho_key(k) for k in changed):
            self._changed()      # re-plans (the Planned offers of every row) and saves
        if self.sort_col == "priority" or self.f_prio.get() != "All":
            self._regrid_categories()

    def _render_categories(self):
        # every category of the plan, men's ("H&M/Men T-Shirt") included: rules_category_rows() only lists the
        # women's labels, so a men's row never showed its planned number (owner 2026-12-15)
        plan = {product_rules.cat_key(c["brand"], c["label"]): c
                for c in (self.plan or {}).get("categories") or []}
        self._planned = {key: ((plan.get(key) or {}).get("planned") or 0) if row.get("supported") else 0
                         for key, row in self.cat_rows.items()}
        for key, v in ((getattr(self, "oysho_plan", None) or {}).get("by_key") or {}).items():   # task #459
            if key in self._planned:
                self._planned[key] = v.get("offers") or 0
        self._draw_rows()

    def _render_products(self):
        self.tree.delete(*self.tree.get_children())
        self._product_urls = {}
        for i, p in enumerate((self.plan or {}).get("products") or []):
            cost = p.get("cost_try")
            iid = self.tree.insert("", "end", values=(
                p.get("level"), p["brand"], p["label"], p.get("name"),
                f"{cost:,.0f}" if isinstance(cost, (int, float)) else "?",
                f"{product_rules.sale_usd(cost):,.2f}" if isinstance(cost, (int, float)) else "?",
                p.get("offers")), tags=(p.get("level"),))
            self._product_urls[iid] = p.get("url")
        rules, errs = self._current_rules()
        self.products_title.configure(text=planned_title_text(
            self.plan, 0 if errs else rules.get("daily_offers"),
            (self.plan or {}).get("reserve_total") if self._db_stats is not None else None))

    def _render_summary(self):
        rules, errs = self._current_rules()
        if errs:
            return
        now = datetime.now()
        sched_text, sched_state = self.scheduled or (None, None)
        off = _text(sched_state).lower() == "disabled"
        when = next_run_at(now, None if off else sched_text)
        self.summary.configure(text="Next run: the new-products task is switched off in Task Scheduler" if off
                               else f"Next run: {next_run_label(when, now)}",
                               fg=STATUS["critical"] if off else FG)
        daily = rules.get("daily_offers") or 0
        if not daily:
            text, color = "Planned: nothing (offers per day is 0)", STATUS["warning"]
        elif self.plan is None:
            text, color = "Planned: counting…", MUTED
        else:
            text, key = planned_summary_text(
                self.plan["total"], len(self.plan["products"]), daily,
                self.plan.get("reserve_total") if self._db_stats is not None else None)
            color = STATUS[key]
        self.summary_plan.configure(text=text, fg=color)
        if hasattr(self, "summary_oysho"):   # task #459
            info = getattr(self, "oysho_info", None) or {}
            otext = oysho_rules.summary_text(self.oysho_plan) if self.oysho_plan else "Oysho: counting…"
            if info and not info.get("catalog"):
                otext += " · no Oysho catalogue yet (the 00:30 run reads it)"
            self.summary_oysho.configure(text=otext)
        state = self.db_state
        if state is None:
            self.summary_db.configure(text="", fg=MUTED)
        elif self._db_stats is not None and self.plan is not None:
            self.summary_db.configure(text=f"{db_ready_text(self.plan.get('totals'))}\n"
                                           f"{db_asof_text((state.get('info') or {}).get('last_sync'))}", fg=MUTED)
        else:
            self.summary_db.configure(text=plan_fallback_text(state.get("reason")), fg=STATUS["warning"])
        notes = []
        note = ozon_limit_text(self.quota, daily)   # task #429: the long sentence is behind the 'ⓘ'
        if note:
            notes.append(note)
        last = last_run_text(load_json(HERE / NEW_PRODUCTS_STATUS_FILE, {}) or {})
        if last:
            notes.append(last)
        if not self.saved_exists:
            notes.append("Not saved yet -- change any value to save")
        self.summary_note.configure(text="\n".join(notes))

    def _tick_summary(self):
        """The 'in 9 h 20 min' countdown stays right while the window is open."""
        try:
            self._render_summary()
        finally:
            self.app.root.after(60_000, self._tick_summary)

    def _open_product(self, event):
        iid = self.tree.identify_row(event.y)
        url = getattr(self, "_product_urls", {}).get(iid)
        if url:
            import webbrowser
            webbrowser.open(url)


register_tab(TAB_PRIORITIZATION, NewProductRulesTab)


class ProductsTab(_WidgetHelpers):
    """Products (task #400): every live M&S and H&M product from product_register.json with its last
    stock check, one summary line per brand, filters (brand, search, overdue only, sort) and a table.
    View only: Refresh (the tab's only button) rebuilds the list from the local job files
    (product_register.refresh_from_local: no Ozon, M&S or H&M call) on a worker thread and hands the
    result back through app.post; loads and refreshes never overlap (self.busy). On open and every 15 min
    (_auto_check) it reloads the list, first rebuilding it when product_register.needs_rebuild sees a job
    file modified after its built_at (so the 02:00 H&M checks show without a manual Refresh); a
    background reload keeps the scroll position and selection. Filtering and sorting are the pure helpers
    products_rows / products_summary. Double-click opens the product's page."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        self.busy = False
        self.reg = None
        self.status = None
        self.cfg = None
        self._urls = {}
        self._keys = {}
        self._search_after = None
        tk, ttk = self.tk, self.ttk

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_PRODUCTS)
        self.refresh_btn = self.button(head, "Refresh", self.refresh)
        self.refresh_btn.pack(side="right")
        self.asof_label = self.label(head, "loading the products list…", 9, MUTED)
        self.asof_label.pack(side="right", padx=(0, 10))

        box = tk.Frame(outer, bg=CARD, padx=12, pady=8)
        box.pack(fill="x", pady=(10, 0))
        self.summary_labels = {}
        self.card_title(box, "Stock checks per brand")
        for brand in (MS, HM):
            line = tk.Frame(box, bg=CARD)
            line.pack(anchor="w", fill="x", pady=(1, 0))
            tk.Frame(line, bg=BRAND_COLORS.get(brand, ACCENT), width=3).pack(side="left", fill="y")
            lbl = tk.Label(line, text=f"{brand}: …", bg=CARD, fg=FG, font=(FONT, 10), anchor="w", justify="left",
                           padx=6)
            lbl.pack(side="left", anchor="w")
            self.summary_labels[brand] = lbl

        filters = tk.Frame(outer, bg=BG)
        filters.pack(fill="x", pady=(8, 0))
        self.brand_var = tk.StringVar(value="All")
        self.search_var = tk.StringVar(value="")
        self.overdue_var = tk.BooleanVar(value=False)
        self.sort_var = tk.StringVar(value=PRODUCTS_SORTS[0][0])
        self.label(filters, "Brand", 9, MUTED).pack(side="left")
        brand_box = ttk.Combobox(filters, textvariable=self.brand_var, values=list(PRODUCTS_BRANDS),
                                 state="readonly", width=6)
        brand_box.pack(side="left", padx=(4, 14))
        brand_box.bind("<<ComboboxSelected>>", lambda e: self._render_table())
        self.label(filters, "Search", 9, MUTED).pack(side="left")
        tk.Entry(filters, textvariable=self.search_var, width=28, bg="#3f3f3b", fg=FG, insertbackground=FG,
                 relief="solid", bd=1, font=(FONT, 10)).pack(side="left", padx=(4, 14))
        self.search_var.trace_add("write", lambda *a: self._search_changed())
        tk.Checkbutton(filters, text="Overdue only", variable=self.overdue_var, command=self._render_table,
                       bg=BG, fg=FG, selectcolor=CARD, activebackground=BG, activeforeground=FG,
                       font=(FONT, 9), bd=0, highlightthickness=0).pack(side="left", padx=(0, 14))
        self.label(filters, "Sort", 9, MUTED).pack(side="left")
        sort_box = ttk.Combobox(filters, textvariable=self.sort_var, values=[s for s, _ in PRODUCTS_SORTS],
                                state="readonly", width=10)
        sort_box.pack(side="left", padx=(4, 14))
        sort_box.bind("<<ComboboxSelected>>", lambda e: self._render_table())
        self.count_label = self.label(filters, "", 9, MUTED)
        self.count_label.pack(side="right")

        table = tk.Frame(outer, bg=BG)
        table.pack(fill="both", expand=True, pady=(6, 0))
        self.tree = ttk.Treeview(table, columns=[c[0] for c in PRODUCTS_TABLE_COLUMNS], show="headings",
                                 selectmode="browse")
        for key, heading, width in PRODUCTS_TABLE_COLUMNS:
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=self.px(width), anchor="e" if key == "sizes" else "w",
                             stretch=key == "name")
        brand_tags(self.tree)
        self.tree.tag_configure("overdue", background="#4d2b29", foreground=FG)
        ysb = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        ysb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._open_product)

        self.msg = self.label(outer, "", 9, MUTED, wraplength=self.px(1100))
        self.msg.pack(anchor="w", pady=(6, 0))
        self.label(outer, f"{PRODUCTS_FOOTNOTE} {PRODUCTS_HINT}", 8, MUTED,
                   wraplength=self.px(1100)).pack(anchor="w", pady=(2, 0))

        self.app.root.after(PRODUCTS_AUTO_FIRST_MS, self._auto_check)

    # ---------- data (worker thread -> app.post -> UI thread) ----------
    def _start(self, work):
        """Runs work() on a daemon thread unless a load / refresh is already running."""
        if self.busy:
            return False
        self.busy = True
        self.refresh_btn.configure(state="disabled")
        threading.Thread(target=work, daemon=True).start()
        return True

    def _auto_check(self):
        """On open and every 15 min (UI thread; local reads only, on a worker thread): reloads the list and
        first rebuilds it from the local job files when needs_rebuild says one changed after its built_at.
        Skipped while a load / Refresh is running (the next tick tries again)."""
        try:
            first = self.reg is None and self.status is None
            def work():  # worker thread: no Tk calls here
                def on_rebuild(reg, status, cfg):
                    self.app.post(self._rebuilding, reg, status, cfg, first)
                reg, status, cfg, res = products_load(str(HERE), auto=True, on_rebuild=on_rebuild)
                self.app.post(self._loaded, reg, status, cfg, res, True, True)  # auto, keep the view
            self._start(work)
        finally:
            self.app.root.after(PRODUCTS_AUTO_EVERY_MS, self._auto_check)

    def _rebuilding(self, reg, status, cfg, first):
        """UI thread, while an automatic rebuild runs: on open the list on disk is drawn first."""
        try:
            if first and reg is not None:
                self.reg, self.status, self.cfg = reg, status, cfg
                self.render()
            self.asof_label.configure(text=f"a job file changed: rebuilding the list since "
                                           f"{datetime.now():%H:%M}…", fg=STATUS["running"])
        except Exception as e:
            print(f"Products render failed: {e}")

    def refresh(self):
        """Refresh button: rebuild the list from the local job files, then show it."""
        def work():  # worker thread: no Tk calls here
            res = product_register.refresh_from_local(repo=str(HERE))
            cfg = product_register.settings(str(HERE))
            if res.get("ok"):
                self.app.post(self._loaded, res.get("register"), "ok", cfg, res)
            else:
                reg, status = product_register.load_with_status(str(HERE))
                self.app.post(self._loaded, reg, status, cfg, res)
        if self._start(work):
            self.asof_label.configure(text=f"refreshing from the local job files since {datetime.now():%H:%M}…",
                                      fg=STATUS["running"])

    def _loaded(self, reg, status, cfg, res, auto=False, keep_view=False):
        try:
            self.reg, self.status, self.cfg = reg, status, cfg
            message = products_message(res, auto, datetime.now())
            if message is not None:
                text, level = message
                self.msg.configure(text=text, fg=STATUS.get(level, MUTED))
            elif not auto:
                self.msg.configure(text="", fg=MUTED)
            self.render(keep_view=keep_view)
        except Exception as e:
            print(f"Products render failed: {e}")
        finally:
            self.busy = False
            self.refresh_btn.configure(state="normal")

    # ---------- drawing (UI thread only) ----------
    def render(self, keep_view=False):
        now = datetime.now()
        text, stale = products_list_asof(self.reg, self.status, now)
        self.asof_label.configure(text=text, fg=STATUS["warning"] if stale else MUTED)
        for brand, lbl in self.summary_labels.items():
            if self.reg is None:
                lbl.configure(text=f"{brand}: —", fg=MUTED)
                continue
            s = products_summary(self.reg, brand, now, self.cfg)
            lbl.configure(text=summary_text(s), fg=STATUS["warning"] if s.get("overdue") else FG)
        self._render_table(keep_view=keep_view)

    def _search_changed(self):
        if self._search_after is not None:
            try:
                self.app.root.after_cancel(self._search_after)
            except Exception:
                pass
        self._search_after = self.app.root.after(PRODUCTS_SEARCH_DELAY_MS, self._render_table)

    def _render_table(self, keep_view=False):
        self._search_after = None
        top, selected = 0.0, None
        if keep_view:  # a background reload: keep where the owner was looking
            try:
                top = self.tree.yview()[0]
                sel = self.tree.selection()
                selected = self._keys.get(sel[0]) if sel else None
            except Exception:
                top, selected = 0.0, None
        self.tree.delete(*self.tree.get_children())
        self._urls, self._keys = {}, {}
        if self.reg is None:
            self.count_label.configure(text="")
            return
        brand = self.brand_var.get()
        rows = products_rows(self.reg, brand, self.search_var.get(), bool(self.overdue_var.get()),
                             products_sort_key(self.sort_var.get()), datetime.now(), self.cfg)
        keys = [key for key, _h, _w in PRODUCTS_TABLE_COLUMNS]
        for r in rows:
            iid = self.tree.insert("", "end", values=tuple(r.get(k, "") for k in keys),
                                   tags=brand_tag(r.get("brand")) + (("overdue",) if r.get("overdue") else ()))
            self._urls[iid] = r.get("url")
            self._keys[iid] = r.get("key")
            if selected is not None and r.get("key") == selected:
                self.tree.selection_set(iid)
        if keep_view and top:
            self.tree.yview_moveto(top)
        total = sum(1 for row in (self.reg.get("products") or {}).values()
                    if isinstance(row, dict) and brand in ("All", row.get("brand")))
        self.count_label.configure(text=products_count_text(len(rows), total))

    def _open_product(self, event):
        url = self._urls.get(self.tree.identify_row(event.y))
        if url:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception as e:
                print(f"could not open {url}: {e}")


register_tab(TAB_PRODUCTS, ProductsTab)


class ProductDBTab(_WidgetHelpers):
    """Product DB (task #437, epic #435): the product database (product_db.sqlite) with the 'Product DB
    progress' card (per brand and total, six bars: codes found, details read, category mapped, sizes mapped,
    ready to push, on Ozon) and one table of every product, with brand / status / category / map-status
    filters and a search. Task #439: the View box switches the table to the 'Mapping worklist' (a second
    Treeview in the same place: the groups of unmapped sizes / categories / colours with their product counts,
    from product_mapping.mapping_worklist, read on the same worker thread). View only: the database is read through product_db.load_view (a mode=ro SQLite
    connection, so the app never blocks or changes a job's writes) on a worker thread and handed back through
    app.post; Refresh (the tab's only button) re-reads it, loads never overlap (self.busy), and it is re-read
    on open and every 15 min keeping the scroll position and selection. The table is ONE Treeview filled in
    chunks (a newer filter cancels an older fill); never one widget per cell. Double-click opens the
    product's page."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        self.busy = False
        self.db = None
        self._urls = {}
        self._keys = {}
        self._search_after = None
        self._fill_gen = 0
        self._bar_pct = {}
        self._worklist_urls = {}
        tk, ttk = self.tk, self.ttk

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_PRODUCT_DB)
        self.refresh_btn = self.button(head, "Refresh", self.refresh)
        self.refresh_btn.pack(side="right")
        self.asof_label = self.label(head, "loading the product database…", 9, MUTED)
        self.asof_label.pack(side="right", padx=(0, 10))

        # the progress card: 3 rows (M&S, H&M, Total) x 6 bars, created once and only re-drawn on a load
        box = tk.Frame(outer, bg=CARD, padx=12, pady=8)
        box.pack(fill="x", pady=(10, 0))
        self.card_title(box, "Product DB progress")
        grid = tk.Frame(box, bg=CARD)
        grid.pack(fill="x")
        for col, (_key, title) in enumerate(PRODUCT_DB_BARS, start=1):
            grid.columnconfigure(col, weight=1, uniform="bar")
            self.label(grid, title, 9, MUTED, True).grid(row=0, column=col, sticky="w", padx=(10, 0))
        self.bar_canvases, self.bar_labels = {}, {}
        for row, (name, color) in enumerate(((MS, BRAND_COLORS[MS]), (HM, BRAND_COLORS[HM]), ("Total", ACCENT)),
                                            start=1):
            self.label(grid, name, 10, color, True).grid(row=row, column=0, sticky="w", pady=(3, 0))
            for col, (key, _title) in enumerate(PRODUCT_DB_BARS, start=1):
                cell = tk.Frame(grid, bg=CARD)
                cell.grid(row=row, column=col, sticky="ew", padx=(10, 0), pady=(3, 0))
                lbl = tk.Label(cell, text="—", bg=CARD, fg=FG, font=(FONT, 9), anchor="w")
                lbl.pack(fill="x")
                canvas = tk.Canvas(cell, height=self.px(7), bg=LINE, highlightthickness=0, bd=0)
                canvas.pack(fill="x")
                canvas.bind("<Configure>", lambda e, k=(name, key), c=color: self._draw_bar(k, c))
                self.bar_canvases[(name, key)] = (canvas, color)
                self.bar_labels[(name, key)] = lbl
        self.progress_note = self.label(box, product_db.PROGRESS_NOTE, 8, MUTED, wraplength=self.px(1100))
        self.progress_note.pack(anchor="w", pady=(6, 0))

        # the Weekly check card (task #442): product_weekly_report.json of the Sunday job, labels made once
        wbox = tk.Frame(outer, bg=CARD, padx=12, pady=6)
        wbox.pack(fill="x", pady=(8, 0))
        self.card_title(wbox, product_weekly_check.CARD_TITLE)
        self.weekly_week = self.label(wbox, "loading…", 9, MUTED)
        self.weekly_week.pack(anchor="w")
        wgrid = tk.Frame(wbox, bg=CARD)
        wgrid.pack(fill="x")
        self.weekly_cells = []
        for r in range(len(product_weekly_check.BRANDS) + 1):
            cells = []
            for c, heading in enumerate(product_weekly_check.CARD_COLUMNS):
                wgrid.columnconfigure(c, weight=1, uniform="weekly")
                lbl = tk.Label(wgrid, text=heading if r == 0 else "", bg=CARD, fg=MUTED if r == 0 else FG,
                               font=(FONT, 9, "bold") if r == 0 or c == 0 else (FONT, 9), anchor="w")
                lbl.grid(row=r, column=c, sticky="w", padx=(0, 10))
                cells.append(lbl)
            self.weekly_cells.append(cells)
        self.weekly_note = self.label(wbox, "", 8, MUTED, wraplength=self.px(1100))
        self.weekly_note.pack(anchor="w", pady=(2, 0))

        filters = tk.Frame(outer, bg=BG)
        filters.pack(fill="x", pady=(8, 0))
        self.brand_var = tk.StringVar(value="All")
        self.status_var = tk.StringVar(value="All")
        self.category_var = tk.StringVar(value="All")
        self.map_var = tk.StringVar(value="All")
        self.search_var = tk.StringVar(value="")
        self.sort_var = tk.StringVar(value=PRODUCT_DB_SORTS[0][0])
        self.filter_boxes = {}
        self.view_var = tk.StringVar(value=PRODUCT_DB_VIEW_PRODUCTS)
        self.label(filters, "View", 9, MUTED).pack(side="left")
        view_box = ttk.Combobox(filters, textvariable=self.view_var, values=list(PRODUCT_DB_VIEWS),
                                state="readonly", width=16)
        view_box.pack(side="left", padx=(4, 10))
        view_box.bind("<<ComboboxSelected>>", lambda e: self._show_view())
        for name, text, var, values, width in (
                ("brand", "Brand", self.brand_var, list(PRODUCT_DB_BRANDS), 5),
                ("status", "Status", self.status_var, ["All"], 13),
                ("category", "Category", self.category_var, ["All"], 16),
                ("map_status", "Map status", self.map_var, ["All"], 9)):
            self.label(filters, text, 9, MUTED).pack(side="left")
            combo = ttk.Combobox(filters, textvariable=var, values=values, state="readonly", width=width)
            combo.pack(side="left", padx=(4, 10))
            combo.bind("<<ComboboxSelected>>", lambda e: (self._render_table(), self._render_worklist()))
            self.filter_boxes[name] = (combo, var)
        self.label(filters, "Search", 9, MUTED).pack(side="left")
        tk.Entry(filters, textvariable=self.search_var, width=20, bg="#3f3f3b", fg=FG, insertbackground=FG,
                 relief="solid", bd=1, font=(FONT, 10)).pack(side="left", padx=(4, 10))
        self.search_var.trace_add("write", lambda *a: self._search_changed())
        self.label(filters, "Sort", 9, MUTED).pack(side="left")
        sort_box = ttk.Combobox(filters, textvariable=self.sort_var, values=[s for s, _ in PRODUCT_DB_SORTS],
                                state="readonly", width=15)
        sort_box.pack(side="left", padx=(4, 10))
        sort_box.bind("<<ComboboxSelected>>", lambda e: self._render_table())
        self.count_label = self.label(filters, "", 9, MUTED)
        self.count_label.pack(side="right")

        table = tk.Frame(outer, bg=BG)
        table.pack(fill="both", expand=True, pady=(6, 0))
        self.tree = ttk.Treeview(table, columns=[c[0] for c in PRODUCT_DB_TABLE_COLUMNS], show="headings",
                                 selectmode="browse", height=4)
        for key, heading, width in PRODUCT_DB_TABLE_COLUMNS:
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=self.px(width), anchor="e" if key == "price" else "w",
                             stretch=key == "name")
        brand_tags(self.tree)
        ysb = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        ysb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._open_product)
        self.table_frame = table

        # the Mapping worklist (task #439): ONE Treeview, shown instead of the product table by the View box
        work = tk.Frame(outer, bg=BG)
        self.worklist_frame = work
        self.worklist_tree = ttk.Treeview(work, columns=[c[0] for c in PRODUCT_DB_WORKLIST_COLUMNS],
                                          show="headings", selectmode="browse", height=4)
        for key, heading, width in PRODUCT_DB_WORKLIST_COLUMNS:
            self.worklist_tree.heading(key, text=heading)
            self.worklist_tree.column(key, width=self.px(width), anchor="e" if key == "products" else "w",
                                      stretch=key in ("labels", "examples"))
        brand_tags(self.worklist_tree)
        wsb = ttk.Scrollbar(work, orient="vertical", command=self.worklist_tree.yview)
        self.worklist_tree.configure(yscrollcommand=wsb.set)
        wsb.pack(side="right", fill="y")
        self.worklist_tree.pack(side="left", fill="both", expand=True)
        self.worklist_tree.bind("<Double-1>", self._open_worklist_example)

        self.msg = self.label(outer, "", 9, MUTED, wraplength=self.px(1100))
        self.msg.pack(anchor="w", pady=(6, 0))
        self.label(outer, f"{PRODUCT_DB_FOOTNOTE} {PRODUCT_DB_HINT}", 8, MUTED,
                   wraplength=self.px(1100)).pack(anchor="w", pady=(2, 0))

        self.app.root.after(PRODUCT_DB_AUTO_FIRST_MS, self._auto_check)

    # ---------- data (worker thread -> app.post -> UI thread) ----------
    def _start(self, keep_view, manual=False):
        """Re-reads the database on a daemon thread unless a load is already running."""
        if self.busy:
            return False
        self.busy = True
        self.refresh_btn.configure(state="disabled")

        def work():  # worker thread: no Tk calls here; local read-only SQLite, never Ozon or a site
            path = product_db.db_path(str(HERE))
            snap = product_db.load_view(path)
            if isinstance(snap, dict):   # task #439: the worklist groups, read-only, [] on any problem
                snap["worklist"] = mapping_worklist(path) if snap.get("status") == "ok" else []
                snap["weekly"] = load_weekly_report(str(HERE))   # task #442: the Weekly check card
            self.app.post(self._loaded, snap, keep_view, manual)
        threading.Thread(target=work, daemon=True).start()
        return True

    def _auto_check(self):
        """On open and every 15 min (UI thread): re-reads the database, keeping the scroll position and
        selection. Skipped while a load is running (the next tick tries again)."""
        try:
            self._start(keep_view=True)
        finally:
            self.app.root.after(PRODUCT_DB_AUTO_EVERY_MS, self._auto_check)

    def refresh(self):
        """Refresh button: read the database again (nothing is rebuilt or synced from here)."""
        if self._start(keep_view=False, manual=True):
            self.asof_label.configure(text=f"reading the product database since {datetime.now():%H:%M}…",
                                      fg=STATUS["running"])

    def _loaded(self, snap, keep_view=False, manual=False):
        try:
            self.db = snap
            self.render(keep_view=keep_view)
            if manual and isinstance(snap, dict) and snap.get("status") == "ok":
                self.msg.configure(text=f"Read again {datetime.now():%H:%M}: {len(snap.get('rows') or []):,} "
                                        f"products.", fg=STATUS["good"])
        except Exception as e:
            print(f"Product DB render failed: {e}")
        finally:
            self.busy = False
            self.refresh_btn.configure(state="normal")

    # ---------- drawing (UI thread only) ----------
    def _draw_bar(self, key, color):
        try:
            canvas, _c = self.bar_canvases[key]
            pct = self._bar_pct.get(key)
            canvas.delete("all")
            if pct:
                width = max(2, int(canvas.winfo_width() * min(100.0, pct) / 100.0))
                canvas.create_rectangle(0, 0, width, canvas.winfo_height() + 1, fill=color, width=0)
        except Exception as e:
            print(f"Product DB render failed: {e}")

    def render(self, keep_view=False):
        text, stale = db_asof(self.db, datetime.now())
        self.asof_label.configure(text=text, fg=STATUS["warning"] if stale else MUTED)
        status = self.db.get("status") if isinstance(self.db, dict) else "missing"
        summary = progress_summary(self.db)
        for (name, key), (_canvas, color) in self.bar_canvases.items():
            entry = summary["total"] if name == "Total" else summary["brands"].get(name) or {}
            bar = entry.get(key) or {}
            self._bar_pct[(name, key)] = bar.get("pct")
            self.bar_labels[(name, key)].configure(text=progress_text(bar))
            self._draw_bar((name, key), color)
        gone = product_db_gone_text(summary)
        self.progress_note.configure(text=product_db.PROGRESS_NOTE + (f" {gone}" if gone else ""))
        self._render_weekly()
        if status == "ok":
            if self.msg.cget("text").startswith((PRODUCT_DB_NO_DB_TEXT, product_db.UNREADABLE_DB_TEXT)):
                self.msg.configure(text="", fg=MUTED)
        elif status == "missing":
            self.msg.configure(text=f"{PRODUCT_DB_NO_DB_TEXT}: tonight's 00:10 new products job builds it "
                                    f"(or run: python product_db.py).", fg=STATUS["warning"])
        else:
            err = (self.db or {}).get("error") if isinstance(self.db, dict) else None
            self.msg.configure(text=product_db.UNREADABLE_DB_TEXT + (f" ({err})" if err else ""),
                               fg=STATUS["critical"])
        options = product_db.filter_options(self.db)
        for name, (combo, var) in self.filter_boxes.items():
            values = options.get(name) or ["All"]
            combo.configure(values=values)
            if var.get() not in values:
                var.set("All")
        self._render_table(keep_view=keep_view)
        self._render_worklist()

    def _render_weekly(self):
        """The Weekly check card from the saved report (task #442): per brand new / reopened / gone / queued for
        re-read / ready now; 'no weekly check yet' without a report; warning colour past 8 days."""
        try:
            card = weekly_report_card(self.db.get("weekly") if isinstance(self.db, dict) else None, datetime.now())
            warn = card.get("empty") or card.get("level") == "warning"
            self.weekly_week.configure(text=card.get("week_text") or "", fg=STATUS["warning"] if warn else MUTED)
            rows = {r["brand"]: r["cells"] for r in card.get("rows") or []}
            for cells, brand in zip(self.weekly_cells[1:], product_weekly_check.BRANDS):
                values = rows.get(brand) or [brand] + ["—"] * (len(cells) - 1)
                for i, (lbl, value) in enumerate(zip(cells, values)):
                    lbl.configure(text=value, fg=BRAND_COLORS.get(brand, FG) if i == 0 else FG)
            note = " · ".join(t for t in (card.get("note"), card.get("top_text")) if t)
            if card.get("empty"):
                note = ("The weekly product check (Sunday 12:00) has not written a report yet "
                        "(owner: python install_product_weekly_task.py once).")
            self.weekly_note.configure(text=note, fg=STATUS["warning"] if card.get("level") == "warning" else MUTED)
        except Exception as e:
            print(f"Product DB render failed: {e}")

    def _worklist_shown(self):
        return self.view_var.get() == PRODUCT_DB_VIEW_WORKLIST

    def _show_view(self):
        """View box: the product table or the Mapping worklist in the same place (both stay filled)."""
        try:
            worklist = self._worklist_shown()
            (self.table_frame if worklist else self.worklist_frame).pack_forget()
            (self.worklist_frame if worklist else self.table_frame).pack(fill="both", expand=True, pady=(6, 0),
                                                                         before=self.msg)
            if not worklist:
                self.msg.configure(text="", fg=MUTED)
            self._render_table(keep_view=True)
            self._render_worklist()
        except Exception as e:
            print(f"Product DB render failed: {e}")

    def _render_worklist(self):
        """Fills the worklist Treeview (a few dozen groups) for the Brand filter; the other filters and the
        search belong to the product table."""
        try:
            self.worklist_tree.delete(*self.worklist_tree.get_children())
            self._worklist_urls = {}
            worklist = self.db.get("worklist") if isinstance(self.db, dict) else None
            rows = product_db_worklist_rows(worklist, self.brand_var.get())
            for cells, url in rows:
                iid = self.worklist_tree.insert("", "end", values=cells, tags=brand_tag(cells[0]))
                self._worklist_urls[iid] = url
            if self._worklist_shown():
                self.count_label.configure(text=product_db_worklist_count(rows))
                if isinstance(self.db, dict) and self.db.get("status") == "ok":
                    self.msg.configure(text=PRODUCT_DB_WORKLIST_HINT if rows else PRODUCT_DB_WORKLIST_EMPTY,
                                       fg=MUTED)
        except Exception as e:
            print(f"Product DB render failed: {e}")

    def _open_worklist_example(self, event):
        url = self._worklist_urls.get(self.worklist_tree.identify_row(event.y))
        if url:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception as e:
                print(f"could not open {url}: {e}")

    def _search_changed(self):
        if self._search_after is not None:
            try:
                self.app.root.after_cancel(self._search_after)
            except Exception:
                pass
        self._search_after = self.app.root.after(PRODUCT_DB_SEARCH_DELAY_MS, self._render_table)

    def _render_table(self, keep_view=False):
        """Filters / sorts in memory (product_db.db_rows), then fills the table in chunks; a newer call
        cancels an older fill through the generation counter."""
        try:
            self._search_after = None
            self._fill_gen += 1
            top, selected = 0.0, None
            if keep_view:  # a background reload: keep where the owner was looking
                try:
                    top = self.tree.yview()[0]
                    sel = self.tree.selection()
                    selected = self._keys.get(sel[0]) if sel else None
                except Exception:
                    top, selected = 0.0, None
            self.tree.delete(*self.tree.get_children())
            self._urls, self._keys = {}, {}
            filters = {name: var.get() for name, (_combo, var) in self.filter_boxes.items()}
            rows = db_rows(self.db, filters, self.search_var.get(), self.sort_var.get())
            total = len((self.db or {}).get("rows") or []) if isinstance(self.db, dict) else 0
            if not total:
                self.count_label.configure(text=PRODUCT_DB_NO_DB_TEXT if not isinstance(self.db, dict)
                                           or self.db.get("status") != "ok" else "")
                return
            if not self._worklist_shown():   # the worklist view shows its own count
                self.count_label.configure(text=product_db_count_text(len(rows), total))
            self._fill(self._fill_gen, rows, 0, top if keep_view else 0.0, selected)
        except Exception as e:
            print(f"Product DB render failed: {e}")

    def _fill(self, gen, rows, start, top, selected):
        try:
            if gen != self._fill_gen:   # a newer filter / load took over
                return
            keys = [key for key, _h, _w in PRODUCT_DB_TABLE_COLUMNS]
            insert = self.tree.insert
            for r in rows[start:start + PRODUCT_DB_INSERT_CHUNK]:
                iid = insert("", "end", values=tuple(r.get(k, "") for k in keys), tags=brand_tag(r.get("brand")))
                self._urls[iid] = r.get("url")
                self._keys[iid] = r.get("key")
                if selected is not None and r.get("key") == selected:
                    self.tree.selection_set(iid)
            start += PRODUCT_DB_INSERT_CHUNK
            if start < len(rows):
                self.app.root.after(1, self._fill, gen, rows, start, top, selected)
            elif top:
                self.tree.yview_moveto(top)
        except Exception as e:
            print(f"Product DB render failed: {e}")

    def _open_product(self, event):
        url = self._urls.get(self.tree.identify_row(event.y))
        if url:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception as e:
                print(f"could not open {url}: {e}")


register_tab(TAB_PRODUCT_DB, ProductDBTab)


# The Russian size rule on the Daily tasks "New products upload" card (owner 2026-12-19; "put new logic in the
# daily tasks and everywhere"). Shown only once the rule is live for new listings: ru_size_rules.NEW_PRODUCTS_LIVE.
RU_SIZE_RULE_NOTE = ("Russian sizes (rule of {date}): each new listing gets the Russian size of its body measurement "
                     "on Ozon's own size chart, per brand and category (the sizes on the Size Charts tab); the old "
                     "one-table rule (XS 42, S 44, M 46 ...) is no longer used.")


def ru_size_rule_note():
    """The note for the new-products card, or "" while new listings still get the old sizes. Never raises."""
    try:
        import ru_size_rules
        if ru_size_rules.NEW_PRODUCTS_LIVE:
            return RU_SIZE_RULE_NOTE.format(date=ru_size_rules.RULES_DATE)
    except Exception:
        pass
    return ""


# --- Price Management (owner 2026-12-15) ------------------------------------------

PRICE_MGMT_BRANDS = ("M&S", "H&M", "Oysho", "Other")    # Oysho: task #462 (priced like H&M)
PRICE_MGMT_STALE_HOURS = 26
# The price rule on the Daily tasks "Price update" card (owner 2026-12-17: "put new logic in the daily tasks and
# everywhere"); daily_price_update.py / elastic_campaign.py hold the numbers (tests keep the text in step).
# The M&S colour check on the Daily tasks "MS stock update" card (owner 2026-12-22, refresh_live_stock.COLOUR_CHECK).
MS_COLOUR_RULE_NOTE = ("Colour check (2026-12-22): each listing is read on its own colour's M&S page; a size M&S shows "
                       "only in another colour counts as 0; a page whose colour data can't be read pushes nothing.")

PRICE_RULE_NOTE = (
    "Price rule (2026-12-17, M&S, H&M and Oysho): first price 4x cost; unsold in stock 7 days -> 3x, 5 more -> 2.7x, 5 more -> 2.5x "
    "(stays).\n"
    "On Elastic Boosting: 2.4x cost, 2.3x after 7 unsold days, 2.2x after 7 more; Ozon's 55% price when lower, "
    "never under 2.2x.\n"
    "Limit (lowest price, for every campaign) = cost / 0.48. Prices are set every day at 05:00.")

PRICE_MGMT_FOOTNOTE = ("Offers (one per size) live on Ozon. The groups follow the 05:00 price job's price plan "
                       "(price_plan.json: how it priced each offer). Ladder days = calendar days in stock without an "
                       "order at that step: 7 at 4x, 5 at 3x, 5 at 2.7x, then 2.5x stays; on Elastic Boosting 2.4x, "
                       "2.3x after 7 days, 2.2x after 7 more. The limit rows count only campaigns other than Elastic "
                       "Boosting: an offer in several counts once, at its lowest campaign price; limit = its min price "
                       "on Ozon (cost / 0.48), \"at\" within $0.01. Refresh reads Ozon (read-only); the 05:00 price "
                       "job refreshes it too.")
PRICE_MGMT_INDENT = "      "


def price_mgmt_cells(row):
    """Display cells for one saved row: label (parts indented), then M&S / H&M / Oysho / Other ('-' = not priced
    by the price job, or a brand an older price_management.json doesn't have). Pure."""
    label = str(row.get("label") or row.get("key") or "")
    out = [(PRICE_MGMT_INDENT + label) if row.get("level") else label]
    for b in PRICE_MGMT_BRANDS:
        v = row.get(b)
        out.append("-" if v is None else (f"{v:,}" if isinstance(v, int) else str(v)))
    return out


def price_mgmt_row_tag(row):
    """Treeview tag of one "Prices today" row: 'alert' (below-limit count), 'warn' (above-limit count), 'group'
    (a group row) or ''. Pure, never raises."""
    try:
        key = row.get("key")
        if key in ("campaign_below_limit", "campaign_above_limit") and any(
                isinstance(row.get(b), int) and row.get(b) > 0 for b in PRICE_MGMT_BRANDS):
            return "alert" if key == "campaign_below_limit" else "warn"
        return "" if row.get("level") else "group"
    except Exception:
        return ""


def price_mgmt_needs_refresh(doc, now=None):
    """True when the saved table should be read again from Ozon: missing, older than 26 h, or not in today's
    row layout (an older price_management.json, or one from before Oysho: no "Oysho" in its live counts, task
    #462). Pure, never raises."""
    try:
        if not isinstance(doc, dict) or price_mgmt_asof(doc, now)[1]:
            return True
        if "Oysho" not in (doc.get("live") or {}):
            return True
        import price_management
        keys = [r.get("key") for r in doc.get("rows") or [] if isinstance(r, dict)]
        return keys != [k for k, _, _ in price_management.ROWS]
    except Exception:
        return True


def price_mgmt_summary(doc):
    """The line under "Prices today". Pure, never raises."""
    try:
        live = doc.get("live") or {}
        by = {r.get("key"): r for r in doc.get("rows") or [] if isinstance(r, dict)}

        def n(key):
            r = by.get(key) or {}
            return sum(r.get(b) for b in price_management.LADDER_BRANDS if isinstance(r.get(b), int))

        import price_management
        parts = ["Live offers: " + " · ".join(f"{b} {int(live.get(b) or 0):,}" for b in PRICE_MGMT_BRANDS)]
        if "ladder" in by:
            parts += [f"priced by the ladder {n('ladder'):,}", f"on an Elastic Boosting price {n('elastic'):,}",
                      f"not priced {n('not_priced'):,}"]
        if "in_other_campaign" in doc:
            parts.append(f"in another campaign {int(doc.get('in_other_campaign') or 0):,}")
        if doc.get("campaign_no_limit"):
            parts.append(f"{int(doc['campaign_no_limit']):,} with no limit on Ozon")
        return " · ".join(parts)
    except Exception:
        return ""


def price_mgmt_plan_note(doc, today=None):
    """(text, warn) naming the price plan the first table follows; warn when it isn't today's. Pure."""
    try:
        if not isinstance(doc, dict) or "plan_date" not in doc:
            return "", False
        plan = doc.get("plan_date")
        today = today or _date.today().isoformat()
        if not plan:
            return "no price plan saved yet (price_plan.json): groups from the ladder state", True
        if plan != today:
            return f"priced by the price job of {plan} (not today)", True
        return f"priced by today's price job ({plan})", False
    except Exception:
        return "", False


PRICE_MGMT_CAMPAIGN_FOOTNOTE = (
    "Campaigns: offers live on Ozon. Elastic Boosting \"in\" is split by how the last 05:00 price job priced the "
    "offer (2.4x / 2.3x / 2.2x step price, Ozon's 55% price, 2.2x above it, its ladder price, or an earlier price "
    "it kept), then by the boost Ozon gives now; \"not in\" "
    "has one reason per offer, the first that applies. Other campaigns: in it, or offered by Ozon and not in.")


def price_mgmt_campaign_cells(row):
    """Display cells for one campaign summary row: label (parts indented), then M&S / H&M / Oysho / Other. Pure."""
    label = str(row.get("label") or row.get("key") or "")
    out = [("      " + label) if row.get("level") else label]
    for b in PRICE_MGMT_BRANDS:
        v = row.get(b)
        out.append(f"{v:,}" if isinstance(v, int) else "-" if v is None else str(v))
    return out


def price_mgmt_campaign_note(doc, today=None):
    """One line under the campaign table: the price plan's date (flagged when not today) and the offers Ozon is
    reviewing (quarantine). '' without an Elastic Boosting summary. Pure, never raises."""
    el = (doc or {}).get("elastic") if isinstance(doc, dict) else None
    if not isinstance(el, dict):
        return ""
    today = today or _date.today().isoformat()
    plan = el.get("plan_date")
    parts = [f"Elastic Boosting {el.get('id')}"]
    if not plan:
        parts.append("no price plan saved yet (price_plan.json): \"in\" counts as kept, \"not in\" by Ozon only")
    elif plan != today:
        parts.append(f"priced by the price job of {plan} (not today)")
    else:
        parts.append(f"priced by today's price job ({plan})")
    try:
        q = int(el.get("quarantined") or 0)
    except (TypeError, ValueError):
        q = 0
    if q:
        parts.append(f"{q:,} in it under Ozon's price review (quarantine)")
    return " · ".join(parts)


def price_mgmt_asof(doc, now=None):
    """(text, stale) for the header. Pure, never raises."""
    built = parse_iso((doc or {}).get("built_at")) if isinstance(doc, dict) else None
    if built is None:
        return "no data yet: click Refresh", True
    now = now or datetime.now()
    if built.tzinfo is not None:
        built = built.astimezone().replace(tzinfo=None)
    stale = (now - built).total_seconds() > PRICE_MGMT_STALE_HOURS * 3600
    return f"data as of {built:%Y-%m-%d %H:%M}" + (" (older than 26h)" if stale else ""), stale


PRICE_MGMT_TAB_FOOTNOTE = (
    "Offers (one per size) live on Ozon. \"Products not in campaigns\": one reason per offer, the first that "
    "applies, then per other active campaign the offers Ozon offered that are not in it. Elastic Boosting \"in\" "
    "is split by how the last 05:00 price job priced the offer and by the boost Ozon gives now. Refresh reads Ozon "
    "(read-only); the 05:00 price job refreshes it too.")
NO_CAMPAIGN_DATA = "No campaign summary yet: click Refresh."


def not_in_campaign_rows(doc):
    """'Products not in campaigns' rows (price_management.not_in_campaign_rows). Pure, never raises."""
    try:
        import price_management
        return price_management.not_in_campaign_rows(doc)
    except Exception:
        return []


def elastic_summary_rows(doc):
    """The short 'Elastic Boosting' rows (price_management.elastic_summary_rows). Pure, never raises."""
    try:
        import price_management
        return price_management.elastic_summary_rows(doc)
    except Exception:
        return []


def other_campaign_in_rows(doc):
    """Other campaigns' 'in the campaign' rows. Pure, never raises."""
    try:
        import price_management
        return price_management.other_campaign_in_rows(doc)
    except Exception:
        return []


def price_mgmt_line(doc, today=None):
    """The one short line under the tables: live offers per brand, then the price plan's date / quarantine
    (price_mgmt_campaign_note). Pure, never raises."""
    try:
        live = (doc or {}).get("live") or {}
        parts = ["Live offers: " + " · ".join(f"{b} {int(live.get(b) or 0):,}" for b in PRICE_MGMT_BRANDS)]
        note = price_mgmt_campaign_note(doc, today)
        if note:
            parts.append(note)
        camps = (doc or {}).get("campaigns") or []
        if camps:
            parts.append(f"{len(camps)} active campaign(s)")
        return " · ".join(parts)
    except Exception:
        return ""


class PriceManagementTab(_WidgetHelpers):
    """Price Management (owner 2026-12-15; task #430): "Products not in campaigns" (Elastic Boosting's reasons,
    other campaigns' "offered, not in"), then a short Elastic Boosting summary, per brand, from
    price_management.json's campaign_rows. Refresh runs price_management.py (read-only toward
    Ozon) on a worker thread; on open the saved table is drawn and, when missing, older than 26 h or in an older
    layout, refreshed once. The body scrolls when the window is short (same pattern as the Overview)."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        self.busy = False
        self._auto_done = False
        tk, ttk = self.tk, self.ttk
        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_PRICE_MANAGEMENT)
        self.refresh_btn = self.button(head, "Refresh", self.refresh)
        self.refresh_btn.pack(side="right")
        self.asof_label = self.label(head, "", 9, MUTED)
        self.asof_label.pack(side="right", padx=(0, 10))
        self.msg = self.label(outer, "", 9, MUTED, wraplength=self.px(1100))
        self.msg.pack(anchor="w", pady=(2, 0))

        # scrollable body: the scrollbar only shows when the tables don't fit (e.g. 980x640)
        wrap = tk.Frame(outer, bg=BG)
        wrap.pack(fill="both", expand=True)
        self.body_canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        self.body_scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.body_canvas.yview)
        self.body_canvas.configure(yscrollcommand=self.body_scroll.set)
        self.body_canvas.pack(side="left", fill="both", expand=True)
        body = self.body = tk.Frame(self.body_canvas, bg=BG)
        self._body_win = self.body_canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: self._update_body_scroll())
        self.body_canvas.bind("<Configure>", self._on_body_canvas_configure)

        # task #430: "Products not in campaigns" first, then a short Elastic Boosting summary (the price rule and
        # "Prices today" left the tab; the rule stays on the Daily tasks "Price update" card)
        self.card_title(body, "Products not in campaigns", size=11, pady=(10, 0))
        self.ntree = self._table(body, "Reason", 8)
        self.card_title(body, "Elastic Boosting", size=11, pady=(10, 0))
        self.etree = self._table(body, "Campaign", 6)
        self.summary = self.label(body, "", 9, MUTED, wraplength=self.px(1100))
        self.summary.pack(anchor="w", pady=(6, 0))
        self.label(body, PRICE_MGMT_TAB_FOOTNOTE, 8, MUTED, wraplength=self.px(1100)).pack(anchor="w", pady=(6, 6))

        # the mouse wheel scrolls the body while the pointer is anywhere over it
        for w in (self.body_canvas, body, self.ntree, self.etree):
            w.bind("<Enter>", self._wheel_on, add="+")
            w.bind("<Leave>", self._wheel_off, add="+")
        self.app.root.after(DAILY_FIRST_REFRESH_MS, self._first_load)

    def _table(self, body, first, height):
        tree = self.ttk.Treeview(body, columns=("step",) + PRICE_MGMT_BRANDS, show="headings",
                                 selectmode="none", height=height)
        tree.heading("step", text=first, anchor="w")
        tree.column("step", width=self.px(470), anchor="w", stretch=False)
        for b in PRICE_MGMT_BRANDS:
            tree.heading(b, text=b, anchor="e")
            tree.column(b, width=self.px(130), anchor="e", stretch=False)
        tree.tag_configure("group", font=(FONT, 9, "bold"), background="#2c2f36")
        tree.pack(anchor="w", pady=(4, 0))
        return tree

    # ---------- scrolling (the Overview's pattern) ----------
    def _on_body_canvas_configure(self, event):
        try:
            self.body_canvas.itemconfigure(self._body_win, width=event.width)
        except Exception:
            pass
        self._update_body_scroll()

    def _body_overflows(self):
        try:
            return self.body.winfo_reqheight() > self.body_canvas.winfo_height() > 1
        except Exception:
            return False

    def _update_body_scroll(self):
        try:
            self.body_canvas.configure(scrollregion=(0, 0, self.body.winfo_reqwidth(),
                                                     self.body.winfo_reqheight()))
            shown = self.body_scroll.winfo_manager() == "pack"
            if self._body_overflows() and not shown:
                self.body_scroll.pack(side="right", fill="y", before=self.body_canvas)
            elif not self._body_overflows() and shown:
                self.body_scroll.pack_forget()
                self.body_canvas.yview_moveto(0)
        except Exception:
            pass

    def _wheel_on(self, event=None):
        try:
            self.body_canvas.bind_all("<MouseWheel>", self._on_wheel)
        except Exception:
            pass

    def _wheel_off(self, event=None):
        """Unbind only when the pointer really left the body (not when it moved onto a table or label in it)."""
        try:
            x, y = self.body_canvas.winfo_pointerxy()
            w = self.body_canvas.winfo_containing(x, y)
            if w is not None and str(w).startswith(str(self.body_canvas)):
                return
            self.body_canvas.unbind_all("<MouseWheel>")
        except Exception:
            pass

    def _on_wheel(self, event):
        if not self._body_overflows():
            return
        try:
            self.body_canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")
        except Exception:
            pass

    # ---------- data ----------
    def _load(self):
        import price_management
        return price_management.load(str(HERE / "price_management.json"))

    def _first_load(self):
        doc = self._load()
        self.render(doc)
        if not self._auto_done and price_mgmt_needs_refresh(doc):
            self._auto_done = True
            self.refresh(auto=True)

    def render(self, doc):
        for tree in (self.ntree, self.etree):
            tree.delete(*tree.get_children())
        text, stale = price_mgmt_asof(doc)
        old_layout = bool(doc) and not stale and price_mgmt_needs_refresh(doc)
        if old_layout:
            text += " (older table layout: click Refresh)"
        self.asof_label.configure(text=text, fg=STATUS["warning"] if stale or old_layout else MUTED)
        if not doc:
            self.summary.configure(text="")
            self._update_body_scroll()
            return
        for tree, rows in ((self.ntree, not_in_campaign_rows(doc)),
                           (self.etree, elastic_summary_rows(doc) + other_campaign_in_rows(doc))):
            if not rows:
                rows = [{"label": NO_CAMPAIGN_DATA, "level": 0}]
            tree.configure(height=max(1, len(rows)))
            for row in rows:
                tree.insert("", "end", values=price_mgmt_campaign_cells(row),
                            tags=() if row.get("level") else ("group",))
        self.summary.configure(text=price_mgmt_line(doc))
        self._update_body_scroll()

    def refresh(self, auto=False):
        if self.busy:
            return False
        self.busy = True
        self.refresh_btn.configure(state="disabled")
        self.msg.configure(text=f"Reading Ozon (prices, campaigns) since {datetime.now():%H:%M}… (a few minutes)",
                           fg=MUTED)

        def work():  # worker thread: no Tk calls here
            rc, out = run_script("price_management")
            self.app.post(self._done, rc, out)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _done(self, rc, out):
        self.busy = False
        self.refresh_btn.configure(state="normal")
        if rc == 0:
            self.msg.configure(text=f"Refreshed {datetime.now():%H:%M}.", fg=MUTED)
        else:
            self.msg.configure(text=f"Refresh failed: {tail(out)}", fg=STATUS["critical"])
        self.render(self._load())


register_tab(TAB_PRICE_MANAGEMENT, PriceManagementTab)


# --- Size Charts (owner 2026-12-18) ------------------------------------------------
# "i want this size chart as jpeg for every category for ms and hm seperately ... make it russian. first put
# them in UI w translations next to photo and i will give go to add to products". size_guides.py builds the
# JPEGs and size_guides/size_guides.json; this tab only shows them. Nothing here talks to Ozon.

SIZE_CHART_COLUMNS = (("brand", "Brand", 46), ("gender", "Gender", 60), ("category", "Category", 112),
                      ("offers", "Live offers", 72), ("status", "Status", 74))
SIZE_CHART_GENDERS = {"women": "Women", "men": "Men"}
SIZE_CHART_STATUS = {"awaiting_go": "waiting", "approved": "approved", "pushed": "on Ozon"}
SIZE_CHART_NOTE = ("Nothing has been sent to Ozon. These charts wait for your go: then each one is added as the "
                   "last photo of the live products of its brand, gender and category. The Russian sizes shown "
                   "are the size rules you approved on 19 Dec 2026; each product's own Russian size changes to "
                   "them in the same edit that adds its chart.")
SIZE_CHART_FOOTNOTE = ("Built by python size_guides.py (reads Ozon and H&M's size guide read-only, M&S from "
                       "marksandspencer.com.tr/size-chart). Reload reads the saved charts again. Double-click the "
                       "photo to open the full JPEG.")
SIZE_CHART_IMAGE = (1200, 1600)


def size_chart_rows(manifest):
    """Manifest -> table rows, M&S then H&M, women then men, by category. Pure, never raises."""
    try:
        charts = (manifest or {}).get("charts") or {}
        rows = []
        for key, e in charts.items():
            if not isinstance(e, dict):
                continue
            rows.append({"key": key, "brand": e.get("brand") or "", "gender": SIZE_CHART_GENDERS.get(
                e.get("gender"), e.get("gender") or ""), "category": e.get("category") or "",
                "offers": f"{int(e.get('live_offers') or 0):,}",
                "status": SIZE_CHART_STATUS.get(e.get("status"), e.get("status") or "")})
        order = {"M&S": 0, "H&M": 1}
        rows.sort(key=lambda r: (order.get(r["brand"], 2), r["gender"] != "Women", r["category"]))
        return rows
    except Exception:
        return []


def size_chart_summary(manifest):
    """-> (summary line, problem line or ""). Pure, never raises."""
    try:
        charts = [e for e in ((manifest or {}).get("charts") or {}).values() if isinstance(e, dict)]
        if not charts:
            return "No size charts yet: run python size_guides.py.", ""
        from collections import Counter
        by = Counter(e.get("brand") for e in charts)
        offers = sum(int(e.get("live_offers") or 0) for e in charts)
        waiting = sum(1 for e in charts if e.get("status") == "awaiting_go")
        built = (manifest.get("built_at") or "")[:16].replace("T", " ")
        line = (f"{len(charts)} charts (M&S {by.get('M&S', 0)}, H&M {by.get('H&M', 0)}) for {offers:,} live offers"
                f" · {waiting} awaiting your go · built {built or '?'}")
        problems = manifest.get("problems") or []
        missing = manifest.get("untranslated") or []
        extra = []
        if problems:
            extra.append(f"{len(problems)} problem(s): " + "; ".join(str(p) for p in problems[:3])
                         + (" …" if len(problems) > 3 else ""))
        if missing:
            extra.append(f"{len(missing)} text(s) without a Russian translation (their charts not drawn)")
        return line, " · ".join(extra)
    except Exception as e:
        return f"Size charts could not be read: {e}", ""


def size_chart_pairs(entry):
    """The Turkish -> Russian pairs shown next to the photo, the title first. Pure, never raises."""
    try:
        pairs = []
        if entry.get("headline_tr") or entry.get("title_ru"):
            pairs.append((entry.get("headline_tr") or "(category)", entry.get("title_ru") or ""))
        for p in entry.get("translations") or []:
            if isinstance(p, (list, tuple)) and len(p) == 2:
                pairs.append((str(p[0]), str(p[1])))
        return pairs
    except Exception:
        return []


def size_chart_ru_line(entry):
    """The chart's Russian sizes as one line, "XS → 42 · S → 44 · ...", or "" when it has none (an older
    manifest). Pure, never raises."""
    try:
        pairs = [p for p in entry.get("ru_sizes") or [] if isinstance(p, (list, tuple)) and len(p) == 2 and p[1]]
        return " · ".join(f"{src} → {str(ru).replace('.', ',')}" for src, ru in pairs)
    except Exception:
        return ""


def size_chart_fit(box_w, box_h, img=SIZE_CHART_IMAGE):
    """The largest (w, h) of the image's shape inside the box, at least 60 x 80. Pure."""
    iw, ih = img
    s = min(max(box_w, 1) / iw, max(box_h, 1) / ih)
    return max(60, int(iw * s)), max(80, int(ih * s))


def size_chart_load():
    """Worker thread: the manifest (local file only)."""
    import size_guides
    return size_guides.load_manifest(size_guides.MANIFEST), str(size_guides.OUT_DIR)


class SizeChartsTab(_WidgetHelpers):
    """Size Charts (owner 2026-12-18): every chart size_guides.py drew (one per brand x gender x category with live
    offers), its JPEG and the Turkish -> Russian texts next to it. View only: Reload reads the manifest again on a
    worker thread; nothing is sent to Ozon (that waits for the owner's go)."""

    def __init__(self, app, parent):
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.dpi = app.dpi
        self.busy = False
        self.manifest = None
        self.out_dir = None
        self.current = None
        self._photo = None
        self._resize_after = None
        tk, ttk = self.tk, self.ttk

        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        self.tab_title(head, TAB_SIZE_CHARTS)
        self.reload_btn = self.button(head, "Reload", self.reload)
        self.reload_btn.pack(side="right")
        self.summary = self.label(outer, "loading the size charts…", 10, FG, wraplength=self.px(1100))
        self.summary.pack(anchor="w", pady=(8, 0))
        self.problems = self.label(outer, "", 9, STATUS["warning"], wraplength=self.px(1100))
        note = self.label(outer, SIZE_CHART_NOTE, 10, STATUS["warning"], bold=True, wraplength=self.px(1100))
        note.pack(anchor="w", pady=(4, 0))

        body = tk.Frame(outer, bg=BG)
        body.pack(fill="both", expand=True, pady=(8, 0))
        body.columnconfigure(1, weight=3)
        body.columnconfigure(2, weight=2)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsw")
        self.tree = ttk.Treeview(left, columns=[c[0] for c in SIZE_CHART_COLUMNS], show="headings",
                                 selectmode="browse")
        for key, heading, width in SIZE_CHART_COLUMNS:
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=self.px(width), anchor="e" if key == "offers" else "w", stretch=False)
        brand_tags(self.tree)
        ysb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        ysb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="y", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_selected())

        self.img_box = tk.Frame(body, bg=CARD)
        self.img_box.grid(row=0, column=1, sticky="nsew", padx=(10, 10))
        self.img_label = tk.Label(self.img_box, bg=CARD, fg=MUTED, text="", font=(FONT, 10), cursor="hand2")
        self.img_label.pack(fill="both", expand=True)
        self.img_label.bind("<Double-1>", lambda e: self._open_image())
        self.img_box.bind("<Configure>", lambda e: self._resized())
        self.file_label = self.label(self.img_box, "", 8, MUTED)
        self.file_label.pack(anchor="w", padx=6, pady=(0, 4))

        right = tk.Frame(body, bg=CARD, padx=10, pady=8)
        right.grid(row=0, column=2, sticky="nsew")
        self.card_title(right, "Turkish → Russian (every text on the photo)")
        text_box = tk.Frame(right, bg=CARD)
        text_box.pack(fill="both", expand=True)
        self.text = tk.Text(text_box, bg=CARD, fg=FG, relief="flat", wrap="word", font=(FONT, 10), width=30,
                            height=10, padx=4, pady=4, highlightthickness=0, cursor="arrow")
        tsb = ttk.Scrollbar(text_box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("tr", foreground=MUTED, font=(FONT, 9))
        self.text.tag_configure("ru", foreground=FG, font=(FONT, 10, "bold"))
        self.text.tag_configure("meta", foreground=ACCENT, font=(FONT, 9))
        self.text.configure(state="disabled")

        self.msg = self.label(outer, "", 9, MUTED, wraplength=self.px(1100))
        self.msg.pack(anchor="w", pady=(6, 0))
        foot = self.label(outer, SIZE_CHART_FOOTNOTE, 8, MUTED, wraplength=self.px(1100))
        foot.pack(anchor="w", pady=(2, 0))
        wrapped = (self.summary, self.problems, note, self.msg, foot)
        outer.bind("<Configure>", lambda e: [w.configure(wraplength=max(200, e.width - 20)) for w in wrapped])
        self.app.root.after(100, self.reload)

    # ---------- data (worker thread -> app.post -> UI thread) ----------
    def reload(self):
        if self.busy:
            return
        self.busy = True
        self.reload_btn.configure(state="disabled")

        def work():  # worker thread: no Tk calls here
            try:
                manifest, out_dir = size_chart_load()
                self.app.post(self._loaded, manifest, out_dir, None)
            except Exception as e:
                self.app.post(self._loaded, None, None, f"{type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, manifest, out_dir, error):
        try:
            self.manifest, self.out_dir = manifest, out_dir
            if error:
                self.msg.configure(text=f"Size charts not read: {error}", fg=STATUS["critical"])
            line, extra = size_chart_summary(manifest)
            self.summary.configure(text=line)
            self.problems.configure(text=extra)
            if extra:
                self.problems.pack(anchor="w", after=self.summary)
            else:
                self.problems.pack_forget()
            keep = self.current
            self.tree.delete(*self.tree.get_children())
            first = None
            for r in size_chart_rows(manifest):
                iid = self.tree.insert("", "end", iid=r["key"],
                                       values=tuple(r[k] for k, _h, _w in SIZE_CHART_COLUMNS),
                                       tags=brand_tag(r["brand"]))
                first = first or iid
            pick = keep if keep and self.tree.exists(keep) else first
            if pick:
                self.tree.selection_set(pick)
                self.tree.see(pick)
            else:
                self._show(None)
        except Exception as e:
            print(f"Size charts render failed: {e}")
        finally:
            self.busy = False
            self.reload_btn.configure(state="normal")

    # ---------- drawing (UI thread only) ----------
    def _entry(self, key):
        return ((self.manifest or {}).get("charts") or {}).get(key) if key else None

    def _show_selected(self):
        sel = self.tree.selection()
        self._show(sel[0] if sel else None)

    def _image_path(self, entry):
        if not entry or not self.out_dir or not entry.get("file"):
            return None
        return Path(self.out_dir) / entry["file"]

    def _show(self, key):
        self.current = key
        entry = self._entry(key)
        self._draw_image()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if entry:
            self.text.insert("end", f"{entry.get('brand')} · {SIZE_CHART_GENDERS.get(entry.get('gender'), '')} · "
                                    f"{entry.get('category')} · {int(entry.get('live_offers') or 0):,} live offers\n",
                             "meta")
            if entry.get("source"):
                self.text.insert("end", f"source: {entry['source']}\n", "meta")
            ru_line = size_chart_ru_line(entry)
            if ru_line:
                self.text.insert("end", "\nRussian size (Российский размер), as on our Ozon listings\n", "tr")
                self.text.insert("end", ru_line + "\n", "ru")
            self.text.insert("end", "\n")
            for tr, ru in size_chart_pairs(entry):
                self.text.insert("end", tr + "\n", "tr")
                self.text.insert("end", ru + "\n\n", "ru")
        self.text.configure(state="disabled")

    def _resized(self):
        if self._resize_after is not None:
            try:
                self.app.root.after_cancel(self._resize_after)
            except Exception:
                pass
        self._resize_after = self.app.root.after(150, self._draw_image)

    def _draw_image(self):
        self._resize_after = None
        path = self._image_path(self._entry(self.current))
        if not path or not path.is_file():
            self._photo = None
            self.img_label.configure(image="", text="no image" if self.current else "")
            self.file_label.configure(text="")
            return
        try:
            from PIL import Image, ImageTk
            w = self.img_box.winfo_width() - 8
            h = self.img_box.winfo_height() - self.file_label.winfo_reqheight() - 12
            with Image.open(path) as im:
                size = size_chart_fit(w, h, im.size)
                self._photo = ImageTk.PhotoImage(im.convert("RGB").resize(size, Image.LANCZOS))
            self.img_label.configure(image=self._photo, text="")
            self.file_label.configure(text=f"{path.name} · double-click to open the full size")
        except Exception as e:
            self._photo = None
            self.img_label.configure(image="", text=f"image not shown: {e}")

    def _open_image(self):
        path = self._image_path(self._entry(self.current))
        if path and path.is_file():
            try:
                os.startfile(str(path))
            except Exception as e:
                print(f"could not open {path}: {e}")


register_tab(TAB_SIZE_CHARTS, SizeChartsTab)


class OzonSalesApp(_WidgetHelpers):
    """The window: one ttk.Notebook with a tab per TAB_BUILDERS entry. Owns
    the single worker-thread -> UI-thread queue; tabs hand results back via
    app.post and never touch Tk from a thread."""

    def __init__(self):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self._results = queue.Queue()  # worker threads -> UI thread
        self.tabs = {}

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self._set_icon()
        self.root.configure(bg=BG)
        self.dpi = max(1.0, self.root.winfo_fpixels("1i") / 96.0)  # DPI-aware: scale pixel sizes
        self.root.geometry(f"{self.px(1180)}x{self.px(780)}")
        self.root.minsize(self.px(980), self.px(640))
        self._style()

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)
        frames = {}
        for name, builder in TAB_BUILDERS.items():
            frame = tk.Frame(self.notebook, bg=BG, padx=16, pady=12)
            self.notebook.add(frame, text=name)
            frames[name] = frame
            try:
                self.tabs[name] = builder(self, frame)
            except Exception as e:
                import traceback
                print(f"Tab {name!r} failed to build: {e}\n{traceback.format_exc()}")
                for w in frame.winfo_children():
                    w.destroy()
                self.label(frame, f"{name} could not be loaded: {e}", 10, STATUS["critical"],
                           wraplength=self.px(900)).pack(anchor="w")
                self.tabs[name] = None
        if DEFAULT_TAB in frames:
            self.notebook.select(frames[DEFAULT_TAB])

        self.root.after(POLL_MS, self._drain_results)

    # ---------- thread hand-off ----------
    def post(self, fn, *args):
        """Called from worker threads: queue fn(*args) for the UI thread
        (tkinter itself must only be touched from the UI thread)."""
        self._results.put((fn, args))

    def _drain_results(self):
        try:
            while True:
                fn, args = self._results.get_nowait()
                try:
                    fn(*args)
                except Exception as e:
                    print(f"UI update failed: {e}")
        except queue.Empty:
            pass
        self.root.after(POLL_MS, self._drain_results)

    def _style(self):
        s = self.ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=FG,
                    bordercolor=LINE, rowheight=self.px(24), font=(FONT, 9))
        s.configure("Treeview.Heading", background=OZON_BLUE, foreground=ON_ACCENT, font=(FONT, 9, "bold"),
                    bordercolor=LINE, lightcolor=OZON_BLUE, darkcolor=OZON_BLUE, relief="flat")
        s.map("Treeview", background=[("selected", "#3a4a66")], foreground=[("selected", FG)])
        s.map("Treeview.Heading", background=[("active", ACCENT_ACTIVE)], foreground=[("active", ON_ACCENT)])
        s.configure("TCombobox", fieldbackground=CARD, background=LINE, foreground=FG, arrowcolor=FG)
        s.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", FG)],
              selectbackground=[("readonly", CARD)], selectforeground=[("readonly", FG)],
              background=[("readonly", LINE)])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        s.configure("Vertical.TScrollbar", background=LINE, troughcolor=BG, arrowcolor=FG, bordercolor=BG)
        s.configure("Horizontal.TScrollbar", background=LINE, troughcolor=BG, arrowcolor=FG, bordercolor=BG)
        s.configure("TNotebook", background=BG, bordercolor=LINE, tabmargins=(0, 4, 0, 0))
        s.configure("TNotebook.Tab", background=LINE, foreground=FG, bordercolor=LINE,
                    lightcolor=LINE, padding=(self.px(14), self.px(5)), font=(FONT, 9))
        s.map("TNotebook.Tab", background=[("selected", OZON_BLUE), ("active", "#4a4a46")],
              foreground=[("selected", ON_ACCENT)], lightcolor=[("selected", OZON_BLUE)],
              font=[("selected", (FONT, 9, "bold"))])

    def _set_icon(self):
        """Ozon favicon for the title bar, taskbar and every Toplevel (e.g. the
        'Add a new website' dialog). A missing or broken file just keeps Tk's
        default icon; it never stops the window opening."""
        self._icon_img = None
        try:
            if sys.platform == "win32" and APP_ICON_ICO.is_file():
                self.root.iconbitmap(default=str(APP_ICON_ICO))  # default= also covers Toplevels
        except Exception as e:
            print(f"App icon not set from {APP_ICON_ICO.name}: {e}")
        try:
            if APP_ICON_PNG.is_file():
                self._icon_img = self.tk.PhotoImage(file=str(APP_ICON_PNG))
                self.root.iconphoto(True, self._icon_img)  # keep the reference on self
        except Exception as e:
            self._icon_img = None
            print(f"App icon not set from {APP_ICON_PNG.name}: {e}")

    def run(self):
        self.root.mainloop()


PlannerApp = OzonSalesApp  # backward-compatible alias


def main():
    try:  # crisp text on scaled displays
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:  # own taskbar identity, so the button shows the Ozon icon instead of pythonw's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
    os.chdir(HERE)
    OzonSalesApp().run()


if __name__ == "__main__":
    main()
