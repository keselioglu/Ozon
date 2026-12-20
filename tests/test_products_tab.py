"""Offline tests for the app's Products tab (task #400): its pure helpers (summary per brand, brand filter,
search, overdue only, sorts, header text) over a fixture register, and its registration. No Tk window, no
network, no file writes."""
import ast
import importlib.machinery
import importlib.util
import os
from datetime import datetime, timedelta

import product_register as pr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(ROOT, "planner_ui.pyw")
NOW = datetime(2026, 12, 14, 12, 0, 0)


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", APP_PATH)
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()


def row(brand, code, group, name, offers, last_at=None, next_due=None, result="in_stock", ozon=None,
        first_seen="2026-12-10T09:00:00", cost=None, url=None):
    checks = {}
    if last_at:
        checks["stock"] = {"last_at": last_at, "result": result, "via": "product_page",
                           "job": "ms_nightly" if brand == "M&S" else "hm_nightly", "last_good_at": last_at,
                           "pushed": True, "ozon_stock": ozon or {}, "next_due": next_due, "detail": None}
    return {"brand": brand, "code": code, "group": group, "name": name, "category": None, "url": url,
            "offers": offers, "first_seen": first_seen, "cost": cost, "checks": checks}


A = ["MS-T001-RED-36", "MS-T001-RED-38", "MS-T001-RED-40"]
REG = {"version": 1, "built_at": "2026-12-14T02:40:00", "live_sources": {}, "products": {
    "M&S:https://ms/u1": row("M&S", "T001", "T001", "Saten Pijama", A, "2026-12-14T02:36:00", "2026-12-15T01:00:00",
                             ozon={A[0]: 2, A[1]: 0, A[2]: 1}, cost={"try": 1299.95, "date": "2026-12-14"},
                             url="https://ms/u1"),
    "M&S:https://ms/u2": row("M&S", "T002", "T002", "Keten Bluz", ["MS-T002-BLUE-36"], "2026-12-12T02:30:00",
                             "2026-12-13T01:00:00", result="sold_out", ozon={"MS-T002-BLUE-36": 0}),
    "M&S:offer:MS-T003-RED": row("M&S", "T003", "T003", None, ["MS-T003-RED-40"],
                                 first_seen="2026-12-14T09:00:00"),
    "H&M:1234567001": row("H&M", "1234567001", "1234567", "Saten Elbise", ["HM-1234567001-M", "HM-1234567001-S"],
                          "2026-12-14T03:42:00", "2026-12-15T02:00:00", result="few_left",
                          ozon={"HM-1234567001-M": 1, "HM-1234567001-S": 0}),
    "H&M:1234567002": row("H&M", "1234567002", "1234567", "Saten Elbise", ["HM-1234567002-S"],
                          "2026-12-14T03:42:00", "2026-12-15T02:00:00", result="sold_out"),
    "H&M:7654321001": row("H&M", "7654321001", "7654321", "Tişört", ["1-HM-7654321001-L"]),
}}


def keys(rows):
    return [r["key"] for r in rows]


# The fixture's H&M rows carry the nightly 02:00 job's checks; H&M is rolling (72 h) by default since task #401.
NIGHTLY = pr.deep_merge(pr.DEFAULT_SETTINGS, {"H&M": {"stock": {"mode": "nightly", "cycle_hours": 24,
                                                                "overdue_grace_hours": 6}}})


def test_products_tab_is_registered_after_new_product_adding():
    assert ui.TAB_PRODUCTS == "Products"
    assert "Products" in ui.TAB_NAMES
    assert ui.TAB_NAMES == ("Overview", "Daily tasks", "New Product Adding", "Products",
                           "Product DB", "Price Management", "Size Charts")
    assert list(ui.TAB_BUILDERS) == list(ui.TAB_NAMES)
    assert ui.TAB_BUILDERS["Products"] is ui.ProductsTab
    assert ui.DEFAULT_TAB == "New Product Adding"
    assert ui.PRODUCTS_FOOTNOTE == "View only. The stock jobs update this list; the app never calls Ozon for it."
    assert [c[1] for c in ui.PRODUCTS_TABLE_COLUMNS] == [
        "Brand", "Code", "Name", "Category", "Sizes", "Stock on Ozon", "Last check", "Result", "Read via",
        "Next due", "Cost"]


