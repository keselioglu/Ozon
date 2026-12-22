"""Offline tests for planner_ui.pyw's data/plan logic -- no Tk window, no network."""
import ast
import importlib.machinery
import importlib.util
import os
import re

import pytest

import daily_plan

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(ROOT, "planner_ui.pyw")
TODAY = "2026-11-24"


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", APP_PATH)
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()


def _inventory():
    cats = {lbl: {"live_offers": 0, "crawled_not_live_offers": 0, "deferred_offers": 0,
                  "discovered_not_live_offers_est": 0} for lbl in daily_plan.CATEGORY_LABELS.values()}
    cats["Pajama"].update(live_offers=100, crawled_not_live_offers=40, deferred_offers=10,
                          discovered_not_live_offers_est=50)
    cats["Socks"].update(live_offers=20, crawled_not_live_offers=5, deferred_offers=0,
                         discovered_not_live_offers_est=5)
    return {
        "built": "2026-11-24T05:00:00",
        "brands": {"M&S": {"categories": cats}, "H&M": {"live": 1200, "add_pipeline": False}},
        "created_history": [
            {"date": "2026-11-17", "created_total": 99, "by_category": {"Pajama": 99}},  # outside 7d
            {"date": "2026-11-20", "created_total": 30, "by_category": {"Pajama": 20, "Socks": 10}},
            {"date": TODAY, "created_total": 7, "by_category": {"Pajama": 7}},
        ],
    }


CATALOG = {"built": "2026-11-24T14:20:19",
           "brands": {"M&S": {"live": 12838, "for_sale": 6243, "stock_fresh": 12114, "price_fresh": 12838},
                      "H&M": {"live": 1273, "for_sale": 310, "stock_fresh": 1270, "price_fresh": 0},
                      "Other": {"live": 0}}}


def test_file_parses():
    with open(APP_PATH, encoding="utf-8") as f:
        ast.parse(f.read())


def test_import_does_not_open_tk():
    assert "tkinter" not in ui.__dict__  # Tk is only imported inside PlannerApp


# --- build_rows ---------------------------------------------------------------

def test_build_rows_numbers_and_days_of_supply():
    created = ui.created_from_history(_inventory(), TODAY)
    day = {"total": 500, "allocations": {"M&S": {"Pajama": 20}}, "fill_remainder": True}
    rows = ui.build_rows(_inventory(), CATALOG, day, created)
    by = {(r["brand"], r["category"]): r for r in rows}
    assert len(rows) == 2 * len(daily_plan.CATEGORY_LABELS)  # one row per category per brand
    pj = by[("M&S", "Pajama")]
    assert (pj["live"], pj["crawled_not_live"], pj["deferred"], pj["discovered_est"]) == (100, 40, 10, 50)
    assert pj["created_today"] == 7
    assert pj["created_7d"] == 27  # 20 + 7, the 2026-11-17 entry is outside the window
    assert pj["allocation"] == 20
    assert pj["pool"] == 100
    assert pj["days_of_supply"] == 5.0
    socks = by[("M&S", "Socks")]
    assert socks["allocation"] == 0 and socks["days_of_supply"] is None
    assert socks["created_7d"] == 10


def test_build_rows_hm_editable_per_category():
    day = {"total": 100, "allocations": {"H&M": {"Dress": 20}}, "fill_remainder": False}
    hm_inv = {"counts": {"Dress": {"products": 30, "offers": 120}}}
    rows = ui.build_rows(_inventory(), CATALOG, day, {}, hm_inv, {"Dress": 4})
    hm = {r["category"]: r for r in rows if r["brand"] == "H&M"}
    assert list(hm) == list(daily_plan.CATEGORY_LABELS.values())
    assert all(ui.is_editable(r) for r in rows)
    d = hm["Dress"]
    assert (d["discovered_est"], d["allocation"], d["created_today"], d["pool"]) == (120, 20, 4, 120)
    assert d["days_of_supply"] == 6.0
    assert ui.fmt_cell("allocation", d) == "20"
    no_inv = [r for r in ui.build_rows(_inventory(), CATALOG, day, {}) if r["brand"] == "H&M"]
    assert all(r["discovered_est"] is None for r in no_inv)


def test_build_rows_with_no_cached_files():
    rows = ui.build_rows(None, None, daily_plan.plan_for_date(daily_plan.default_plan(), TODAY), None)
    assert all(r["live"] in (0, None) for r in rows)


def test_merge_created_today_uses_fresh_split():
    created = ui.created_from_history(_inventory(), TODAY)
    merged = ui.merge_created_today(created, {("M&S", "Pajama"): 12, ("M&S", "Dress"): 3, ("H&M", "Top"): 9})
    assert merged["today"] == {"Pajama": 12, "Dress": 3}
    assert merged["7d"]["Pajama"] == 32
    assert merged["7d"]["Dress"] == 3


def test_created_today_total_and_deferred():
    assert ui.created_today_total({"date": TODAY, "new_offer_ids": ["a", "b"]}, TODAY) == 2
    assert ui.created_today_total({"date": "2026-11-23", "new_offer_ids": ["a"]}, TODAY) == 0
    assert ui.created_today_total(None, TODAY) == 0
    assert ui.deferred_count([{}, {}]) == 2
    assert ui.deferred_count(None) == 0


def test_quota_text_unknown_when_missing():
    assert ui.quota_text(None)[0] == "unknown"
    assert ui.quota_text({"limit": None, "usage": 3})[0] == "unknown"
    assert ui.quota_text({"limit": 2000, "usage": 120, "reset_at": "x"})[0] == "120 / 2,000"


def test_brand_cards_skip_empty_brands():
    cards = ui.brand_cards(CATALOG)
    assert [c[0] for c in cards] == ["M&S", "H&M"]
    assert "6,243 for sale" in cards[0][2]


# --- plan editing -------------------------------------------------------------

