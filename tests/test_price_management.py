"""price_management.py + the app's Price Management tab helpers (owner 2026-12-15). Offline."""
import json
import sys
import types
from datetime import datetime

try:
    import set_margin_floor_prices  # noqa: F401  (untracked helper on the live PC)
except ImportError:
    stub = types.ModuleType("set_margin_floor_prices")
    stub.fetch_all_prices = lambda: []
    sys.modules["set_margin_floor_prices"] = stub

import price_management as pm  # noqa: E402


def _live(**offers):
    return {oid: {"product_id": pid, "min_price": mn} for oid, (pid, mn) in offers.items()}


def test_campaign_class_limit_2_7x_at_below():
    # limit 50 -> cost 24 -> 2.7x cost = 64.80 (owner 2026-12-15: "between limit and 2.7x")
    assert pm.campaign_class(60.0, 50.0) == "campaign_limit_to_2_7x"
    assert pm.campaign_class(64.80, 50.0) == "campaign_limit_to_2_7x"   # 2.7x itself is in the row
    assert pm.campaign_class(64.90, 50.0) == "campaign_above_2_7x"
    assert pm.campaign_class(50.0, 50.0) == "campaign_at_limit"
    assert pm.campaign_class(50.005, 50.0) == "campaign_at_limit"
    assert pm.campaign_class(49.0, 50.0) == "campaign_below_limit"
    assert pm.campaign_class(49.0, None) == "campaign_no_limit"
    assert pm.campaign_class(0, 50.0) is None and pm.campaign_class(None, 50.0) is None


def test_lowest_action_price_wins_across_campaigns():
    got = pm.lowest_action_prices([{"id": 1, "action_price": 70}, {"id": 1, "action_price": 55},
                                   {"id": 2, "action_price": "40.5"}, {"id": 3, "action_price": 0}])
    assert got == {1: 55.0, 2: 40.5}


def test_build_counts_steps_and_campaigns_per_brand():
    live = _live(**{"MS-T1-S": (1, "50"), "MS-T1-M": (2, "50"), "HM-1234567001-S": (3, "40"),
                    "1-HM-1234567002-M": (4, "40"), "OTHER-1": (5, "10")})
    ladder = {"MS-T1-S": {"stage": 0}, "MS-T1-M": {"stage": 2}, "HM-1234567001-S": {"stage": 1},
              "1-HM-1234567002-M": {"stage": 3}, "OTHER-1": {"stage": 0},     # Other is never on the ladder
              "MS-GONE": {"stage": 0}}                                          # not live: not counted
    enrolled = {1: 60.0, 2: 50.0, 3: 39.0, 5: 12.0, 4: 100.0}   # 4: limit 40 -> 2.7x cost 51.84
    doc = pm.build(live, ladder, enrolled, now=datetime(2026, 12, 15, 12, 0))
    rows = {r["key"]: r for r in doc["rows"]}
    assert [r["key"] for r in doc["rows"]] == [k for k, _, _ in pm.ROWS]
    assert rows["stage_0"]["M&S"] == 1 and rows["stage_2"]["M&S"] == 1
    assert rows["stage_1"]["H&M"] == 1 and rows["stage_3"]["H&M"] == 1
    assert rows["stage_0"]["Other"] is None
    assert rows["campaign_limit_to_2_7x"]["label"] == "On sale at campaign price (between limit and 2.7x)"
    assert {b: rows["campaign_limit_to_2_7x"][b] for b in pm.BRANDS} == {"M&S": 1, "H&M": 0, "Other": 1}
    assert "campaign_above_2_7x" not in rows and doc["campaign_above_2_7x"] == 1   # owner 2026-12-15: no row
    assert rows["campaign_at_limit"]["M&S"] == 1 and rows["campaign_below_limit"]["H&M"] == 1
    assert doc["on_ladder"] == 4 and doc["in_campaign"] == 5 and doc["campaign_no_limit"] == 0
    assert doc["live"] == {"M&S": 2, "H&M": 2, "Other": 1}


