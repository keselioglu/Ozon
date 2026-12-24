"""Owner 2026-12-16: "add a limit for HM 500 per day and start the job at 00.10 and run till 08:00 and check HM
site slowly so it doesnt block".

  - product_rules: hm_daily_offers (default 500, None = no limit) caps H&M's share of the plan, M&S gets the rest
  - the app's "H&M max per day" field (parse_rules_inputs)
  - run_new_products: the Ozon day of a run started before 03:00 local (job_day, seconds_until_day), the upload
    waits for it and is cut to the real quota (trim_to_quota); SlowHM reads H&M in groups with rests; what H&M
    does not deliver goes to M&S (ms_top_up); the product list is the job's first step (refresh_product_list)
  - auto_translate: an answer cut off mid-text is asked for once more
  - the new-products-day-filled health check, the 00:10 task installer
No network, no Chrome, no real waiting (fake clock)."""
import importlib.machinery
import importlib.util
import json
import sys
import types
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest

import auto_translate as at
import health_new_products_fill_check as fill
import hm_site
import install_new_products_task as task
import product_rules as pr
import run_new_products as rnp

REPO = Path(__file__).resolve().parent.parent


# --- the H&M limit in the plan ----------------------------------------------------------------------

def _cands(brand, label, products, offers=4, cost=1000):
    return [{"brand": brand, "label": label, "name": f"{brand} {label} {i}", "offers": offers, "cost_try": cost,
             "url": f"https://x/{brand}/{label}/{i}"} for i in range(products)]


def _rules(**kw):
    return dict(pr.default_rules(), min_sale_usd=0, max_sale_usd=0, **kw)


def test_default_hm_limit_is_500_and_it_is_saved_and_loaded(tmp_path):
    assert pr.default_rules()["hm_daily_offers"] == 500 == pr.DEFAULT_HM_DAILY_OFFERS
    path = str(tmp_path / "rules.json")
    saved, errs = pr.save_rules(_rules(daily_offers=1800, hm_daily_offers=300), path)
    assert not errs and saved["hm_daily_offers"] == 300 and pr.load_rules(path)["hm_daily_offers"] == 300
    saved, errs = pr.save_rules(_rules(daily_offers=1800, hm_daily_offers=None), path)       # empty = no limit
    assert not errs and pr.load_rules(path)["hm_daily_offers"] is None
    # a file saved before the limit existed gets the default
    (tmp_path / "old.json").write_text(json.dumps({"version": 1, "daily_offers": 1800, "min_sale_usd": 15,
                                                   "max_cost_try": 8000, "priorities": {}}), encoding="utf-8")
    assert pr.load_rules(str(tmp_path / "old.json"))["hm_daily_offers"] == 500


@pytest.mark.parametrize("bad", [-1, 2001, 1.5, "500", True])
def test_a_bad_hm_limit_is_refused(bad):
    assert any("H&M max per day" in e for e in pr.validate(_rules(hm_daily_offers=bad)))


def test_hm_cap_helper():
    assert pr.hm_cap(_rules(daily_offers=1800, hm_daily_offers=500)) == 500
    assert pr.hm_cap(_rules(daily_offers=300, hm_daily_offers=500)) == 300      # never above the day's number
    assert pr.hm_cap(_rules(daily_offers=1800, hm_daily_offers=None)) is None
    assert pr.hm_cap({}) is None


def test_the_plan_gives_hm_at_most_its_limit_and_ms_the_rest():
    cands = (_cands("H&M", "Dress", 200, 5) + _cands("H&M", "Top", 200, 5) + _cands("M&S", "Dress", 300, 5)
             + _cands("M&S", "Top", 300, 5))
    plan = pr.build_plan(_rules(daily_offers=1800, hm_daily_offers=500), cands)
    by = Counter()
    for p in plan["products"]:
        by[p["brand"]] += p["offers"]
    assert by == {"H&M": 500, "M&S": 1300} and plan["total"] == 1800
    assert plan["allocation"] == {"H&M/Dress": 250, "H&M/Top": 250, "M&S/Dress": 650, "M&S/Top": 650}
    # without the limit the four medium categories share the day equally, as before
    free = pr.build_plan(_rules(daily_offers=1800, hm_daily_offers=None), cands)
    assert free["allocation"] == {k: 450 for k in ("H&M/Dress", "H&M/Top", "M&S/Dress", "M&S/Top")}


def test_urgent_hm_categories_take_their_part_of_the_limit_first():
    cands = _cands("H&M", "Pajama", 100) + _cands("H&M", "Top", 200) + _cands("M&S", "Top", 500)
    rules = _rules(daily_offers=1800, hm_daily_offers=500, priorities={"H&M/Pajama": "urgent"})
    plan = pr.build_plan(rules, cands)
    assert plan["allocation"] == {"H&M/Pajama": 400, "H&M/Top": 100, "M&S/Top": 1300}
    # an urgent category bigger than the limit is cut to it
    small = pr.build_plan(dict(rules, hm_daily_offers=200), cands)
    assert small["allocation"] == {"H&M/Pajama": 200, "M&S/Top": 1600}