def test_day_keys_cover_default_and_next_7_days():
    keys = ui.day_keys(TODAY)
    assert keys[0] == "Default"
    assert keys[1] == TODAY
    assert keys[-1] == "2026-12-01"
    assert len(keys) == 1 + 1 + 7
    assert ui.day_label("2026-11-25", TODAY).startswith("Today+1")


def test_get_day_without_override_copies_default():
    plan = daily_plan.default_plan()
    plan["default"]["allocations"] = {"M&S": {"Pajama": 5}}
    day = ui.get_day(plan, "2026-11-26")
    day["allocations"]["M&S"]["Pajama"] = 99
    assert plan["default"]["allocations"]["M&S"]["Pajama"] == 5
    assert not ui.has_override(plan, "2026-11-26")


def test_set_allocation_both_brands():
    day = ui.get_day(daily_plan.default_plan(), "Default")
    assert ui.set_allocation(day, "H&M", "Top", 10)["allocations"] == {"H&M": {"Top": 10}}
    with pytest.raises(ValueError):
        ui.set_allocation(day, "Other", "Top", 10)
    with pytest.raises(ValueError):
        ui.set_allocation(day, "M&S", "Top", -1)
    assert ui.set_allocation(day, "M&S", "Top", 10)["allocations"] == {"M&S": {"Top": 10}}
    assert day["allocations"] == {}


def test_spread_evenly_and_by_pool():
    assert ui.spread_evenly(10, ["a", "b", "c"]) == {"a": 4, "b": 3, "c": 3}
    assert sum(ui.spread_evenly(500, list(daily_plan.CATEGORY_LABELS.values())).values()) == 500
    assert ui.by_pool_size(100, {"a": 300, "b": 100, "c": 0}) == {"a": 75, "b": 25, "c": 0}
    assert sum(ui.by_pool_size(7, {"a": 1, "b": 1, "c": 1, "d": 10}).values()) == 7
    assert ui.by_pool_size(500, {"a": 30, "b": 20}) == {"a": 30, "b": 20}  # never above the pool
    assert ui.by_pool_size(500, {"a": 0}) == {"a": 0}


def test_save_roundtrip_default_and_override(tmp_path):
    path = str(tmp_path / "daily_plan.json")
    plan = daily_plan.default_plan()
    day = ui.set_allocation(ui.get_day(plan, "Default"), "M&S", "Pajama", 120)
    day = ui.set_allocation(day, "M&S", "Socks", 0)  # zero entries are dropped
    plan = ui.set_day(plan, "Default", day)
    over = ui.get_day(plan, "2026-11-26")
    over["total"] = 300
    over["fill_remainder"] = False
    plan = ui.set_day(plan, "2026-11-26", ui.apply_helper(over, {"Dress": 50, "Top": 0}))
    saved, errors = ui.save_plan_from_ui(plan, path)
    assert errors == []
    loaded = daily_plan.load_plan(path)
    assert loaded == saved
    assert loaded["default"] == {"total": 500, "allocations": {"M&S": {"Pajama": 120}}, "fill_remainder": True}
    assert daily_plan.plan_for_date(loaded, "2026-11-26") == \
        {"total": 300, "allocations": {"M&S": {"Dress": 50}}, "fill_remainder": False}
    assert ui.get_day(loaded, "2026-11-26") == daily_plan.plan_for_date(loaded, "2026-11-26")

    cleared, errors = ui.save_plan_from_ui(ui.clear_override(loaded, "2026-11-26"), path)
    assert errors == [] and daily_plan.load_plan(path)["overrides"] == {}
    assert cleared["default"] == loaded["default"]


def test_over_total_cannot_be_saved(tmp_path):
    path = tmp_path / "daily_plan.json"
    day = ui.get_day(daily_plan.default_plan(), "Default")
    day["total"] = 100
    day = ui.apply_helper(day, {"Pajama": 60, "Socks": 41})
    assert ui.allocation_sum(day) == 101
    plan = ui.set_day(daily_plan.default_plan(), "Default", day)
    saved, errors = ui.save_plan_from_ui(plan, str(path))
    assert saved is None and errors
    assert not path.exists()


# --- safety: read-only toward Ozon --------------------------------------------

def test_ozon_read_refuses_other_endpoints():
    for path in ("/v3/product/import", "/v1/actions/products/activate", "/v2/products/stocks"):
        with pytest.raises(PermissionError):
            ui.ozon_read(path)


def test_source_names_only_the_quota_endpoint():
    with open(APP_PATH, encoding="utf-8") as f:
        src = f.read()
    endpoints = set(re.findall(r"[\"'](/v\d+/[a-z0-9/_\-]+)[\"']", src))
    assert endpoints == {"/v4/product/info/limit"}
    assert "call(" not in src.replace("return call(path", "")  # only ozon_read calls ozon_client


def test_commands_never_upload_for_real():
    for action, argv in ui.COMMANDS.items():
        if "upload_to_ozon.py" in argv:
            assert "--dry-run" in argv
        assert not any("--apply" in a for a in argv)
    assert ui.command_argv("preview")[-2:] == ["upload_to_ozon.py", "--dry-run"]


