"""Offline tests for the plan from the product database (task #440, epic #435 phase 5): product_db.plan_rows /
usable_for_plan / load_plan over tmp databases, product_rules.db_candidates / db_plan (shares by priority, H&M
limit, price limits, reserve, waiting counts, a category running out, the plan's rules), the tab's text helpers
and its fallback to the site-list plan, and the new-products-db-plan health check. No Tk window, no network;
conftest points product_db.DB_PATH at a tmp file."""
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import daily_plan
import health_db_plan_check as hc
import planner_ui as ui
import product_db as pdb
import product_rules as pr

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 20, 11, 0, 0)
SYNCED = "2026-12-20T00:41:00"
READ = "2026-12-19T10:00:00"


def prod(brand, key, status="ready", label="Dress", sizes=3, price=1000.0, name="Pamuklu Elbise"):
    row = dict.fromkeys(pdb.ALL_COLS)
    ready = status == "ready"
    row.update(brand=brand, product_key=key, code=key, name=name, category=label, label=label,
               department="Women", status=status, price_try=price, url=f"https://shop.example/p/{key}",
               supported=0 if status == "not_supported" else 1, on_ozon=1 if status == "on_ozon" else 0,
               details_read_at=READ if status in ("ready", "needs_mapping") else None,
               category_map_status="ok" if ready else None, colour_map_status="ok" if ready else None,
               size_map_status="ok" if ready else None,
               size_map_detail=json.dumps({"mapped": [f"S{i}" for i in range(sizes)], "unmapped": []})
               if ready else None)
    return row


def make_db(rows, path=None, synced=SYNCED, details=()):
    path = path or pdb.db_path()
    conn = pdb.connect(path)
    assert pdb.migrate(conn) is None
    conn.execute("BEGIN")
    conn.executemany(f"INSERT INTO products ({', '.join(pdb.ALL_COLS)}) VALUES ({', '.join('?' * len(pdb.ALL_COLS))})",
                     [tuple(r[c] for c in pdb.ALL_COLS) for r in rows])
    for brand, key, price, sale in details:
        conn.execute("INSERT INTO product_details (brand, product_key, read_at, result, price, sale_price) "
                     "VALUES (?, ?, ?, 'ok', ?, ?)", (brand, key, READ, price, sale))
    if synced:
        conn.execute("INSERT INTO meta (key, value) VALUES ('last_sync_at', ?)", (synced,))
    conn.execute("COMMIT")
    conn.close()
    return path


def rules(daily=100, hm=None, **priorities):
    r = pr.default_rules()
    r.update(daily_offers=daily, hm_daily_offers=hm, min_sale_usd=0, max_sale_usd=0,
             priorities=dict(priorities))
    return r


def row(brand, label, n, offers=3, status="ready", cost=1000.0):
    return [{"brand": brand, "label": label, "key": f"{brand}/{label}", "status": status,
             "offers": offers if status == "ready" else 0, "cost_try": cost, "name": f"{label} {i}",
             "url": f"https://x/{brand}/{label}/{i}", "article": f"{label}{i}", "product_key": f"{brand}-{label}-{i}"}
            for i in range(n)]


# --- product_db: plan_rows / usable_for_plan / load_plan ------------------------------------------------------

