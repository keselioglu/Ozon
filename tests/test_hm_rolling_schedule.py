"""Offline tests for hm_rolling_schedule.py (task #401): the run windows of the every-30-min H&M stock check.
Every live H&M product is read at least once every 72 h, the runs read similar amounts, new products are
read at once and then slotted, archived ones leave, a category sighting moves the next check. Pure: no file,
no network, no clock."""
from collections import Counter
from datetime import datetime, timedelta

import hm_rolling_schedule as sched
import product_register as pr

CYCLE, INTERVAL = 72, 30
NOW0 = datetime(2026, 12, 15, 0, 5)          # the 00:05 run
R = CYCLE * 60 // INTERVAL                   # 144 run windows per cycle


def _groups(n, last_good=NOW0, arts_per_group=1, next_due=None):
    return {f"{1000000 + i}": {f"{1000000 + i}{a:03d}": {"key": f"H&M:{1000000 + i}{a:03d}",
                                                         "last_good": last_good, "next_due": next_due}
                               for a in range(1, arts_per_group + 1)}
            for i in range(n)}


def _run_at(j):
    """The j-th run after NOW0 (j=1: the next run window's :05 / :35 run)."""
    return sched.window_start(sched.window_of(NOW0, INTERVAL) + j, INTERVAL) + timedelta(minutes=5)


def _read(groups, due, t):
    return sched.after_checks(groups, {pn: {art: t + timedelta(minutes=3) for art in groups[pn]} for pn in due},
                              CYCLE, INTERVAL)


# --- the run windows ------------------------------------------------------------------------------------

def test_run_windows_start_at_00_and_30():
    t = datetime(2026, 12, 15, 10, 17, 42)
    assert sched.window_start(t, INTERVAL) == datetime(2026, 12, 15, 10, 0)
    assert sched.window_start(datetime(2026, 12, 15, 10, 30), INTERVAL) == datetime(2026, 12, 15, 10, 30)
    k = sched.window_of(t, INTERVAL)
    assert sched.window_start(k + 1, INTERVAL) == datetime(2026, 12, 15, 10, 30)
    # a check at t is due again t + 72 h, floored to its run window: the run 72 h later reads it
    assert sched.next_due_after_check(t, CYCLE, INTERVAL) == datetime(2026, 12, 18, 10, 0)
    assert sched.check_key(True) == "stock" and sched.check_key(False) == "stock_dry_run"


def test_least_loaded_window_ties_go_to_the_earliest():
    loads = Counter()
    k0 = sched.window_of(NOW0, INTERVAL)
    assert sched.least_loaded(loads, NOW0, NOW0 + timedelta(hours=2), INTERVAL) == k0 + 1
    loads[k0 + 1] = 1
    assert sched.least_loaded(loads, NOW0, NOW0 + timedelta(hours=2), INTERVAL) == k0 + 2
    # (after, until] holds no window start -> None
    assert sched.least_loaded(loads, NOW0, NOW0 + timedelta(minutes=20), INTERVAL) is None


# --- spreading ------------------------------------------------------------------------------------------

def test_slots_spread_the_cycle_evenly_max_min_at_most_1():
    groups = _groups(1107)
    slots = sched.plan_slots(groups, NOW0, CYCLE, INTERVAL)
    assert len(slots) == 1107
    k0 = sched.window_of(NOW0, INTERVAL)
    loads = Counter(sched.window_of(s, INTERVAL) for s in slots.values())
    assert set(loads) == set(range(k0 + 1, k0 + R + 1))                  # (now, now + 72 h]: 144 windows
    assert max(loads.values()) - min(loads.values()) <= 1                # 7 or 8 a window
    assert all(NOW0 < s <= NOW0 + timedelta(hours=CYCLE) for s in slots.values())
    assert all(s == sched.window_start(s, INTERVAL) for s in slots.values())
    # every article of the group got the slot; planned groups need none any more
    assert all(a["next_due"] == slots[pn] for pn, arts in groups.items() for a in arts.values())
    assert sched.plan_slots(groups, NOW0, CYCLE, INTERVAL) == {}