def test_read_quota_offline_returns_none(monkeypatch):
    import ozon_client
    monkeypatch.setattr(ozon_client, "call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    assert ui.read_quota() is None


def test_run_script_missing_file_is_skipped(tmp_path):
    rc, out = ui.run_script("catalog_status", cwd=tmp_path)
    assert rc is None and "not found" in out


# --- shortcut installer -------------------------------------------------------

def test_shortcut_ps_command_quotes_paths():
    import install_desktop_shortcut as inst
    cmd = inst.build_ps_command(r"C:\Users\O'Neil\Desktop\Ozon Daily Planner.lnk",
                                r"C:\Py\pythonw.exe", r"C:\repo\planner_ui.pyw", r"C:\repo")
    assert "O''Neil" in cmd
    assert "$s.Arguments = '\"C:\\repo\\planner_ui.pyw\"'" in cmd
    assert "$s.WorkingDirectory = 'C:\\repo'" in cmd
    assert inst.shortcut_path().name == "Ozon Sales.lnk"


class _FakeRun:
    """Stands in for subprocess.run: records argv, optionally writes the .lnk."""

    def __init__(self, lnk, returncode=0):
        self.lnk, self.returncode, self.calls = lnk, returncode, []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if self.returncode == 0:
            self.lnk.write_bytes(b"lnk")
        return type("P", (), {"returncode": self.returncode, "stdout": "", "stderr": ""})()


def _shortcut_env(monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    legacy = desktop / "Ozon Daily Planner.lnk"
    legacy.write_bytes(b"old")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "planner_ui.pyw").write_text("", encoding="utf-8")
    return desktop, legacy, repo


def test_shortcut_main_creates_new_and_removes_legacy_idempotent(monkeypatch, tmp_path):
    import install_desktop_shortcut as inst
    desktop, legacy, repo = _shortcut_env(monkeypatch, tmp_path)
    fake = _FakeRun(desktop / "Ozon Sales.lnk")
    monkeypatch.setattr(inst.subprocess, "run", fake)
    assert inst.main(["--repo", str(repo)]) == 0
    assert (desktop / "Ozon Sales.lnk").exists()
    assert not legacy.exists()
    cmd = " ".join(fake.calls[0])
    assert "Ozon Sales.lnk" in cmd and "planner_ui.pyw" in cmd
    # (b) second run: nothing left to remove, same shortcut rewritten
    assert inst.main(["--repo", str(repo)]) == 0
    assert len(fake.calls) == 2
    assert (desktop / "Ozon Sales.lnk").exists()


def test_shortcut_main_failure_keeps_legacy(monkeypatch, tmp_path):
    import install_desktop_shortcut as inst
    desktop, legacy, repo = _shortcut_env(monkeypatch, tmp_path)
    fake = _FakeRun(desktop / "Ozon Sales.lnk", returncode=1)
    monkeypatch.setattr(inst.subprocess, "run", fake)
    assert inst.main(["--repo", str(repo)]) == 1
    assert legacy.exists()
    assert not (desktop / "Ozon Sales.lnk").exists()


def test_shortcut_legacy_removal_error_still_succeeds(monkeypatch, tmp_path):
    import install_desktop_shortcut as inst
    desktop, legacy, repo = _shortcut_env(monkeypatch, tmp_path)
    monkeypatch.setattr(inst.subprocess, "run", _FakeRun(desktop / "Ozon Sales.lnk"))

    def boom(self, *a, **k):
        raise OSError("locked")
    monkeypatch.setattr(inst.Path, "unlink", boom)
    assert inst.main(["--repo", str(repo)]) == 0
    assert legacy.exists()


def test_shortcut_names(monkeypatch, tmp_path):
    import install_desktop_shortcut as inst
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert inst.shortcut_path().name == "Ozon Sales.lnk"
    assert inst.shortcut_path().parent == tmp_path / "Desktop"
    assert [p.name for p in inst.legacy_shortcut_paths()] == ["Ozon Daily Planner.lnk"]


# --- tabbed shell -------------------------------------------------------------

def test_app_title_and_tabs():
    assert ui.APP_TITLE == "Ozon Sales"
    assert ui.TAB_NAMES == ("Overview", "Daily tasks", "New Product Adding", "Products",
                           "Product DB", "Price Management", "Size Charts")  # task #400
    assert ui.tab_names() == list(ui.TAB_NAMES)
    assert ui.DEFAULT_TAB == "New Product Adding"
    assert ui.NewProductAddingTab is ui.PrioritizationTab
    assert ui.PlannerApp is ui.OzonSalesApp


def test_source_assigns_title_and_defines_prioritization_tab():
    with open(APP_PATH, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    titles = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "APP_TITLE" for t in n.targets)]
    assert titles and isinstance(titles[0].value, ast.Constant) and titles[0].value.value == "Ozon Sales"
    assert any(isinstance(n, ast.ClassDef) and n.name == "PrioritizationTab" for n in ast.walk(tree))


def test_register_tab_appends_replaces_in_place_and_decorates(monkeypatch):
    monkeypatch.setattr(ui, "TAB_BUILDERS", dict(ui.TAB_BUILDERS))

    def dummy(app, parent):
        return "dummy"

    assert ui.register_tab("Extra", dummy) is dummy
    assert ui.tab_names() == list(ui.TAB_NAMES) + ["Extra"]

    def other(app, parent):
        return "other"

    ui.register_tab("Overview", other)
    assert ui.tab_names() == list(ui.TAB_NAMES) + ["Extra"]
    assert ui.TAB_BUILDERS["Overview"] is other

    @ui.register_tab("Decorated")
    def decorated(app, parent):
        return "decorated"

    assert ui.TAB_BUILDERS["Decorated"] is decorated
    assert decorated(None, None) == "decorated"
    assert ui.tab_names()[-1] == "Decorated"


def test_register_tab_changes_are_restored():
    assert ui.tab_names() == list(ui.TAB_NAMES)
    assert ui.TAB_BUILDERS["New Product Adding"] is ui.NewProductRulesTab  # rules tab since 2026-11-26


def test_parse_rules_inputs_and_category_rows():
    vals, errs = ui.parse_rules_inputs("100", "", "2500")
    assert errs == [] and vals == {"daily_offers": 100, "min_sale_usd": 0, "max_sale_usd": 2500}
    assert ui.parse_rules_inputs("1.5", "x", "-3")[1] and len(ui.parse_rules_inputs("1.5", "x", "-3")[1]) == 3
    assert ui.parse_rules_inputs("", "39,5", "")[0]["min_sale_usd"] == 39.5
    rows = ui.rules_category_rows({"categories": [{"brand": "H&M", "label": "Dress", "available": 9, "planned": 4}]})
    assert len(rows) == 2 * len(set(ui.daily_plan.CATEGORY_LABELS.values()))
    assert rows[0]["brand"] == "M&S" and any(r["label"] == "Dress" and r["planned"] == 4 for r in rows)