def test_plan_rows_gives_ready_and_waiting_products_with_offers_and_cost():
    path = make_db([prod("M&S", "1001", sizes=4, price=900.0), prod("M&S", "1002", "needs_details"),
                    prod("H&M", "1234567001", "needs_mapping", label="Men T-Shirt"),
                    prod("H&M", "1234567002", sizes=2, price=500.0),
                    prod("M&S", "1003", "on_ozon"), prod("M&S", "1004", "not_supported"), prod("M&S", "1005", "gone")],
                   details=[("M&S", "1001", 1200.0, None), ("H&M", "1234567002", 800.0, 600.0)])
    rows = pdb.plan_rows(path)
    assert [(r["brand"], r["product_key"], r["status"]) for r in rows] == [
        ("M&S", "1001", "ready"), ("M&S", "1002", "needs_details"), ("H&M", "1234567001", "needs_mapping"),
        ("H&M", "1234567002", "ready")]
    by = {r["product_key"]: r for r in rows}
    assert by["1001"]["offers"] == 4 and by["1001"]["cost_try"] == 1200.0     # the page's price wins over the list's
    assert by["1234567002"]["offers"] == 2 and by["1234567002"]["cost_try"] == 600.0   # H&M: the sale price
    assert by["1002"]["offers"] == 0 and by["1234567001"]["key"] == "H&M/Men T-Shirt"
    assert by["1001"]["key"] == pr.cat_key("M&S", "Dress") and by["1001"]["url"].endswith("/1001")
    assert pdb.plan_rows() == rows                                             # None = the default path


def test_usable_for_plan_rules_and_the_30_hour_boundary(tmp_path):
    missing = str(tmp_path / "none.sqlite")
    ok, reason, info = pdb.usable_for_plan(missing, NOW)
    assert not ok and "no product database" in reason and info["ready_products"] == 0
    assert not os.path.exists(missing)                                         # never created
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a database at all" * 50)
    ok, reason, _ = pdb.usable_for_plan(str(junk), NOW)
    assert not ok and "unreadable" in reason
    path = make_db([prod("M&S", "1001", sizes=4), prod("M&S", "1002", "needs_details")])
    ok, reason, info = pdb.usable_for_plan(path, NOW)
    assert ok and reason == "" and info == {"last_sync": SYNCED, "ready_products": 1, "ready_offers": 4}
    assert pdb.usable_for_plan(path, "2026-12-21T06:41:00")[0] is True         # exactly 30 h
    ok, reason, _ = pdb.usable_for_plan(path, "2026-12-21T06:41:01")
    assert not ok and "older than 30 h" in reason
    assert pdb.PLAN_MAX_AGE_HOURS == 30


def test_usable_for_plan_needs_a_sync_time_and_a_ready_product(tmp_path):
    a = make_db([prod("M&S", "1001")], path=str(tmp_path / "a.sqlite"), synced=None)
    assert pdb.usable_for_plan(a, NOW)[1] == "product database has no sync time"
    b = make_db([prod("M&S", "1001", "needs_details"), prod("M&S", "1002", sizes=0)], path=str(tmp_path / "b.sqlite"))
    ok, reason, info = pdb.usable_for_plan(b, NOW)
    assert not ok and reason == "no product is ready in the database yet" and info["ready_products"] == 0


def test_load_plan_is_one_read_and_empty_when_not_usable(tmp_path):
    path = make_db([prod("M&S", "1001", sizes=4), prod("M&S", "1002", "needs_details")])
    got = pdb.load_plan(path, NOW)
    assert got["ok"] and got["rows"] == pdb.plan_rows(path) and got["info"]["ready_offers"] == 4
    old = pdb.load_plan(path, "2026-12-25T00:00:00")
    assert not old["ok"] and old["rows"] == [] and "older than 30 h" in old["reason"]
    assert pdb.load_plan(str(tmp_path / "none.sqlite"), NOW)["ok"] is False


def test_the_database_is_read_only_and_a_writer_does_not_block(tmp_path):
    path = make_db([prod("M&S", "1001", sizes=4)])
    before = os.stat(path).st_mtime_ns
    writer = pdb.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE products SET name = 'x'")
    try:
        assert pdb.usable_for_plan(path, NOW)[0] and len(pdb.plan_rows(path)) == 1   # WAL: the reader does not wait
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert os.stat(path).st_mtime_ns == before
    conn = pdb.open_readonly(path)
    assert pdb.plan_rows(conn) and pdb.usable_for_plan(conn, NOW)[0]             # an open connection works too
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM products")
    conn.close()
    src = (ROOT / "product_db.py").read_text(encoding="utf-8")
    start = src.index("def _plan_read(")
    body = src[start:src.index("# --- CLI", start)]
    assert "open_readonly(" in body and "connect(" not in body.replace("open_readonly(", "")