def test_summary_counts_per_brand():
    ms = ui.products_summary(REG, "M&S", NOW)
    assert {k: ms[k] for k in ("products", "groups", "offers", "checked_24h", "within_cycle", "overdue",
                               "never_checked", "cycle_hours", "mode", "nightly_at")} == {
        "products": 3, "groups": 3, "offers": 5, "checked_24h": 1, "within_cycle": 1, "overdue": 1,
        "never_checked": 1, "cycle_hours": 24, "mode": "nightly", "nightly_at": "01:00"}
    hm = ui.products_summary(REG, "H&M", NOW, NIGHTLY)
    assert (hm["products"], hm["groups"], hm["checked_24h"], hm["within_cycle"], hm["overdue"]) == (3, 2, 2, 2, 1)
    assert ui.summary_text(hm) == ("H&M: 3 products (2 H&M products) · checked in the last 24 h 2 · "
                                   "within the cycle (24 h) 2 · overdue 1 · nightly 02:00")
    assert ui.summary_text(ms) == ("M&S: 3 products · checked in the last 24 h 1 · within the cycle (24 h) 1 · "
                                   "overdue 1 · nightly 01:00")
    big = dict(hm, products=1795, groups=1107, checked_24h=1795, within_cycle=1795, overdue=0)
    assert ui.summary_text(big) == ("H&M: 1,795 products (1,107 H&M products) · checked in the last 24 h 1,795 · "
                                    "within the cycle (24 h) 1,795 · overdue 0 · nightly 02:00")


def test_summary_with_the_rolling_default():
    """Task #401: H&M is checked around the clock, every product within 72 h (2 h grace)."""
    hm = ui.products_summary(REG, "H&M", NOW)
    assert (hm["cycle_hours"], hm["mode"], hm["checked_24h"], hm["within_cycle"], hm["overdue"]) == (72, "rolling", 2, 2, 1)
    assert ui.summary_text(hm) == ("H&M: 3 products (2 H&M products) · checked in the last 24 h 2 · "
                                   "within the cycle (72 h) 2 · overdue 1 · rolling, every 72 h")


def test_summary_follows_the_settings():
    cfg = pr.deep_merge(pr.DEFAULT_SETTINGS, {"H&M": {"stock": {"mode": "rolling", "cycle_hours": 72,
                                                                "overdue_grace_hours": 2}}})
    hm = ui.products_summary(REG, "H&M", NOW + timedelta(days=2), cfg)
    assert (hm["checked_24h"], hm["within_cycle"], hm["cycle_hours"], hm["mode"]) == (0, 2, 72, "rolling")
    assert ui.summary_text(hm).endswith("· rolling, every 72 h")


def test_brand_filter():
    assert len(ui.products_rows(REG, "All", now=NOW)) == 6
    assert {r["brand"] for r in ui.products_rows(REG, "M&S", now=NOW)} == {"M&S"}
    assert len(ui.products_rows(REG, "H&M", now=NOW)) == 3
    assert ui.products_rows(REG, "Other", now=NOW) == []


def test_search_over_code_name_and_offer_id():
    assert keys(ui.products_rows(REG, search="bluz", now=NOW)) == ["M&S:https://ms/u2"]
    assert keys(ui.products_rows(REG, search="  SATEN ", sort="code", now=NOW)) == [
        "H&M:1234567001", "H&M:1234567002", "M&S:https://ms/u1"]
    assert keys(ui.products_rows(REG, search="t003", now=NOW)) == ["M&S:offer:MS-T003-RED"]
    assert keys(ui.products_rows(REG, search="HM-1234567002-S", now=NOW)) == ["H&M:1234567002"]
    assert keys(ui.products_rows(REG, "M&S", search="1234567", now=NOW)) == []
    assert ui.products_rows(REG, search="nothing like this", now=NOW) == []


def test_overdue_only_and_the_overdue_flag():
    rows = ui.products_rows(REG, overdue_only=True, now=NOW, cfg=NIGHTLY)
    assert keys(rows) == ["H&M:7654321001", "M&S:https://ms/u2"]       # never checked since 12-10 / due 12-13
    assert all(r["overdue"] for r in rows)
    assert not any(r["overdue"] for r in ui.products_rows(REG, now=NOW, cfg=NIGHTLY) if r["key"] not in keys(rows))
    assert keys(ui.products_rows(REG, "M&S", overdue_only=True, now=NOW)) == ["M&S:https://ms/u2"]
    # task #401 default (H&M rolling, 72 h): the never-checked H&M row is due 72 h after first_seen, still overdue
    assert keys(ui.products_rows(REG, overdue_only=True, now=NOW)) == ["M&S:https://ms/u2", "H&M:7654321001"]