def test_read_only_endpoints_and_commands_unchanged():
    assert ui.READ_ONLY_ENDPOINTS == frozenset({"/v4/product/info/limit"})
    assert set(ui.COMMANDS) == {"catalog_status", "inventory", "walk", "preview", "account_snapshot",
                                "overview_refresh", "price_management"}  # price_management: read-only (owner 2026-12-15)
    assert ui.COMMANDS["catalog_status"] == ["catalog_status.py"]
    assert ui.COMMANDS["inventory"] == ["category_inventory.py"]
    assert ui.COMMANDS["walk"] == ["category_inventory.py", "--walk"]
    assert ui.COMMANDS["preview"] == ["upload_to_ozon.py", "--dry-run"]
    assert ui.COMMANDS["account_snapshot"] == ["account_snapshot.py"]
    assert ui.COMMANDS["overview_refresh"] == ["overview_refresh.py"]


# --- New Product Adding table -------------------------------------------------

def test_source_uses_new_product_plan_and_new_sources_without_new_endpoints():
    with open(APP_PATH, encoding="utf-8") as f:
        src = f.read()
    assert "import new_product_plan" in src and "import new_sources" in src
    assert "new_product_plan.build_rows(" in src
    assert "new_product_plan.save_plan(" in src
    assert "new_sources.create_request(" in src
    endpoints = set(re.findall(r"[\"'](/v\d+/[a-z0-9/_\-]+)[\"']", src))
    assert endpoints == {"/v4/product/info/limit"}
    # bare mentions (docs/comments) may only name the quota read, or the upload
    # endpoint the --dry-run exits before
    assert set(re.findall(r"/v\d+/[a-z0-9/_\-]+", src)) <= {"/v4/product/info/limit", "/v3/product/import"}
    assert ui.READ_ONLY_ENDPOINTS == frozenset({"/v4/product/info/limit"})
    assert not any(m in src for m in ("import requests", "urllib.request", "http.client", "urlopen"))
    assert "NewProductAddingTab" in src
    assert "03:00 job" in ui.NP_CAPTION
    assert ui.ALLOC_SECTION_TITLE.startswith("Daily plan allocations (offers)")


def test_urls_entry_validation_and_parse():
    assert ui.urls_entry_ok("") and ui.urls_entry_ok("120")
    assert not ui.urls_entry_ok("-1") and not ui.urls_entry_ok("1.5") and not ui.urls_entry_ok("abc")
    assert not ui.urls_entry_ok("1" * (ui.URLS_MAX_DIGITS + 1))
    assert ui.parse_urls_to_add(" 007 ") == 7
    for bad in ("", "  ", "-3", "x", None):
        with pytest.raises(ValueError):
            ui.parse_urls_to_add(bad)


def test_priority_labels_and_fmt():
    assert ui.priority_from_label("Very high") == "very_high"
    assert ui.priority_from_label("Very low") == "very_low"
    assert ui.priority_from_label("nope") is None
    assert ui.np_fmt(None) == "—" and ui.np_fmt(1234) == "1,234" and ui.np_fmt(True) == "—"


def test_np_dirty_and_save_state():
    import new_product_plan as npp
    saved = npp.default_plan()
    assert ui.np_save_state(saved, saved) == ([], "")
    same = npp.set_entry(saved, "M&S", "Pajama", priority="medium", urls_to_add=0)
    assert not ui.np_is_dirty(same, saved)  # explicit defaults == missing entry
    changed = npp.set_entry(saved, "M&S", "Pajama", urls_to_add=5)
    assert ui.np_is_dirty(changed, saved)
    assert ui.np_save_state(changed, saved) == ([], "Unsaved changes.")
    bad = {"version": 1, "categories": {"M&S/Pajama": {"urls_to_add": -3}}}
    errors, note = ui.np_save_state(bad, saved)
    assert errors and note.startswith("Can't save")


def test_np_rows_sort_and_add_buttons():
    import new_product_plan as npp
    inv = {"brands": {"M&S": {"categories": {
        "Pajama": {"live_products": 10, "crawled_not_live_products": 4, "discovered_not_live_products": 3},
        "Socks": {"live_products": 2, "crawled_not_live_products": 1}}}}}
    plan = npp.set_entry(npp.default_plan(), "M&S", "Socks", priority="very_high")
    rows = npp.build_rows(inv, plan)
    assert rows[0]["category"] == "Socks" and rows[-1]["brand"] == "H&M"
    pj = next(r for r in rows if r["category"] == "Pajama" and r["brand"] == "M&S")
    assert (pj["total_urls"], pj["eligible_urls"]) == (17, 7)
    assert npp.add_all(pj) == 7 and npp.add_half(pj) == 3
    assert ui.np_fmt(rows[-1]["eligible_urls"]) == "0"
    assert ui.np_fmt(None) == "—"


class _Var:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _Widget:
    def __init__(self):
        self.opts = {}

    def configure(self, **kw):
        self.opts.update(kw)


def _fake_np_tab(monkeypatch, tmp_path, eligible=7):
    import new_product_plan as npp
    monkeypatch.setattr(ui, "HERE", tmp_path)
    tab = ui.PrioritizationTab.__new__(ui.PrioritizationTab)
    tab.np_plan = npp.default_plan()
    tab.np_saved = npp.default_plan()
    tab.np_save_btn = _Widget()
    tab.np_note = _Widget()
    tab.status_var = _Var()
    var = _Var("0")
    ent = _Widget()
    tab.np_vars = {("M&S", "Pajama"): (var, ent, eligible)}
    return tab, var, ent