def test_the_limit_is_not_filled_up_with_hm_when_ms_runs_out():
    # M&S has only 400 offers: the day ends at 400 + the H&M limit, H&M never goes past it
    cands = _cands("H&M", "Top", 400) + _cands("M&S", "Top", 100)
    plan = pr.build_plan(_rules(daily_offers=1800, hm_daily_offers=500), cands)
    assert plan["allocation"] == {"H&M/Top": 500, "M&S/Top": 400} and plan["total"] == 900


def test_a_limit_above_what_hm_would_get_changes_nothing():
    cands = _cands("H&M", "Top", 50) + _cands("M&S", "Top", 500)
    a = pr.build_plan(_rules(daily_offers=1800, hm_daily_offers=500), cands)
    b = pr.build_plan(_rules(daily_offers=1800, hm_daily_offers=None), cands)
    assert a["allocation"] == b["allocation"] == {"H&M/Top": 200, "M&S/Top": 1600}


# --- the app's field --------------------------------------------------------------------------------

def _ui():
    name = "planner_ui_slow_run"
    if name not in sys.modules:
        loader = importlib.machinery.SourceFileLoader(name, str(REPO / "planner_ui.pyw"))
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        loader.exec_module(mod)
    return sys.modules[name]


def test_the_apps_hm_max_field():
    ui = _ui()
    assert ui.parse_rules_inputs("1800", "15", "8000", "500") == (
        {"hm_daily_offers": 500, "daily_offers": 1800, "min_sale_usd": 15, "max_sale_usd": 8000}, [])
    assert ui.parse_rules_inputs("1800", "", "", "")[0]["hm_daily_offers"] is None        # empty = no limit
    assert ui.parse_rules_inputs("1800", "", "", " 0 ")[0]["hm_daily_offers"] == 0
    assert "hm_daily_offers" not in ui.parse_rules_inputs("1800", "", "")[0]              # field not there
    for bad in ("x", "1.5", "-3"):
        vals, errs = ui.parse_rules_inputs("1800", "", "", bad)
        assert "hm_daily_offers" not in vals and len(errs) == 1 and errs[0].startswith("H&M max per day")
    assert ui.NEW_PRODUCTS_RUN_AT == (0, 10)


# --- the Ozon day -----------------------------------------------------------------------------------

def _utc(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


def test_a_run_started_before_the_ozon_day_works_for_the_next_day(monkeypatch):
    monkeypatch.setattr(rnp, "OZON_DAY_LOOKAHEAD_H", 3)            # conftest switches it off for the other tests
    assert rnp.job_day(_utc("2026-12-16 21:10")) == "2026-12-17"   # 00:10 local (UTC+3): tomorrow's Ozon day
    assert rnp.job_day(_utc("2026-12-16 20:59")) == "2026-12-16"   # 23:59 local: still today's
    assert rnp.job_day(_utc("2026-12-17 00:00")) == "2026-12-17"   # the old 03:00 start: unchanged
    assert rnp.job_day(_utc("2026-12-17 08:30")) == "2026-12-17"


def test_seconds_until_the_upload_may_start():
    assert rnp.UPLOAD_NOT_BEFORE_S == 300
    assert rnp.seconds_until_day("2026-12-17", _utc("2026-12-16 21:10")) == 2 * 3600 + 55 * 60   # until 00:05 UTC
    assert rnp.seconds_until_day("2026-12-17", _utc("2026-12-17 00:05")) == 0
    assert rnp.seconds_until_day("2026-12-17", _utc("2026-12-17 03:30")) == 0
    assert rnp.seconds_until_day("not a date") == 0 and rnp.seconds_until_day(None) == 0


def test_trim_to_quota_keeps_whole_products_in_order():
    chosen = [("M&S", "Top", [1, 2, 3], "a"), ("H&M", "Top", [1, 2], "b"), ("M&S", "Top", [1], "c")]
    assert rnp.trim_to_quota(chosen, None) == (chosen, [])
    assert rnp.trim_to_quota(chosen, 6) == (chosen, [])
    kept, dropped = rnp.trim_to_quota(chosen, 4)
    assert [e[3] for e in kept] == ["a", "c"] and [e[3] for e in dropped] == ["b"]
    assert rnp.trim_to_quota(chosen, 0) == ([], chosen)


def test_the_plan_counts_on_the_full_limit_before_the_day_begins(monkeypatch):
    import daily_plan
    import upload_to_ozon
    monkeypatch.setattr(pr, "rules_exist", lambda path=pr.RULES_FILE: False)
    monkeypatch.setattr(daily_plan, "load_plan", lambda *a, **k: {
        "version": 1, "default": {"total": 100, "allocations": {}, "fill_remainder": True}, "overrides": {}})
    monkeypatch.setattr(daily_plan, "created_today", lambda *a, **k: (0, Counter()))
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: {"daily_create": {"limit": 2000, "usage": 1950}})
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    assert rnp.targets_for_today("2026-12-17")[0]["total"] == 50                     # the day's own quota
    early = rnp.targets_for_today("2026-12-17", day_started=False)[0]
    assert early["total"] == 100 and early["quota_left"] == 2000                     # yesterday's usage not counted