@pytest.mark.parametrize("junk", [None, 5, "", "nope", [], {}, object()])
def test_helpers_never_raise_on_garbage(junk):
    assert isinstance(pdb.plan_rows(junk), list)
    assert pdb.usable_for_plan(junk, junk)[0] in (True, False)
    assert isinstance(pdb.load_plan(junk, junk), dict)
    assert pr.db_candidates(junk, junk)["candidates"] == [] or junk is None
    plan = pr.db_plan(junk, junk, junk, junk)
    assert plan["source"] == "db" and plan["total"] == 0 and plan["reserve_total"] == 0
    assert isinstance(pr.db_plan_problems(junk), list)
    assert isinstance(pr.db_cell_text(junk, junk, junk, junk), str)
    assert pr.db_ready_text(junk).startswith("Ready in the database:")
    assert pr.db_asof_text(junk).startswith("database as of")
    assert pr.plan_fallback_text(junk).startswith(pr.PLAN_FALLBACK_NOTE)
    assert pr.db_sort_value(junk, junk) == 0
    assert pr.db_plan([{"brand": "M&S"}, {"brand": "M&S", "label": "Dress", "status": "ready", "offers": "x"}, 7],
                      rules())["total"] == 0


# --- product_rules: db_candidates / db_plan -------------------------------------------------------------------

def test_db_candidates_counts_ready_and_waiting_per_key():
    rows = (row("M&S", "Dress", 5) + row("M&S", "Dress", 2, status="needs_details")
            + row("M&S", "Skirt", 3, status="needs_mapping") + row("H&M", "Dress", 4, offers=2)
            + row("M&S", "Dress", 1, offers=0))                      # ready but no offer: not a candidate
    got = pr.db_candidates(rows, rules())
    assert got["by_key"]["M&S/Dress"] == {"ready_products": 5, "ready_offers": 15, "usable_products": 5,
                                          "usable_offers": 15, "needs_details": 2, "needs_mapping": 0}
    assert got["by_key"]["M&S/Skirt"]["needs_mapping"] == 3 and got["by_key"]["M&S/Skirt"]["ready_products"] == 0
    assert got["totals"] == {"ready_products": 9, "ready_offers": 23, "needs_details": 2, "needs_mapping": 3}
    assert len(got["candidates"]) == 9 and set(got["candidates"][0]) >= {"brand", "label", "key", "article", "url",
                                                                        "name", "cost_try", "offers"}


def test_db_candidates_reads_a_database_path_too():
    path = make_db([prod("M&S", "1001", sizes=4), prod("M&S", "1002", "needs_details"),
                    prod("H&M", "1234567002", sizes=2)])
    got = pr.db_candidates(path, rules())
    assert got["totals"] == {"ready_products": 2, "ready_offers": 6, "needs_details": 1, "needs_mapping": 0}
    assert pr.db_plan(path, rules(daily=6))["total"] == 6


def test_shares_by_priority_urgent_first_medium_equal_never_nothing():
    rows = row("M&S", "Dress", 10) + row("M&S", "Skirt", 40) + row("M&S", "Top", 40) + row("M&S", "Socks", 40)
    r = rules(daily=90, **{"M&S/Dress": "urgent", "M&S/Socks": "never"})
    plan = pr.db_plan(rows, r)
    by = plan["by_key"]
    assert by["M&S/Dress"]["tonight"] == 30 and by["M&S/Dress"]["level"] == "urgent"     # all of it first
    assert by["M&S/Skirt"]["tonight"] == 30 and by["M&S/Top"]["tonight"] == 30           # the rest, equally
    assert by["M&S/Socks"]["tonight"] == 0 and by["M&S/Socks"]["reserve"] == 0
    assert plan["total"] == 90 and len(plan["products"]) == 30 and pr.db_plan_problems(plan, r) == []
    assert plan["source"] == "db" and plan["daily"] == 90
    # the daily argument wins over the rules' number
    assert pr.db_plan(rows, r, daily=30)["by_key"]["M&S/Skirt"]["tonight"] == 0
    # a priority change re-plans
    r2 = rules(daily=90, **{"M&S/Dress": "never", "M&S/Socks": "medium"})
    by2 = pr.db_plan(rows, r2)["by_key"]
    assert by2["M&S/Dress"]["tonight"] == 0 and by2["M&S/Socks"]["tonight"] == 30