def test_sorts():
    assert keys(ui.products_rows(REG, sort="next_due", now=NOW, cfg=NIGHTLY)) == [
        "H&M:7654321001", "M&S:https://ms/u2", "M&S:https://ms/u1", "H&M:1234567001", "H&M:1234567002",
        "M&S:offer:MS-T003-RED"]
    assert keys(ui.products_rows(REG, sort="last_check", now=NOW)) == [
        "H&M:7654321001", "M&S:offer:MS-T003-RED", "M&S:https://ms/u2", "M&S:https://ms/u1", "H&M:1234567001",
        "H&M:1234567002"]
    assert [r["code"] for r in ui.products_rows(REG, sort="code", now=NOW)] == [
        "1234567001", "1234567002", "7654321001", "T001", "T002", "T003"]
    assert ui.products_sort_key("Last check") == "last_check" and ui.products_sort_key("Code") == "code"
    assert ui.products_sort_key("Next due") == "next_due" and ui.products_sort_key("??") == "next_due"


def test_display_values():
    by = {r["key"]: r for r in ui.products_rows(REG, now=NOW)}
    u1 = by["M&S:https://ms/u1"]
    assert {k: u1[k] for k in ("brand", "code", "name", "category", "sizes", "stock", "last_check", "result", "via",
                                "next_due", "cost", "url", "overdue")} == {
        "brand": "M&S", "code": "T001", "name": "Saten Pijama", "category": "—", "sizes": 3,
        "stock": "2 of 3 sizes in stock", "last_check": "2026-12-14 02:36", "result": "in stock",
        "via": "product page", "next_due": "2026-12-15 01:00", "cost": "₺1,299.95 (2026-12-14)",
        "url": "https://ms/u1", "overdue": False}
    never = by["M&S:offer:MS-T003-RED"]
    assert (never["result"], never["last_check"], never["next_due"], never["stock"], never["name"], never["cost"]) == (
        "not checked yet", "—", "—", "—", "—", "—")
    assert by["H&M:1234567001"]["stock"] == "1 of 2 sizes in stock"
    assert by["H&M:1234567001"]["result"] == "few left"
    assert by["H&M:1234567002"]["stock"] == "—"                       # nothing pushed for it yet


def test_header_text_and_counts():
    assert ui.products_list_asof(REG, "ok", NOW) == ("list as of 2026-12-14 02:40", False)
    text, stale = ui.products_list_asof(REG, "ok", NOW + timedelta(hours=25))
    assert stale and text == "list as of 2026-12-14 02:40 (older than 26h)"
    assert ui.products_list_asof(None, "missing", NOW) == (ui.PRODUCTS_NO_LIST_TEXT, True)
    assert ui.products_list_asof(None, "corrupt", NOW) == (ui.PRODUCTS_CORRUPT_TEXT, True)
    assert ui.products_list_asof(dict(REG, built_at=None), "ok", NOW) == ("list as of ?", True)
    assert ui.products_count_text(6, 6) == "6 products"
    assert ui.products_count_text(2, 4211) == "2 of 4,211 products shown"


def test_helpers_never_raise_on_garbage():
    for bad in (None, {}, {"products": "x"}, {"products": {"k": "not a row", "j": {"brand": "M&S", "checks": 5}}}, []):
        assert isinstance(ui.products_rows(bad, now=NOW), list)
        s = ui.products_summary(bad, "M&S", NOW)
        assert isinstance(s, dict) and "products" in s
        assert isinstance(ui.summary_text(s), str)
    assert isinstance(ui.summary_text(None), str)
    assert ui.products_list_asof("garbage", "ok", NOW)[1] is True


# --- source guards ----------------------------------------------------------------------------------------

with open(APP_PATH, encoding="utf-8") as _f:
    SOURCE = _f.read()
TREE = ast.parse(SOURCE)


def _cls():
    return next(n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "ProductsTab")


def test_products_tab_has_one_button_refresh_and_starts_no_process():
    cls = _cls()
    calls = [c for c in ast.walk(cls) if isinstance(c, ast.Call)]
    buttons = [c for c in calls if isinstance(c.func, ast.Attribute) and c.func.attr in ("button", "Button")]
    assert len(buttons) == 1
    assert isinstance(buttons[0].args[1], ast.Constant) and buttons[0].args[1].value == "Refresh"
    for c in calls:
        f = c.func
        base = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else None
        name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else None)
        assert base not in ("subprocess", "os", "ozon_client"), name
        assert name not in ("run_script", "_run_bg", "Popen", "system", "ozon_read", "read_quota"), name
    src = ast.get_source_segment(SOURCE, cls)
    assert "product_register.refresh_from_local(" in src and "threading.Thread(" in src and "self.app.post(" in src
    assert "<Double-1>" in src and "overdue" in src