# --- SlowHM -----------------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(round(s))
        self.t += s


class Site:
    """The fake H&M: every browser opened is recorded; product(article) answers from `script(n)` (n = the
    n-th product request overall): None/"ok" a page, "403" HMBlocked, "gone" None."""

    def __init__(self, clock, script=lambda n: "ok", home_blocked=lambda n: False, fail_open=lambda n: False):
        self.clock, self.script, self.home_blocked, self.fail_open = clock, script, home_blocked, fail_open
        self.opened, self.closed, self.requests, self.open_times = 0, 0, [], []

    def open(self):
        site = self
        n = site.opened + 1
        if site.fail_open(n):
            site.opened += 1
            raise RuntimeError("H&M Chrome port still busy after 2 min")

        class Browser:
            home_state = {"status": 403 if site.home_blocked(n) else 200, "title": "", "blocked": site.home_blocked(n)}

            def __enter__(self):
                site.opened += 1
                site.open_times.append(site.clock())
                return self

            def __exit__(self, *exc):
                site.closed += 1
                return False

            def product(self, article):
                site.requests.append((site.opened, article))
                what = site.script(len(site.requests))
                if what == "403":
                    raise hm_site.HMBlocked(f"{article}: {{'status': 403}}", 403)
                return None if what == "gone" else {"details": {}, "variation": {"a": article}}

            def listing(self, path, page=1):
                site.requests.append((site.opened, f"listing {page}"))
                return [{"p": page}], 9
        return Browser()


@pytest.fixture
def slow(monkeypatch):
    """The real pace (conftest zeroes it for every other test)."""
    monkeypatch.setattr(rnp, "HM_PAGE_GAP_S", (20, 30))
    monkeypatch.setattr(rnp, "HM_GROUP_EVERY_S", 20 * 60)
    monkeypatch.setattr(rnp, "HM_BLOCK_REST_S", 30 * 60)
    logs = []

    def make(site, clock, **kw):
        return rnp.SlowHM(open_browser=site.open, clock=clock, sleep=clock.sleep, gap=lambda a, b: 25,
                          log=logs.append, **kw)
    make.logs = logs
    return make


def test_pace_constants():
    # conftest sets the rests to 0; these are the module's own values
    src = (REPO / "run_new_products.py").read_text(encoding="utf-8")
    for line in ("HM_GROUP_PAGES = 15", "HM_PAGE_GAP_S = (20, 30)", "HM_GROUP_EVERY_S = 20 * 60",
                 "HM_BLOCK_REST_S = 30 * 60", "HM_BLOCKED_GROUPS_STOP = 3", "HM_OVERSHOOT = 1.15",
                 "HM_READ_UNTIL_S = 15600", "MS_READ_UNTIL_S = 18000", "BUILD_UNTIL_S = 24000"):
        assert line in src, line
    assert rnp.HM_GROUP_PAGES == 15 and rnp.HM_BLOCKED_GROUPS_STOP == 3


def test_groups_of_15_pages_one_group_every_20_minutes_each_in_a_new_browser(slow):
    clock = Clock()
    site = Site(clock)
    hm = slow(site, clock)
    for i in range(40):
        assert hm.product(f"{i:010d}")["variation"]["a"] == f"{i:010d}"
    assert site.opened == 3 and site.closed == 2                   # the third group's browser is still open
    assert site.open_times == [0, 1200, 2400]                      # a group starts every 20 min
    assert [b for b, _a in site.requests] == [1] * 15 + [2] * 15 + [3] * 10
    assert clock.sleeps.count(25) == 14 + 14 + 9                   # 25 s between the pages of a group
    assert clock.sleeps.count(1200 - 14 * 25) == 2                 # the rest of the 20 minutes
    assert hm.pages_read == 40 and hm.groups == 3 and hm.renewals == 2
    assert hm.product_pages_blocked is False and hm.stop_text is None
    hm.close()
    assert site.closed == 3
    hm.close()                                                     # closing twice is fine
    assert site.closed == 3
    # about 45 pages an hour
    assert 40 / (clock() / 3600) < 60