def test_go_live_spreads_until_each_deadline_from_the_02_00_checks():
    # the 02:00 job read the products 01:00-03:30 yesterday: deadline = that + 72 h, about 48 h ahead
    now = datetime(2026, 12, 15, 10, 5)
    groups = {}
    for i in range(500):
        last = datetime(2026, 12, 14, 1, 0) + timedelta(seconds=18 * i)
        groups[str(2000000 + i)] = {f"{2000000 + i}001": {"key": "k", "last_good": last, "next_due": None}}
    slots = sched.plan_slots(groups, now, CYCLE, INTERVAL)
    for pn, slot in slots.items():
        last = next(iter(groups[pn].values()))["last_good"]
        assert now < slot <= last + timedelta(hours=CYCLE)
    loads = Counter(sched.window_of(s, INTERVAL) for s in slots.values())
    k_first = sched.window_of(now, INTERVAL) + 1
    k_last = sched.window_of(datetime(2026, 12, 17, 1, 0), INTERVAL)          # every deadline is after this
    inner = [loads.get(k, 0) for k in range(k_first, k_last + 1)]
    assert max(inner) - min(inner) <= 1


def test_144_runs_read_each_group_exactly_once_per_cycle_and_similar_amounts():
    groups = _groups(1107, arts_per_group=2)
    sched.plan_slots(groups, NOW0, CYCLE, INTERVAL)
    reads = {pn: [] for pn in groups}
    per_run = []
    for j in range(1, 2 * R + 1):
        t = _run_at(j)
        due = sched.due_groups(groups, t)
        per_run.append(len(due))
        _read(groups, due, t)
        for pn in due:
            reads[pn].append(j)
    assert max(per_run) - min(per_run) <= 1                               # 7 or 8 reads in every run
    assert sum(per_run[:R]) == 1107
    for pn, runs in reads.items():
        assert len(runs) == 2 and 1 <= runs[0] <= R and runs[1] - runs[0] == R, (pn, runs)


def test_a_new_group_is_read_in_the_next_run_then_slotted():
    groups = _groups(300)
    sched.plan_slots(groups, NOW0, CYCLE, INTERVAL)
    for j in range(1, 11):
        t = _run_at(j)
        _read(groups, sched.due_groups(groups, t), t)
    new = "7777777"
    groups[new] = {"7777777001": {"key": "H&M:7777777001", "last_good": None, "next_due": None},
                   "7777777002": {"key": "H&M:7777777002", "last_good": None, "next_due": None}}
    assert sched.never_checked(groups[new]) and not sched.needs_slot(groups[new])
    t = _run_at(11)
    due = sched.due_groups(groups, t, cap=3)
    assert due[0] == new                                                  # never checked: first
    assert sched.due_articles(groups[new], t) == ["7777777001", "7777777002"]
    loads_before = sched.window_loads(groups, INTERVAL, skip={new})
    out = sched.after_checks(groups, {new: {"7777777001": t, "7777777002": t}}, CYCLE, INTERVAL)
    slot = out[new]["7777777001"]
    assert out[new]["7777777002"] == slot
    assert t < slot <= t + timedelta(hours=CYCLE)
    k = sched.window_of(slot, INTERVAL)
    rng = range(sched.window_of(t, INTERVAL) + 1, sched.window_of(t + timedelta(hours=CYCLE), INTERVAL) + 1)
    assert loads_before.get(k, 0) == min(loads_before.get(x, 0) for x in rng)   # the least-loaded window
    assert not sched.never_checked(groups[new]) and new not in sched.due_groups(groups, _run_at(12))


def test_an_archived_group_leaves_and_is_never_read():
    reg = {"version": 1, "built_at": None, "live_sources": {}, "products": {}}
    offers = ["HM-1111111001-S", "HM-2222222001-M"]
    pr.sync_hm_offers(reg, offers, NOW0)
    groups = sched.group_view(reg, "stock")
    assert set(groups) == {"1111111", "2222222"}
    assert sched.due_groups(groups, NOW0) == ["1111111", "2222222"]       # never checked: due at once
    # archived on Ozon: the live list no longer has it -> its row leaves the list, it is never read
    joined, left = pr.sync_hm_offers(reg, ["HM-1111111001-S"], NOW0 + timedelta(hours=1))
    assert (joined, left) == (0, 1)
    groups = sched.group_view(reg, "stock")
    assert set(groups) == {"1111111"}
    for j in range(1, R + 1):
        assert "2222222" not in sched.due_groups(groups, _run_at(j))