# --- rebuild on open / every 15 min when a job file is newer (review of attempt 1) -------------------------

def test_products_tab_checks_on_open_and_every_15_minutes():
    assert ui.PRODUCTS_AUTO_FIRST_MS == 100 and ui.PRODUCTS_AUTO_EVERY_MS == 15 * 60_000
    src = ast.get_source_segment(SOURCE, _cls())
    assert "self.app.root.after(PRODUCTS_AUTO_FIRST_MS, self._auto_check)" in src
    assert "self.app.root.after(PRODUCTS_AUTO_EVERY_MS, self._auto_check)" in src
    assert "products_load(str(HERE), auto=True" in src


def _fake_pr(monkeypatch, needs, refresh_res=None, disk=(REG, "ok")):
    calls = []
    monkeypatch.setattr(pr, "load_with_status", lambda repo: (calls.append(("load", repo)) or disk))
    monkeypatch.setattr(pr, "settings", lambda repo: {"cfg": True})
    monkeypatch.setattr(pr, "needs_rebuild", lambda reg, repo: (calls.append(("needs", reg is disk[0])) or needs))
    monkeypatch.setattr(pr, "refresh_from_local", lambda repo: (calls.append(("refresh", repo)) or refresh_res))
    return calls


def test_products_load_rebuilds_only_when_needed(monkeypatch):
    new = dict(REG, built_at="2026-12-14T09:55:00")
    seen = []
    calls = _fake_pr(monkeypatch, needs=False)
    assert ui.products_load("R", auto=True, on_rebuild=lambda *a: seen.append(a)) == (REG, "ok", {"cfg": True}, None)
    assert calls == [("load", "R"), ("needs", True)] and seen == []
    calls = _fake_pr(monkeypatch, needs=True)
    assert ui.products_load("R") == (REG, "ok", {"cfg": True}, None)     # a plain load never rebuilds
    assert calls == [("load", "R")]
    ok = {"ok": True, "register": new, "brands": {}, "notes": [], "saved": True}
    calls = _fake_pr(monkeypatch, needs=True, refresh_res=ok)
    assert ui.products_load("R", auto=True, on_rebuild=lambda *a: seen.append(a)) == (new, "ok", {"cfg": True}, ok)
    assert calls == [("load", "R"), ("needs", True), ("refresh", "R")]
    assert seen == [(REG, "ok", {"cfg": True})]                            # the list on disk, before the rebuild
    bad = {"ok": False, "error": "product_register.lock is held by another job (waited 60 s)", "register": None}
    _fake_pr(monkeypatch, needs=True, refresh_res=bad, disk=(None, "missing"))
    assert ui.products_load("R", auto=True, on_rebuild="not callable") == (None, "missing", {"cfg": True}, bad)


def test_products_load_never_raises(monkeypatch):
    def boom(*a, **k):
        raise OSError("disk gone")
    monkeypatch.setattr(pr, "load_with_status", boom)
    monkeypatch.setattr(pr, "settings", boom)
    reg, status, cfg, res = ui.products_load("R", auto=True)
    assert (reg, status, cfg) == (None, "corrupt", None) and res == {"ok": False, "error": "OSError: disk gone"}
    _fake_pr(monkeypatch, needs=True, refresh_res={"ok": True, "register": REG})
    assert ui.products_load("R", auto=True, on_rebuild=boom)[3] == {"ok": True, "register": REG}


def test_products_message():
    at = datetime(2026, 12, 15, 9, 55)
    ok = {"ok": True, "saved": True, "notes": ["n1"], "brands": {
        "M&S": {"products": 2419, "joined": 1, "left": 0}, "H&M": {"products": 1792, "joined": 0, "left": 2}}}
    line = "Products list: M&S 2,419 products (+1, -0), H&M 1,792 products (+0, -2); saved product_register.json"
    assert ui.products_message(None, True, at) is None and ui.products_message(None, False, at) is None
    assert ui.products_message(ok, False, at) == (f"Refreshed 09:55: {line} · n1", "good")
    assert ui.products_message(ok, True, at) == (
        f"Rebuilt automatically 09:55 (a job file changed since the last build): {line} · n1", "good")
    bad = {"ok": False, "error": "product_register.lock is held by another job (waited 60 s)"}
    assert ui.products_message(bad, False, at) == (
        "Refresh failed 09:55: Products list not updated: product_register.lock is held by another job (waited 60 s)",
        "critical")
    assert ui.products_message(bad, True, at) == (
        "Automatic rebuild failed 09:55: Products list not updated: product_register.lock is held by another job "
        "(waited 60 s) (tries again in 15 min)", "warning")
    assert ui.products_message("garbage", True, at)[1] == "warning"