def test_a_403_ends_the_group_and_the_next_one_starts_30_minutes_later(slow):
    clock = Clock()
    site = Site(clock, script=lambda n: "403" if n == 3 else "ok")
    hm = slow(site, clock)
    hm.product("a")
    hm.product("b")
    with pytest.raises(hm_site.HMBlocked):
        hm.product("c")
    assert site.closed == 1 and hm.blocked_groups == 1 and not hm.product_pages_blocked
    blocked_at = clock()
    assert hm.product("d") is not None                             # the next read waits, then a new browser
    assert site.opened == 2 and site.open_times[1] == blocked_at + 1800
    assert hm.blocked_groups == 0                                  # a good read: H&M lets us in again
    assert any("resting 30 min before the next group (blocked group 1 of 3)" in m for m in slow.logs)
    assert len(site.requests) == 4                                 # the refused product is not asked for again


def test_three_blocked_groups_in_a_row_end_the_hm_part(slow):
    clock = Clock()
    site = Site(clock, script=lambda n: "403")
    hm = slow(site, clock)
    for _ in range(3):
        with pytest.raises(hm_site.HMBlocked):
            hm.product("a")
    assert hm.product_pages_blocked is True
    assert hm.stop_text == "H&M answered 403 in 3 groups in a row, each after a rest - H&M part stopped"
    assert site.opened == 3 and site.closed == 3 and len(site.requests) == 3
    with pytest.raises(hm_site.HMBlocked):
        hm.product("b")                                            # no request, no browser any more
    assert site.opened == 3 and len(site.requests) == 3
    assert clock.sleeps == [1800, 1800]                            # a rest before the 2nd and 3rd try


def test_a_blocked_home_page_counts_as_a_blocked_group(slow):
    clock = Clock()
    site = Site(clock, home_blocked=lambda n: n == 1)
    hm = slow(site, clock)
    with pytest.raises(hm_site.HMBlocked):
        hm.product("a")
    assert site.requests == [] and site.closed == 1 and hm.blocked_groups == 1
    assert hm.product("a") is not None and site.open_times == [0, 1800]


def test_a_rest_never_runs_past_the_deadline(slow):
    clock = Clock()
    site = Site(clock, script=lambda n: "403" if n == 1 else "ok")
    hm = slow(site, clock, deadline=600)                           # 10 min of H&M time left
    with pytest.raises(hm_site.HMBlocked):
        hm.product("a")
    with pytest.raises(hm_site.HMError) as e:
        hm.product("b")
    assert not isinstance(e.value, hm_site.HMBlocked) and "reading time is over" in str(e.value)
    assert clock() == 600 and site.opened == 1 and len(site.requests) == 1    # waited to the mark, no request


def test_a_chrome_that_will_not_start_ends_the_hm_part_after_three_tries(slow):
    clock = Clock()
    site = Site(clock, fail_open=lambda n: True)
    hm = slow(site, clock)
    for _ in range(3):
        with pytest.raises(hm_site.HMError):
            hm.product("a")
    assert hm.product_pages_blocked is True and hm.stop_text.startswith(
        "the H&M Chrome could not be started 3 times in a row (RuntimeError: H&M Chrome port still busy")
    assert site.requests == [] and clock.sleeps == [300, 300]      # 5 min between the tries


def test_listing_pages_come_from_the_product_list(slow):
    clock = Clock()
    site = Site(clock)
    hm = slow(site, clock, pages={("/p", 1): (["hit"], 3)})
    assert hm.listing("/p", 1) == (["hit"], 3) and site.opened == 0            # no browser for a saved page
    assert hm.listing("/p", 2) == ([{"p": 2}], 9) and site.opened == 1         # a page not saved is read
    assert hm.fresh_session() == {"status": None, "title": "", "blocked": False} and len(site.requests) == 1


def test_the_real_browser_is_opened_like_the_stock_jobs(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, **kw):
            seen.update(kw)
    monkeypatch.setattr(hm_site, "HMBrowser", Fake)
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: seen.setdefault("port_wait", max_wait_s))
    assert isinstance(rnp.open_hm_browser(), Fake)
    assert seen == {"port_wait": 120, "lock_wait_s": 120, "log": rnp.log, "hidden": True, "fresh_start": True,
                    "renew": False}
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: False)
    with pytest.raises(RuntimeError, match="H&M Chrome port still busy after 2 min"):
        rnp.open_hm_browser()


def test_hm_browser_without_renewals_never_retries_a_403():
    b = hm_site.HMBrowser(renew=False)
    calls = []

    def page(url):
        calls.append(url)
        raise hm_site.HMBlocked(f"{url}: {{'status': 403}}", 403)
    b._product_page = page
    b.renew_session = lambda *a, **k: calls.append("renew")
    b.session_pages = 99                                            # past renew_every: still no renewal
    with pytest.raises(hm_site.HMBlocked):
        b.product("0123456789")
    assert calls == ["/tr_tr/productpage.0123456789.html"]
    assert hm_site.HMBrowser().renew is True                        # the other jobs keep their renewals


