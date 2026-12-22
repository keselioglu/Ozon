"""Offline tests for planner_ui.pyw's pure Daily tasks builders -- no Tk, no schtasks."""
import ast
import importlib.machinery
import importlib.util
import os
import re
from datetime import datetime

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(ROOT, "planner_ui.pyw")
NOW = datetime(2026, 11, 24, 11, 0, 0)


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", APP_PATH)
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()


def _task(name, **kw):
    t = {"name": name, "path": "\\" + name, "status": "Ready", "state": "Enabled",
         "last_run": "11/24/2026 4:00:00 AM", "last_result_code": 0, "last_result_text": "Success",
         "ok": True, "next_run": "11/25/2026 4:00:00 AM", "action": None, "bat": None}
    t.update(kw)
    return t


class _WeirdError:
    def __str__(self):
        return "weird error object"


def _status(**dr_kw):
    daily_run = {
        "date": "2026-11-24", "state": "completed", "started_at": "2026-11-24T04:00:01",
        "finished_at": "2026-11-24T09:12:00",
        "steps": [
            {"name": "Stockout re-check (recheck_stockouts.py)", "script": "recheck_stockouts.py",
             "status": "timeout", "seconds": 3600.2},
            {"name": "Upload (upload_to_ozon.py)", "script": "upload_to_ozon.py", "status": "failed",
             "seconds": 723},
            {"name": "Crawl (crawler.py)", "script": "crawler.py", "status": "ok", "seconds": 45.4},
            {"name": "Auto-translate (auto_translate.py)", "script": "auto_translate.py",
             "status": "timeout", "seconds": 10800},
        ],
        "attention": ["Upload step failed", "", None],
        "created_today": 412, "plan_total": 500,
        "content_summary": "content: avg 63.2, 120 groups improved",
        "upload_totals": "upload: 412 created, 30 updated",
        "is_today": True, "stale": False, "failed_steps": [],
    }
    daily_run.update(dr_kw)
    return {
        "collected_at": NOW.isoformat(), "today": "2026-11-24",
        "tasks": [
            _task("MandsOzonDailyRun"),
            _task("OzonSales_DailyHMStockUpdate", last_result_code=1,
                  last_result_text="Error (code 1 / 0x1)", ok=False,
                  last_run="11/24/2026 7:00:00 AM", next_run="11/25/2026 7:00:00 AM"),
            _task("MandsOzonQuotaFill", status="Running", last_result_code=0x41301,
                  last_result_text="Running", ok=None, next_run="11/25/2026 10:15:00 AM"),
            _task("MandsOzonDailyReport", last_run=None, last_result_code=0x41303,
                  last_result_text="Never run", ok=None, next_run="11/24/2026 10:00:00 PM"),
            _task("MandsOzonOddTime", last_run="vendredi 4h", next_run="bientôt"),
        ],
        "daily_run": daily_run,
        "last_runs": [],
        "errors": ["schtasks timed out after 30s", _WeirdError(), "schtasks timed out after 30s"],
        "tasks_error": "schtasks timed out after 30s",
    }


def _levels(rows):
    return {r["task_name"]: r["level"] for r in rows}


def test_import_still_tk_free():
    assert "tkinter" not in ui.__dict__
    for fn in ("task_result_level", "parse_task_time", "task_is_stale", "build_task_rows",
               "step_level", "build_step_rows", "build_run_summary", "attention_items",
               "stale_banner", "error_lines", "level_color", "task_display_name",
               "build_task_sections"):
        assert callable(getattr(ui, fn))


def test_task_levels_from_fixture():
    rows = ui.build_task_rows(_status(), now=NOW)
    lv = _levels(rows)
    assert lv["MandsOzonDailyRun"] == "good"
    assert lv["OzonSales_DailyHMStockUpdate"] == "critical"
    assert lv["MandsOzonQuotaFill"] == "running"
    assert lv["MandsOzonDailyReport"] == "warning"
    assert lv["MandsOzonOddTime"] == "good"  # unparseable time is never stale
    for r in rows:
        assert r["tag"] == r["level"]
        assert set(r) == {"name", "task_name", "next_run", "last_run", "result", "status", "level", "tag"}
    hm = next(r for r in rows if r["task_name"] == "OzonSales_DailyHMStockUpdate")
    assert hm["name"] == "H&M stock update"
    never = next(r for r in rows if r["name"] == "MandsOzonDailyReport")
    assert never["last_run"] == "never"
    odd = next(r for r in rows if r["name"] == "MandsOzonOddTime")
    assert "(stale)" not in odd["result"]


def test_task_rows_sorted_by_next_run_then_name():
    names = [r["name"] for r in ui.build_task_rows(_status(), now=NOW)]
    assert names == ["MandsOzonDailyReport", "MandsOzonDailyRun", "H&M stock update",
                     "MandsOzonQuotaFill", "MandsOzonOddTime"]


def test_missed_next_run_is_stale_warning():
    t = _task("MandsOzonDailyRun", last_run="11/23/2026 4:00:00 AM", next_run="11/24/2026 4:00:00 AM")
    assert ui.task_is_stale(t, NOW)
    assert ui.task_result_level(t, NOW) == "warning"
    row = ui.build_task_rows({"tasks": [t]}, now=NOW)[0]
    assert row["result"] == "Success (stale)"
    # within the 10 min grace: not stale
    t2 = _task("X", next_run="11/24/2026 10:55:00 AM")
    assert not ui.task_is_stale(t2, NOW)


def test_26h_rule_only_without_next_run():
    old = _task("X", last_run="11/22/2026 4:00:00 AM", next_run=None)
    assert ui.task_is_stale(old, NOW)
    assert ui.task_result_level(old, NOW) == "warning"
    fresh = _task("X", last_run="11/24/2026 4:00:00 AM", next_run=None)
    assert not ui.task_is_stale(fresh, NOW)
    unparseable_last = _task("X", last_run="??", next_run="11/20/2026 4:00:00 AM")
    assert not ui.task_is_stale(unparseable_last, NOW)


def test_running_and_disabled_variants():
    assert ui.task_result_level(_task("X", status="RUNNING", last_result_code=0), NOW) == "running"
    assert ui.task_result_level(_task("X", status="Çalışıyor"), NOW) == "running"
    assert ui.task_result_level(_task("X", last_result_code=0x41302), NOW) == "warning"
    assert ui.task_result_level(_task("X", state="Disabled"), NOW) == "warning"
    assert ui.task_result_level(_task("X", state="Devre dışı"), NOW) == "warning"
    assert ui.task_result_level(_task("X", ok=None, last_result_code=0x41300), NOW) == "warning"


@pytest.mark.parametrize("s, expected", [
    ("11/24/2026 4:00:00 AM", datetime(2026, 11, 24, 4, 0, 0)),
    ("11/24/2026 16:05:00", datetime(2026, 11, 24, 16, 5, 0)),
    ("24.11.2026 16:05:00", datetime(2026, 11, 24, 16, 5, 0)),
    ("24/11/2026 16:05:00", datetime(2026, 11, 24, 16, 5, 0)),
    ("2026-11-24 16:05:00", datetime(2026, 11, 24, 16, 5, 0)),
    ("garbage", None), ("", None), (None, None), (12345, None),
])
def test_parse_task_time(s, expected):
    assert ui.parse_task_time(s) == expected