def test_labels_follow_the_7_5_5_ladder_and_elastic_steps():
    import daily_price_update as dpu   # set_margin_floor_prices stubbed above when missing
    import elastic_campaign as ec
    assert dpu.STEP_DAYS_BY_STAGE == (7, 5, 5) and dpu.ELASTIC_STEP_DAYS_BY_STAGE == (7, 7, 5)
    assert ec.ELASTIC_STEPS == (2.4, 2.3, 2.2) and dpu.LADDER[-1] * dpu.FIRST_MULTIPLIER == 2.5
    labels = [label for _, label, stage in pm.ROWS if stage is not None]
    assert labels == ["Step 1: 4x, on Elastic 2.4x (0-7 days unsold)",
                      "Step 2: 3x, on Elastic 2.3x (7-12 days; Elastic 7-14)",
                      "Step 3: 2.7x, on Elastic 2.2x (12-17 days; Elastic 14+)",
                      "Step 4: 2.5x, on Elastic 2.2x (17+ days unsold)"]


def test_save_load_and_print(tmp_path, capsys, monkeypatch):
    doc = pm.build(_live(**{"MS-1": (1, "5")}), {"MS-1": {"stage": 1}}, {}, now=datetime(2026, 12, 15))
    path = tmp_path / "pm.json"
    pm.save(doc, str(path))
    assert pm.load(str(path)) == json.loads(path.read_text(encoding="utf-8"))
    assert pm.load(str(tmp_path / "missing.json")) is None
    monkeypatch.setattr(pm, "OUT_FILE", str(path))
    monkeypatch.setattr(pm, "load", lambda p=str(path): json.loads(open(p, encoding="utf-8").read()))
    assert pm.main(["--print"]) == 0
    assert "Step 2: 3x, on Elastic 2.3x (7-12 days; Elastic 7-14)" in capsys.readouterr().out


def test_tab_helpers():
    import planner_ui as ui
    assert "Price Management" in ui.tab_names()
    assert ui.price_mgmt_cells({"label": "x", "M&S": 6407, "H&M": 0, "Other": None}) == ["x", "6,407", "0", "-"]
    text, stale = ui.price_mgmt_asof({"built_at": "2026-12-15T10:00:00"}, now=datetime(2026, 12, 15, 11))
    assert text == "data as of 2026-12-15 10:00" and not stale
    assert ui.price_mgmt_asof({"built_at": "2026-12-13T10:00:00"}, now=datetime(2026, 12, 15, 11))[1]
    assert ui.price_mgmt_asof(None) == ("no data yet: click Refresh", True)


def test_script_is_read_only_toward_ozon():
    """The app runs it from Refresh: it may only read Ozon (prices list, campaigns, campaign products)."""
    import re
    src = open(pm.__file__, encoding="utf-8").read()
    assert not re.search(r"import/prices|/activate|/deactivate|product/import|--apply|stocks\"", src)
    assert "from set_margin_floor_prices import fetch_all_prices" in src        # /v5/product/info/prices
    assert not re.search(r"products/update|\bpush\(|enroll_products", src)
    assert "from enroll_campaigns import list_active_campaigns, list_candidates" in src   # GET /v1/actions
    assert "ec.read_campaign(call" in src                                        # v2 lists, read-only
    assert "from margin_pricing import get_real_stock" in src                    # /v4/product/info/stocks


