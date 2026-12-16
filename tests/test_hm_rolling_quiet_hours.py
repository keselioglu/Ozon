"""Quiet hours of the H&M rolling stock job (owner 2026-12-15): no run 02:30-06:00, so the 03:00
new-products job has H&M to itself, and no run window is planned in them."""
from collections import Counter
from datetime import datetime, timedelta

import hm_rolling_schedule as sched
import hm_rolling_stock as hrs
import product_register as pr
from test_hm_rolling_stock import FakeEnv, LAST_GOOD, checks, history, make_repo, run

QUIET = (150, 360)                                  # 02:30-06:00


class AtEnv(FakeEnv):
    def __init__(self, repo, at, **kw):
        super().__init__(repo, **kw)
        self.at = at

    def now(self):
        return self.at


def test_quiet_minutes_parses_and_rejects():
    assert pr.quiet_minutes({"from": "02:30", "until": "06:00"}) == QUIET
    assert pr.quiet_minutes({"from": "23:00", "until": "01:00"}) == (1380, 60)
    for bad in (None, {}, {"from": "02:30"}, {"from": "2:3", "until": "06:00"}, {"from": "05:00", "until": "05:00"},
                "02:30-06:00", {"from": "25:00", "until": "06:00"}):
        assert pr.quiet_minutes(bad) is None


def test_default_is_00_05_to_05_00_and_bad_settings_are_refused():
    # owner 2026-12-16: the new products job starts at 00:10 and reads H&M slowly until 04:30 (was 02:30-06:00)
    assert pr.DEFAULT_SETTINGS["H&M"]["stock"]["quiet_hours"] == {"from": "00:05", "until": "05:00"}
    assert hrs.rolling_settings(pr.settings(path="does-not-exist.json"))["quiet"] == (5, 300)
    cfg = pr.deep_merge(pr.DEFAULT_SETTINGS, {"H&M": {"stock": {"quiet_hours": {"from": "x", "until": "06:00"}}}})
    assert any("quiet_hours" in p for p in pr.settings_problems(cfg))
    off = pr.deep_merge(pr.DEFAULT_SETTINGS, {"H&M": {"stock": {"quiet_hours": None}}})
    assert not pr.settings_problems(off)
    assert hrs.rolling_settings(off)["quiet"] is None


def test_in_quiet_and_out_of_quiet():
    d = datetime(2026, 12, 16)
    assert not sched.in_quiet(d.replace(hour=2, minute=29), QUIET)
    assert sched.in_quiet(d.replace(hour=2, minute=30), QUIET)
    assert sched.in_quiet(d.replace(hour=5, minute=59), QUIET)
    assert not sched.in_quiet(d.replace(hour=6), QUIET)
    assert not sched.in_quiet(d.replace(hour=3), None)
    over = (1380, 60)                                # 23:00-01:00, over midnight
    assert sched.in_quiet(d.replace(hour=23, minute=30), over) and sched.in_quiet(d.replace(hour=0, minute=30), over)
    assert not sched.in_quiet(d.replace(hour=1), over)
    assert sched.out_of_quiet(d.replace(hour=3), QUIET) == d.replace(hour=6)
    assert sched.out_of_quiet(d.replace(hour=7), QUIET) == d.replace(hour=7)
    assert sched.out_of_quiet(d.replace(hour=23, minute=30), over) == d.replace(day=17, hour=1)


def test_no_slot_and_no_next_due_in_the_quiet_hours():
    t = datetime(2026, 12, 15, 3, 10)                # a manual check in the quiet hours
    assert sched.next_due_after_check(t, 72, 30) == datetime(2026, 12, 18, 3, 0)
    assert sched.next_due_after_check(t, 72, 30, QUIET) == datetime(2026, 12, 18, 6, 0)
    now = datetime(2026, 12, 15, 2, 0)
    assert sched.least_loaded(Counter(), now, now + timedelta(hours=3), 30) == sched.window_of(
        datetime(2026, 12, 15, 2, 30), 30)
    k = sched.least_loaded(Counter(), now, now + timedelta(hours=5), 30, QUIET)
    assert sched.window_start(k, 30) == datetime(2026, 12, 15, 6, 0)
    assert sched.least_loaded(Counter(), now, now + timedelta(hours=3), 30, QUIET) is None
    # plan_slots: 200 groups over 72 h, none in 02:30-06:00
    groups = {f"{1000000 + i}": {f"{1000000 + i}001": {"key": f"H&M:{1000000 + i}001",
                                                         "last_good": datetime(2026, 12, 15, 1, 0),
                                                         "next_due": None}}
              for i in range(200)}
    slots = sched.plan_slots(groups, datetime(2026, 12, 15, 1, 0), 72, 30, QUIET)
    assert len(slots) == 200 and not any(sched.in_quiet(s, QUIET) for s in slots.values())


def test_a_run_in_the_quiet_hours_is_skipped_without_any_call(tmp_path):
    repo = make_repo(tmp_path)
    env = AtEnv(repo, datetime(2026, 12, 16, 3, 5, 0))
    assert run(repo, env, "--apply") == 0
    assert env.lines[-1] == ("Done. H&M rolling stock check 2026-12-16 03:05 skipped (quiet hours 00:05-05:00: the "
                             "new products job has H&M to itself).")
    h = history(repo)[-1]
    assert h["skipped"].startswith("quiet hours 00:05-05:00") and h["apply"] is True and h["finished_at"]
    assert env.hm.calls == [] and env.pushed == []
    assert checks(repo)["2222222001"]["last_at"] == LAST_GOOD
    assert not (repo / hrs.LOCK_FILE).exists()


def test_runs_just_outside_the_quiet_hours_and_a_manual_override_go_ahead(tmp_path):
    for at, argv in ((datetime(2026, 12, 15, 23, 35), ()), (datetime(2026, 12, 16, 5, 5), ()),
                     (datetime(2026, 12, 16, 4, 0), ("--ignore-quiet-hours",))):
        repo = make_repo(tmp_path / at.strftime("%H%M"))
        env = AtEnv(repo, at)
        assert run(repo, env, "--apply", *argv) == 0
        assert not history(repo)[-1]["skipped"], (at, env.lines[-1])
        assert env.hm.calls


def test_quiet_hours_off_by_setting(tmp_path):
    repo = make_repo(tmp_path, settings={"quiet_hours": None})
    env = AtEnv(repo, datetime(2026, 12, 16, 3, 5))
    assert run(repo, env, "--apply") == 0
    assert not history(repo)[-1]["skipped"]


def test_category_pages_per_run_cover_the_skipped_quiet_runs():
    st = {"total_pages": 277}
    assert hrs.pages_per_run(st, 30, 24) == 6                     # 48 runs
    assert hrs.pages_per_run(st, 30, 24, QUIET) == 7              # 41 runs outside 02:30-06:00
    assert hrs.quiet_share(QUIET) == 210 / 1440 and hrs.quiet_share(None) == 0.0
    assert hrs.quiet_share((1380, 60)) == 120 / 1440
    assert hrs.pages_per_run({"total_pages": 2}, 30, 1, QUIET) == 1   # a 1 h pass: no quiet share
