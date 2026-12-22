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


def test_limit_class_at_above_below_within_a_cent():
    assert pm.limit_class(50.0, 50.0) == "campaign_at_limit"
    assert pm.limit_class(50.01, 50.0) == "campaign_at_limit"
    assert pm.limit_class(49.99, 50.0) == "campaign_at_limit"
    assert pm.limit_class(50.02, 50.0) == "campaign_above_limit"
    assert pm.limit_class(200.0, 50.0) == "campaign_above_limit"     # no upper band any more
    assert pm.limit_class(49.98, 50.0) == "campaign_below_limit"
    assert pm.limit_class(49.0, None) == "campaign_no_limit"
    assert pm.limit_class(0, 50.0) is None and pm.limit_class(None, 50.0) is None


def test_lowest_action_price_wins_across_campaigns():
    got = pm.lowest_action_prices([{"id": 1, "action_price": 70}, {"id": 1, "action_price": 55},
                                   {"id": 2, "action_price": "40.5"}, {"id": 3, "action_price": 0}])
    assert got == {1: 55.0, 2: 40.5}


def _plan_inputs():
    live = _live(**{"MS-A-S": (1, "50"), "MS-A-M": (2, "50"), "MS-B-S": (3, "50"), "MS-C-S": (4, "50"),
                    "MS-D-S": (5, "50"), "MS-E-S": (6, "50"), "MS-NEW-S": (7, "50"),
                    "HM-1234567001-S": (11, "40"), "HM-1234567002-S": (12, "40"), "1-HM-1234567003-M": (13, "40"),
                    "HM-1234567004-S": (14, "40"), "HM-1234567005-S": (15, "40"),
                    "OTHER-1": (21, "10"), "OTHER-2": (22, None)})
    ladder = {"MS-A-S": {"stage": 0}, "MS-A-M": {"stage": 1}, "MS-B-S": {"stage": 3},
              "HM-1234567005-S": {"stage": 2, "on_elastic": True}, "MS-GONE": {"stage": 0}}
    plan = {"date": "2026-12-17", "offers": {
        "MS-A-S": {"kind": "step", "stage": 0}, "MS-A-M": {"kind": "step", "stage": 1},
        "MS-B-S": {"kind": "step", "stage": 3},                         # stage 3 on Elastic: still 2.2x
        "MS-C-S": {"kind": "deep", "stage": 0}, "MS-D-S": {"kind": "floor", "stage": 2, "campaign": None},
        "MS-E-S": {"kind": "own", "stage": 1},
        "HM-1234567001-S": {"kind": "not_eligible", "stage": 0},
        "HM-1234567002-S": {"kind": "not_eligible", "stage": 3},
        "1-HM-1234567003-M": {"kind": "shallow", "stage": 1},            # a plan from before 2026-12-17
        "HM-1234567005-S": {"kind": "not_eligible"},                     # stage from the ladder entry
        "OTHER-1": {"kind": "not_eligible"}},
        "not_priced": {"H&M cost too old": ["HM-1234567004-S"]}}
    # other campaigns only (Elastic Boosting excluded by read_ozon): limit 50 / 40 / 10
    enrolled = {1: 50.0, 2: 60.0, 11: 39.0, 21: 10.005, 22: 5.0}
    return live, ladder, plan, enrolled