def test_np_save_commits_typed_but_uncommitted_value(monkeypatch, tmp_path):
    import json
    tab, var, _ent = _fake_np_tab(monkeypatch, tmp_path)
    var.set("50")  # typed, no <Return>/<FocusOut> (tk.Button never takes focus)
    tab.on_np_save()
    data = json.loads((tmp_path / ui.NP_PLAN_FILE).read_text(encoding="utf-8"))
    assert data["categories"]["M&S/Pajama"]["urls_to_add"] == 50
    assert tab.np_note.opts["text"] == ""


def test_np_save_aborts_when_pending_value_is_invalid(monkeypatch, tmp_path):
    tab, var, _ent = _fake_np_tab(monkeypatch, tmp_path)
    var.set("")  # emptied, never committed
    tab.on_np_save()
    assert not (tmp_path / ui.NP_PLAN_FILE).exists()
    assert var.get() == "0"  # reverted
    assert tab.status_var.get().startswith("Not saved")


def test_np_live_typing_updates_note_and_warning(monkeypatch, tmp_path):
    tab, var, ent = _fake_np_tab(monkeypatch, tmp_path, eligible=7)
    var.set("9")
    tab.on_np_urls_live("M&S", "Pajama")
    assert tab.np_note.opts["text"] == "Unsaved changes."
    assert ent.opts["fg"] == ui.STATUS["warning"]
    var.set("")  # mid-typing: not reverted, plan keeps the last parseable value
    tab.on_np_urls_live("M&S", "Pajama")
    assert var.get() == ""
    import new_product_plan as npp
    assert npp.get_entry(tab.np_plan, "M&S", "Pajama")["urls_to_add"] == 9


def test_opens_on_first_planned_day_and_planned_offers():
    plan = daily_plan.default_plan()
    assert ui.first_planned_day(plan, TODAY) == "Default"
    plan["overrides"] = {"2026-11-26": {"total": 100, "fill_remainder": False,
                                        "allocations": {"H&M": {"Dress": 20}, "M&S": {"Pajama": 20}}}}
    assert ui.first_planned_day(plan, TODAY) == "2026-11-26"
    day = ui.get_day(plan, "2026-11-26")
    assert ui.planned_offers(day, "H&M", "Dress") == 20 and ui.planned_offers(day, "M&S", "Pajama") == 20
    assert ui.planned_offers(day, "M&S", "Socks") == 0 and ui.planned_offers(None, "M&S", "Socks") == 0
    plan["overrides"] = {"2026-12-30": {"total": 5}}  # outside the 7-day selector -> Default
    assert ui.first_planned_day(plan, TODAY) == "Default"


def test_roll_day_moves_today_and_auto_day_forward(monkeypatch):
    """App left open across midnight UTC must count the new day (2026-11-26 'Created today' 0 bug)."""
    import types
    plan = {"default": {"total": 0, "allocations": {}, "fill_remainder": False}, "overrides": {}}
    tab = types.SimpleNamespace(today="2026-11-25", day_key="2026-11-26", dirty=False, plan=plan,
                                created_by_cat={("M&S", "Pajama"): 5}, day=None)
    monkeypatch.setattr(ui.daily_plan, "utc_today", lambda: "2026-11-26")
    assert ui.PrioritizationTab._roll_day(tab) is True
    assert tab.today == "2026-11-26"
    assert tab.created_by_cat is None
    assert tab.day_key == "2026-11-26"  # still >= today, left as chosen
    assert ui.PrioritizationTab._roll_day(tab) is False
    tab.today, tab.day_key = "2026-11-25", "2026-11-25"
    ui.PrioritizationTab._roll_day(tab)
    assert tab.day_key >= "2026-11-26"


def test_next_new_products_day():
    from datetime import datetime, timezone
    late = datetime(2026, 11, 26, 7, 0, tzinfo=timezone.utc)
    assert ui.next_new_products_day({"date": "2026-11-26"}, late) == "2026-11-27"
    early = datetime(2026, 11, 26, 0, 10, tzinfo=timezone.utc)
    assert ui.next_new_products_day({"date": "2026-11-25"}, early) == "2026-11-26"   # tonight's run not done yet
    assert ui.next_new_products_day({"date": "2026-11-26"}, early) == "2026-11-27"


def test_new_products_metrics_shows_plan_reserve_quota_last_run():
    panel = {"next_day": "2026-11-27",
             "next_plan": {"total": 100, "allocations": {"M&S": {"Dress": 60}, "H&M": {"Top": 40}}},
             "reserve": 100, "quota": {"limit": 2000, "usage": 93},
             "last": {"date": "2026-11-26", "state": "completed", "plan": {"total": 100},
                      "created": {"M&S/Dress": 50, "H&M/Top": 43}, "failed": {}}}
    metrics, note, level = ui.new_products_metrics(panel)
    values = {lbl: v for lbl, v, _ in metrics}
    assert values["Next run plan (2026-11-27)"] == "100 offers"
    assert values["Reserve +100% (separate)"] == "100 offers"   # owner 2026-12-18: 100% (was 15%)
    assert values["Today's Ozon quota left"] == "1907 / 2000"
    assert "created 93 / 100" in values["Last run (2026-11-26)"]
    assert "M&S Dress 60" in note and "H&M Top 40" in note


def test_new_products_metrics_zero_plan_warns():
    metrics, note, level = ui.new_products_metrics({"next_day": "2026-11-27", "next_plan": {"total": 0},
                                                    "quota": None, "last": {}})
    assert metrics[0][2] == "warning" and "nothing planned" in metrics[0][1]
    assert metrics[2][1] == "quota read failed"
    assert level == "warning" and "set the plan" in note