def test_hm_goal_is_the_share_plus_15_percent_without_a_reserve():
    assert rnp.hm_goal("Top", {("H&M", "Top"): 100}, {"total": 1800}) == pytest.approx(115)
    assert rnp.hm_goal("Top", {}, {"total": 200}) == pytest.approx(230)


# --- what H&M did not deliver goes to M&S -----------------------------------------------------------

def test_ms_makes_up_what_hm_did_not_find(monkeypatch):
    logs = []
    monkeypatch.setattr(rnp, "log", logs.append)
    rules = _rules(daily_offers=1800, priorities={"M&S/Pajama": "urgent"})
    want = {("H&M", "Top"): 300, ("H&M", "Dress"): 200, ("M&S", "Top"): 600, ("M&S", "Dress"): 600,
            ("M&S", "Pajama"): 100}
    cached = {("M&S", "Top"): _cands("M&S", "Top", 400), ("M&S", "Dress"): _cands("M&S", "Dress", 160),
              ("M&S", "Pajama"): _cands("M&S", "Pajama", 25), ("M&S", "Coat"): _cands("M&S", "Coat", 50),
              ("H&M", "Top"): _cands("H&M", "Top", 500)}
    rules["priorities"]["M&S/Coat"] = "never"
    report = {"hm_found": {"Top": {"products": 20, "offers_est": 80}, "Dress": {"products": 0, "offers_est": 0}}}
    added = rnp.ms_top_up(want, {"rules": rules, "cached": cached}, report)
    # H&M is 220 + 200 = 420 short; M&S Dress has 40 beyond its share, Top takes the rest; Pajama (urgent) is
    # already all in, Coat is switched off
    assert added == 420 and report["ms_top_up"] == {"hm_short": 420, "added": {"Top": 380, "Dress": 40}}
    assert want[("M&S", "Top")] == 980 and want[("M&S", "Dress")] == 640 and want[("M&S", "Pajama")] == 100
    assert want[("H&M", "Top")] == 300                              # H&M's own share is left as it was
    assert any("M&S adds 420" in m for m in logs)


def test_no_top_up_when_hm_delivered_or_without_the_owners_rules():
    want = {("H&M", "Top"): 100, ("M&S", "Top"): 100}
    cached = {("M&S", "Top"): _cands("M&S", "Top", 400)}
    full = {"hm_found": {"Top": {"products": 30, "offers_est": 120}}}
    assert rnp.ms_top_up(want, {"rules": _rules(), "cached": cached}, full) == 0 and "ms_top_up" not in full
    short = {"hm_found": {}}
    assert rnp.ms_top_up(want, {"cached": cached}, short) == 0 and want[("M&S", "Top")] == 100


# --- the run: H&M first, then M&S; the upload waits for the day -------------------------------------

TYPE_ID = 93238


def _entry(art, n=2):
    return ("M&S", "Underwear", [{"offer_id": f"MS-{art}-{i}", "type_id": TYPE_ID, "price": "1", "name": "x",
                                  "_stock": 2} for i in range(n)], f"https://m/{art}")


