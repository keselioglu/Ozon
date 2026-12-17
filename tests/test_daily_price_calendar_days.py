"""daily_price_update.py: the 7 / 5 / 5 days of the markdown ladder (7 / 7 / 5 on Elastic Boosting, owner
2026-12-17; 14 / 7 / 7 before) are CALENDAR days in stock, not job
runs (owner 2026-12-14: "of course calendar days, don't be late reducing prices, it is important").
Before, a day the job didn't price a brand was lost: H&M skipped 4 of 10 days, and M&S's 2.7x
step came on 12-14 instead of 12-10. Offline: the env fixture fakes every Ozon call and loader."""
import datetime as _dt
import json

# first: it stubs set_margin_floor_prices (untracked helper on the live PC) when missing, e.g. in a worktree
from test_daily_price_update_hm import HM_IDS, MS_IDS, REAL_DATE, _ladder, _on_day, _run, env  # noqa: F401, I001
import daily_price_update as dpu  # noqa: E402

D0 = REAL_DATE(2026, 12, 1)


def _d(n):
    return (D0 + _dt.timedelta(days=n)).isoformat()


def _entry(stage=1, since=0, days=0, checked=0, was_in_stock=True, **extra):
    return {"first_price": 80.0, "first_date": _d(-20), "stage": stage, "stage_since": _d(since),
            "in_stock_days": days, "counted_on": _d(checked), "checked_on": _d(checked),
            "was_in_stock": was_in_stock, **extra}


def test_daily_runs_count_one_day_in_stock_and_none_sold_out():
    e = _entry()
    assert dpu.in_stock_days_to_add(e, _d(1), True) == 1
    assert dpu.in_stock_days_to_add(e, _d(1), False) == 0


def test_days_without_a_run_count_when_in_stock_at_the_run_before():
    e = _entry()                                              # in stock at the day-0 run
    assert dpu.in_stock_days_to_add(e, _d(3), True) == 3      # days 1, 2 (no run) + day 3
    assert dpu.in_stock_days_to_add(e, _d(3), False) == 2     # days 1, 2; sold out today


def test_days_without_a_run_dont_count_when_sold_out_at_the_run_before():
    e = _entry(was_in_stock=False)
    assert dpu.in_stock_days_to_add(e, _d(3), True) == 1      # only today
    assert dpu.in_stock_days_to_add(e, _d(3), False) == 0


def test_second_run_the_same_day_adds_nothing():
    assert dpu.in_stock_days_to_add(_entry(checked=2), _d(2), True) == 0


def test_entry_no_run_looked_at_yet_counts_from_its_counted_on_day():
    new = {"first_price": 80.0, "first_date": _d(0), "stage": 0, "stage_since": _d(0),
           "in_stock_days": 0, "counted_on": _d(0)}               # a new upload / H&M start entry
    assert dpu.in_stock_days_to_add(new, _d(1), True) == 1
    assert dpu.in_stock_days_to_add(new, _d(4), True) == 4        # job off days 1-3: still counted
    assert dpu.in_stock_days_to_add(new, _d(4), False) == 3


def test_step_records_the_check_and_stock():
    e, ev = dpu.step(_entry(days=2), _d(2), True, None)
    assert ev is None and (e["in_stock_days"], e["counted_on"], e["checked_on"], e["was_in_stock"]) == (4, _d(2), _d(2), True)
    assert e["on_elastic"] is False
    e, ev = dpu.step(e, _d(3), False, None, True)
    assert ev is None and (e["in_stock_days"], e["counted_on"], e["checked_on"], e["was_in_stock"]) == (4, _d(2), _d(3), False)
    assert e["on_elastic"] is True


def test_step_drops_exactly_7_calendar_days_after_the_last_step_despite_missed_runs():
    """At 4x since day 0, in stock all along, no order; the job missed days 3 and 5."""
    e = _entry(stage=0, since=0, days=0, checked=0)
    for day in (1, 2, 4, 6):
        e, ev = dpu.step(e, _d(day), True, None)
        assert ev is None, day
    assert e["in_stock_days"] == 6
    e, ev = dpu.step(e, _d(7), True, None)
    assert ev == "drop" and (e["stage"], e["stage_since"], e["in_stock_days"]) == (1, _d(7), 0)


