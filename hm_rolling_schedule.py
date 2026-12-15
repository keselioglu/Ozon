"""
H&M rolling stock schedule (task #401): which H&M products the every-30-minute stock job
(hm_rolling_stock.py, OzonSales_HMRollingStock) reads when, so every live H&M product is checked at least
once every cycle (72 h) and the runs read similar amounts. Pure: no file, no network, no clock (every
function takes its times); stdlib only (product_register's time helpers).

Unit = an H&M group: the 7-digit product, one H&M product page. Its colour articles are the products list's
H&M rows (product_register.json, key "H&M:<10-digit article>"). An article's schedule is its check in the
list: checks["stock"] when the job pushes (--apply), checks["stock_dry_run"] in a dry run (so the list's real
stock check stays the pushed one):
  last_good   the check's last_good_at (a dry run falls back to checks["stock"]'s: the 02:00 job's import);
  next_due    only when the rolling job set it (scheduled_by "hm_rolling"); a next_due from the old 02:00
              job's import is not a rolling one, so such an article still gets a slot.

Run windows: buckets of run_interval_minutes (30) counted from local midnight; a slot is a window's start
and the run in that window (the task starts at :05 and :35) reads it. R = cycle / interval = 144 windows.
  group_due      the earliest next_due of its articles.
  never checked  an article without last_good (a brand-new offer, no cost yet): its group is due at once
                 and read first.
  slots          plan_slots(): a group with articles lacking a rolling next_due gets the least-loaded window
                 in (now, deadline], ties going to the earliest; deadline = the oldest last_good among those
                 articles + cycle. At go-live last_good comes from the imported 02:00 checks, so the first
                 cycle is spread evenly. A deadline already passed (or before the next window) is the slot
                 itself: due now.
  after a check  after_checks(): an article checked at t (category page or product page) gets next_due =
                 t + cycle floored to its run window (window_start(t + cycle)), so the run 72 h later reads
                 it instead of the one 30 min after that (no drift); an article's FIRST check gets the
                 least-loaded window in (t, t + cycle] instead, so new products spread out.
  due_groups     never-checked first, then the oldest group_due; at most `cap`.
  quiet hours    (owner 2026-12-15) quiet = (from_minute, until_minute) of the local day, e.g. 02:30-06:00
                 = (150, 360), over midnight when from > until; None = no quiet hours. The job does not run
                 then (the 03:00 new-products job has H&M to itself), so no slot is planned in a window whose
                 start is quiet (least_loaded), and a next_due that falls in it moves to its end (out_of_quiet).
"""
import re
from collections import Counter
from datetime import datetime, timedelta

from product_register import ROLLING_JOB, parse_time

SCHEDULER = ROLLING_JOB                 # checks[...]["scheduled_by"] of a rolling next_due
CHECK_LIVE = "stock"                    # the pushed stock check (--apply)
CHECK_DRY_RUN = "stock_dry_run"         # a dry run's check (task #401: never the list's real stock check)
EPOCH = datetime(2000, 1, 1)            # local midnight: run windows start at :00 / :30
ARTICLE_RE = re.compile(r"\d{10}")


def check_key(apply):
    """The check the job reads and writes: "stock" with --apply, "stock_dry_run" in a dry run."""
    return CHECK_LIVE if apply else CHECK_DRY_RUN