def test_step_levels_and_rows():
    rows = ui.build_step_rows(_status()["daily_run"])
    by = {r["script"]: r for r in rows}
    assert by["recheck_stockouts.py"]["level"] == "warning"
    assert by["recheck_stockouts.py"]["result"] == "TIMED OUT (normal for this step)"
    assert by["upload_to_ozon.py"]["level"] == "critical"
    assert by["upload_to_ozon.py"]["result"] == "FAILED"
    assert by["crawler.py"]["level"] == "good"
    assert by["crawler.py"]["result"] == "ok"
    assert by["auto_translate.py"]["level"] == "critical"
    assert by["auto_translate.py"]["result"] == "TIMED OUT"
    assert by["upload_to_ozon.py"]["seconds"] == "12m 03s"
    assert by["crawler.py"]["seconds"] == "0m 45s"
    assert by["auto_translate.py"]["seconds"] == "3h 00m 00s"
    assert ui.step_level({"status": "weird"}) == "warning"
    assert ui.step_level({"status": "crashed"}) == "critical"
    assert ui.step_level({"ok": False}) == "critical"
    assert ui.build_step_rows({"steps": [{"name": "x", "seconds": None}]})[0]["seconds"] == "—"


def test_run_summary_and_attention():
    summary = {label: (value, level) for label, value, level in ui.build_run_summary(_status()["daily_run"])}
    assert summary["State"] == ("completed", "good")
    assert summary["Plan created/total"] == ("412 / 500", "good")
    assert summary["Content"][1] == "good"
    assert summary["Attention"] == ("1", "warning")
    assert ui.attention_items(_status()["daily_run"]) == ["Upload step failed"]

    running = {l: (v, lv) for l, v, lv in ui.build_run_summary(
        {"state": "running", "finished_at": "x", "created_today": None, "plan_total": 500})}
    assert running["State"] == ("running", "running")
    assert running["Finished"][0] == "—"
    assert running["Plan created/total"] == ("? / 500", "warning")
    assert running["Content"] == ("content status unknown", "warning")
    assert running["Upload totals"] == ("upload status unknown", "warning")
    assert running["Attention"] == ("0", "good")
    for state, lvl in (("failed", "critical"), ("blocked", "critical"), ("unknown", "warning")):
        assert ui.build_run_summary({"state": state})[0] == ("State", state, lvl)


def test_stale_banner():
    stale = _status(date="2026-11-23", is_today=False, stale=True)
    assert ui.stale_banner(stale) == "Latest daily run is not from today (file date 2026-11-23, today 2026-11-24)"
    no_date = _status(date=None, is_today=False, stale=True)
    assert "file has no date" in ui.stale_banner(no_date)
    assert ui.stale_banner(_status()) is None
    missing = {"today": "2026-11-24", "daily_run": {"state": "unknown", "error": "daily_run_status.json not found",
                                                    "is_today": False, "stale": False, "failed_steps": []}}
    assert ui.stale_banner(missing) is None


def test_error_lines_dedup_and_non_str():
    assert ui.error_lines(_status()) == ["schtasks timed out after 30s", "weird error object"]
    assert ui.error_lines({"tasks_error": "only this"}) == ["only this"]


def test_level_color():
    for key, hexval in ui.STATUS.items():
        assert ui.level_color(key) == hexval
    assert ui.level_color("good") == "#3fa66a"
    assert ui.level_color("critical") == "#e5534b"
    assert ui.level_color("running") == "#4c8bf5"
    assert ui.level_color("warning") == "#d9a43a"
    assert ui.level_color("muted") == ui.MUTED
    assert ui.level_color(None) == ui.MUTED
    assert ui.level_color(["unhashable"]) == ui.MUTED


GARBAGE = [None, {}, [], "text", 42, 3.5, object(), {"tasks": "nope", "daily_run": "x", "errors": 5},
           {"tasks": [None, 1, "x", {"name": None, "last_result_code": "0x1", "ok": "yes"}],
            "daily_run": {"steps": [None, "x", {"status": None, "seconds": "12"}],
                          "attention": "not a list", "state": 7, "is_today": None, "stale": "yes"},
            "errors": [None, "", 3, _WeirdError()]}]


@pytest.mark.parametrize("bad", GARBAGE)
def test_builders_never_raise(bad):
    assert isinstance(ui.build_task_rows(bad), list)
    assert isinstance(ui.build_task_rows(bad, now="not a datetime"), list)
    assert ui.task_result_level(bad) in ui.STATUS
    assert isinstance(ui.task_is_stale(bad, NOW), bool)
    assert ui.step_level(bad) in ui.STATUS
    assert isinstance(ui.build_step_rows(bad), list)
    assert isinstance(ui.build_run_summary(bad), list)
    assert isinstance(ui.attention_items(bad), list)
    banner = ui.stale_banner(bad)
    assert banner is None or isinstance(banner, str)
    assert all(isinstance(e, str) for e in ui.error_lines(bad))
    assert isinstance(ui.level_color(bad if isinstance(bad, str) else None), str)
    dr = bad.get("daily_run") if isinstance(bad, dict) else bad
    assert isinstance(ui.build_step_rows(dr), list)
    assert isinstance(ui.build_run_summary(dr), list)


def test_garbage_details():
    bad = GARBAGE[-1]
    rows = ui.build_task_rows(bad)
    assert len(rows) == 4 and all(r["level"] in ui.STATUS for r in rows)
    assert ui.error_lines(bad) == ["3", "weird error object"]
    assert ui.stale_banner(bad).startswith("Latest daily run is not from today")


# --- DailyTasksTab: refresh/threading logic (fake app, no Tk) -------------------

class _FakeRoot:
    def __init__(self):
        self.pending = {}
        self.cancelled = []
        self._n = 0

    def after(self, ms, fn):
        self._n += 1
        aid = f"after#{self._n}"
        self.pending[aid] = (ms, fn)
        return aid

    def after_cancel(self, aid):
        self.cancelled.append(aid)
        self.pending.pop(aid, None)


class _FakeWidget:
    def __init__(self):
        self.config = {}

    def configure(self, **kw):
        self.config.update(kw)


class _FakeApp:
    def __init__(self):
        self.root = _FakeRoot()
        self.posted = []

    def post(self, fn, *args):
        self.posted.append((fn, args))


class _HeldThread:
    """Stands in for threading.Thread: records the target, runs it only on demand."""
    started = []

    def __init__(self, target=None, daemon=None):
        assert daemon is True
        self.target = target

    def start(self):
        _HeldThread.started.append(self)


def _fake_tab(monkeypatch):
    _HeldThread.started = []
    monkeypatch.setattr(ui.threading, "Thread", _HeldThread)
    tab = ui.DailyTasksTab.__new__(ui.DailyTasksTab)
    tab.app = _FakeApp()
    tab.busy = False
    tab._after_id = None
    tab.status = None
    tab.refresh_btn = _FakeWidget()
    tab.collected_label = _FakeWidget()
    tab.rendered = []
    tab.render = lambda status: tab.rendered.append(status)
    return tab


def test_refresh_never_overlaps_and_posts_result(monkeypatch):
    tab = _fake_tab(monkeypatch)
    calls = []
    monkeypatch.setattr(ui.task_status, "collect_status", lambda: calls.append(1) or _status())
    tab._schedule(ui.DAILY_FIRST_REFRESH_MS)
    first = tab._after_id
    tab.refresh()
    assert tab.busy and tab.refresh_btn.config["state"] == "disabled"
    assert first in tab.app.root.cancelled and tab._after_id is None
    tab.refresh()  # busy -> no second collect
    tab.refresh()
    assert len(_HeldThread.started) == 1
    _HeldThread.started[0].target()  # worker: collects, then hands back via app.post only
    assert calls == [1] and tab.rendered == [] and tab.busy
    fn, args = tab.app.posted[0]
    fn(*args)  # UI thread drains the queue
    assert not tab.busy and tab.refresh_btn.config["state"] == "normal"
    assert tab.rendered and tab.rendered[0]["tasks"]
    assert len(tab.app.root.pending) == 1
    assert list(tab.app.root.pending.values())[0][0] == ui.DAILY_REFRESH_MS == 60_000


