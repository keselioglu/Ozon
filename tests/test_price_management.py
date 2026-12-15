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


def test_labels_follow_the_14_7_7_ladder():
    import daily_price_update as dpu   # set_margin_floor_prices stubbed above when missing
    assert dpu.STEP_DAYS_BY_STAGE == (14, 7, 7)
    labels = [label for _, label, stage in pm.ROWS if stage is not None]
    assert labels == ["4x (newly added)", "3x (14-21 days unsold)", "2.7x (21-28 days unsold)",
                      "2.43x (28+ days unsold)"]


def test_save_load_and_print(tmp_path, capsys, monkeypatch):
    doc = pm.build(_live(**{"MS-1": (1, "5")}), {"MS-1": {"stage": 1}}, {}, now=datetime(2026, 12, 15))
    path = tmp_path / "pm.json"
    pm.save(doc, str(path))
    assert pm.load(str(path)) == json.loads(path.read_text(encoding="utf-8"))
    assert pm.load(str(tmp_path / "missing.json")) is None
    monkeypatch.setattr(pm, "OUT_FILE", str(path))
    monkeypatch.setattr(pm, "load", lambda p=str(path): json.loads(open(p, encoding="utf-8").read()))
    assert pm.main(["--print"]) == 0
    assert "3x (14-21 days unsold)" in capsys.readouterr().out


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
    assert "from enroll_campaigns import list_active_campaigns" in src           # GET /v1/actions


def test_health_check(tmp_path, capsys):
    import health_price_management_check as h
    doc = pm.build(_live(**{"MS-1": (1, "5")}), {"MS-1": {"stage": 1}}, {}, now=datetime(2026, 12, 15, 6))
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