def test_build_places_each_offer_by_the_plan():
    live, ladder, plan, enrolled = _plan_inputs()
    doc = pm.build(live, ladder, enrolled, now=datetime(2026, 12, 17, 12, 0), plan=plan,
                   elastic_enrolled={1, 3, 4, 99})
    rows = {r["key"]: r for r in doc["rows"]}
    assert [r["key"] for r in doc["rows"]] == [k for k, _, _ in pm.ROWS]
    ms = {k: rows[k]["M&S"] for k in rows}
    hm = {k: rows[k]["H&M"] for k in rows}
    assert (ms["el_step_24"], ms["el_step_23"], ms["el_step_22"], ms["el_deep"], ms["el_floor"], ms["el_own"]) \
        == (1, 1, 1, 1, 1, 1)
    assert ms["elastic"] == 6 and ms["ladder"] == 0 and ms["not_priced"] == 1     # MS-NEW: not in the plan
    assert (hm["stage_0"], hm["stage_1"], hm["stage_2"], hm["stage_3"]) == (1, 1, 1, 1)
    assert hm["ladder"] == 4 and hm["elastic"] == 0 and hm["not_priced"] == 1
    for b in pm.LADDER_BRANDS:                                   # exactly one group per live offer
        assert sum(rows[g][b] for g in pm.PRICED_GROUPS) == doc["live"][b]
        for g, parts in pm.ROW_GROUPS.items():
            assert rows[g][b] == sum(rows[k][b] for k in parts)
    for k in ("ladder", "stage_0", "stage_3", "elastic", "el_step_24", "el_own", "not_priced"):
        assert rows[k]["Other"] is None
    # limit rows: other campaigns only, every brand, within a cent
    assert (rows["campaign_at_limit"]["M&S"], rows["campaign_above_limit"]["M&S"]) == (1, 1)
    assert rows["campaign_below_limit"]["H&M"] == 1 and rows["campaign_at_limit"]["Other"] == 1
    assert rows["limit"] == {"key": "limit", "label": rows["limit"]["label"], "level": 0,
                             "M&S": 2, "H&M": 1, "Oysho": 0, "Other": 1}
    assert doc["campaign_no_limit"] == 1 and doc["in_other_campaign"] == 5
    assert doc["in_campaign"] == 7                               # 5 others + Elastic-only 3 and 4
    assert doc["on_ladder"] == 10 and doc["plan_date"] == "2026-12-17"
    assert doc["live"] == {"M&S": 7, "H&M": 5, "Oysho": 0, "Other": 2}
    assert "campaign_above_2_7x" not in doc


def test_build_without_a_plan_uses_on_elastic():
    live, ladder, _, enrolled = _plan_inputs()
    doc = pm.build(live, ladder, {}, now=datetime(2026, 12, 17), plan=None)
    rows = {r["key"]: r for r in doc["rows"]}
    assert (rows["stage_0"]["M&S"], rows["stage_1"]["M&S"], rows["stage_3"]["M&S"]) == (1, 1, 1)
    assert rows["el_step_22"]["H&M"] == 1 and rows["elastic"]["H&M"] == 1      # on_elastic, stage 2
    assert rows["not_priced"]["M&S"] == 4 and rows["not_priced"]["H&M"] == 4  # no ladder entry
    assert doc["plan_date"] is None and rows["limit"]["M&S"] == 0
    assert pm.price_row(None, None, {"stage": 3, "on_elastic": True}) == "el_step_22"
    assert pm.price_row(None, None, {"stage": "x"}) == "stage_0"
    assert pm.price_row({}, None, {"stage": 1}) == "not_priced"               # a plan without the offer


def test_no_2_7x_campaign_limit_left():
    import planner_ui as ui
    src = open(pm.__file__, encoding="utf-8").read()
    for bad in ("2_7x", "CAMPAIGN_TOP_MULTIPLE", "campaign_class", "1.296", "limit and 2.7", "limit to 2.7"):
        assert bad not in src
    texts = [ui.PRICE_MGMT_FOOTNOTE, ui.PRICE_MGMT_CAMPAIGN_FOOTNOTE] + [label for _, label, _ in pm.ROWS]
    for t in texts:
        assert "1.296" not in t and "limit and 2.7" not in t and "2.7 x cost" not in t
    assert [label for k, label, _ in pm.ROWS if "2.7" in label] == ["Step 3: 2.7x cost (after 12 unsold days)"]


def _x(v):
    return f"{v:g}x"