def test_step_days_are_7_5_5_and_7_7_5_on_elastic():
    """Owner 2026-12-17: 4x for 7 unsold in-stock days, then 3x for 5, 2.7x for 5, then 2.5x for good. On Elastic
    Boosting 2.4x for 7, 2.3x for 7, then 2.2x (the third step only moves the ladder price, 2.7x -> 2.5x)."""
    assert dpu.STEP_DAYS_BY_STAGE == (7, 5, 5) and dpu.ELASTIC_STEP_DAYS_BY_STAGE == (7, 7, 5)
    assert dpu.LADDER == [1.0, 0.75, 0.675, 0.625]
    for on_elastic, want in ((False, {1: 7, 2: 12, 3: 17}), (True, {1: 7, 2: 14, 3: 19})):
        e = _entry(stage=0, since=0, days=0, checked=0)
        drops = {}
        for day in range(1, 40):
            e, ev = dpu.step(e, _d(day), True, None, on_elastic)
            if ev == "drop":
                drops[e["stage"]] = day
        assert drops == want and e["stage"] == 3, on_elastic
    assert [dpu.ladder_price(80.0, s) for s in range(4)] == [80.0, 60.0, 54.0, 50.0]


def test_a_product_leaving_elastic_keeps_its_step_and_days():
    """One step counter: 6 days at 2.3x on Elastic Boosting, then Ozon stops listing it -> 3x needs 5 -> drop."""
    e = _entry(stage=1, since=0, days=6, checked=0)
    e, ev = dpu.step(e, _d(1), True, None, True)
    assert ev == "drop" and e["stage"] == 2                    # 7 days at stage 1 on Elastic Boosting
    e = _entry(stage=1, since=0, days=4, checked=0)
    e, ev = dpu.step(e, _d(1), True, None, False)            # 5 days at 3x without it
    assert ev == "drop" and e["stage"] == 2


def test_step_doesnt_count_a_sold_out_stretch_nobody_looked_at():
    e = _entry(stage=0, since=0, days=0, checked=0)
    for day in range(1, 6):
        e, _ = dpu.step(e, _d(day), True, None)               # days 1-5 in stock
    e, _ = dpu.step(e, _d(6), False, None)                    # sold out at the day-6 run
    e, ev = dpu.step(e, _d(10), True, None)                   # no run on days 7-9, back in stock
    assert ev is None and e["in_stock_days"] == 6             # 1-5 + day 10


def test_step_sale_restarts_the_clock_and_records_the_check():
    e, ev = dpu.step(_entry(days=10), _d(5), True, _d(4))
    assert ev == "sold"
    assert (e["stage_since"], e["in_stock_days"], e["checked_on"], e["was_in_stock"]) == (_d(5), 0, _d(5), True)
    e, ev = dpu.step(e, _d(19), True, None)                   # 14 calendar days later, one run only
    assert ev == "drop"


def test_hm_skipped_days_dont_delay_the_hm_step(env, monkeypatch):
    """End to end: H&M at 3x since today, H&M skipped on 2 days (costs not fresh), still
    drops to 2.7x on day 5 (3x lasts 5 days without Elastic Boosting, owner 2026-12-17), not on day 7."""
    tmp_path, state, sent = env
    today = REAL_DATE.today()
    t0 = today.isoformat()
    lad = {oid: {"first_price": 80.0, "first_date": (today - _dt.timedelta(days=20)).isoformat(), "stage": 1,
                 "stage_since": t0, "in_stock_days": 0, "counted_on": t0, "checked_on": t0,
                 "was_in_stock": True, "brand": "H&M"} for oid in HM_IDS}
    (tmp_path / dpu.LADDER_FILE).write_text(json.dumps(lad), encoding="utf-8")
    skipped = {2, 3}
    for day in range(1, 7):
        sent.clear()
        _on_day(monkeypatch, day)
        state["hm_fresh"] = set() if day in skipped else set(HM_IDS)
        assert _run(monkeypatch, "--apply") == 0
        prices = {u["offer_id"]: u["price"] for u in sent if u["offer_id"] in HM_IDS}
        if day in skipped:
            assert prices == {}, day                          # H&M not pushed that day
        elif day < 5:
            assert set(prices.values()) == {"60.00"}, day     # still 3x
        else:
            assert set(prices.values()) == {"54.00"}, day     # 2.7x on day 5
    assert {e["stage"] for o, e in _ladder(tmp_path).items() if o in HM_IDS} == {2}