def test_health_check(tmp_path, capsys):
    import health_price_management_check as h
    doc = pm.build(_live(**{"MS-1": (1, "5")}), {"MS-1": {"stage": 1}}, {}, now=datetime(2026, 12, 15, 6))
    assert h.check(doc, now=datetime(2026, 12, 15, 11)) == [
        "no campaign summary in price_management.json (campaign_rows): run python price_management.py"]
    doc["campaign_rows"] = []                       # no campaign on Ozon at all: fine
    assert h.check(doc, now=datetime(2026, 12, 15, 11)) == []
    assert "h old" in h.check(doc, now=datetime(2026, 12, 17, 11))[0]
    assert h.check(None)[0].startswith("cannot read")
    empty = pm.build({}, {}, {}, now=datetime(2026, 12, 15, 6))
    assert any("count 0" in p for p in h.check(empty, now=datetime(2026, 12, 15, 7)))
    assert h.main(["--file", str(tmp_path / "missing.json")]) == 1


def test_ozon_failure_is_one_line_no_traceback(monkeypatch, capsys, tmp_path):
    lad = tmp_path / "lad.json"
    lad.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pm, "LADDER_FILE", str(lad))
    def boom():
        raise RuntimeError("connection reset")
    monkeypatch.setattr(pm, "read_ozon", boom)
    assert pm.main([]) == 1
    out = capsys.readouterr().out
    assert "Price management not refreshed: Ozon read failed (RuntimeError: connection reset)" in out
    assert "Traceback" not in out


# --- campaign summary (owner 2026-12-16) ---------------------------------------------------------------

def _summary_inputs():
    live = {"MS-A": {"product_id": 1, "price": "50"}, "MS-B": {"product_id": 2, "price": "50"},
            "MS-C": {"product_id": 3, "price": "50"}, "MS-D": {"product_id": 4, "price": "50"},
            "HM-1234567001-S": {"product_id": 5, "price": "60"}, "HM-1234567001-M": {"product_id": 6, "price": "60"},
            "HM-1234567002-S": {"product_id": 7, "price": "60"}, "HM-1234567003-S": {"product_id": 8, "price": "60"},
            "HM-1234567004-S": {"product_id": 9, "price": "60"}, "HM-1234567005-S": {"product_id": 10, "price": "60"},
            "XX-1": {"product_id": 11, "price": "10"}}
    camp = {1: {"enrolled": True, "boost": 55, "shallow": 70}, 2: {"enrolled": True, "boost": 30.5},
            3: {"enrolled": True, "boost": 15}, 4: {"enrolled": True, "boost": 54.96},
            5: {"enrolled": False, "shallow": 55.0},                       # candidate, price 60 above 55
            6: {"enrolled": False, "shallow": 65.0},                       # candidate, price 60 in range
            7: {"enrolled": False, "shallow": 50.0}}                       # kind "floor", above the range
    plan = {"date": "2026-12-16", "offers": {
        "MS-A": {"kind": "step", "stage": 0}, "MS-B": {"kind": "floor", "stage": 2}, "MS-C": {"kind": "own"},
        "HM-1234567001-S": {"kind": "step", "stage": 1}, "HM-1234567001-M": {"kind": "deep"},
        "HM-1234567002-S": {"kind": "floor"}, "HM-1234567003-S": {"kind": "not_eligible"},
        "HM-1234567004-S": {"kind": "not_eligible"}, "XX-1": {"kind": "not_eligible"}},
        "not_priced": {"H&M cost too old": ["HM-1234567005-S"], "Ozon refused the price push": ["MS-D"]}}
    stock = {"HM-1234567004-S": 2}
    return live, camp, plan, stock