def test_hm_daily_limit():
    rows = row("H&M", "Dress", 100) + row("H&M", "Top", 100) + row("M&S", "Dress", 100)
    r = rules(daily=120, hm=30)
    plan = pr.db_plan(rows, r)
    hm = sum(s["tonight"] for k, s in plan["by_key"].items() if k.startswith("H&M/"))
    assert hm == 30 and plan["by_key"]["M&S/Dress"]["tonight"] == 90 and plan["total"] == 120
    assert pr.db_plan_problems(plan, r) == []
    no_cap = pr.db_plan(rows, rules(daily=120))
    assert sum(s["tonight"] for k, s in no_cap["by_key"].items() if k.startswith("H&M/")) > 70


def test_price_limits_keep_products_out_of_tonight_and_reserve_but_not_out_of_ready():
    rows = row("M&S", "Dress", 5, cost=1000.0) + row("M&S", "Dress", 5, cost=100000.0)
    r = rules(daily=60)
    r["max_sale_usd"] = 500
    plan = pr.db_plan(rows, r)
    s = plan["by_key"]["M&S/Dress"]
    assert s["ready_products"] == 10 and s["ready_offers"] == 30 and s["usable_offers"] == 15
    assert s["tonight"] == 15 and s["reserve"] == 0 and plan["blocked"] == {"sale price above max": 5}
    assert all(p["cost_try"] == 1000.0 for p in plan["products"])


def test_reserve_first_the_planned_categories_then_the_others_up_to_100_percent():
    rows = row("M&S", "Dress", 100) + row("M&S", "Skirt", 100)
    r = rules(daily=60)
    plan = pr.db_plan(rows, r)
    assert plan["reserve_target"] == daily_plan.reserve_for(60) == 60
    by = plan["by_key"]
    assert by["M&S/Dress"]["tonight"] == 30 and by["M&S/Dress"]["reserve"] == 30      # pass 1: its own number
    assert by["M&S/Skirt"]["reserve"] == 30 and plan["reserve_total"] == 60
    picked = {p["key"] for p in plan["products"]}
    assert not picked & {p["key"] for p in plan["reserve_products"]} and len(plan["reserve_products"]) == 20
    assert pr.db_plan_problems(plan, r) == []
    # pass 2: a category with no spare of its own is covered by the other switched-on one
    rows = row("M&S", "Dress", 10) + row("M&S", "Skirt", 100)
    plan = pr.db_plan(rows, rules(daily=60))
    by = plan["by_key"]
    assert by["M&S/Dress"]["tonight"] == 30 and by["M&S/Dress"]["reserve"] == 0
    assert by["M&S/Skirt"]["tonight"] == 30 and by["M&S/Skirt"]["reserve"] == 60 and plan["reserve_total"] == 60


def test_reserve_runs_out_and_never_comes_from_a_never_category():
    rows = row("M&S", "Dress", 12) + row("M&S", "Socks", 100)
    r = rules(daily=30, **{"M&S/Socks": "never"})
    plan = pr.db_plan(rows, r)
    assert plan["total"] == 30 and plan["reserve_total"] == 6 and plan["reserve_target"] == 30
    assert plan["by_key"]["M&S/Socks"]["reserve"] == 0 and pr.db_plan_problems(plan, r) == []
    assert pr.db_plan(rows, rules(daily=0))["reserve_total"] == 0