def test_manual_refresh_keeps_one_pending_timer(monkeypatch):
    tab = _fake_tab(monkeypatch)
    monkeypatch.setattr(ui.task_status, "collect_status", _status)
    for _ in range(3):
        tab.refresh()
        _HeldThread.started[-1].target()
        fn, args = tab.app.posted.pop()
        fn(*args)
        assert len(tab.app.root.pending) == 1
    assert len(_HeldThread.started) == 3


def test_collect_failure_becomes_error_entry(monkeypatch):
    tab = _fake_tab(monkeypatch)

    def boom():
        raise RuntimeError("schtasks exploded")

    monkeypatch.setattr(ui.task_status, "collect_status", boom)
    tab.refresh()
    _HeldThread.started[0].target()
    fn, args = tab.app.posted[0]
    fn(*args)
    errs = ui.error_lines(tab.rendered[0])
    assert errs and "schtasks exploded" in errs[0]
    assert not tab.busy and len(tab.app.root.pending) == 1


def test_render_failure_still_clears_busy(monkeypatch):
    tab = _fake_tab(monkeypatch)

    def bad_render(status):
        raise ValueError("bad")

    tab.render = bad_render
    tab.busy = True
    tab._apply({})
    assert not tab.busy and len(tab.app.root.pending) == 1


def test_collect_daily_status_non_dict(monkeypatch):
    monkeypatch.setattr(ui.task_status, "collect_status", lambda: None)
    out = ui.collect_daily_status()
    assert out["tasks"] == [] and "not a dict" in out["errors"][0]


def test_collected_text():
    assert ui.collected_text({"collected_at": "2026-11-24T11:02:03"}) == "collected 11:02:03"
    assert ui.collected_text({}) == "collected —"
    assert ui.collected_text({"collected_at": "garbage"}) == "collected —"
    assert ui.collected_text(None) == "collected —"


# --- source guards (ast / grep on planner_ui.pyw) --------------------------------

with open(APP_PATH, encoding="utf-8") as _f:
    SOURCE = _f.read()
TREE = ast.parse(SOURCE)
FORBIDDEN_CALL_NAMES = {"system", "run_script", "command_argv", "_run_bg", "Popen", "check_call",
                        "check_output", "startfile"}


def _call_name(node):
    f = node.func
    if isinstance(f, ast.Attribute):
        base = f.value.id if isinstance(f.value, ast.Name) else None
        return base, f.attr
    if isinstance(f, ast.Name):
        return None, f.id
    return None, None


def _daily_nodes():
    lines = SOURCE.splitlines()
    start = next(i for i, ln in enumerate(lines, 1) if ln.startswith("# --- Daily tasks (pure)"))
    end = next(i for i, ln in enumerate(lines, 1) if ln.startswith("# --- Tabs"))
    pure = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and start < n.lineno < end]
    cls = [n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "DailyTasksTab"]
    assert len(cls) == 1 and len(pure) >= 10
    return pure + cls


def test_daily_tasks_code_starts_no_process():
    for node in _daily_nodes():
        for call in (n for n in ast.walk(node) if isinstance(n, ast.Call)):
            base, name = _call_name(call)
            assert base not in ("subprocess", "os"), f"{node.name}: {base}.{name}"
            assert name not in FORBIDDEN_CALL_NAMES, f"{node.name}: {name}"


def test_source_has_no_scheduler_write_switches():
    low = SOURCE.lower()
    for switch in ("/run", "/change", "/end", "/create", "/delete"):
        assert switch not in low, switch
    assert not re.search(r"schtasks[^\n]*/(run|change|end|create|delete)", low)


def test_daily_tab_registered_and_order_unchanged():
    assert ui.TAB_BUILDERS["Daily tasks"] is ui.DailyTasksTab
    assert ui.TAB_NAMES == ("Overview", "Daily tasks", "New Product Adding", "Products",
                           "Product DB", "Price Management", "Size Charts")  # task #400
    assert list(ui.TAB_BUILDERS) == list(ui.TAB_NAMES)
    assert ui.DEFAULT_TAB == "New Product Adding"
    assert set(ui.COMMANDS) == {"catalog_status", "inventory", "walk", "preview", "account_snapshot",
                                "overview_refresh", "price_management"}  # price_management: read-only (owner 2026-12-15)
    assert set(ui.TIMEOUTS) == set(ui.COMMANDS)


def test_daily_tab_has_exactly_one_button_refresh():
    cls = next(n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "DailyTasksTab")
    buttons = [c for c in ast.walk(cls)
               if isinstance(c, ast.Call) and _call_name(c)[1] in ("button", "Button", "Checkbutton")]
    assert len(buttons) == 1
    assert isinstance(buttons[0].args[1], ast.Constant) and buttons[0].args[1].value == "Refresh"


# --- optional real-Tk smoke test (skipped without a display) ---------------------

def test_daily_tab_renders_in_real_tk():
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0
                self.posted = []

            def post(self, fn, *args):
                self.posted.append((fn, args))

        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.DailyTasksTab(App(), frame)
        tab._apply(_status(is_today=False, stale=True, date="2026-11-23"))
        cards = tab.sections.winfo_children()
        assert len(cards) == 5
        assert cards[2].winfo_children()[0].cget("text") == "H&M stock update"
        # no latest-run panel, step table or stale banner (task #193), even when stale
        for attr in ("steps", "banner", "summary", "attention"):
            assert not hasattr(tab, attr)
        assert tab.errors.winfo_manager() == "pack"
        assert tab.collected_label.cget("text") == "collected 11:00:00"

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        assert not any(isinstance(w, ttk.Treeview) for w in walk(frame))
        texts = [w.cget("text") for w in walk(frame) if isinstance(w, tkinter.Label)]
        assert "Latest daily run" not in texts
        assert not any("not from today" in t for t in texts)
        buttons = [w for w in walk(frame) if isinstance(w, tkinter.Button)]
        assert [b.cget("text") for b in buttons] == ["Refresh"]
        tab._apply({"collected_at": NOW.isoformat(), "today": "2026-11-24",
                    "daily_run": {"is_today": True, "stale": False}, "tasks": [], "errors": []})
        assert tab.errors.winfo_manager() == ""
        tab._cancel_timer()
    finally:
        root.destroy()


def test_account_snapshot_step_is_warning_only():
    assert ui.step_level({"script": "account_snapshot.py", "status": "failed"}) == "warning"
    assert ui.step_level({"script": "account_snapshot.py", "status": "timeout"}) == "warning"
    assert ui.step_level({"name": "Account snapshot (account_snapshot.py)", "status": "failed"}) == "warning"
    assert ui.step_level({"script": "account_snapshot.py", "status": "ok"}) == "good"
    assert ui.step_level({"script": "upload_to_ozon.py", "status": "failed"}) == "critical"
    assert ui.step_level({"script": "crawler.py", "status": "timeout"}) == "critical"


# --- task display names + per-task sections (task #102) ---------------------------

LABELS = ["URLs checked", "Prices checked", "SKU prices updated", "Campaign limit prices updated",
          "SKU stock checked", "SKU stock updated"]
STOCK_LABELS = ["URLs checked", "SKU stock checked", "SKU stock updated"]
STOCK_TASKS = {"OzonSales_DailyStockUpdate", "OzonSales_DailyHMStockUpdate"}


def _labels_for(section):
    return STOCK_LABELS if section["task_name"] in STOCK_TASKS else LABELS