def test_elastic_counts_in_and_out_with_one_reason_each():
    live, camp, plan, stock = _summary_inputs()
    c = pm.elastic_counts(live, camp, plan, stock)
    assert c["el_in"] == {"M&S": 4, "H&M": 0, "Other": 0}
    assert (c["el_in_step_24"]["M&S"], c["el_in_floor"]["M&S"], c["el_in_own"]["M&S"], c["el_in_kept"]["M&S"]) \
        == (1, 1, 1, 1)                                   # MS-D: Ozon refused today's push, kept its price
    assert (c["el_boost_55"]["M&S"], c["el_boost_25_54"]["M&S"], c["el_boost_under_25"]["M&S"]) == (2, 1, 1)
    assert c["el_boost"] == c["el_in"]
    assert c["el_out"] == {"M&S": 0, "H&M": 6, "Other": 1}
    h = {k: c[k]["H&M"] for k in ("el_out_not_priced", "el_out_floor", "el_out_above", "el_out_in_range",
                                  "el_out_no_stock", "el_out_not_offered")}
    assert h == {"el_out_not_priced": 1, "el_out_floor": 1, "el_out_above": 1, "el_out_in_range": 1,
                 "el_out_no_stock": 1, "el_out_not_offered": 1}
    assert c["el_out_no_stock"]["Other"] == 1


def test_in_row_by_kind_and_step():
    rows = [pm.in_row({"kind": "step", "stage": s}) for s in (0, 1, 2, 3, None, "x")]
    assert rows == ["el_in_step_24", "el_in_step_23", "el_in_step_22", "el_in_step_22", "el_in_step_24",
                    "el_in_step_24"]
    assert [pm.in_row({"kind": k}) for k in ("deep", "floor", "own", "shallow", None)] == [
        "el_in_deep", "el_in_floor", "el_in_own", "el_in_kept", "el_in_kept"]   # "shallow": a plan before 12-17
    assert pm.in_row(None) == "el_in_kept"
    live, camp, plan, stock = _summary_inputs()
    plan["offers"]["HM-1234567002-S"] = {"kind": "none"}  # the old rule's "no campaign price": the floor row
    assert pm.elastic_counts(live, camp, plan, stock)["el_out_floor"]["H&M"] == 1


def test_elastic_counts_without_a_plan_and_new_offers():
    live, camp, plan, stock = _summary_inputs()
    c = pm.elastic_counts(live, camp, None, stock)        # no price_plan.json: Ozon's view only
    assert c["el_in_kept"]["M&S"] == 4 and c["el_out_not_priced"]["H&M"] == 0 and c["el_out_floor"]["H&M"] == 0
    assert c["el_out_above"]["H&M"] == 2 and c["el_out_in_range"]["H&M"] == 1   # 7: price 60 above 50
    live["MS-NEW"] = {"product_id": 99, "price": "40"}    # live after the plan was built: not priced yet
    assert pm.elastic_counts(live, camp, plan, stock)["el_out_not_priced"]["M&S"] == 1


def test_campaign_rows_and_other_campaigns():
    live, camp, plan, stock = _summary_inputs()
    others = [{"id": 7, "title": "Новогодний бустинг", "enrolled": {1, 5}, "candidates": {2, 5, 6, 500}}]
    rows = pm.campaign_rows(pm.elastic_counts(live, camp, plan, stock), others, live)
    keys = [r["key"] for r in rows]
    assert keys[:len(pm.CAMPAIGN_ROWS)] == [k for k, _, _ in pm.CAMPAIGN_ROWS]
    assert rows[-2] == {"key": "c7_in", "label": "Новогодний бустинг: in the campaign", "level": 0,
                        "M&S": 1, "H&M": 1, "Other": 0}
    assert rows[-1] == {"key": "c7_offered", "label": "offered, not in", "level": 1, "M&S": 1, "H&M": 1, "Other": 0}
    assert [r["key"] for r in pm.campaign_rows(None, others, live)] == ["c7_in", "c7_offered"]


def _doc_with_summary():
    live, camp, plan, stock = _summary_inputs()
    doc = pm.build({o: {"product_id": i["product_id"], "min_price": "20"} for o, i in live.items()},
                   {"MS-A": {"stage": 0}}, {}, now=datetime(2026, 12, 16, 7))
    doc["campaign_rows"] = pm.campaign_rows(pm.elastic_counts(live, camp, plan, stock), [], live)
    doc["elastic"] = {"id": 1977747, "title": "Elastic", "quarantined": 3, "plan_date": "2026-12-16"}
    return doc