@pytest.fixture
def job(monkeypatch):
    rec = {"order": [], "targets_kw": None, "sleeps": [], "sent": [], "ms_want": None, "build_deadline": None}
    remaining = {"total": 6, "plan_total": 6, "created_before": 0, "quota_left": 2000, "per_category": {}}
    want = {("M&S", "Underwear"): 3, ("H&M", "Underwear"): 3}

    def targets(today, n, o=None, **kw):
        rec["targets_kw"] = kw
        return remaining, want, set()
    monkeypatch.setattr(rnp, "targets_for_today", targets)

    def hm_cands(labels, want, remaining, report, hm, **kw):
        rec["order"].append("hm")
        report["hm_found"]["Underwear"] = {"products": 0, "offers_est": 0}
        return {}
    monkeypatch.setattr(rnp, "hm_candidates", hm_cands)

    def ms_cands(labels, want, remaining, report, deadline=None):
        rec["order"].append("ms")
        rec["ms_want"] = dict(want)
        return {"Underwear": [{"url": "https://m/T1", "rows": []}, {"url": "https://m/T2", "rows": []}]}
    monkeypatch.setattr(rnp, "ms_candidates", ms_cands)

    def pick(ms_found, hm_found, want, open_brands, remaining, dry_run, report):
        rec["order"].append("pick")
        rec["build_deadline"] = remaining.get("build_deadline")
        report["reserve"] = {"planned": 0, "built": 0, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [_entry("T1000001"), _entry("T1000002")], []
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    monkeypatch.setattr(rnp, "save_ms_rows", lambda p: None)
    monkeypatch.setattr(rnp, "log_new_items", lambda its, t: rec.setdefault("logged_day", t))
    monkeypatch.setattr(rnp, "upload", lambda its: rec["sent"].append([i["offer_id"] for i in its]) or ["t"])
    monkeypatch.setattr(rnp, "wait_for_import", lambda tids: ({o: "imported" for o in rec["sent"][-1]}, {}))
    monkeypatch.setitem(sys.modules, "update_stocks", types.SimpleNamespace(push_stock_updates_for=lambda u: None))
    monkeypatch.setattr(rnp, "rejected_after_import", lambda ids: {})
    monkeypatch.setattr(rnp, "wait_for_prices", lambda ids: set(ids))
    monkeypatch.setattr(rnp, "log", lambda msg="": rec.setdefault("log", []).append(msg))
    return rec


def test_hm_is_read_first_then_ms_then_the_build(job):
    rep = rnp.run(today="2026-12-10")
    assert job["order"] == ["hm", "ms", "pick"]
    assert job["targets_kw"] == {}                                  # the day has begun: the plan as before
    assert job["sleeps"] == [] and rep["state"] == "completed" and sum(rep["created"].values()) == 4
    assert rep["hm_slow"] == {"groups": 0, "product_pages": 0}
    assert rep["plan"]["allocations_final"] == {"M&S/Underwear": 3, "H&M/Underwear": 3}
    assert isinstance(job["build_deadline"], float)                 # pick_and_build gets the BUILD_UNTIL_S mark
    assert "quota_left_at_upload" not in rep["plan"]


def test_a_run_before_the_ozon_day_waits_and_is_cut_to_the_days_real_quota(job, monkeypatch):
    import upload_to_ozon
    waits = iter([600, 600, 0])
    monkeypatch.setattr(rnp, "seconds_until_day", lambda day, now=None: next(waits, 0))
    real = rnp.time
    monkeypatch.setattr(rnp, "time", types.SimpleNamespace(time=real.time, monotonic=real.monotonic,
                                                           sleep=job["sleeps"].append))
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: {"daily_create": {"limit": 2000, "usage": 1997}})
    rep = rnp.run(today="2026-12-17")
    assert job["targets_kw"] == {"day_started": False}              # planned with the full limit
    assert job["sleeps"] == [600]                                   # waited for the day before the upload
    assert job["sent"] == [["MS-T1000001-0", "MS-T1000001-1"]]      # 3 left on Ozon: one whole product of 2
    assert rep["plan"]["quota_left_at_upload"] == 3 and rep["over_quota"] == {"offers": 2, "products": 1}
    assert rep["selected"] == {"M&S/Underwear": 2} and job["logged_day"] == "2026-12-17"


def test_main_passes_its_own_start_with_the_product_list_step(monkeypatch, tmp_path):
    import hm_chrome_lock
    seen = {}
    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)
    monkeypatch.setattr(rnp, "telegram", lambda text: None)
    monkeypatch.setattr(rnp, "refresh_product_list", lambda: seen.setdefault("list", datetime.now()))

    def run(**kw):
        seen["run"] = kw
        return {"date": "2026-12-17", "dry_run": False, "state": "nothing_planned", "created": {}, "failed": {}}
    monkeypatch.setattr(rnp, "run", run)
    assert rnp.main(["--product-list"]) == 0
    assert seen["run"]["started"] <= seen["list"]                   # the time marks count from before the list
    seen.clear()
    assert rnp.main([]) == 0 and "list" not in seen and "started" not in seen["run"]
    seen.clear()
    assert rnp.main(["--product-list", "--dry-run"]) == 0 and "list" not in seen   # a dry run reads no list


# --- the product list as the job's first step -------------------------------------------------------