def test_a_category_sighting_moves_next_due_to_seen_plus_cycle():
    groups = _groups(10)
    sched.plan_slots(groups, NOW0, CYCLE, INTERVAL)
    pn = "1000003"
    art = f"{pn}001"
    seen = datetime(2026, 12, 15, 14, 7, 31)
    out = sched.after_checks(groups, {pn: {art: seen}}, CYCLE, INTERVAL)
    assert out == {pn: {art: datetime(2026, 12, 18, 14, 0)}}             # seen + 72 h, in its run window
    assert groups[pn][art]["last_good"] == seen
    assert sched.group_due(groups[pn]) == datetime(2026, 12, 18, 14, 0)


def test_an_overdue_deadline_is_due_now_and_due_order():
    old = NOW0 - timedelta(days=4)
    groups = {"1000001": {"1000001001": {"key": "a", "last_good": old, "next_due": None}},
              "1000002": {"1000002001": {"key": "b", "last_good": NOW0 - timedelta(hours=1), "next_due": None}},
              "1000003": {"1000003001": {"key": "c", "last_good": None, "next_due": None}},
              "1000004": {"1000004001": {"key": "d", "last_good": old, "next_due": NOW0 - timedelta(hours=5)}}}
    slots = sched.plan_slots(groups, NOW0, CYCLE, INTERVAL)
    assert slots["1000001"] == old + timedelta(hours=CYCLE)               # deadline passed: due now
    assert NOW0 < slots["1000002"] <= NOW0 + timedelta(hours=71)
    assert set(slots) == {"1000001", "1000002"}                           # never-checked / scheduled ones: none
    # never checked first, then the oldest due: 1000001 (24 h ago) before 1000004 (5 h ago)
    assert sched.due_groups(groups, NOW0) == ["1000003", "1000001", "1000004"]
    assert sched.due_groups(groups, NOW0, cap=2) == ["1000003", "1000001"]


def test_group_view_dry_run_falls_back_to_the_pushed_checks_last_good():
    reg = {"products": {
        "H&M:1234567001": {"brand": "H&M", "code": "1234567001", "group": "1234567", "checks": {
            "stock": {"last_good_at": "2026-12-14T03:42:00", "next_due": "2026-12-17T03:42:00", "job": "hm_nightly"}}},
        "H&M:1234567002": {"brand": "H&M", "code": "1234567002", "group": "1234567", "checks": {
            "stock": {"last_good_at": "2026-12-14T03:42:00", "next_due": "2026-12-16T10:00:00",
                      "scheduled_by": "hm_rolling"},
            "stock_dry_run": {"last_good_at": "2026-12-15T09:05:00", "next_due": "2026-12-18T09:00:00",
                              "scheduled_by": "hm_rolling"}}},
        "H&M:offer:HM-X": {"brand": "H&M", "code": "HM-X", "group": "HM-X", "checks": {}},
        "M&S:u": {"brand": "M&S", "code": "T1", "group": "T1", "checks": {}}}}
    live = sched.group_view(reg, "stock")
    assert set(live) == {"1234567"}                                       # only 10-digit H&M articles
    a1, a2 = live["1234567"]["1234567001"], live["1234567"]["1234567002"]
    assert a1["next_due"] is None                                         # the 02:00 import's: not a rolling one
    assert a2["next_due"] == datetime(2026, 12, 16, 10, 0) and a1["key"] == "H&M:1234567001"
    dry = sched.group_view(reg, "stock_dry_run")["1234567"]
    assert dry["1234567001"] == {"key": "H&M:1234567001", "last_good": datetime(2026, 12, 14, 3, 42),
                                 "next_due": None}
    assert dry["1234567002"]["last_good"] == datetime(2026, 12, 15, 9, 5)
    assert dry["1234567002"]["next_due"] == datetime(2026, 12, 18, 9, 0)