def test_health_check_campaign_summary_adds_up():
    import health_price_management_check as h
    doc = _doc_with_summary()
    assert h.check(doc, now=datetime(2026, 12, 16, 11)) == []
    doc["campaign_rows"][1]["M&S"] += 1                   # 2.4x row off by one
    assert any("add up" in p for p in h.check(doc, now=datetime(2026, 12, 16, 11)))
    doc = _doc_with_summary()
    doc["live"]["H&M"] += 1                               # an offer missing from the summary
    assert any("is not the" in p for p in h.check(doc, now=datetime(2026, 12, 16, 11)))
    doc = _doc_with_summary()
    doc["campaign_rows"] = [r for r in doc["campaign_rows"] if r["key"] != "el_out_floor"]
    assert h.check(doc, now=datetime(2026, 12, 16, 11)) == ["campaign rows missing: el_out_floor"]


def test_campaign_text_and_tab_helpers():
    import planner_ui as ui
    doc = _doc_with_summary()
    text = pm.campaign_table_text(doc)
    assert "Elastic Boosting: in the campaign" in text and "    at 2.4x cost (first 7 unsold days)" in text
    assert "3 in it under Ozon's price review" in text
    row = {"key": "el_in_deep", "label": "at the deep price (55% boost)", "level": 1, "M&S": 6469, "H&M": 0,
           "Other": 0}
    assert ui.price_mgmt_campaign_cells(row) == ["      at the deep price (55% boost)", "6,469", "0", "0"]
    assert ui.price_mgmt_campaign_cells({"label": "G", "level": 0, "M&S": 1})[0] == "G"
    assert ui.price_mgmt_campaign_note(doc, today="2026-12-16") == (
        "Elastic Boosting 1977747 · priced by today's price job (2026-12-16) · "
        "3 in it under Ozon's price review (quarantine)")
    assert "(not today)" in ui.price_mgmt_campaign_note(doc, today="2026-12-17")
    assert ui.price_mgmt_campaign_note({}) == "" and ui.price_mgmt_campaign_note(None) == ""
    assert ui.price_mgmt_campaign_note({"elastic": {"id": 1, "quarantined": "x"}}).startswith("Elastic Boosting 1")


def test_main_saves_the_campaign_summary(monkeypatch, tmp_path, capsys):
    live, camp, plan, stock = _summary_inputs()
    lad = tmp_path / "lad.json"
    lad.write_text('{"MS-A": {"stage": 0}}', encoding="utf-8")
    planf = tmp_path / "plan.json"
    planf.write_text(json.dumps(plan), encoding="utf-8")
    out = tmp_path / "pm.json"
    monkeypatch.setattr(pm, "LADDER_FILE", str(lad))
    monkeypatch.setattr(pm, "read_plan", lambda path=None: json.loads(planf.read_text(encoding="utf-8")))
    monkeypatch.setattr(pm, "save", lambda doc, path=None: out.write_text(json.dumps(doc), encoding="utf-8"))
    summary = {"elastic": {"id": 1977747, "title": "Elastic", "quarantined": 0}, "camp": camp, "stock": stock,
               "others": [{"id": 7, "title": "NY", "enrolled": {1}, "candidates": set()}]}
    monkeypatch.setattr(pm, "read_ozon", lambda: ({o: {**i, "min_price": "20"} for o, i in live.items()},
                                                  {1: 50.0}, [], summary))
    assert pm.main([]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["elastic"]["plan_date"] == "2026-12-16"
    assert [r["key"] for r in doc["campaign_rows"]][-2:] == ["c7_in", "c7_offered"]
    printed = capsys.readouterr().out
    assert "Elastic Boosting: not in the campaign" in printed and "NY: in the campaign" in printed
    import health_price_management_check as h
    assert h.campaign_problems(doc) == []