def test_products_tab_rebuilds_on_open_when_a_job_file_is_newer_in_real_tk(tmp_path, monkeypatch):
    """The 02:00 H&M job's files are newer than the list: opening the tab rebuilds it (local files only),
    so the H&M rows carry that check without a manual Refresh; the next tick finds nothing newer."""
    import json
    import threading
    import pytest
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")

    class SyncThread:  # runs the worker inline; its posts are drained on this (the UI) thread below
        def __init__(self, target=None, daemon=None):
            self.target = target

        def start(self):
            self.target()

    class App:
        def __init__(self):
            self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0
            self.posted = []

        def post(self, fn, *args):
            self.posted.append((fn, args))

        def drain(self):
            names = []
            while self.posted:
                fn, args = self.posted.pop(0)
                names.append(fn.__name__)
                fn(*args)
            return names

    monkeypatch.setattr(pr, "category_for_name", lambda name: None)
    monkeypatch.setattr(ui, "HERE", tmp_path)
    monkeypatch.setattr(ui.threading, "Thread", SyncThread)
    assert threading.Thread is SyncThread
    now = datetime.now().replace(microsecond=0)
    built = now - timedelta(hours=8)
    live = ["HM-1234567001-M", "HM-1234567001-S", "MS-T07000105-RED-40"]
    (tmp_path / pr.LIVE_IDS_FILE).write_text(json.dumps({"built": pr.iso(now - timedelta(hours=9)),
                                                         "offer_ids": live}), encoding="utf-8")
    assert pr.refresh_from_local(now=built, repo=str(tmp_path))["ok"]     # the 01:00 rebuild
    old = (built - timedelta(hours=1)).timestamp()
    os.utime(tmp_path / pr.LIVE_IDS_FILE, (old, old))
    run_day = now - timedelta(hours=6)                                     # then the 02:00 H&M job
    (tmp_path / pr.HM_LAST_RUN_FILE).write_text(json.dumps(
        {"date": pr.iso(run_day), "decisions": {"HM-1234567001-M": {"stock": 2, "why": "in_stock"},
                                                "HM-1234567001-S": {"stock": 1, "why": "few_left"}},
         "read_failed_products": [], "apply": True, "pushed": True}), encoding="utf-8")
    (tmp_path / pr.HM_READS_FILE).write_text(json.dumps(
        {"version": 1, "date": run_day.date().isoformat(), "products": {
            "1234567": {"arts": ["1234567001"], "read_at": pr.iso(now - timedelta(hours=7)), "res": {}}}}),
        encoding="utf-8")
    mid = (built + timedelta(hours=1)).timestamp()
    for name in (pr.HM_LAST_RUN_FILE, pr.HM_READS_FILE):
        os.utime(tmp_path / name, (mid, mid))
    try:
        root.withdraw()
        app = App()
        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.ProductsTab(app, frame)
        assert tab.reg is None and not app.posted
        tab._auto_check()                                                  # what the after(100) runs on open
        assert app.drain() == ["_rebuilding", "_loaded"]
        assert tab.busy is False and str(tab.refresh_btn.cget("state")) == "normal"
        assert tab.msg.cget("text").startswith("Rebuilt automatically ")
        chk = tab.reg["products"]["H&M:1234567001"]["checks"]["stock"]
        assert chk["result"] == "in_stock" and chk["job"] == "hm_nightly" and chk["pushed"] is True
        disk = pr.load(str(tmp_path))
        assert disk["built_at"] == tab.reg["built_at"] and pr.parse_time(disk["built_at"]) >= now
        assert "checked in the last 24 h 1" in tab.summary_labels["H&M"].cget("text")
        assert tab.asof_label.cget("text").startswith("list as of ")
        assert len(tab.tree.get_children()) == 2
        first = tab.tree.get_children()[0]
        tab.tree.selection_set(first)
        selected_key = tab._keys[first]
        msg = tab.msg.cget("text")
        tab._auto_check()                                                  # 15 min later: nothing newer
        assert app.drain() == ["_loaded"]
        assert tab.msg.cget("text") == msg and pr.load(str(tmp_path))["built_at"] == disk["built_at"]
        assert [tab._keys[i] for i in tab.tree.selection()] == [selected_key]   # the view is kept
        tab.busy = True                                                    # a Refresh is running: skipped
        tab._auto_check()
        assert app.posted == []
    finally:
        root.destroy()