def test_a_category_running_out_is_short():
    rows = (row("M&S", "Dress", 100) + row("M&S", "Skirt", 4) + row("M&S", "Top", 5, status="needs_details")
            + row("M&S", "Coat", 3, status="needs_mapping") + row("M&S", "Socks", 2))
    r = rules(daily=120, **{"M&S/Coat": "urgent", "M&S/Socks": "never"})
    plan = pr.db_plan(rows, r)
    by = plan["by_key"]
    assert by["M&S/Dress"]["wanted"] == 40 and not by["M&S/Dress"]["short"]
    assert by["M&S/Skirt"]["short"] and by["M&S/Skirt"]["wanted"] == 40 and by["M&S/Skirt"]["tonight"] == 12
    assert by["M&S/Top"]["short"] and by["M&S/Top"]["needs_details"] == 5 and by["M&S/Top"]["tonight"] == 0
    assert by["M&S/Coat"]["short"] and by["M&S/Coat"]["needs_mapping"] == 3        # urgent with nothing ready
    assert not by["M&S/Socks"]["short"]                                            # never: not judged
    assert by["M&S/Dress"]["tonight"] == 108 and plan["total"] == 120              # the others' share moves on
    # more keys to judge (a row with nothing in the database)
    more = pr.db_plan(rows, r, keys=["M&S/Jacket", "Kids/M&S/Dress", 7])["by_key"]
    assert more["M&S/Jacket"]["short"] and more["M&S/Jacket"]["ready_products"] == 0 and "Kids/M&S/Dress" not in more


def test_db_plan_problems_names_a_broken_plan():
    rows = row("M&S", "Dress", 10) + row("H&M", "Dress", 10)
    r = rules(daily=30, hm=9)
    plan = pr.db_plan(rows, r)
    assert pr.db_plan_problems(plan, r) == []
    bad = json.loads(json.dumps(plan))
    bad["by_key"]["M&S/Dress"]["tonight"] = 40
    bad["by_key"]["H&M/Dress"]["tonight"] = 12
    bad["total"] = 52
    bad["reserve_products"] = bad["products"][:1]
    text = " | ".join(pr.db_plan_problems(bad, r))
    assert "above the day's number" in text and "above the H&M limit" in text
    assert "M&S/Dress: tonight 40" in text and "both planned and reserve" in text
    assert pr.db_plan_problems({"source": "db", "error": "boom"}) == ["the database plan failed: boom"]
    assert pr.db_plan_problems(pr.build_plan(r, [])) == ["not a database plan"]


def test_db_plan_over_15000_rows_stays_fast():
    import time
    rows = []
    for i, label in enumerate(sorted(set(daily_plan.CATEGORY_LABELS.values()))[:30]):
        rows += row("M&S" if i % 2 else "H&M", label, 300) + row("M&S", label, 200, status="needs_details")
    assert len(rows) == 15000
    r = rules(daily=2000, hm=500)
    best = min(_timed(lambda: pr.db_plan(rows, r), time) for _ in range(3))
    assert best < 1.0, best
    assert pr.db_plan_problems(pr.db_plan(rows, r), r) == []


def _timed(fn, time):
    t = time.perf_counter()
    fn()
    return time.perf_counter() - t


# --- the tab's texts ------------------------------------------------------------------------------------------

def test_cell_texts():
    s = {"ready_products": 312, "ready_offers": 1240, "tonight": 120, "wanted": 250, "short": True, "reserve": 80,
         "needs_details": 1500, "needs_mapping": 7}
    assert ui.db_cell_text(s, "ready", True, "medium") == "312 / 1,240"
    assert ui.db_cell_text(s, "planned", True, "medium") == "120 of 250 ⚠"
    assert ui.db_cell_text(dict(s, short=False), "planned", True, "urgent") == "120"
    assert ui.db_cell_text(s, "reserve", True, "medium") == "80"
    assert ui.db_cell_text(s, "wait_details", True, "medium") == "1,500"
    assert ui.db_cell_text(s, "wait_mapping", True, "medium") == "7"
    # never: no Tonight / Reserve, but what is ready and waiting still shows (so the owner can switch it on)
    assert [ui.db_cell_text(s, c, True, "never") for c in ui.CATEGORY_DB_KEYS] == ["312 / 1,240", "", "", "1,500", "7"]
    # a row the job can't build keeps 'not yet'
    assert [ui.db_cell_text(s, c, False, "never") for c in ui.CATEGORY_DB_KEYS] == ["", "not yet", "", "", ""]
    # nothing of the category in the database
    assert [ui.db_cell_text(None, c, True, "medium") for c in ui.CATEGORY_DB_KEYS] == ["0 / 0", "0", "0", "0", "0"]