def test_labels_follow_the_price_job_constants():
    import daily_price_update as dpu   # set_margin_floor_prices stubbed above when missing
    import elastic_campaign as ec
    labels = {k: label for k, label, _ in pm.ROWS}
    mult = [round(dpu.FIRST_MULTIPLIER * s, 4) for s in dpu.LADDER]
    days, el_days = dpu.STEP_DAYS_BY_STAGE, dpu.ELASTIC_STEP_DAYS_BY_STAGE
    assert labels["stage_0"] == f"Step 1: {_x(mult[0])} cost (0-{days[0]} unsold days)"
    assert labels["stage_1"] == f"Step 2: {_x(mult[1])} cost (after {days[0]} unsold days)"
    assert labels["stage_2"] == f"Step 3: {_x(mult[2])} cost (after {sum(days[:2])} unsold days)"
    assert labels["stage_3"] == f"Step 4: {_x(mult[3])} cost (after {sum(days)} unsold days, stays)"
    s = ec.ELASTIC_STEPS
    assert labels["el_step_24"] == f"A: {_x(s[0])} cost (first {el_days[0]} unsold days)"
    assert labels["el_step_23"] == f"A: {_x(s[1])} cost (after {el_days[0]} unsold days)"
    assert labels["el_step_22"] == f"A: {_x(s[2])} cost (after {sum(el_days[:2])} unsold days)"
    assert f"between {_x(ec.ELASTIC_FLOOR)} and the step" in labels["el_deep"]
    assert labels["el_floor"].startswith(f"C: {_x(ec.ELASTIC_FLOOR)} cost")
    assert f"cost / {dpu.FLOOR_RATIO:g}" in labels["limit"] and pm.FLOOR_RATIO == dpu.FLOOR_RATIO
    assert set(ec.KINDS) - {"not_eligible"} == {"step"} | set(pm.ELASTIC_KIND_ROW)
    assert len(pm.ROWS) == 17 and [k for k, _, _ in pm.ROWS] == [
        "ladder", "stage_0", "stage_1", "stage_2", "stage_3", "elastic", "el_step_24", "el_step_23", "el_step_22",
        "el_deep", "el_floor", "el_own", "not_priced", "limit", "campaign_at_limit", "campaign_above_limit",
        "campaign_below_limit"]


def test_save_load_and_print(tmp_path, capsys, monkeypatch):
    doc = pm.build(_live(**{"MS-1": (1, "5")}), {"MS-1": {"stage": 1}}, {}, now=datetime(2026, 12, 15))
    path = tmp_path / "pm.json"
    pm.save(doc, str(path))
    assert pm.load(str(path)) == json.loads(path.read_text(encoding="utf-8"))
    assert pm.load(str(tmp_path / "missing.json")) is None
    monkeypatch.setattr(pm, "OUT_FILE", str(path))
    monkeypatch.setattr(pm, "load", lambda p=str(path): json.loads(open(p, encoding="utf-8").read()))
    assert pm.main(["--print"]) == 0
    out = capsys.readouterr().out
    assert "    Step 2: 3x cost (after 7 unsold days)" in out and "Ladder price (not on Elastic Boosting)" in out


def test_tab_helpers():
    import planner_ui as ui
    assert "Price Management" in ui.tab_names()
    assert ui.price_mgmt_cells({"label": "x", "M&S": 6407, "H&M": 0, "Oysho": 12, "Other": None}) == [
        "x", "6,407", "0", "12", "-"]
    # task #462: a row from before Oysho (no Oysho key) shows "-" in the Oysho column
    assert ui.price_mgmt_cells({"label": "x", "M&S": 6407, "H&M": 0, "Other": None}) == ["x", "6,407", "0", "-", "-"]
    assert ui.price_mgmt_cells({"label": "x", "level": 1, "M&S": 1, "H&M": None})[0] == "      x"
    assert ui.price_mgmt_row_tag({"key": "ladder", "level": 0}) == "group"
    assert ui.price_mgmt_row_tag({"key": "stage_0", "level": 1, "M&S": 5}) == ""
    assert ui.price_mgmt_row_tag({"key": "campaign_below_limit", "level": 1, "M&S": 0, "H&M": 2}) == "alert"
    assert ui.price_mgmt_row_tag({"key": "campaign_above_limit", "level": 1, "Other": 3}) == "warn"
    assert ui.price_mgmt_row_tag({"key": "campaign_above_limit", "level": 1, "M&S": 0}) == ""
    assert ui.price_mgmt_row_tag(None) == ""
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