def window_of(t, interval_min):
    """Index of the run window holding t."""
    return int((t - EPOCH).total_seconds() // (float(interval_min) * 60))


def window_start(k_or_t, interval_min):
    """The start of run window k (an int), or of the window holding a datetime."""
    k = window_of(k_or_t, interval_min) if isinstance(k_or_t, datetime) else int(k_or_t)
    return EPOCH + timedelta(minutes=float(interval_min) * k)


def in_quiet(t, quiet):
    """True when the local time of t is inside the quiet hours [from, until) (over midnight when from >
    until). quiet None or from == until = never."""
    if not quiet:
        return False
    f, u = quiet
    m = t.hour * 60 + t.minute
    if f == u:
        return False
    return f <= m < u if f < u else (m >= f or m < u)


def out_of_quiet(t, quiet):
    """t itself, or, when t is in the quiet hours, the end of those quiet hours (the first moment after t at
    the until time)."""
    if not in_quiet(t, quiet):
        return t
    u = quiet[1]
    cand = t.replace(hour=u // 60, minute=u % 60, second=0, microsecond=0)
    return cand if cand > t else cand + timedelta(days=1)


def next_due_after_check(t, cycle_h, interval_min, quiet=None):
    """next_due of an article checked at t: t + cycle, floored to its run window (moved to the end of the
    quiet hours when it falls in them)."""
    return out_of_quiet(window_start(t + timedelta(hours=float(cycle_h)), interval_min), quiet)


def article_state(row, key):
    """{"last_good", "next_due"} of one H&M row for the check `key` (see the module doc)."""
    checks = row.get("checks") if isinstance(row.get("checks"), dict) else {}
    chk = checks.get(key) if isinstance(checks.get(key), dict) else {}
    real = checks.get(CHECK_LIVE) if isinstance(checks.get(CHECK_LIVE), dict) else {}
    last_good = parse_time(chk.get("last_good_at")) or parse_time(real.get("last_good_at"))
    nd = parse_time(chk.get("next_due")) if chk.get("scheduled_by") == SCHEDULER else None
    return {"last_good": last_good, "next_due": nd}


def group_view(reg, key):
    """{7-digit group: {10-digit article: {"key" (the list's row key), "last_good", "next_due"}}} of the
    list's H&M article rows. Rows without a 10-digit article are left out (they have no H&M page)."""
    out = {}
    products = (reg or {}).get("products") if isinstance(reg, dict) else None
    for k, row in (products or {}).items():
        if not isinstance(row, dict) or row.get("brand") != "H&M":
            continue
        code = row.get("code")
        if not isinstance(code, str) or not ARTICLE_RE.fullmatch(code):
            continue
        state = article_state(row, key)
        state["key"] = k
        out.setdefault(code[:7], {})[code] = state
    return out


def never_checked(arts):
    """True when an article of the group was never read (no last_good)."""
    return any(a.get("last_good") is None for a in arts.values())


def group_due(arts):
    """The earliest rolling next_due of the group's articles, or None."""
    dues = [a["next_due"] for a in arts.values() if a.get("next_due") is not None]
    return min(dues) if dues else None


def needs_slot(arts):
    """Every article was read once, but one has no rolling next_due yet (go-live, a dry run's first day)."""
    return bool(arts) and not never_checked(arts) and any(a.get("next_due") is None for a in arts.values())


def window_loads(groups, interval_min, skip=()):
    """Counter {run window: groups due in it} over the groups with a group_due."""
    loads = Counter()
    for pn, arts in groups.items():
        if pn in skip:
            continue
        due = group_due(arts)
        if due is not None:
            loads[window_of(due, interval_min)] += 1
    return loads


def least_loaded(loads, after, until, interval_min, quiet=None):
    """The least-loaded run window whose start is in (after, until] and not in the quiet hours, ties going
    to the earliest -> its index, or None when there is no such window."""
    lo = window_of(after, interval_min) + 1
    hi = window_of(until, interval_min)
    ks = [k for k in range(lo, hi + 1) if not in_quiet(window_start(k, interval_min), quiet)]
    if not ks:
        return None
    return min(ks, key=lambda k: (loads.get(k, 0), k))


def plan_slots(groups, now, cycle_h, interval_min, quiet=None):
    """Slots for the groups that need one (needs_slot) -> {pn: slot}. Each gets the least-loaded run window
    in (now, deadline] (deadline = the oldest last_good of its unscheduled articles + cycle; none left ->
    the deadline itself), earliest deadlines first; those articles' next_due is set in `groups` in place."""
    pending = []
    for pn, arts in groups.items():
        if needs_slot(arts):
            oldest = min(a["last_good"] for a in arts.values() if a.get("next_due") is None)
            pending.append((oldest + timedelta(hours=float(cycle_h)), pn))
    loads = window_loads(groups, interval_min, skip={pn for _, pn in pending})
    out = {}
    for deadline, pn in sorted(pending):
        k = least_loaded(loads, now, deadline, interval_min, quiet)
        slot = window_start(k, interval_min) if k is not None else deadline
        arts = groups[pn]
        for a in arts.values():
            if a.get("next_due") is None:
                a["next_due"] = slot
        out[pn] = slot
        loads[window_of(group_due(arts), interval_min)] += 1
    return out


def after_checks(groups, checked, cycle_h, interval_min, quiet=None):
    """Schedules the articles checked in a run. checked: {pn: {article: datetime of the check}} -> {pn:
    {article: next_due}}; `groups` is updated in place (last_good = the check time, next_due). An article
    read before gets next_due_after_check(); an article's first check gets its group's least-loaded window
    in (t, t + cycle] (t = the group's latest first-check time). Articles not in `groups` are skipped."""
    out = {}
    firsts = {}
    for pn, arts_t in (checked or {}).items():
        arts = groups.get(pn)
        if not arts:
            continue
        for art, t in arts_t.items():
            st = arts.get(art)
            if st is None:
                continue
            if st.get("last_good") is None:
                firsts.setdefault(pn, []).append((art, t))
            else:
                st["next_due"] = next_due_after_check(t, cycle_h, interval_min, quiet)
                out.setdefault(pn, {})[art] = st["next_due"]
            st["last_good"] = t
    for pn in sorted(firsts):
        arts = groups[pn]
        t = max(t for _, t in firsts[pn])
        for art, _ in firsts[pn]:
            arts[art]["next_due"] = None
        loads = window_loads(groups, interval_min, skip={pn})
        k = least_loaded(loads, t, t + timedelta(hours=float(cycle_h)), interval_min, quiet)
        slot = window_start(k, interval_min) if k is not None else next_due_after_check(t, cycle_h, interval_min,
                                                                                         quiet)
        for art, _ in firsts[pn]:
            arts[art]["next_due"] = slot
            out.setdefault(pn, {})[art] = slot
    return out


def due_articles(arts, now):
    """The group's articles due at `now`: never read, or their rolling next_due has come."""
    return sorted(a for a, st in arts.items()
                  if st.get("last_good") is None or (st.get("next_due") is not None and st["next_due"] <= now))


def due_groups(groups, now, cap=None):
    """The groups due at `now`: never-checked first (by group), then the oldest group_due; at most cap."""
    never, dated = [], []
    for pn, arts in groups.items():
        if not arts:
            continue
        if never_checked(arts):
            never.append(pn)
            continue
        due = group_due(arts)
        if due is not None and due <= now:
            dated.append((due, pn))
    out = sorted(never) + [pn for _, pn in sorted(dated)]
    return out if cap is None else out[:max(0, int(cap))]