def test_task_display_name():
    assert ui.task_display_name("OzonSales_DailyStockUpdate") == "MS stock update"
    assert ui.task_display_name("ozonsales_dailystockupdate") == "MS stock update"
    assert ui.task_display_name("\\OzonSales_DAILYStockUpdate") == "MS stock update"
    assert ui.task_display_name("OzonSales_DailyHMStockUpdate") == "H&M stock update"
    assert ui.task_display_name("OzonSales_DailyPriceUpdate") == "Price update"
    assert ui.task_display_name("MandsOzonDailyRun") == "MandsOzonDailyRun"
    assert ui.task_display_name("Something Else") == "Something Else"
    assert ui.task_display_name(None) == ""


def test_build_task_rows_uses_display_name():
    rows = ui.build_task_rows({"tasks": [_task("OzonSales_DailyStockUpdate")]}, now=NOW)
    assert rows[0]["name"] == "MS stock update"
    assert rows[0]["task_name"] == "OzonSales_DailyStockUpdate"


def _blank(**kw):
    m = {k: None for k in ("urls_checked", "prices_checked", "sku_price_updated",
                           "campaign_limit_updated", "sku_stock_checked", "sku_stock_updated")}
    m.update(kw)
    return m


def _section_status(metrics):
    return {"today": "2026-11-25",
            "tasks": [_task("OzonSales_DailyStockUpdate", next_run="11/26/2026 1:00:00 AM"),
                      _task("OzonSales_DailyHMStockUpdate", next_run="11/26/2026 2:00:00 AM"),
                      _task("OzonSales_DailyPriceUpdate", next_run="11/26/2026 5:00:00 AM"),
                      _task("MandsOzonDailyRun", next_run="11/26/2026 4:00:00 AM")],
            "task_metrics": metrics}


METRICS = {
    "ms_stock": _blank(date="2026-11-25", urls_checked=2254, sku_stock_checked=12838,
                       sku_stock_updated=1760, prices_checked=99),
    "hm_stock": _blank(date="2026-11-25", urls_checked=300, sku_stock_checked=1500,
                       sku_stock_updated=40),
    "price": _blank(refresh_date="2026-11-25", update_date="2026-11-25", urls_checked=2100,
                    prices_checked=12000, sku_price_updated=350, campaign_limit_updated=120,
                    sku_stock_checked=5),
}


def test_sections_metrics_in_fixed_order():
    secs = ui.build_task_sections(_section_status(METRICS), now=NOW)
    assert [s["title"] for s in secs] == ["MS stock update", "H&M stock update",
                                          "MandsOzonDailyRun", "Price update"]
    assert [s["title"] for s in secs] == [r["name"] for r in
                                          ui.build_task_rows(_section_status(METRICS), now=NOW)]
    for s in secs:
        assert [m[0] for m in s["metrics"]] == _labels_for(s)
        if s["task_name"] in STOCK_TASKS:
            assert not any("price" in m[0].lower() for m in s["metrics"])
        assert set(s) >= {"title", "task_name", "next_run", "last_run", "result", "level",
                          "metrics", "note"}
        # the price card carries the price rule (owner 2026-12-17), the M&S stock card the colour check
        # (owner 2026-12-22), the others no note
        assert s["note"] == {"Price update": ui.PRICE_RULE_NOTE,
                             "MS stock update": ui.MS_COLOUR_RULE_NOTE}.get(s["title"])


def test_ms_stock_section_values():
    ms = ui.build_task_sections(_section_status(METRICS), now=NOW)[0]
    assert ms["task_name"] == "OzonSales_DailyStockUpdate"
    vals = {lbl: (v, lv) for lbl, v, lv in ms["metrics"]}
    assert vals["URLs checked"][0] == "2,254"
    assert vals["SKU stock checked"][0] == "12,838"
    assert vals["SKU stock updated"][0] == "1,760"
    assert list(vals) == STOCK_LABELS  # no price lines, even when the record has a price value
    assert all(lv == "good" for _, lv in vals.values())
    hm = ui.build_task_sections(_section_status(METRICS), now=NOW)[1]
    assert [(l, v) for l, v, _ in hm["metrics"]] == [
        ("URLs checked", "300"), ("SKU stock checked", "1,500"), ("SKU stock updated", "40")]


def test_price_section_values():
    price = next(s for s in ui.build_task_sections(_section_status(METRICS), now=NOW)
                 if s["title"] == "Price update")
    vals = {lbl: v for lbl, v, _ in price["metrics"]}
    assert vals == {"URLs checked": "2,100", "Prices checked": "12,000", "SKU prices updated": "350",
                    "Campaign limit prices updated": "120", "SKU stock checked": "—",
                    "SKU stock updated": "—"}


def test_mandsozon_and_none_values_are_dash():
    m = dict(METRICS, ms_stock=_blank(date="2026-11-25", urls_checked=10))
    secs = ui.build_task_sections(_section_status(m), now=NOW)
    run = next(s for s in secs if s["task_name"] == "MandsOzonDailyRun")
    assert all(v == "—" and lv == "muted" for _, v, lv in run["metrics"])
    assert run["note"] is None
    ms = secs[0]
    assert [v for _, v, _ in ms["metrics"]] == ["10", "—", "—"]
    assert len(run["metrics"]) == 6


def test_old_record_gives_warning_note():
    m = dict(METRICS, ms_stock=dict(METRICS["ms_stock"], date="2026-11-24"),
             price=dict(METRICS["price"], refresh_date="2026-11-23", update_date="2026-11-24"))
    secs = ui.build_task_sections(_section_status(m), now=NOW)
    assert secs[0]["note"] == "counts from 2026-11-24 (latest run not recorded)\n" + ui.MS_COLOUR_RULE_NOTE
    assert secs[0]["note_level"] == "warning"
    assert secs[1]["note"] is None
    price = next(s for s in secs if s["title"] == "Price update")
    assert price["note"] == "counts from 2026-11-23 (latest run not recorded)\n" + ui.PRICE_RULE_NOTE
    assert price["metrics"][0][1] == "2,100"  # older counts are still shown


@pytest.mark.parametrize("garbage", [None, {}, [], "x", 5, {"ms_stock": "bad"},
                                     {"price": None, "ms_stock": [1, 2]},
                                     {"ms_stock": {"urls_checked": "lots", "date": 7}}])
def test_garbage_task_metrics_never_raises(garbage):
    secs = ui.build_task_sections(_section_status(garbage), now=NOW)
    assert len(secs) == 4
    for s in secs:
        assert [m[0] for m in s["metrics"]] == _labels_for(s)
        assert all(v == "—" for _, v, _ in s["metrics"])


@pytest.mark.parametrize("status", [None, "x", {"tasks": "bad"}, {"tasks": [None, 5]}])
def test_sections_garbage_status(status):
    secs = ui.build_task_sections(status, now=NOW)
    assert isinstance(secs, list)
    for s in secs:
        assert len(s["metrics"]) == len(_labels_for(s))


# --- stock examples panel (task #201) ------------------------------------------------

EXAMPLES = [
    {"offer_id": "MS-1-42", "sku": 1234567, "stock_before": 5, "stock_after": 0,
     "url": "https://www.marksandspencer.com.tr/tr-tr/some-very-long-product-name-that-goes-on-p-123456"},
    {"offer_id": "MS-2-M", "sku": None, "url": None, "stock_before": None, "stock_after": 2000},
]


ROW_KEYS = {"offer_text", "offer_copy", "size_text", "url", "url_text", "last_text", "current_text"}