def test_task_section_uses_new_products_panel():
    st = {"today": "2026-11-26", "tasks": [{"name": "\\OzonSales_DailyNewProducts", "next_run": "27.11.2026 03:00:00"}],
          "new_products": {"next_day": "2026-11-27", "next_plan": {"total": 10}, "reserve": 2,
                           "quota": {"limit": 2000, "usage": 0}, "last": {}}}
    secs = ui.build_task_sections(st)
    assert secs[0]["title"] == "New products upload"
    assert secs[0]["metrics"][0][1] == "10 offers"


def test_quick_plan_rows_and_day():
    rows = [{"brand": "H&M", "category": "Dress", "pool": 30}, {"brand": "M&S", "category": "Underwear", "pool": 400},
            {"brand": "M&S", "category": "Pajama", "pool": 50}, {"brand": "M&S", "category": "Socks", "pool": 0}]
    day = {"total": 5, "allocations": {"M&S": {"Socks": 5}}}
    out = ui.quick_plan_rows(rows, day)
    assert [(r["brand"], r["category"]) for r in out] == [("M&S", "Underwear"), ("M&S", "Pajama"),
                                                          ("M&S", "Socks"), ("H&M", "Dress")]
    assert out[2]["planned"] == 5  # nothing available but already planned -> still shown
    d, errs = ui.quick_plan_day({("M&S", "Underwear"): 40, ("H&M", "Dress"): 20, ("M&S", "Pajama"): 0})
    assert errs == [] and d == {"total": 60, "allocations": {"M&S": {"Underwear": 40}, "H&M": {"Dress": 20}},
                                "fill_remainder": False}
    assert ui.quick_plan_day({("M&S", "Underwear"): None})[1]
    assert ui.parse_quick_value("") == 0 and ui.parse_quick_value(" 12 ") == 12
    assert ui.parse_quick_value("1.5") is None and ui.parse_quick_value("-3") is None


def test_quick_plan_saved_day_passes_validation():
    plan = {"version": 1, "default": {"total": 0, "allocations": {}, "fill_remainder": False}, "overrides": {}}
    d, _ = ui.quick_plan_day({("M&S", "Underwear"): 40, ("H&M", "Dress"): 20})
    assert ui.plan_errors(ui.set_day(plan, "2026-11-27", d)) == []


def test_last_planned_day_and_summary():
    plan = {"default": {"total": 0, "allocations": {}, "fill_remainder": False},
            "overrides": {"2026-11-25": {"total": 0, "allocations": {}, "fill_remainder": False},
                          "2026-11-26": {"total": 100, "allocations": {"M&S": {"Dress": 100}}, "fill_remainder": False}}}
    day, key = ui.last_planned_day(plan, "2026-11-27")
    assert key == "2026-11-26" and day["allocations"] == {"M&S": {"Dress": 100}}
    assert ui.last_planned_day(plan, "2026-11-26") == (None, None)
    s = ui.quick_plan_summary({("M&S", "Dress"): 100}, {"limit": 2000, "usage": 93})
    assert "Total 100" in s and "+100 reserve (100%" in s and "1,907 / 2,000" in s


# --- app icon (task #145): Ozon's favicon from assets/ -------------------------

def test_shortcut_uses_ozon_icon_when_present(monkeypatch, tmp_path):
    import install_desktop_shortcut as inst
    desktop, legacy, repo = _shortcut_env(monkeypatch, tmp_path)
    (repo / "assets").mkdir()
    (repo / "assets" / "ozon.ico").write_bytes(b"ico")
    fake = _FakeRun(desktop / "Ozon Sales.lnk")
    monkeypatch.setattr(inst.subprocess, "run", fake)
    assert inst.main(["--repo", str(repo)]) == 0
    ico = repo.resolve() / "assets" / "ozon.ico"
    assert f"$s.IconLocation = '{ico},0'" in " ".join(fake.calls[0])


def test_shortcut_icon_falls_back_to_pythonw(monkeypatch, tmp_path):
    import install_desktop_shortcut as inst
    desktop, legacy, repo = _shortcut_env(monkeypatch, tmp_path)
    fake = _FakeRun(desktop / "Ozon Sales.lnk")
    monkeypatch.setattr(inst.subprocess, "run", fake)
    assert inst.main(["--repo", str(repo)]) == 0
    assert f"$s.IconLocation = '{inst.pythonw_exe()},0'" in " ".join(fake.calls[0])
    assert inst.icon_location(repo, r"C:\Py\pythonw.exe") == r"C:\Py\pythonw.exe,0"


def test_build_ps_command_icon_param():
    import install_desktop_shortcut as inst
    args = (r"C:\d\x.lnk", r"C:\Py\pythonw.exe", r"C:\r\a.pyw", r"C:\r")
    assert "$s.IconLocation = 'C:\\Py\\pythonw.exe,0'" in inst.build_ps_command(*args)
    cmd = inst.build_ps_command(*args, icon=r"C:\r\assets\ozon.ico,0")
    assert "$s.IconLocation = 'C:\\r\\assets\\ozon.ico,0'" in cmd


def test_icon_assets_exist_and_are_multi_size():
    from PIL import Image
    with Image.open(os.path.join(ROOT, "assets", "ozon.ico")) as im:
        assert im.format == "ICO"
        sizes = set(im.info.get("sizes", []))
    assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= sizes
    with Image.open(os.path.join(ROOT, "assets", "ozon.png")) as im:
        assert im.format == "PNG" and im.size == (256, 256)
    assert ui.APP_ICON_ICO.parts[-2:] == ("assets", "ozon.ico")
    assert ui.APP_ICON_PNG.parts[-2:] == ("assets", "ozon.png")


def test_app_sets_icon_and_taskbar_identity():
    with open(APP_PATH, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "OzonSalesApp")
    cls_src = ast.get_source_segment(src, cls)
    assert "self._set_icon()" in cls_src
    assert "iconbitmap(default=" in cls_src and "iconphoto(True" in cls_src
    assert "SetCurrentProcessExplicitAppUserModelID" in src.split("def main():", 1)[1]