def test_refresh_product_list_runs_site_products_into_the_days_log(monkeypatch, tmp_path):
    import site_products
    monkeypatch.setattr(rnp, "HERE", str(tmp_path))
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw["timeout"], kw["cwd"]))
        kw["stdout"].write("Done. Product list 2026-12-17: M&S 7,360 products\n")
        return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda **kw: kw == {"max_age_hours": 99})
    assert rnp.refresh_product_list(now=datetime(2026, 12, 17, 0, 10, 5), run=run) == "built"
    assert calls == [([sys.executable, "-u", str(tmp_path / "site_products.py"), "--max-minutes",
                       str(rnp.PRODUCT_LIST_MAX_MINUTES)], rnp.PRODUCT_LIST_TIMEOUT_S, str(tmp_path))]
    # task #474: the parent never kills the step before its own time limit lets it save
    assert rnp.PRODUCT_LIST_TIMEOUT_S >= rnp.PRODUCT_LIST_MAX_MINUTES * 60 + 15 * 60
    text = (tmp_path / "product_list_2026-12-17.log").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "[17/12/2026 00:10:05] Starting product list (first step of the new products job)"
    assert lines[1].startswith("Done. Product list 2026-12-17: ")
    assert lines[2].endswith("Finished with exit code 0")
    # a list built in the last 3 h is kept; a failing or hanging read never stops the job
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda **kw: kw == {"max_age_hours": 3})
    assert rnp.refresh_product_list(run=run) == "fresh" and len(calls) == 1
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda **kw: False)
    assert rnp.refresh_product_list(now=datetime(2026, 12, 17, 0, 10), run=lambda c, **k: types.SimpleNamespace(
        returncode=1)) == "failed"

    def hangs(cmd, **kw):
        raise rnp.subprocess.TimeoutExpired(cmd, kw["timeout"])
    assert rnp.refresh_product_list(now=datetime(2026, 12, 17, 0, 10), run=hangs) == "failed"


# --- a cut-off translation is asked for once more ---------------------------------------------------

def test_a_cut_off_translation_answer_is_asked_for_again_with_more_room():
    import test_auto_translate_description as tad
    good = tad._entry(tad.GOOD)
    cut = json.dumps(good, ensure_ascii=False)[:120]                # "Unterminated string ..."
    client = tad.FakeClient([cut, good])
    entry, err = at.generate_translation("T1", tad.NAME, tad.SPECS, client=client)
    assert err is None and entry["description"] == tad.GOOD
    assert [c["max_tokens"] for c in client.calls] == [1500, at.RETRY_MAX_TOKENS] == [1500, 3000]
    assert client.calls[0]["messages"] == client.calls[1]["messages"]            # the same request again
    # cut off twice: skipped as before, never guessed
    client = tad.FakeClient([cut, cut])
    entry, err = at.generate_translation("T1", tad.NAME, tad.SPECS, client=client)
    assert entry is None and err.startswith("Model output was not valid JSON") and len(client.calls) == 2


# --- the health check -------------------------------------------------------------------------------

def _line(**kw):
    rec = {"date": "2026-12-17", "dry_run": False, "state": "completed",
           "plan": {"total": 1800, "left": 1800}, "created": {"M&S/Top": 1250, "H&M/Top": 480},
           "hm_slow": {"groups": 11, "product_pages": 160}}
    rec.update(kw)
    return rec


def test_fill_check_passes_a_filled_day_and_names_what_it_read():
    lines, problems = fill.check(_line(ms_top_up={"hm_short": 20, "added": {"Top": 20}}), "2026-12-17")
    assert problems == []
    assert lines == ["New products 2026-12-17: completed, created 1,730 of 1,800 (96%) - M&S 1,250, H&M 480; "
                     "H&M slow read 160 page(s) in 11 group(s); H&M 20 short of its share, M&S added 20"]
    assert fill.check(None, "2026-12-17") == (
        ["New products 2026-12-17: no run recorded (log-new-products reports a missing run)"], [])
    assert fill.check(_line(state="nothing_planned"), "2026-12-17") == (
        ["New products 2026-12-17: nothing planned"], [])
    assert fill.check(_line(created={"M&S/Top": 1530}), "2026-12-17")[1] == []        # exactly 85% passes


def test_fill_check_names_the_reserve():
    # owner 2026-12-18: the reserve is 100% of the day; the summary line says what it built and used
    rs = {"planned": 1800, "built": 1650, "used_for_shortfall": 70, "used_for_failed_imports": 0}
    lines, problems = fill.check(_line(reserve=rs), "2026-12-17")
    assert problems == []
    assert lines[0].endswith("; reserve built 1,650 of 1,800, used 70 for short categories")
    assert "reserve" not in fill.check(_line(), "2026-12-17")[0][0]                  # older lines: nothing added


def test_fill_check_fails_a_short_day_and_a_blocked_hm():
    short = _line(created={"M&S/Top": 1051, "H&M/Top": 272},
                  skipped_at_build={"no size/colour could be mapped": 46, "translation: x": 14, "other": 1},
                  build_stopped={"reason": "run_time_limit", "at": "06:50:00"})
    _lines, problems = fill.check(short, "2026-12-17")
    assert problems == ["PROBLEM: the run created 1,323 of the day's 1,800 offers, under 85% (building stopped at "
                        "the time limit; dropped at build: no size/colour could be mapped 46, translation: x 14, "
                        "other 1)"]
    blocked = _line(hm_blocked="H&M answered 403 in 3 groups in a row, each after a rest - H&M part stopped")
    assert fill.check(blocked, "2026-12-17")[1] == [
        "PROBLEM: H&M stopped the slow read: H&M answered 403 in 3 groups in a row, each after a rest - H&M part "
        "stopped (160 product page(s) read before)"]
    # Ozon's quota at the upload was the real limit of the day
    capped = _line(created={"M&S/Top": 500}, plan={"total": 1800, "left": 1800, "quota_left_at_upload": 520})
    assert fill.check(capped, "2026-12-17")[1] == []