def test_summary_texts():
    totals = {"ready_products": 312, "ready_offers": 1240, "needs_details": 5100, "needs_mapping": 99}
    assert ui.db_ready_text(totals) == ("Ready in the database: 312 products (1,240 offers) · waiting for details "
                                        "5,100 · waiting for mapping 99")
    assert ui.db_asof_text("2026-12-20T01:42:10") == "database as of 2026-12-20 01:42"
    assert ui.db_asof_text(None) == "database as of ?"
    assert ui.PLAN_FALLBACK_NOTE == "Plan from the site list (product database not ready)"
    assert ui.plan_fallback_text("no product database yet") == (
        "Plan from the site list (product database not ready) (no product database yet)")
    text, key = ui.planned_summary_text(2000, 360, 2000, reserve=1250)
    assert text == "Planned: 2,000 offers from 360 products · + 1,250 reserve (100%)" and key == "good"
    assert "+ 0 reserve (100%)" in ui.planned_summary_text(2000, 360, 2000, reserve=0)[0]
    text, key = ui.planned_summary_text(900, 200, 2000, reserve=0)
    assert key == "warning" and "only 900 of 2,000" in text
    assert ui.planned_summary_text(2000, 360, 2000)[0].endswith("+ 2,000 reserve (100%)")     # unchanged default
    plan = {"products": [{"brand": "M&S", "offers": 3}]}
    assert ui.planned_title_text(plan, 2000, 7).endswith("· reserve +7")
    assert "reserve" not in ui.planned_title_text(plan, 2000, 0)


def test_table_columns_and_sorting_by_the_database_columns():
    keys = [c[0] for c in ui.CATEGORY_TABLE_COLUMNS]
    heads = {c[0]: c[1] for c in ui.CATEGORY_TABLE_COLUMNS}
    i = keys.index("priority")
    assert keys[i + 1:i + 6] == ["ready", "planned", "reserve", "wait_details", "wait_mapping"]
    assert [heads[k] for k in keys[i + 1:i + 6]] == ["Ready in DB", "Tonight", "Reserve", "Waiting for details",
                                                     "Waiting for mapping"]
    assert tuple(keys[i + 1:i + 6]) == ui.CATEGORY_DB_KEYS and set(keys) == set(ui.CATEGORY_COLUMN_PX)
    rows = {"M&S/Dress": {"brand": "M&S", "supported": True}, "M&S/Skirt": {"brand": "M&S", "supported": True},
            "M&S/Top": {"brand": "M&S", "supported": True}}
    stats = {"M&S/Dress": {"ready_offers": 5, "reserve": 9, "needs_details": 1},
             "M&S/Skirt": {"ready_offers": 50, "reserve": 0, "needs_details": 7}}
    f = ui.filter_sort_category_rows
    lv = dict.fromkeys(rows, "medium")
    assert f(rows, lv, sort_col="ready", reverse=True, stats=stats)[0] == "M&S/Skirt"
    assert f(rows, lv, sort_col="reserve", reverse=True, stats=stats)[0] == "M&S/Dress"
    assert f(rows, lv, sort_col="wait_details", reverse=True, stats=stats)[0] == "M&S/Skirt"
    assert f(rows, lv, sort_col="wait_mapping", reverse=True) == list(rows)     # no stats: the list's order


# --- the tab: database plan, fallback, no file read on a priority change ---------------------------------------

class _Label:
    def __init__(self):
        self.text, self.fg = "", None

    def configure(self, text=None, fg=None, **_):
        self.text, self.fg = (text if text is not None else self.text), fg