class _IconRoot:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def iconbitmap(self, **kw):
        self.calls.append(("iconbitmap", kw))
        if self.fail:
            raise RuntimeError("bad ico")

    def iconphoto(self, default, img):
        self.calls.append(("iconphoto", default))
        if self.fail:
            raise RuntimeError("bad png")


class _IconTk:
    def __init__(self, fail=False):
        self.fail = fail

    def PhotoImage(self, file):
        if self.fail:
            raise RuntimeError("bad png")
        return object()


def _icon_app(root, tk):
    app = ui.OzonSalesApp.__new__(ui.OzonSalesApp)
    app.root, app.tk = root, tk
    return app


def test_set_icon_missing_assets_keeps_default(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "APP_ICON_ICO", tmp_path / "nope.ico")
    monkeypatch.setattr(ui, "APP_ICON_PNG", tmp_path / "nope.png")
    root = _IconRoot()
    app = _icon_app(root, _IconTk())
    app._set_icon()
    assert root.calls == [] and app._icon_img is None


def test_set_icon_broken_files_never_raise(monkeypatch, tmp_path):
    (tmp_path / "ozon.ico").write_bytes(b"junk")
    (tmp_path / "ozon.png").write_bytes(b"junk")
    monkeypatch.setattr(ui, "APP_ICON_ICO", tmp_path / "ozon.ico")
    monkeypatch.setattr(ui, "APP_ICON_PNG", tmp_path / "ozon.png")
    app = _icon_app(_IconRoot(fail=True), _IconTk(fail=True))
    app._set_icon()  # must not raise
    assert app._icon_img is None


def test_set_icon_uses_assets():
    root = _IconRoot()
    app = _icon_app(root, _IconTk())
    app._set_icon()
    assert ("iconphoto", True) in root.calls and app._icon_img is not None
    if ui.sys.platform == "win32":
        assert ("iconbitmap", {"default": str(ui.APP_ICON_ICO)}) in root.calls


def test_candidates_source_text_names_the_all_products_read():
    # 2026-12-14: the tab's products come from the 03:00 job's read of the all-products pages
    listing = {"M&S": {"read_at": "2026-12-15T03:12:44", "complete": True},
               "H&M": {"read_at": "2026-12-15T03:21:05", "complete": False}}
    assert ui.candidates_source_text(listing, 3400, 612, "2026-12-14 10:00", "2026-12-01 09:00") == (
        "3,400 M&S (all products read 2026-12-15 03:12) · 612 H&M (all products read 2026-12-15 03:21 · not complete)")
    assert ui.candidates_source_text({}, 5, 6, "2026-12-14 10:00", "2026-12-01 09:00") == (
        "5 M&S (crawl 2026-12-14 10:00) · 6 H&M (site read 2026-12-01 09:00)")
    assert ui.candidates_source_text(None, 0, 0) == "0 M&S (crawl ?) · 0 H&M (site read ?)"

# --- task #429: 'ⓘ' icons, reserve, max sale price in USD -------------------------------------------------

def test_planned_summary_shows_the_reserve():
    n = ui.daily_plan.reserve_for(2000)
    text, key = ui.planned_summary_text(2000, 360, 2000)
    assert text == f"Planned: 2,000 offers from 360 products · + {n:,} reserve ({ui.daily_plan.RESERVE_TEXT})"
    assert key == "good" and "+ 2,000 reserve (100%)" in text
    text, key = ui.planned_summary_text(1500, 300, 2000)
    assert key == "warning" and "only 1,500 of 2,000" in text and "reserve" in text
    assert ui.reserve_text(0) == ""
    plan = {"products": [{"brand": "M&S", "offers": 3}]}
    assert ui.planned_title_text(plan, 2000).endswith(f"· reserve +{n:,}")
    assert ui.planned_title_text(None, 2000) == "Planned for the next run"


def test_ozon_limit_short_text():
    assert ui.ozon_limit_text({"limit": 2000, "usage": 500}, 1800) == \
        "Ozon limit 2,000 new offers a day · 1,500 left today"
    assert ui.ozon_limit_text({"limit": 2000, "usage": 0}, 2500).endswith("the run stops at 2,000")
    assert ui.ozon_limit_text(None, 10) == "" and ui.ozon_limit_text({"x": 1}, 10) == ""


def test_explanations_are_behind_info_icons():
    from pathlib import Path
    assert callable(getattr(ui._WidgetHelpers, "info_icon", None))
    full = (Path(__file__).resolve().parent.parent / "planner_ui.pyw").read_text(encoding="utf-8")
    start = full.index("class NewProductRulesTab(")
    src = full[start:full.index(chr(10) + "class ", start + 10)]
    # the long texts are only handed to info_icon, never packed as a label
    assert "self.info_icon(chead, CATEGORY_LEGEND)" in src
    assert "self.label(chead, CATEGORY_LEGEND" not in src
    assert "info_icon(foot, NEW_PRODUCTS_FOOTNOTE" in src and "Double-click a product to open" not in src
    assert "empty = no limit\"" not in src and "RULES_FIELD_HINTS" in src
    assert "info_icon(prow, RESERVE_INFO)" in src and "info_icon(nrow, OZON_LIMIT_INFO" in src
    assert "Ozon lets us create" not in src
    assert '"Max sale price ($)"' in src and "Max cost price" not in src


def test_parse_rules_inputs_max_sale_usd():
    vals, errs = ui.parse_rules_inputs("100", "15", "664")
    assert errs == [] and vals["max_sale_usd"] == 664 and "max_cost_try" not in vals
    assert ui.parse_rules_inputs("100", "15", "-1")[1] == ["Max sale price: must be 0 or more"]


# --- task #459: Oysho rows in New Product Adding save to oysho_rules.json ------------------------------------