def test_stock_example_columns():
    assert ui.STOCK_EXAMPLE_COLUMNS == ("Offer ID", "Size", "URL", "Last stock in Ozon",
                                        "Current stock in Ozon")
    # the Ozon SKU column is gone from the display (task #233)
    assert "Ozon SKU" not in ui.STOCK_EXAMPLE_COLUMNS
    assert "Ozon SKU" not in SOURCE


def test_build_stock_examples_formats_rows():
    rows = ui.build_stock_examples({"examples": EXAMPLES})
    assert rows[0]["offer_text"] == "MS-1-42" and rows[0]["offer_copy"] == "MS-1-42"
    assert rows[0]["size_text"] == "42"  # no `size` (older line) -> offer_id tail
    assert rows[0]["url"] == EXAMPLES[0]["url"]
    assert len(rows[0]["url_text"]) <= ui.URL_TEXT_MAX
    assert rows[0]["url_text"].endswith("p-123456") and "://" not in rows[0]["url_text"]
    assert (rows[0]["last_text"], rows[0]["current_text"]) == ("5", "0")
    # the SKU is not shown any more (task #233); the offer_id stays copyable
    assert rows[1] == {"offer_text": "MS-2-M", "offer_copy": "MS-2-M", "size_text": "M", "url": None,
                       "url_text": "—", "last_text": "—", "current_text": "2,000"}
    assert all(set(r) == ROW_KEYS for r in rows)
    short = ui.build_stock_examples({"examples": [
        {"offer_id": "HM-1", "sku": 9, "url": "https://www2.hm.com/tr_tr/productpage.1.html",
         "stock_before": 1, "stock_after": 5}]})[0]
    assert short["url_text"] == "productpage.1.html"


@pytest.mark.parametrize("bad", [None, "x", 5, [], [1, 2], {"examples": "x"},
                                 {"examples": [None, "a", 3]}, {"examples": None}])
def test_build_stock_examples_never_raises(bad):
    assert ui.build_stock_examples(bad) == []


def test_build_stock_examples_missing_everything_is_dash():
    row = ui.build_stock_examples({"examples": [{"url": "ftp://x"}]})[0]
    assert row == {"offer_text": "—", "offer_copy": None, "size_text": "—", "url": None,
                   "url_text": "—", "last_text": "—", "current_text": "—"}


def test_build_stock_examples_size_passed_through_and_fallback():
    rows = ui.build_stock_examples({"examples": [
        {"offer_id": "MS-T1-BLACK-42", "sku": 123, "size": "42 (UK 14REG)"},
        {"offer_id": "HM-1185566013-XS/S", "sku": 9, "size": "XS/S"},
        {"offer_id": "HM-9", "sku": 9},          # one hyphen -> no tail fallback
        {"offer_id": "MS-A-B-38", "size": ""},   # empty size -> tail
        {"offer_id": 5, "sku": [1], "size": None},
    ]})
    assert [r["size_text"] for r in rows] == ["42 (UK 14REG)", "XS/S", "—", "38", "—"]
    assert rows[0]["offer_text"] == "MS-T1-BLACK-42" and rows[0]["offer_copy"] == "MS-T1-BLACK-42"
    assert rows[2]["offer_text"] == "HM-9"
    # a numeric offer_id goes through _text(), the copy value matches what is shown
    assert rows[4]["offer_text"] == "5" and rows[4]["offer_copy"] == "5"
    assert all("sku_text" not in r for r in rows)


def test_sections_examples_only_on_stock_cards():
    m = dict(METRICS, ms_stock=dict(METRICS["ms_stock"], examples=EXAMPLES),
             hm_stock=dict(METRICS["hm_stock"], examples=EXAMPLES[:1]),
             price=dict(METRICS["price"], examples=EXAMPLES))
    secs = {s["task_name"]: s for s in ui.build_task_sections(_section_status(m), now=NOW)}
    assert len(secs["OzonSales_DailyStockUpdate"]["examples"]) == 2
    assert len(secs["OzonSales_DailyHMStockUpdate"]["examples"]) == 1
    assert secs["OzonSales_DailyStockUpdate"]["examples_title"] == "3 random stock updates (2026-11-25)"
    assert secs["OzonSales_DailyPriceUpdate"]["examples"] == []
    assert secs["MandsOzonDailyRun"]["examples"] == []
    assert secs["OzonSales_DailyPriceUpdate"]["examples_title"] == ""
    # no examples key (older records) -> [] but still a stock-card title
    secs = ui.build_task_sections(_section_status(METRICS), now=NOW)
    assert secs[0]["examples"] == [] and secs[0]["examples_title"].startswith("3 random")


# --- click-to-copy Offer ID, no Ozon SKU column (task #233) ---------------------------

def test_build_stock_examples_offer_copy():
    rows = ui.build_stock_examples({"examples": [
        {"offer_id": "MS-1-42"}, {"offer_id": "  MS-3-L "}, {"offer_id": None}, {"offer_id": ""},
        {"offer_id": "   "}, {"offer_id": "—"}, {"sku": 7}]})
    assert [r["offer_copy"] for r in rows] == ["MS-1-42", "MS-3-L", None, None, None, None, None]
    assert [r["offer_text"] for r in rows] == ["MS-1-42", "MS-3-L", "—", "—", "—", "—", "—"]
    assert all(set(r) == ROW_KEYS for r in rows)


class _Clip:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def clipboard_clear(self):
        self.calls.append(("clear",))

    def clipboard_append(self, text):
        if self.fail:
            raise RuntimeError("clipboard busy")
        self.calls.append(("append", text))


def test_copy_to_clipboard_copies_full_offer_id():
    clip = _Clip()
    assert ui.copy_to_clipboard(clip, "MS-1-42") is True
    assert clip.calls == [("clear",), ("append", "MS-1-42")]
    clip = _Clip()
    assert ui.copy_to_clipboard(clip, "  MS-T61004100-BLACK-42 ") is True
    assert clip.calls == [("clear",), ("append", "MS-T61004100-BLACK-42")]


@pytest.mark.parametrize("bad", [None, "", "   ", "—", " — ", 5, 3.5, ["MS-1-42"], b"MS-1-42"])
def test_copy_to_clipboard_refuses_without_touching_widget(bad):
    clip = _Clip()
    assert ui.copy_to_clipboard(clip, bad) is False
    assert clip.calls == []


def test_copy_to_clipboard_widget_error_is_false():
    assert ui.copy_to_clipboard(_Clip(fail=True), "MS-1-42") is False
    assert ui.copy_to_clipboard(object(), "MS-1-42") is False  # no clipboard methods at all
    assert ui.copy_to_clipboard(None, "MS-1-42") is False


class _FakeHint(_FakeWidget):
    def __init__(self, exists=True):
        super().__init__()
        self.exists = exists

    def winfo_exists(self):
        if self.exists is None:
            raise RuntimeError("invalid command name")  # like a destroyed Tk widget
        return self.exists


def test_copy_offer_feedback_and_restore(monkeypatch):
    tab = _fake_tab(monkeypatch)  # built with __new__: no _copy_after_id attribute yet
    calls = []
    monkeypatch.setattr(ui, "copy_to_clipboard", lambda w, t: calls.append((w, t)) or True)
    hint = _FakeHint()
    tab._copy_offer("MS-1-42", hint)
    assert calls == [(tab.app.root, "MS-1-42")]
    assert hint.config == {"text": "copied MS-1-42", "fg": ui.STATUS["good"]}
    (aid, (ms, restore)), = tab.app.root.pending.items()
    assert ms == ui.COPY_FEEDBACK_MS and tab._copy_after_id == aid
    # a second click restarts the feedback time: one pending restore only
    tab._copy_offer("MS-2-M", hint)
    assert tab.app.root.cancelled == [aid] and len(tab.app.root.pending) == 1
    assert hint.config["text"] == "copied MS-2-M"
    _, (_, restore) = next(iter(tab.app.root.pending.items()))
    restore()
    assert hint.config == {"text": ui.STOCK_EXAMPLES_COPY_HINT, "fg": ui.MUTED}
    assert tab._copy_after_id is None