def _tab(db_rows, candidates, levels=None):
    tab = ui.NewProductRulesTab.__new__(ui.NewProductRulesTab)
    tab.db_rows, tab.candidates, tab._db_stats = db_rows, candidates, None
    tab.db_state = {"ok": db_rows is not None, "reason": "" if db_rows is not None else "no product database yet",
                    "info": {"last_sync": SYNCED}}
    return tab


def test_tab_plans_from_the_database_rows_and_falls_back_to_the_site_list(monkeypatch):
    listing = [{"brand": "M&S", "label": "Skirt", "key": "u1", "url": "u1", "article": "T1", "name": "Etek",
                "cost_try": 1000.0, "offers": 5}]
    r = rules(daily=30)
    # no file may be opened while re-planning (a priority click happens on the Tk thread)
    monkeypatch.setattr(pdb, "plan_rows", lambda *a, **k: pytest.fail("the database was read on a re-plan"))
    monkeypatch.setattr(pdb, "open_readonly", lambda *a, **k: pytest.fail("the database was opened on a re-plan"))
    tab = _tab(row("M&S", "Dress", 100), listing)
    plan = tab._plan_for(r)
    assert plan["source"] == "db" and plan["total"] == 30 and tab._db_stats["M&S/Dress"]["tonight"] == 30
    assert {p["label"] for p in plan["products"]} == {"Dress"}                 # the picked DATABASE products
    never = tab._plan_for(dict(r, priorities={"M&S/Dress": "never"}))
    assert never["total"] == 0 and tab._db_stats["M&S/Dress"]["tonight"] == 0  # a priority change re-plans
    # database not usable: today's plan from the site list, exactly build_plan over the candidates
    tab = _tab(None, listing)
    plan = tab._plan_for(r)
    assert tab._db_stats is None and "source" not in plan and plan == pr.build_plan(r, listing)
    # a database plan that fails falls back too, and says why
    tab = _tab(row("M&S", "Dress", 3), listing)
    monkeypatch.setattr(pr, "db_plan", lambda *a, **k: {"source": "db", "error": "boom", "products": []})
    assert tab._plan_for(r) == pr.build_plan(r, listing) and tab._db_stats is None
    assert tab.db_state["ok"] is False and tab.db_state["reason"] == "boom"


def test_tab_source_keeps_one_treeview_the_short_tag_and_the_save_path():
    full = (ROOT / "planner_ui.pyw").read_text(encoding="utf-8")
    start = full.index("class NewProductRulesTab(")
    src = full[start:full.index("\nclass ", start + 10)]
    assert src.count("ttk.Treeview(") == 2                                    # the category table + the product list
    assert 'tag_configure("short", foreground=STATUS["warning"])' in src
    assert "product_db.load_plan(" in src and src.index("product_db.load_plan(") < src.index("def _periodic_reload")
    assert "product_rules.save_rules(rules, self.rules_path)" in src
    assert "plan_fallback_text(" in src and "db_ready_text(" in src and "db_asof_text(" in src
    replan = src[src.index("def _plan_for("):src.index("def _changed(")]
    assert "product_db." not in replan and "open(" not in replan
    # the 30 h rule lives in product_db only
    assert "PLAN_MAX_AGE_HOURS" not in full and "PLAN_MAX_AGE_HOURS" not in (ROOT / "product_rules.py").read_text(
        encoding="utf-8")


def test_run_new_products_uses_the_same_database_plan_and_freshness_rule():
    """Task #441 (phase 6): the job plans from the database with the tab's own functions: product_db.load_plan
    (= usable_for_plan + the rows) and product_rules.db_plan; it has no freshness rule of its own."""
    src = (ROOT / "run_new_products.py").read_text(encoding="utf-8")
    assert "product_db.load_plan(" in src and "pr.db_plan(" in src
    assert "PLAN_MAX_AGE_HOURS" not in src


# --- the health check -----------------------------------------------------------------------------------------