def test_tab_needs_refresh_on_an_old_layout_and_summary():
    import planner_ui as ui
    now = datetime(2026, 12, 17, 11)
    live, ladder, plan, enrolled = _plan_inputs()
    doc = json.loads(json.dumps(pm.build(live, ladder, enrolled, now=datetime(2026, 12, 17, 6), plan=plan)))
    assert ui.price_mgmt_needs_refresh(doc, now=now) is False
    assert ui.price_mgmt_needs_refresh(doc, now=datetime(2026, 12, 19, 11)) is True     # stale
    assert ui.price_mgmt_needs_refresh(None) is True
    old = {"built_at": "2026-12-17T06:00:00", "live": {"M&S": 1}, "on_ladder": 1, "in_campaign": 1,
           "rows": [{"key": "stage_0", "label": "Step 1: 4x, on Elastic 2.4x (0-7 days unsold)", "M&S": 1,
                     "H&M": 0, "Other": None},
                    {"key": "campaign_limit_to_2_7x", "label": "On sale at campaign price", "M&S": 1, "H&M": 0,
                     "Other": 0}]}
    assert ui.price_mgmt_needs_refresh(old, now=now) is True
    for r in old["rows"]:                                         # an old file still draws
        ui.price_mgmt_cells(r), ui.price_mgmt_row_tag(r)
    assert ui.price_mgmt_summary(old).startswith("Live offers: M&S 1 · H&M 0 · Oysho 0 · Other 0")
    assert ui.price_mgmt_plan_note(old) == ("", False)
    text = ui.price_mgmt_summary(doc)
    assert ("priced by the ladder 4 · on an Elastic Boosting price 6 · not priced 2 · in another campaign 5 · "
            "1 with no limit on Ozon") in text
    assert ui.price_mgmt_plan_note(doc, today="2026-12-17") == ("priced by today's price job (2026-12-17)", False)
    assert ui.price_mgmt_plan_note(doc, today="2026-12-18") == (
        "priced by the price job of 2026-12-17 (not today)", True)
    assert ui.price_mgmt_plan_note({"plan_date": None})[1] is True
    import health_price_management_check as h
    assert any(p.startswith("rows missing") for p in h.check({**old, "campaign_rows": []}, now=now))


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


def test_health_check_groups_and_live_totals(tmp_path, capsys):
    import health_price_management_check as h
    now = datetime(2026, 12, 17, 11)
    live, ladder, plan, enrolled = _plan_inputs()

    def fresh():
        d = json.loads(json.dumps(pm.build(live, ladder, enrolled, now=datetime(2026, 12, 17, 6), plan=plan)))
        d["campaign_rows"] = []
        return d

    assert h.check(fresh(), now=now) == []
    path = tmp_path / "pm.json"
    pm.save(fresh(), str(path))
    h.main(["--file", str(path)])                               # prints the tables (age vs the real clock)
    assert "Ladder price (not on Elastic Boosting)" in capsys.readouterr().out
    d = fresh()
    d["rows"][1]["H&M"] += 1                                    # stage_0 off by one: ladder group and live
    probs = h.check(d, now=now)
    assert any("'Ladder price (not on Elastic Boosting)' is 4 but its rows add up to 5" in p for p in probs)
    d = fresh()
    by = {r["key"]: r for r in d["rows"]}
    by["not_priced"]["M&S"] += 1                                # an offer counted twice
    assert any(p.startswith("M&S: ladder 0 + Elastic 6 + not priced 2 is not the 7 live") for p in h.check(d, now=now))
    d = fresh()
    by = {r["key"]: r for r in d["rows"]}
    by["campaign_above_limit"]["Other"] = 4                     # limit group off
    assert any("Other: 'Other campaigns: limit price" in p for p in h.check(d, now=now))
    d = fresh()
    d["rows"] = [r for r in d["rows"] if r["key"] != "el_own"]
    assert h.check(d, now=now)[0].startswith("rows missing: el_own")
    nothing = pm.build({"MS-1": {"product_id": 1, "min_price": "5"}}, {}, {}, now=datetime(2026, 12, 17, 6),
                       plan={"offers": {}})
    nothing["campaign_rows"] = []
    assert any("count 0 offers" in p for p in h.check(nothing, now=now))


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
    assert c["el_in"] == {"M&S": 4, "H&M": 0, "Oysho": 0, "Other": 0}
    assert (c["el_in_step_24"]["M&S"], c["el_in_floor"]["M&S"], c["el_in_own"]["M&S"], c["el_in_kept"]["M&S"]) \
        == (1, 1, 1, 1)                                   # MS-D: Ozon refused today's push, kept its price
    assert (c["el_boost_55"]["M&S"], c["el_boost_25_54"]["M&S"], c["el_boost_under_25"]["M&S"]) == (2, 1, 1)
    assert c["el_boost"] == c["el_in"]
    assert c["el_out"] == {"M&S": 0, "H&M": 6, "Oysho": 0, "Other": 1}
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
                        "M&S": 1, "H&M": 1, "Oysho": 0, "Other": 0}
    assert rows[-1] == {"key": "c7_offered", "label": "offered, not in", "level": 1, "M&S": 1, "H&M": 1,
                        "Oysho": 0, "Other": 0}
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
           "Oysho": 3, "Other": 0}
    assert ui.price_mgmt_campaign_cells(row) == ["      at the deep price (55% boost)", "6,469", "0", "3", "0"]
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


