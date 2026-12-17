"""health_price_ladder_check.py (check `price-ladder`): an in-stock offer the last price run looked at
must never still have its step's days in stock below the last step (owner 2026-12-14: "don't be late reducing
prices"; 7 / 5 / 5 days, on Elastic Boosting 7 / 7 / 5, owner 2026-12-17). Offline, temp files only."""
import json
import sys
import types

try:
    import set_margin_floor_prices  # noqa: F401  (untracked helper on the live PC)
except ImportError:
    stub = types.ModuleType("set_margin_floor_prices")
    stub.fetch_all_prices = lambda: []
    sys.modules["set_margin_floor_prices"] = stub

import daily_price_update as dpu  # noqa: E402
import health_price_ladder_check as h  # noqa: E402


def _e(stage=1, days=3, checked="2026-12-15", was_in_stock=True, **kw):
    return {"first_price": 80.0, "first_date": "2026-11-24", "stage": stage, "stage_since": "2026-12-05",
            "in_stock_days": days, "counted_on": checked, "checked_on": checked, "was_in_stock": was_in_stock, **kw}


def _run(tmp_path, ladder, capsys):
    p = tmp_path / "price_ladder_state.json"
    p.write_text(json.dumps(ladder), encoding="utf-8")
    rc = h.main(["--ladder", str(p)])
    return rc, capsys.readouterr().out


def test_constants_match_the_price_job():
    assert h.STEP_DAYS == dpu.STEP_DAYS and h.LAST_STAGE == len(dpu.LADDER) - 1
    assert h.STEP_DAYS_BY_STAGE == dpu.STEP_DAYS_BY_STAGE
    assert h.ELASTIC_STEP_DAYS_BY_STAGE == dpu.ELASTIC_STEP_DAYS_BY_STAGE


def test_three_x_is_overdue_after_5_days_or_7_on_elastic(tmp_path, capsys):
    # owner 2026-12-17: 7 / 5 / 5 -> at 3x (stage 1) 5 unsold in-stock days is already overdue; on Elastic
    # Boosting (on_elastic) the same step lasts 7 days
    rc, out = _run(tmp_path, {"MS-1": _e(stage=1, days=5), "MS-2": _e(stage=0, days=6),
                              "MS-3": _e(stage=1, days=6, on_elastic=True)}, capsys)
    assert rc == 1 and "1 overdue" in out and "MS-1" in out
    assert "MS-2" not in out.split("PROBLEM")[-1] and "MS-3" not in out.split("PROBLEM")[-1]
    rc, out = _run(tmp_path, {"MS-3": _e(stage=1, days=7, on_elastic=True)}, capsys)
    assert rc == 1 and "MS-3" in out


def test_ok_when_nothing_overdue(tmp_path, capsys):
    rc, out = _run(tmp_path, {"MS-1": _e(), "HM-1-S": _e(brand="H&M", stage=0, days=6)}, capsys)
    assert rc == 0 and "Price ladder OK" in out
    assert "H&M: newest check 2026-12-15, 1 entries checked that day, 0 overdue" in out


def test_overdue_in_stock_entry_fails_and_names_it(tmp_path, capsys):
    lad = {"MS-1": _e(days=14), "MS-2": _e(), "1-HM-3-L": _e(days=20)}   # 1-HM-3-L: H&M by its prefix
    rc, out = _run(tmp_path, lad, capsys)
    assert rc == 1 and "Price ladder: 2 problem(s)" in out
    assert ("PROBLEM: M&S: 1 in-stock offer(s) checked on 2026-12-15 have their step's days (7 / 5 / 5, on Elastic "
            "Boosting 7 / 7 / 5) in stock") in out and "MS-1" in out
    assert "PROBLEM: H&M: 1 in-stock offer(s)" in out and "1-HM-3-L" in out


def test_not_overdue_last_step_sold_out_or_not_checked_on_the_last_day(tmp_path, capsys):
    lad = {"MS-1": _e(stage=3, days=40),                         # final step: never lowered further
           "MS-2": _e(days=15, was_in_stock=False),              # sold out at the last run
           "MS-3": _e(days=15, checked="2026-12-10"),            # not looked at by the newest run
           "MS-4": _e()}
    rc, out = _run(tmp_path, lad, capsys)
    assert rc == 0 and "Price ladder OK" in out


def test_ladder_from_before_the_calendar_rule_passes_with_a_note(tmp_path, capsys):
    old = {"first_price": 80.0, "first_date": "2026-11-24", "stage": 1, "stage_since": "2026-11-26",
           "in_stock_days": 20, "counted_on": "2026-12-13"}
    rc, out = _run(tmp_path, {"MS-1": old}, capsys)
    assert rc == 0 and "run from before the calendar-day rule - not checked" in out


def test_missing_or_bad_file_fails(tmp_path, capsys):
    assert h.main(["--ladder", str(tmp_path / "nope.json")]) == 1
    assert "PROBLEM: cannot read" in capsys.readouterr().out
    (tmp_path / "bad.json").write_text("[1, 2]", encoding="utf-8")
    assert h.main(["--ladder", str(tmp_path / "bad.json")]) == 1


def test_real_run_leaves_no_overdue_entry(tmp_path, capsys):
    """step() itself never leaves an in-stock entry overdue (what the check guards)."""
    e = _e(stage=0, days=0, checked="2026-12-01")
    for day in ("2026-12-03", "2026-12-08", "2026-12-15", "2026-12-16"):
        e, _ = dpu.step(e, day, True, None)
        rc, out = _run(tmp_path, {"MS-1": e}, capsys)
        assert rc == 0, (day, out)