class _Var:
    def __init__(self, v=""):
        self.v = v

    def get(self):
        return self.v

    def set(self, v):
        self.v = v


class _Msg:
    text = ""

    def configure(self, text=None, **_):
        if text is not None:
            self.text = text


def _oysho_tab(tmp_path, monkeypatch):
    import json as _json
    import oysho_rules
    np_path = tmp_path / "new_product_rules.json"
    np_path.write_text(_json.dumps({"version": 1, "daily_offers": 2000, "priorities": {"M&S/Pajama": "urgent"}}),
                       encoding="utf-8")
    oy_path = tmp_path / "oysho_rules.json"
    oy_path.write_text(_json.dumps({"_doc": "doc", "daily_offers": 500,
                                    "priorities": {"Oysho/Pajama": "urgent", "Oysho/Bra": "never"}}),
                       encoding="utf-8")

    class Root:
        def after(self, _ms, fn):
            fn()
            return "id"

        def after_cancel(self, _id):
            pass

    class App:
        root = Root()

    tab = ui.NewProductRulesTab.__new__(ui.NewProductRulesTab)
    tab.app, tab._loading, tab.msg = App(), False, _Msg()
    tab.rules_path, tab.rules = str(np_path), ui.product_rules.load_rules(str(np_path))
    tab.oysho_path, tab.oysho_rules = str(oy_path), oysho_rules.load(oy_path)
    tab.oysho_max_var = _Var("500")
    tab._oysho_save_after, tab._save_after, tab.oysho_plan = None, None, None
    tab.oysho_rows = [{"key": "Oysho/Pajama", "label": "Pajama", "supported": True, "locked": False,
                       "candidate_offers": [3, 2]},
                      {"key": "Oysho/Underwear", "label": "Underwear", "supported": True, "locked": False,
                       "candidate_offers": [4]},
                      {"key": "Oysho/not added: bag", "label": "not added: bag", "supported": False, "locked": True,
                       "candidate_offers": []}]
    tab.cat_rows = {r["key"]: r for r in tab.oysho_rows}
    tab.cat_rows["M&S/Pajama"] = {"key": "M&S/Pajama", "supported": True}
    tab.levels = {"Oysho/Pajama": "urgent", "Oysho/Underwear": "urgent", "Oysho/not added: bag": "never",
                  "M&S/Pajama": "urgent"}
    tab._draw_rows = lambda *a, **k: None
    tab._render_categories = lambda *a, **k: None
    tab._render_summary = lambda *a, **k: None
    tab.f_prio, tab.sort_col = _Var("All"), None
    tab._changed = lambda: pytest.fail("an Oysho edit went to new_product_rules.json")
    return tab, np_path, oy_path


def test_oysho_level_and_max_save_to_oysho_rules_only(tmp_path, monkeypatch):
    import oysho_daily
    tab, np_path, oy_path = _oysho_tab(tmp_path, monkeypatch)
    np_before = np_path.read_bytes()
    tab._set_level(["Oysho/Pajama"], "never")
    tab.oysho_max_var.set("300")
    tab._oysho_changed()
    assert np_path.read_bytes() == np_before                     # new_product_rules.json untouched
    rules = oysho_daily.load_rules(oy_path)
    assert rules["daily_offers"] == 300 and rules["priorities"]["Oysho/Pajama"] == "never"
    assert rules["priorities"]["Oysho/Bra"] == "never" and "Oysho/not added: bag" not in rules["priorities"]
    assert __import__("json").loads(oy_path.read_text(encoding="utf-8"))["_doc"] == "doc"
    assert tab.msg.text.startswith("Saved") and tab.oysho_plan["total"] == 4      # Pajama never: Underwear only
    # a 'not added' row's priority can't change
    tab._set_level(["Oysho/not added: bag"], "urgent")
    assert tab.levels["Oysho/not added: bag"] == "never"


def test_oysho_bad_max_is_not_saved(tmp_path, monkeypatch):
    tab, _np, oy_path = _oysho_tab(tmp_path, monkeypatch)
    before = oy_path.read_bytes()
    for text in ("abc", "2001", "-3", ""):
        tab.oysho_max_var.set(text)
        tab._oysho_changed()
        assert oy_path.read_bytes() == before and tab.msg.text.startswith("Not saved: Oysho max per day")


def test_ms_level_change_does_not_touch_oysho_rules(tmp_path, monkeypatch):
    tab, _np, oy_path = _oysho_tab(tmp_path, monkeypatch)
    before = oy_path.read_bytes()
    called = []
    tab._changed = lambda: called.append(1)
    tab._set_level(["M&S/Pajama"], "medium")
    assert called == [1] and oy_path.read_bytes() == before
    tab.daily_var, tab.min_var, tab.max_var, tab.hm_max_var = _Var("2000"), _Var("15"), _Var("664"), _Var("")
    tab.levels["Oysho/Pajama"] = "never"
    rules, errs = tab._current_rules()
    assert errs == [] and not any(k.startswith("Oysho/") for k in rules["priorities"])


def test_oysho_cells_and_max_parse():
    row = {"locked": False}
    assert ui.oysho_cell_text(row, "ready", "urgent", 5) == "—"
    assert ui.oysho_cell_text(row, "planned", "urgent", 1200) == "1,200"
    assert ui.oysho_cell_text(row, "planned", "never", 0) == ""
    assert ui.oysho_cell_text({"locked": True}, "priority", "never", 0) == "not added"
    assert ui.oysho_cell_text(row, "products", "urgent", 0) is None
    assert ui.parse_oysho_max("300") == (300, []) and ui.parse_oysho_max("x")[0] is None
    assert "Oysho max per day" in ui.RULES_FIELD_HINTS["oysho_daily_offers"] or \
        "Oysho's own nightly job (00:30)" in ui.RULES_FIELD_HINTS["oysho_daily_offers"]