def _doc_with_other_campaign():
    live, camp, plan, stock = _summary_inputs()
    doc = _doc_with_summary()
    others = [{"id": 7, "title": "Новогодний бустинг", "enrolled": {1, 5}, "candidates": {2, 5, 6, 500}}]
    doc["campaign_rows"] = pm.campaign_rows(pm.elastic_counts(live, camp, plan, stock), others, live)
    return doc


def test_not_in_campaign_rows_add_up_to_el_out():
    import planner_ui as ui
    doc = _doc_with_other_campaign()
    by = {r["key"]: r for r in doc["campaign_rows"]}
    rows = ui.not_in_campaign_rows(doc)
    assert rows[0]["key"] == "el_out" and rows[0]["level"] == 0
    assert [r["key"] for r in rows[1:7]] == list(pm.EL_OUT_PARTS)
    for b in pm.BRANDS:
        assert rows[0][b] == by["el_out"][b] == sum(r[b] for r in rows[1:7])
    assert rows[-1] == {"key": "c7_offered", "label": "Новогодний бустинг: offered, not in", "level": 0,
                        "M&S": 1, "H&M": 1, "Oysho": 0, "Other": 0}
    assert len(rows) == 8


def test_elastic_summary_rows_fold_into_their_totals():
    import planner_ui as ui
    doc = _doc_with_other_campaign()
    by = {r["key"]: r for r in doc["campaign_rows"]}
    rows = ui.elastic_summary_rows(doc)
    assert len(rows) <= 8
    keys = [r["key"] for r in rows]
    assert keys == ["el_in", "in_step", "in_deep", "in_other", "boost", "el_out"]
    r = {x["key"]: x for x in rows}
    for b in pm.BRANDS:
        assert r["el_in"][b] == by["el_in"][b] == r["in_step"][b] + r["in_deep"][b] + r["in_other"][b]
        assert sum(r["boost"]["parts"][b]) == by["el_in"][b]
        assert r["boost"][b] == " / ".join(f"{by[k][b]:,}" for k in pm.EL_BOOST_PARTS)
        assert r["el_out"][b] == by["el_out"][b]
    assert ui.other_campaign_in_rows(doc) == [{"key": "c7_in", "label": "Новогодний бустинг: in the campaign",
                                               "level": 0, "M&S": 1, "H&M": 1, "Oysho": 0, "Other": 0}]
    for row in rows:
        ui.price_mgmt_campaign_cells(row)
    line = ui.price_mgmt_line(doc, today="2026-12-16")
    assert line.startswith("Live offers: M&S") and "priced by today's price job (2026-12-16)" in line


def test_new_tables_on_garbage_input():
    import planner_ui as ui
    for bad in (None, {}, [], "x", 5, {"campaign_rows": "x"}, {"campaign_rows": [1, None, "a"]},
                {"campaign_rows": [{"key": "el_in", "M&S": "x"}]}):
        assert ui.not_in_campaign_rows(bad) == []
        assert ui.elastic_summary_rows(bad) == []
        assert ui.other_campaign_in_rows(bad) == []
        assert isinstance(ui.price_mgmt_line(bad), str)
    # an Elastic summary with odd values: counted as 0, never raises
    doc = {"campaign_rows": [{"key": "el_in", "M&S": "x"}, {"key": "el_out", "H&M": True}]}
    assert ui.elastic_summary_rows(doc)[0]["M&S"] == 0
    assert ui.not_in_campaign_rows(doc)[0]["H&M"] == 0


def test_health_check_passes_on_a_sample_with_other_campaigns():
    import health_price_management_check as h
    assert h.check(_doc_with_other_campaign(), now=datetime(2026, 12, 16, 11)) == []


def test_tab_no_longer_builds_the_price_rule_or_prices_today():
    import planner_ui as ui
    src = open(ui.__file__, encoding="utf-8").read()
    tab = src[src.index("class PriceManagementTab"):src.index("register_tab(TAB_PRICE_MANAGEMENT")]
    assert "PRICE_RULE_NOTE" not in tab and "\"Prices today (" not in tab and "self.tree" not in tab
    assert tab.index("Products not in campaigns") < tab.index('"Elastic Boosting"')