def test_copy_offer_restore_survives_rerender(monkeypatch):
    tab = _fake_tab(monkeypatch)
    monkeypatch.setattr(ui, "copy_to_clipboard", lambda w, t: True)
    for gone in (False, None):  # destroyed hint: winfo_exists False, or it raises
        hint = _FakeHint()
        tab._copy_offer("MS-1-42", hint)
        hint.exists = gone
        hint.config.clear()
        tab.app.root.pending.pop(tab._copy_after_id)[1]()  # must not raise
        assert hint.config == {}


def test_copy_offer_failed_copy_leaves_hint(monkeypatch):
    tab = _fake_tab(monkeypatch)
    monkeypatch.setattr(ui, "copy_to_clipboard", lambda w, t: False)
    hint = _FakeHint()
    tab._copy_offer("MS-1-42", hint)
    assert hint.config == {} and tab.app.root.pending == {}


def _click(widget):
    """Runs widget's <Button-1> binding without mapping the window (event_generate needs a
    viewable widget): the %-fields get harmless values, %W the widget itself."""
    script = widget.bind("<Button-1>")
    assert script
    widget.tk.eval(re.sub(r"%[A-Za-z#]", lambda m: widget._w if m.group() == "%W" else "0", script))


def test_offer_id_click_to_copy_in_real_tk(monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    calls = []
    # never touch the owner's real clipboard from a test
    monkeypatch.setattr(ui, "copy_to_clipboard", lambda w, t: calls.append((w, t)) or True)
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0

            def post(self, fn, *args):
                pass

        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.DailyTasksTab(App(), frame)
        tab._cancel_timer()
        examples = EXAMPLES + [{"offer_id": None, "sku": 5, "stock_before": 1, "stock_after": 2}]
        status = _section_status(dict(METRICS, ms_stock=dict(METRICS["ms_stock"], examples=examples)))
        tab._apply(status)
        tab._cancel_timer()

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        labels = [w for w in walk(frame) if isinstance(w, tkinter.Label)]
        texts = [w.cget("text") for w in labels]
        assert "Ozon SKU" not in texts
        hints = [w for w in labels if w.cget("text") == ui.STOCK_EXAMPLES_COPY_HINT]
        assert len(hints) == 1  # MS card has rows; the H&M card's empty state gets no hint
        hint = hints[0]
        box = hint.master
        heads = [box.grid_slaves(row=1, column=c)[0].cget("text")
                 for c in range(len(ui.STOCK_EXAMPLE_COLUMNS))]
        assert tuple(heads) == ui.STOCK_EXAMPLE_COLUMNS
        assert int(hint.grid_info()["row"]) == 2 + len(examples)
        offers = [box.grid_slaves(row=r, column=0)[0] for r in range(2, 2 + len(examples))]
        assert [o.cget("text") for o in offers] == ["MS-1-42", "MS-2-M", "—"]
        for o in offers[:2]:
            assert o.bind("<Button-1>") and str(o.cget("cursor")) == "hand2"
        assert not offers[2].bind("<Button-1>") and str(offers[2].cget("cursor")) == ""
        assert [box.grid_slaves(row=2, column=c)[0].cget("text") for c in (1, 3, 4)] == ["42", "5", "0"]
        buttons = [w for w in walk(frame) if isinstance(w, tkinter.Button)]
        assert [b.cget("text") for b in buttons] == ["Refresh"]

        def run_pending_restore():
            aid = tab._copy_after_id
            script = root.tk.splitlist(root.tk.call("after", "info", aid))[0]
            root.tk.call("after", "cancel", aid)
            root.tk.eval(script)

        _click(offers[0])
        assert calls == [(root, "MS-1-42")]
        assert hint.cget("text") == "copied MS-1-42"
        run_pending_restore()
        assert hint.cget("text") == ui.STOCK_EXAMPLES_COPY_HINT and tab._copy_after_id is None

        # click, then the 60 s re-render destroys the panel before the restore runs
        _click(offers[1])
        assert calls[-1] == (root, "MS-2-M") and hint.cget("text") == "copied MS-2-M"
        tab._apply(status)
        tab._cancel_timer()
        assert not hint.winfo_exists()
        run_pending_restore()
        assert errors == []
    finally:
        root.destroy()


# --- 'Fix product errors' card (task #241) ---------------------------------------------

@pytest.fixture(autouse=True)
def _show_fix_errors_card(request, monkeypatch):
    """Task #428 hides the 'Fix product errors' card for now (HIDDEN_TASKS); its card builder stays for
    the undo, so the fix-errors tests below run with it shown again."""
    if request.node.name.startswith("test_fix_errors"):
        monkeypatch.setattr(ui, "HIDDEN_TASKS", ())

FIX_LABELS = ["Products with errors", "Not for sale", "Archived: older than 3 months",
              "Archived: other rules", "Fixed (re-imported)", "Left for the owner"]
FIX_ENTRY = {"source": "product_error_fixes_history.jsonl", "date": "2026-11-25",
             "finished_at": "2026-11-25T03:31:02+00:00", "apply": True, "not_for_sale": 2469,
             "with_errors": 1234, "old_errors": 8, "archived": 80, "archived_old": 8,
             "archive_fbo_pending": 1, "archive_failed": 0, "imported": 12, "import_failed": 0,
             "reported": 51, **_blank()}


def _fix_status(entry=None, **extra_metrics):
    st = _section_status(dict(METRICS, **extra_metrics))
    st["tasks"] = st["tasks"] + [_task("OzonSales_DailyFixProductErrors",
                                       next_run="11/26/2026 6:30:00 AM")]
    if entry is not None:
        st["task_metrics"]["fix_errors"] = entry
    return st


def _fix_card(status):
    return next(s for s in ui.build_task_sections(status, now=NOW)
                if s["task_name"] == "OzonSales_DailyFixProductErrors")


def test_fix_errors_card_labels_and_values():
    card = _fix_card(_fix_status(FIX_ENTRY))
    assert card["title"] == "Fix product errors"
    assert [m[0] for m in card["metrics"]] == FIX_LABELS
    assert [(v, lv) for _, v, lv in card["metrics"]] == [
        ("1,234", "good"), ("2,469", "good"), ("8", "good"), ("72", "good"), ("12", "good"),
        ("51", "good")]
    assert card["note"] is None and card["note_level"] is None
    assert card["examples"] == [] and card["examples_title"] == ""
    # the full scheduler path (\OzonSales_DailyFixProductErrors) is matched too
    st = _fix_status(FIX_ENTRY)
    st["tasks"][-1]["name"] = r"\OzonSales_DailyFixProductErrors"
    card = next(s for s in ui.build_task_sections(st, now=NOW) if s["title"] == "Fix product errors")
    assert card["task_name"] == r"\OzonSales_DailyFixProductErrors"
    assert [m[0] for m in card["metrics"]] == FIX_LABELS
    assert [m[1] for m in card["metrics"]][0] == "1,234"


def test_fix_errors_card_without_entry_is_all_dash():
    card = _fix_card(_fix_status())
    assert [m[0] for m in card["metrics"]] == FIX_LABELS
    assert all(v == "—" and lv == "muted" for _, v, lv in card["metrics"])
    assert card["note"] is None


def test_fix_errors_other_rules_and_old_lines():
    vals = lambda e: [v for _, v, _ in ui.fix_errors_metrics(e, "2026-11-25")[0]]
    # a line from before task #240: no archived_old -> "other rules" shows every archive
    old = dict(FIX_ENTRY, archived_old=None, old_errors=None, archived=72)
    assert vals(old)[2:4] == ["—", "72"]
    assert vals(dict(FIX_ENTRY, archived=None))[2:4] == ["8", "—"]
    assert vals(dict(FIX_ENTRY, archived=8, archived_old=8))[3] == "0"
    assert vals(dict(FIX_ENTRY, archived=3, archived_old=8))[3] == "—"  # inconsistent -> unknown
    assert vals(dict(FIX_ENTRY, archived=10, archived_old="x"))[3] == "—"


def test_fix_errors_card_notes():
    stale = _fix_card(_fix_status(dict(FIX_ENTRY, date="2026-11-24", apply=False, archive_failed=3)))
    assert stale["note"] == "counts from 2026-11-24 (latest run not recorded)"
    assert stale["note_level"] == "warning"
    assert [v for _, v, _ in stale["metrics"]][0] == "1,234"  # older counts are still shown
    dry = _fix_card(_fix_status(dict(FIX_ENTRY, apply=False, archived=None, archived_old=None,
                                     imported=None, archive_failed=None, import_failed=None)))
    assert dry["note"] == "latest run was a dry run (nothing changed on Ozon)"
    assert dry["note_level"] == "warning"
    assert [v for _, v, _ in dry["metrics"]] == ["1,234", "2,469", "—", "—", "—", "51"]
    failed = _fix_card(_fix_status(dict(FIX_ENTRY, archive_failed=2, import_failed=1234)))
    assert failed["note"] == "archive failed 2, import failed 1,234"
    assert failed["note_level"] == "warning"
    only_import = _fix_card(_fix_status(dict(FIX_ENTRY, archive_failed=None, import_failed=5)))
    assert only_import["note"] == "archive failed 0, import failed 5"
    # apply unknown (None) is not called a dry run
    assert _fix_card(_fix_status(dict(FIX_ENTRY, apply=None)))["note"] is None


def test_fix_errors_card_leaves_other_cards_unchanged():
    with_fix = {s["task_name"]: s for s in ui.build_task_sections(_fix_status(FIX_ENTRY), now=NOW)}
    without = {s["task_name"]: s for s in ui.build_task_sections(_section_status(METRICS), now=NOW)}
    assert set(with_fix) - set(without) == {"OzonSales_DailyFixProductErrors"}
    for name, sec in without.items():
        assert with_fix[name] == sec


@pytest.mark.parametrize("bad", [None, "x", 5, [], [1, 2], {"date": 7, "apply": "no"},
                                 {"with_errors": "lots", "archived": True, "archived_old": [1]},
                                 {"date": None, "archive_failed": "2", "import_failed": -1},
                                 {"archived": 2 ** 70, "archived_old": 1.5}])
def test_fix_errors_garbage_never_raises(bad):
    metrics, note, level = ui.fix_errors_metrics(bad, "2026-11-25")
    assert [m[0] for m in metrics] == FIX_LABELS
    assert note is None or isinstance(note, str)
    assert level in (None, "warning")
    for today in (None, 5, "", object()):
        assert len(ui.fix_errors_metrics(bad, today)[0]) == 6
    card = _fix_card(_fix_status(bad))
    assert [m[0] for m in card["metrics"]] == FIX_LABELS


def test_fix_errors_card_from_task_status(tmp_path):
    """End to end: a real history line read by task_status, shown on the card."""
    import json
    import task_status as ts
    (tmp_path / "product_error_fixes_history.jsonl").write_text(json.dumps(
        {"at": "2026-12-02T03:30:28+00:00", "apply": True, "not_for_sale": 469,
         "counts": {"archive:SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT": 72,
                    "report:SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT": 59, "fix:DESCRIPTION_DECLINE": 12},
         "build_problems": 0, "archived": 72, "archive_fbo_pending": 0, "archive_failed": 0,
         "imported": 12, "import_failed": 0}) + "\n", encoding="utf-8")
    metrics, _ = ts.load_task_metrics(tmp_path)
    st = _fix_status(metrics["fix_errors"])
    st["today"] = metrics["fix_errors"]["date"]
    card = _fix_card(st)
    assert [(l, v) for l, v, _ in card["metrics"]] == [
        ("Products with errors", "143"), ("Not for sale", "469"),
        ("Archived: older than 3 months", "—"), ("Archived: other rules", "72"),
        ("Fixed (re-imported)", "12"), ("Left for the owner", "59")]
    assert card["note"] is None


# --- task #401: the H&M stock check every 30 min, the retired 02:00 card ------------------------------------

def test_hm_rolling_card_and_the_disabled_02_00_card():
    entry = {"urls_checked": 140, "sku_stock_checked": 2310, "sku_stock_updated": 85, "date": "2026-11-24",
             "runs": 22, "runs_skipped": 1, "apply": True,
             "examples": [{"offer_id": "HM-1234567001-S", "url": "https://www2.hm.com/tr_tr/productpage.1234567001.html",
                           "stock_before": 0, "stock_after": 2, "size": "S"}]}
    status = {"today": "2026-11-24", "task_metrics": {"hm_rolling": entry},
              "tasks": [_task("OzonSales_HMRollingStock", next_run="11/24/2026 11:35:00 AM"),
                        _task("OzonSales_DailyHMStockUpdate", state="Disabled", status="Disabled",
                              next_run="N/A")]}
    secs = {s["task_name"]: s for s in ui.build_task_sections(status, NOW)}
    card = secs["OzonSales_HMRollingStock"]
    assert card["title"] == "H&M stock (every 30 min)" == ui.task_display_name("OzonSales_HMRollingStock")
    # owner 2026-12-16: the three stock counts, then the stock age row (dashes without hm_stock_age)
    assert card["metrics"][:3] == [("URLs checked", "140", "good"), ("SKU stock checked", "2,310", "good"),
                                   ("SKU stock updated", "85", "good")]
    assert [m[0] for m in card["metrics"][3:]] == ["Up to date (last 24 h)", "Updated in 24-48 hours",
                                                   "Updated in 48-72 hours", "Updated in 72-96 hours",
                                                   "Older than 96 h or never read"]
    assert card["note"] == "today: 22 run(s), 1 skipped" and card["note_level"] == "muted"
    assert card["examples"][0]["offer_text"] == "HM-1234567001-S" and card["examples_title"].startswith(
        "3 random stock updates (2026-11-24)")
    # owner 2026-12-16: the retired 02:00 card is hidden while its task is disabled
    assert "OzonSales_DailyHMStockUpdate" not in secs
    # a dry-run day says so; no line today: dashes
    status["task_metrics"]["hm_rolling"] = dict(entry, apply=False)
    card = {s["task_name"]: s for s in ui.build_task_sections(status, NOW)}["OzonSales_HMRollingStock"]
    assert card["note"] == "today: 22 run(s), 1 skipped · dry run (nothing pushed to Ozon)"
    assert card["note_level"] == "warning"
    status["task_metrics"] = {}
    card = {s["task_name"]: s for s in ui.build_task_sections(status, NOW)}["OzonSales_HMRollingStock"]
    assert [m[1] for m in card["metrics"]] == ["—"] * 8 and card["note"] is None
    assert ui.TASK_METRIC_APPLIES["hm_rolling"] == ui.TASK_SECTION_FIELDS["hm_rolling"] == (
        "urls_checked", "sku_stock_checked", "sku_stock_updated")
    assert "hm_rolling" in ui.STOCK_EXAMPLE_KEYS


# --- task #428: no AI spend card, merge / content / fix cards hidden, stock cards side by side ------------------

def _t428_status(**extra):
    st = {"today": "2026-11-24", "collected_at": NOW.isoformat(), "errors": [],
          "task_metrics": {"ms_stock": _blank(date="2026-11-24", urls_checked=10)},
          "ai_spend": {"today": {"usd": 0.5, "calls": 3}, "days": []},
          "tasks": [_task("OzonSales_DailyStockUpdate", next_run="11/25/2026 1:00:00 AM"),
                    _task("OzonSales_HMRollingStock", next_run="11/24/2026 11:35:00 AM"),
                    _task("OzonSales_DailyPriceUpdate", next_run="11/25/2026 5:00:00 AM"),
                    _task("OzonSales_DailyLookalikeMerge", next_run="11/25/2026 5:45:00 AM"),
                    _task("OzonSales_DailyContent", next_run="11/25/2026 7:30:00 AM"),
                    _task("OzonSales_DailyFixProductErrors", next_run="11/25/2026 6:30:00 AM")]}
    st.update(extra)
    return st


def test_t428_no_ai_spend_and_hidden_cards():
    st = _t428_status()
    secs = ui.build_task_sections(st, NOW)
    names = [s["task_name"] for s in secs]
    assert not any(s["title"] == ui.AI_SPEND_TITLE for s in secs)
    assert names == [r["task_name"] for r in ui.build_task_rows(st, NOW) if not ui._hidden_row(r)]
    assert set(names) == {"OzonSales_DailyStockUpdate", "OzonSales_HMRollingStock", "OzonSales_DailyPriceUpdate"}
    assert ui.HIDDEN_TASKS == ("ozonsales_dailylookalikemerge", "ozonsales_dailycontent",
                               "ozonsales_dailyfixproducterrors")
    # hidden whatever their state, and the full scheduler path too
    st["tasks"][3]["name"] = r"\OzonSales_DailyLookalikeMerge"
    assert "OzonSales_DailyLookalikeMerge" not in str([s["task_name"] for s in ui.build_task_sections(st, NOW)])


def test_t428_stock_cards_share_a_row_group():
    secs = {s["task_name"]: s for s in ui.build_task_sections(_t428_status(), NOW)}
    assert secs["OzonSales_DailyStockUpdate"]["row_group"] == secs["OzonSales_HMRollingStock"]["row_group"] == "stock"
    assert secs["OzonSales_DailyPriceUpdate"]["row_group"] is None
    # the H&M card keeps its stock-age row
    assert len(secs["OzonSales_HMRollingStock"]["metrics"]) == 8


def test_t428_collect_daily_status_has_no_ai_spend(monkeypatch):
    monkeypatch.setattr(ui.task_status, "collect_status", lambda: {"tasks": [], "errors": []})
    monkeypatch.setattr(ui, "collect_new_products_panel", lambda: None)
    called = []
    monkeypatch.setattr(ui, "collect_ai_spend", lambda *a, **k: called.append(1) or (None, None))
    assert "ai_spend" not in ui.collect_daily_status() and called == []


def test_t428_stock_cards_render_side_by_side_in_real_tk():
    tkinter = pytest.importorskip("tkinter")
    from tkinter import ttk
    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()

        class App:
            def __init__(self):
                self.root, self.tk, self.ttk, self.dpi = root, tkinter, ttk, 1.0

            def post(self, fn, *args):
                pass

        frame = tkinter.Frame(root, bg=ui.BG)
        tab = ui.DailyTasksTab(App(), frame)
        tab._apply(_t428_status())
        children = tab.sections.winfo_children()
        assert len(children) == 2   # the stock row + the price card
        row = children[0]
        cards = row.winfo_children()
        assert [c.winfo_manager() for c in cards] == ["grid", "grid"]
        assert [int(c.grid_info()["column"]) for c in cards] == [0, 1]
        assert [c.winfo_children()[0].cget("text") for c in cards] == ["H&M stock (every 30 min)", "MS stock update"]   # build order (next run)
        for col in (0, 1):
            assert int(row.grid_columnconfigure(col)["weight"]) == 1
            assert row.grid_columnconfigure(col)["uniform"] == "row_stock"
        assert children[1].winfo_manager() == "pack"
        # only one of the two: full width (packed, no row frame)
        st = _t428_status()
        st["tasks"] = [t for t in st["tasks"] if t["name"] != "OzonSales_HMRollingStock"]
        tab._apply(st)
        children = tab.sections.winfo_children()
        assert len(children) == 2 and all(c.winfo_manager() == "pack" for c in children)
        assert children[0].winfo_children()[0].cget("text") == "MS stock update"
        tab._apply({"tasks": None, "task_metrics": "x"})   # missing data never raises
        tab._cancel_timer()
    finally:
        root.destroy()


# --- task #460: the 'Oysho (nightly)' card ----------------------------------------------------------------

OYSHO_ENTRY = {"date": "2026-11-24", "finished_at": "2026-11-24T04:10:00", "apply": True, "error": None,
               "catalogue_colours": 812, "catalogue_complete": True, "catalogue_error": None,
               "stock_live": 71, "stock_changed": 9, "stock_note": None,
               "new_candidates": 640, "new_created": 112, "new_not_imported": 8}


def _oysho_status(entry):
    st = _status()
    st["tasks"] = [_task("OzonSales_Oysho", last_run="11/24/2026 12:30:00 AM", next_run="11/25/2026 12:30:00 AM")]
    st["task_metrics"] = {"oysho": entry} if entry is not None else {}
    return st


def test_oysho_card_six_metrics():
    secs = ui.build_task_sections(_oysho_status(OYSHO_ENTRY), NOW)
    assert len(secs) == 1 and secs[0]["title"] == "Oysho (nightly)"
    assert secs[0]["metrics"] == [("Catalogue colours", "812", "good"), ("Stock: live offers", "71", "good"),
                                  ("Stock changed", "9", "good"), ("New offers created", "112", "good"),
                                  ("Not imported", "8", "warning"), ("Candidates", "640", "good")]
    assert secs[0]["note"] is None and secs[0]["examples"] == []
    assert ui.task_title_bar("OzonSales_Oysho") == ui.BRAND_COLORS["Oysho"]


def test_oysho_card_missing_history_dashes():
    secs = ui.build_task_sections(_oysho_status(None), NOW)
    assert secs[0]["title"] == "Oysho (nightly)"
    assert [v for _, v, _ in secs[0]["metrics"]] == [ui.DASH] * 6 and secs[0]["note"] is None


def test_oysho_card_notes():
    _, note, level = ui.oysho_metrics(dict(OYSHO_ENTRY, date="2026-11-23"), "2026-11-24")
    assert note == "counts from 2026-11-23 (latest run not recorded)" and level == "warning"
    _, note, level = ui.oysho_metrics(dict(OYSHO_ENTRY, apply=False), "2026-11-24")
    assert note == ui.OYSHO_DRY_RUN_NOTE and level == "warning"
    _, note, level = ui.oysho_metrics(dict(OYSHO_ENTRY, catalogue_complete=False, catalogue_error="2 not read"),
                                      "2026-11-24")
    assert note == "catalogue read incomplete (2 not read)" and level == "warning"
    metrics, note, level = ui.oysho_metrics(dict(OYSHO_ENTRY, error="RuntimeError: boom", stock_live=None,
                                                 new_created=None), "2026-11-24")
    assert note == "error: RuntimeError: boom" and level == "critical"
    assert metrics[1][1] == ui.DASH and metrics[3][1] == ui.DASH
    for bad in (None, "x", [1], {"stock_live": "lots"}):
        m, _, _ = ui.oysho_metrics(bad, "2026-11-24")
        assert len(m) == 6