def _check(capsys, *args):
    rc = hc.main(list(args))
    return rc, capsys.readouterr().out.strip().splitlines()


def _rules_file(tmp_path, **extra):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"version": 1, "daily_offers": 12, "hm_daily_offers": 4, "min_sale_usd": 0,
                                "max_sale_usd": 0, "priorities": {}, **extra}), encoding="utf-8")
    return str(path)


def test_health_check_ok(capsys, tmp_path):
    path = make_db([prod("M&S", f"10{i:02d}", sizes=3) for i in range(6)]
                   + [prod("H&M", f"12345670{i:02d}", sizes=2) for i in range(6)]
                   + [prod("M&S", "2001", "needs_details", label="Skirt"), prod("M&S", "2002", "needs_mapping")])
    rc, out = _check(capsys, "--db", path, "--rules", _rules_file(tmp_path), "--now", NOW.isoformat())
    assert rc == 0 and out[-1] == "DB plan OK", out
    assert out[0].startswith("DB plan (database as of 2026-12-20 00:41): ready 12 product(s) / 30 offer(s); "
                             "tonight 10 of 12 offer(s) from 4 product(s)")
    assert "waiting for details 1, for mapping 1" in out[0] and "reserve 12 of 12" in out[0]
    assert any(line.startswith("categories running out") and "M&S/Skirt" in line for line in out)


def test_health_check_fails_when_the_database_is_not_usable(capsys, tmp_path):
    rc, out = _check(capsys, "--db", str(tmp_path / "none.sqlite"), "--rules", _rules_file(tmp_path))
    assert rc == 1 and out[-1] == "DB plan: 1 problem(s)"
    assert out[0].startswith("PROBLEM: the New Product Adding tab is planning from the site list: no product database")
    path = make_db([prod("M&S", "1001")])
    rc, out = _check(capsys, "--db", path, "--rules", _rules_file(tmp_path), "--now", "2026-12-22T11:00:00")
    assert rc == 1 and "older than 30 h" in out[0]
    assert not (tmp_path / "none.sqlite").exists()


def test_health_check_fails_on_a_plan_above_its_limits_or_a_failing_helper(capsys, tmp_path, monkeypatch):
    path = make_db([prod("M&S", f"10{i:02d}", sizes=3) for i in range(6)])
    args = ("--db", path, "--rules", _rules_file(tmp_path), "--now", NOW.isoformat())
    real = pr.db_plan

    def too_many(*a, **k):
        plan = real(*a, **k)
        plan["by_key"]["M&S/Dress"]["reserve"] = 99
        return plan
    monkeypatch.setattr(pr, "db_plan", too_many)
    rc, out = _check(capsys, *args)
    assert rc == 1 and any("above its 18 ready offers" in line for line in out) and out[-1].startswith("DB plan: ")
    monkeypatch.setattr(pr, "db_plan", real)
    monkeypatch.setattr(pr, "db_cell_text", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(ui, "db_cell_text", lambda *a, **k: 1 / 0)
    rc, out = _check(capsys, *args)
    assert rc == 1 and any("database helpers fail (ZeroDivisionError" in line for line in out)
    monkeypatch.setattr(pr, "db_plan", lambda *a, **k: 1 / 0)
    rc, out = _check(capsys, *args)
    assert rc == 1 and any("the database plan check failed" in line for line in out)


def test_health_check_is_read_only_and_listed_with_a_why():
    src = (ROOT / "health_db_plan_check.py").read_text(encoding="utf-8")
    for bad in ("requests", "urllib", "ozon_client", "playwright", "subprocess", "save_rules", ".write("):
        assert bad not in src, bad
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    ids = [c["id"] for c in data["checks"]]
    assert ids.count("new-products-db-plan") == 1 and ids[-1] == "stock-levels"
    check = data["checks"][ids.index("new-products-db-plan")]
    assert check["run"] == "python health_db_plan_check.py" and len(check["why"]) > 100
    assert not check.get("pre_merge") and check.get("enabled", True) is not False
    assert isinstance(check.get("timeout_s"), int)