def test_fill_check_main_reads_the_days_last_real_line(tmp_path, capsys):
    path = tmp_path / "new_products_history.jsonl"
    rows = [_line(date="2026-12-16", created={"M&S/Top": 10}), _line(created={"M&S/Top": 5}),
            {"date": "2026-12-17", "state": "interrupted"}, _line(dry_run=True, created={}), "not json"]
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert fill.main(["--date", "2026-12-17", "--history", str(path)]) == 1
    out = capsys.readouterr().out
    assert "created 5 of 1,800" in out and out.strip().endswith("New products day: 1 problem(s)")
    assert fill.main(["--date", "2026-12-18", "--history", str(path)]) == 0
    assert capsys.readouterr().out.strip().endswith("New products day OK")
    assert fill.main(["--date", "2026-12-18", "--history", str(tmp_path / "none.jsonl")]) == 0


def test_health_checks_json_has_the_new_check_and_the_retired_task():
    checks = {c["id"]: c for c in json.loads((REPO / "health_checks.json").read_text(encoding="utf-8"))["checks"]}
    assert checks["new-products-day-filled"]["run"] == "python health_new_products_fill_check.py"
    assert checks["new-products-day-filled"]["why"]
    assert checks["job-product-list"]["enabled"] is False and "OzonSales_ProductList was removed" in \
        checks["job-product-list"]["disabled_reason"]
    assert checks["log-product-list"]["task"] == "OzonSales_DailyNewProducts"
    assert checks["job-new-products"]["task"] == "OzonSales_DailyNewProducts"


# --- the scheduled task -----------------------------------------------------------------------------

def test_the_task_starts_at_00_10_and_may_run_until_08_00():
    xml = task.build_task_xml(r"C:\Git\mands-product-crawl", "PC\\owner", pythonw=r"C:\Py\pythonw.exe")
    assert "<URI>\\OzonSales_DailyNewProducts</URI>" in xml
    assert "<StartBoundary>2026-12-16T00:10:00</StartBoundary>" in xml
    assert "<ExecutionTimeLimit>PT7H50M</ExecutionTimeLimit>" in xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml
    assert "<StartWhenAvailable>true</StartWhenAvailable>" in xml
    assert ('<Arguments>"C:\\Git\\mands-product-crawl\\hidden_launch.pyw" '
            '"C:\\Git\\mands-product-crawl\\run_new_products.bat"</Arguments>') in xml
    out = []
    assert task.main(["--dry-run"], out=out.append) == 0 and out[-1] == "Nothing registered (--dry-run)."
    bat = (REPO / "run_new_products.bat").read_text(encoding="utf-8")
    assert "run_new_products.py --product-list >> %LOG% 2>&1" in bat
    assert rnp.LOCK_STALE_S > 7 * 3600 + 50 * 60 and rnp.RUN_LIMIT_TEXT == "7h50m"


def test_slow_read_collects_the_hidden_chrome_window_stats(slow):
    """Task #422: each group's hidden H&M Chrome reports window_stats on __exit__; SlowHM keeps whether any of
    them took the foreground (report hm_slow.chrome_foreground_taken, additive)."""
    clock = Clock()
    site = Site(clock)
    real_open = site.open
    taken = iter([False, True])

    def open_with_stats():
        b = real_open()
        real_exit = type(b).__exit__

        def exit_(self, *exc):
            self.window_stats = {"mode": "hidden", "foreground_taken": next(taken)}
            return real_exit(self, *exc)
        type(b).__exit__ = exit_
        return b
    site.open = open_with_stats
    hm = slow(site, clock)
    for i in range(16):                                   # 15 pages, then a second group
        hm.product(f"{1000000000 + i}")
    assert hm.window_groups == 1 and hm.foreground_taken is False
    hm.close()
    assert hm.window_groups == 2 and hm.foreground_taken is True
    # a browser without stats (a stand-in, an older mode) is not counted
    plain = slow(Site(clock), clock)
    plain.product("1")
    plain.close()
    assert plain.window_groups == 0 and plain.foreground_taken is False


def test_every_new_products_hm_chrome_is_hidden():
    src = (REPO / "run_new_products.py").read_text(encoding="utf-8")
    assert src.count("HMBrowser(") == 2
    assert "hidden=True, fresh_start=True, renew=False)" in src            # the slow read's browsers
    assert "max(1, left)))), hidden=True) as hm:" in src                  # the view-all fallback scan
