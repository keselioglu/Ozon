"""The price rule of 2026-12-17 is shown on the Daily tasks "Price update" card and in the bat header,
and the text says the same as the code (owner 2026-12-17: "put new logic in the daily tasks and everywhere")."""
import importlib.machinery
import importlib.util
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import daily_price_update as dpu
import elastic_campaign as ec
import update_price_bat_comments as bat


def _load_app():
    path = os.path.join(ROOT, "planner_ui.pyw")
    loader = importlib.machinery.SourceFileLoader("planner_ui_price_rule", path)
    spec = importlib.util.spec_from_loader("planner_ui_price_rule", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()
NOW = datetime(2026, 12, 17, 11, 0, 0)


def _task(name, **kw):
    t = {"name": name, "path": "\\" + name, "status": "Ready", "state": "Enabled",
         "last_run": "12/17/2026 5:00:00 AM", "last_result_code": 0, "last_result_text": "Success",
         "ok": True, "next_run": "12/18/2026 5:00:00 AM", "action": None, "bat": None}
    t.update(kw)
    return t


def _price(**kw):
    m = {k: None for k in ("urls_checked", "prices_checked", "sku_price_updated",
                           "campaign_limit_updated", "sku_stock_checked", "sku_stock_updated")}
    m.update(kw)
    return m


def _sections(price_metrics):
    status = {"today": "2026-12-17",
              "tasks": [_task("OzonSales_DailyPriceUpdate"),
                        _task("OzonSales_DailyStockUpdate", next_run="12/18/2026 1:00:00 AM")],
              "task_metrics": {"price": price_metrics,
                               "ms_stock": _price(date="2026-12-17", urls_checked=10)}}
    return {s["task_name"]: s for s in ui.build_task_sections(status, now=NOW)}


def test_price_card_shows_the_rule():
    secs = _sections(_price(refresh_date="2026-12-17", update_date="2026-12-17", sku_price_updated=24617))
    price = secs["OzonSales_DailyPriceUpdate"]
    assert price["note"] == ui.PRICE_RULE_NOTE
    assert price["note_level"] == "muted"
    # only the price card carries it
    assert ui.PRICE_RULE_NOTE not in (secs["OzonSales_DailyStockUpdate"]["note"] or "")


def test_price_card_keeps_the_stale_warning_above_the_rule():
    secs = _sections(_price(refresh_date="2026-12-15", update_date="2026-12-15", sku_price_updated=5))
    price = secs["OzonSales_DailyPriceUpdate"]
    first, rest = price["note"].split("\n", 1)
    assert first.startswith("counts from 2026-12-15")
    assert rest == ui.PRICE_RULE_NOTE
    assert price["note_level"] == "warning"


def test_price_card_shows_the_rule_before_the_first_run():
    secs = _sections(None)
    assert secs["OzonSales_DailyPriceUpdate"]["note"] == ui.PRICE_RULE_NOTE


def _x(v):
    return f"{v:g}x"


def test_rule_text_matches_the_code():
    ladder = [round(dpu.FIRST_MULTIPLIER * s, 4) for s in dpu.LADDER]
    assert ladder == [4.0, 3.0, 2.7, 2.5]
    assert dpu.STEP_DAYS_BY_STAGE == (7, 5, 5)
    assert dpu.ELASTIC_STEP_DAYS_BY_STAGE == (7, 7, 5)
    assert ec.ELASTIC_STEPS == (2.4, 2.3, 2.2) and ec.ELASTIC_FLOOR == 2.2
    assert dpu.FLOOR_RATIO == 0.48
    days, el_days = dpu.STEP_DAYS_BY_STAGE, dpu.ELASTIC_STEP_DAYS_BY_STAGE
    note = ui.PRICE_RULE_NOTE
    assert f"first price {_x(ladder[0])} cost" in note
    assert (f"{days[0]} days -> {_x(ladder[1])}, {days[1]} more -> {_x(ladder[2])}, "
            f"{days[2]} more -> {_x(ladder[3])}") in note
    s = ec.ELASTIC_STEPS
    assert (f"On Elastic Boosting: {_x(s[0])} cost, {_x(s[1])} after {el_days[0]} unsold days, "
            f"{_x(s[2])} after {el_days[1]} more") in note
    assert f"never under {_x(ec.ELASTIC_FLOOR)}" in note
    assert f"cost / {dpu.FLOOR_RATIO:g}" in note
    for text in (ui.PRICE_MGMT_FOOTNOTE,):
        assert (f"{days[0]} at {_x(ladder[0])}, {days[1]} at {_x(ladder[1])}, {days[2]} at {_x(ladder[2])}, "
                f"then {_x(ladder[3])} stays") in text
        assert f"on Elastic Boosting {_x(s[0])}, {_x(s[1])} after {el_days[0]}" in text


def test_bat_header_has_the_rule():
    text = bat.rewrite("@echo off\nREM old\n%PY% -u daily_price_update.py --apply\n")
    assert "price rule of 2026-12-17" in text
    assert "7 -> 3x, 5 -> 2.7x, 5 -> 2.5x (stays)" in text
    assert "on Elastic Boosting 2.4x cost, 2.3x after 7 unsold days, 2.2x after 7 more" in text
    assert "never under 2.2x" in text and "cost / 0.48" in text
    assert "2.43" not in text and "14 / 7 / 7" not in text
