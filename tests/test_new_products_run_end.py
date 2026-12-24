"""Task #473 (health check job-new-products 2026-12-24: the 00:10 run ended at 08:26, Task Scheduler stopped
the task at its 7h50m limit, result 0x41306). The run now has a hard end RUN_END_S inside the task limit:
- the build stops at min(BUILD_UNTIL_S, RUN_END_S - UPLOAD_TAIL_RESERVE_S) (report build_stopped.mark);
- every wait after the build (import, prices, the reject delay, the reserve re-uploads, the photo re-send,
  Telegram) is cut at RUN_END_S, and the run still writes its status / history line, prints its Done line and
  exits 0 before the run end; report["run_end_reached"] lists what was skipped or shortened;
- a normal-speed run keeps its marks and its output;
- step-time and slow-product lines in the log;
- an H&M page whose evaluate never comes back fails within hm_site.PAGE_LIMIT_S.
Fake clock, no network, no real waiting."""
import json
import sys
import types
from datetime import datetime

import pytest

import hm_site
import run_new_products as rnp
import upload_to_ozon
from test_new_products_parallel_translate import _fake_translate, _hm, _remaining, builds  # noqa: F401

TYPE_ID = next(iter(rnp.daily_plan.CATEGORY_LABELS))


class Clock:
    """time.time() and time.monotonic() on one fake clock; sleep() moves it."""

    def __init__(self):
        import time as real
        self.t = real.time()
        self.t0 = self.t
        self.sleeps = []

    def time(self):
        return self.t

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += max(0.0, s)

    def at(self):
        """seconds since the clock started (= since the run started)"""
        return self.t - self.t0


def _entry(art, n=2):
    return ("M&S", "Underwear", [{"offer_id": f"MS-{art}-{i}", "type_id": TYPE_ID, "price": "1", "name": "x",
                                  "_stock": 2} for i in range(n)], f"https://m/{art}")


@pytest.fixture
def job(monkeypatch):
    clk = Clock()
    monkeypatch.setattr(rnp, "time", types.SimpleNamespace(time=clk.time, monotonic=clk.monotonic, sleep=clk.sleep))
    rec = {"clock": clk, "log": [], "sent": [], "build_at": None, "build_s": 60, "import_s": 30,
           "imported_all": True, "price_waits": [], "import_waits": [], "pushed": [], "telegram": [],
           "rejected_checked": 0, "photos": 0, "build_deadline": None, "build_mark": None}
    remaining = {"total": 4, "plan_total": 4, "created_before": 0, "quota_left": 2000, "per_category": {}}
    want = {("M&S", "Underwear"): 4}
    monkeypatch.setattr(rnp, "targets_for_today", lambda today, n, o=None, **kw: (remaining, want, set()))
    monkeypatch.setattr(rnp, "ms_candidates", lambda labels, want, remaining, report, deadline=None: {
        "Underwear": [{"url": "https://m/T1", "rows": []}]})
    monkeypatch.setattr(rnp, "db_path_state", lambda now=None: (False, "test", []))

    def pick(ms_found, hm_found, want, open_brands, remaining, dry_run, report):
        rec["build_deadline"] = remaining.get("build_deadline")
        rec["build_mark"] = remaining.get("build_mark")
        clk.t = clk.t0 + rec["build_s"]                     # the build ends here
        report["reserve"] = {"planned": 4, "built": 2, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [_entry("T1000001"), _entry("T1000002")], [_entry("T1000003")]
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    monkeypatch.setattr(rnp, "save_ms_rows", lambda p: None)
    monkeypatch.setattr(rnp, "log_new_items", lambda its, t: None)
    monkeypatch.setattr(rnp, "upload", lambda its: rec["sent"].append([i["offer_id"] for i in its]) or ["t"])

    def wait_for_import(tids, max_wait_s=None):
        rec["import_waits"].append(max_wait_s)
        clk.t += rec["import_s"] if max_wait_s is None else min(rec["import_s"], max_wait_s)
        ids = rec["sent"][-1]
        return ({o: "imported" if (rec["imported_all"] or i == 0) else "failed" for i, o in enumerate(ids)}, {})
    monkeypatch.setattr(rnp, "wait_for_import", wait_for_import)

    def wait_for_prices(ids, timeout=None):
        rec["price_waits"].append(timeout)
        clk.t += 10 if timeout is None else min(10, timeout)  # Ozon has the prices after 10 s
        return set(ids)
    monkeypatch.setattr(rnp, "wait_for_prices", wait_for_prices)
    monkeypatch.setitem(sys.modules, "update_stocks", types.SimpleNamespace(
        push_stock_updates_for=lambda u: rec["pushed"].append(len(u))))

    def rejected(ids):
        rec["rejected_checked"] += 1
        return {}
    monkeypatch.setattr(rnp, "rejected_after_import", rejected)
    monkeypatch.setattr(rnp, "retry_failed_images", lambda items: rec.__setitem__("photos", rec["photos"] + 1) or [])
    monkeypatch.setattr(rnp, "log", lambda msg="": rec["log"].append(msg))
    monkeypatch.setattr(rnp, "telegram", lambda text: rec["telegram"].append(text))
    monkeypatch.setattr(rnp, "refresh_product_list", lambda: None)
    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    import hm_chrome_lock
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)
    return rec


def _history(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def test_the_run_end_sits_inside_the_task_limit_and_the_build_mark_is_unchanged():
    assert rnp.RUN_END_S == 27000 and rnp.RUN_LIMIT_TEXT == "7h50m"
    assert rnp.RUN_END_S <= 7 * 3600 + 50 * 60 - 20 * 60            # 07:40 for a 00:10 start, 20 min under 08:00
    assert rnp.BUILD_UNTIL_S <= rnp.RUN_END_S - rnp.UPLOAD_TAIL_RESERVE_S


# --- (a) the build stop --------------------------------------------------------------------------------------

def test_the_build_gets_the_earlier_of_the_two_marks(job, monkeypatch):
    rnp.run(today="2026-12-24")
    assert job["build_mark"] == "build_until"                        # today's constants: the BUILD_UNTIL_S mark
    assert job["build_deadline"] == pytest.approx(job["clock"].t0 + rnp.BUILD_UNTIL_S)
    monkeypatch.setattr(rnp, "RUN_END_S", 25000)                     # the run end less the reserve comes first
    job["build_s"] = 60
    rnp.run(today="2026-12-24")
    assert job["build_mark"] == "run_end"
    assert job["build_deadline"] == pytest.approx(job["clock"].t0 + 25000 - rnp.UPLOAD_TAIL_RESERVE_S)


def test_a_slow_build_stops_at_the_run_end_less_the_reserve(builds, monkeypatch):
    monkeypatch.setattr(rnp, "TRANSLATE_WORKERS", 1)
    monkeypatch.setattr(rnp, "translate", _fake_translate([]))
    box = {"t": 0.0}
    deadline = min(rnp.BUILD_UNTIL_S, 25000 - rnp.UPLOAD_TAIL_RESERVE_S)

    def slow_items(rec, det, tr, rate, dims):
        box["t"] += 3600                                             # each product takes an hour
        return [{"offer_id": f"HM-{rec['article']}-{i}", "price": "1", "name": "x", "_stock": 2} for i in range(2)]
    import hm_catalog
    monkeypatch.setattr(hm_catalog, "build_items", slow_items)
    remaining = dict(_remaining(40), build_mark="run_end")
    report = {}
    chosen, _sp = rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(10)]}, {("H&M", "Dress"): 40},
                                     set(), remaining, False, report, deadline=deadline, clock=lambda: box["t"])
    assert deadline == 22000
    assert len(chosen) == 7 and box["t"] == 7 * 3600                 # built at 0 h ... 6 h, none from 22,000 s on
    assert report["build_stopped"]["reason"] == "run_time_limit" and report["build_stopped"]["mark"] == "run_end"
    assert any("before the run end" in m for m in builds["log"])
    # every product over SLOW_PRODUCT_S has its own line
    slow = [m for m in builds["log"] if m.strip().startswith("slow product:")]
    assert slow and "translation" in slow[0] and "build" in slow[0]   # task #475: no per-product Ozon check


# --- (b) + (c): the waits after the build are cut at the run end ---------------------------------------------

def test_a_late_build_has_its_waits_cut_and_still_ends_with_done_and_exit_0(job, monkeypatch, capsys):
    clk = job["clock"]
    monkeypatch.setattr(rnp, "REJECT_CHECK_DELAY_S", 300)
    job["build_s"] = rnp.RUN_END_S - 600                             # 10 min left after the build
    job["imported_all"] = False                                      # one offer not imported: a reserve upload
    assert rnp.main(["--product-list"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("Done. New products ")
    assert clk.at() <= rnp.RUN_END_S + 1                                 # nothing waited past the run end
    rep = _history(rnp.HISTORY_FILE)[-1]                             # the history line is written
    rer = rep["run_end_reached"]
    assert rer["end"] and rer["at"]
    assert rer["shortened"] == ["upload: import wait", "price wait"]
    assert rer["skipped"] == ["reserve upload for offers not imported", "photo re-send"]
    assert job["import_waits"] == [pytest.approx(600, abs=1)] and job["price_waits"] == [pytest.approx(570, abs=1)]
    assert len(job["sent"]) == 1 and job["pushed"] == [1]            # no reserve upload; stock pushed
    assert job["rejected_checked"] == 1 and job["photos"] == 0
    assert len(job["telegram"]) == 1 and "run end" in job["telegram"][0]
    assert any(m.startswith("! run end ") and "08:30" in m for m in job["log"])
    assert rep["state"] == "completed_with_errors" and "step_seconds" in rep
    with open(rnp.STATUS_FILE, encoding="utf-8") as f:
        assert json.load(f)["run_end_reached"] == rer


def test_the_moderation_wait_is_cut_to_what_is_left(job, monkeypatch, capsys):
    clk = job["clock"]
    monkeypatch.setattr(rnp, "REJECT_CHECK_DELAY_S", 300)
    job["build_s"] = rnp.RUN_END_S - 250
    assert rnp.main(["--product-list"]) == 0
    rep = _history(rnp.HISTORY_FILE)[-1]
    assert "moderation wait before the reject check" in rep["run_end_reached"]["shortened"]
    assert clk.sleeps == [pytest.approx(150, abs=1)] and job["rejected_checked"] == 1
    assert clk.at() <= rnp.RUN_END_S + 1
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("Done. New products ")


def test_no_time_left_at_all_skips_the_stock_push_but_still_uploads(job, capsys):
    job["build_s"] = rnp.RUN_END_S - 10
    job["import_s"] = 10
    assert rnp.main(["--product-list"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("Done. New products ")
    rep = _history(rnp.HISTORY_FILE)[-1]
    assert job["sent"] and job["pushed"] == [] and job["price_waits"] == []
    assert rep["run_end_reached"]["skipped"] == ["stock push", "reject check", "photo re-send", "Telegram"]
    assert job["telegram"] == [] and job["rejected_checked"] == 0
    assert rep["stock_not_pushed_run_end"] and rep["state"] == "completed_with_errors"
    assert job["import_waits"] == [pytest.approx(10, abs=1)]                               # the import wait cut to what was left
    assert sum(rep["created"].values()) == 4                         # the upload itself still counts


# --- (d) a normal-speed run is unchanged ---------------------------------------------------------------------

def test_a_normal_run_keeps_its_marks_and_output(job, monkeypatch, capsys):
    monkeypatch.setattr(rnp, "REJECT_CHECK_DELAY_S", 300)
    assert rnp.main(["--product-list"]) == 0
    rep = _history(rnp.HISTORY_FILE)[-1]
    assert "run_end_reached" not in rep and rep["state"] == "completed"
    assert job["import_waits"] == [None] and job["price_waits"] == [None]   # today's calls, today's waits
    assert job["rejected_checked"] == 1 and job["photos"] == 1 and len(job["telegram"]) == 1
    assert "run end" not in job["telegram"][0]
    assert job["build_mark"] == "build_until"
    assert not any(m.startswith("! run end") for m in job["log"])
    assert capsys.readouterr().out.strip().splitlines()[-1] == \
        f"Done. New products {rep['date']}: completed, created 4 offer(s), not imported 0."
    # the step-time lines: build, the steps before the upload, the upload, the import wait
    steps = rep["step_seconds"]
    for name in ("build", "before the upload (Ozon day, quota)", "upload", "upload: import wait", "price wait",
                 "stock push", "reject check"):
        assert name in steps
    assert any(m.strip().startswith("step time: upload took") for m in job["log"])


# --- the DB refresh's time line and slow products -------------------------------------------------------------

def test_the_db_refresh_logs_its_time_and_slow_products(monkeypatch):
    clk = Clock()
    monkeypatch.setattr(rnp, "time", types.SimpleNamespace(time=clk.time, monotonic=clk.monotonic, sleep=clk.sleep))
    logs = []
    monkeypatch.setattr(rnp, "log", logs.append)
    import product_rules as pr

    class Ref:
        def __init__(self, *a, **k):
            from collections import Counter, defaultdict
            self.offers, self.products, self.dropped = Counter(), Counter(), Counter()
            self.ms_found, self.hm_found, self.keys, self.cut, self.ms_stop, self.refreshed = (
                defaultdict(list), defaultdict(list), {}, [], None, 0)

        def refresh(self, p):
            clk.t += 75 if p["key"] == "slow" else 5
            self.offers[f"{p['brand']}/{p['label']}"] += 2
            self.refreshed += 1
            return "ok"
    monkeypatch.setattr(rnp, "DBRefresh", Ref)
    monkeypatch.setattr(rnp, "load_saved_hm_pages", lambda: {})
    monkeypatch.setattr(pr, "rules_exist", lambda: True)
    monkeypatch.setattr(pr, "load_rules", lambda: {})
    monkeypatch.setattr(pr, "db_candidates", lambda rows, rules: {"candidates": []})
    monkeypatch.setattr(rnp, "targets_for_today", lambda *a, **k: (
        {"total": 4, "plan_total": 4, "created_before": 0, "quota_left": 2000, "rules": {}}, {}, set()))
    picks = [{"brand": "M&S", "label": "Underwear", "key": "slow"}, {"brand": "M&S", "label": "Underwear", "key": "ok"}]
    monkeypatch.setattr(pr, "db_plan", lambda rows, rules, daily=None: {
        "allocation": {"M&S/Underwear": 4}, "products": picks, "reserve_products": [], "totals": {}, "by_key": {}})
    report = {"ms_found": {}, "hm_found": {}}
    rnp.db_prepare(report, datetime.now(), "2026-12-24", [{"brand": "M&S"}], dry_run=True)
    assert report["step_seconds"]["DB refresh"] == pytest.approx(80)
    assert any("slow product: M&S/slow refresh took 75 s" in m for m in logs)
    assert not any("M&S/ok" in m for m in logs)
    assert any(m.strip().startswith("step time: DB refresh took 1 min 20 s") for m in logs)


# --- the product list step's timeout ----------------------------------------------------------------------------

def test_a_product_list_timeout_says_the_job_goes_on(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.setattr(rnp, "HERE", str(tmp_path))
    logs = []
    monkeypatch.setattr(rnp, "log", logs.append)
    import site_products
    monkeypatch.setattr(site_products, "listing_is_fresh", lambda max_age_hours=None: False)

    def run(*a, **k):
        raise subprocess.TimeoutExpired(a[0], k.get("timeout"))
    assert rnp.refresh_product_list(run=run) == "failed"
    assert any(f"did not finish within {rnp.PRODUCT_LIST_TIMEOUT_S // 60} min" in m and "goes on without a fresh list" in m for m in logs)


# --- hm_site: a page whose evaluate never comes back -----------------------------------------------------------

def test_an_hm_page_that_hangs_fails_within_the_page_limit(monkeypatch):
    clk = Clock()
    monkeypatch.setattr(hm_site, "time", types.SimpleNamespace(time=clk.time, monotonic=clk.monotonic,
                                                               sleep=clk.sleep))

    class HangPage:
        """evaluate() 'hangs' until the in-page guard answers {status 0, timeout} after FETCH_GUARD_MS."""

        def __init__(self):
            self.evaluates, self.gotos = 0, []

        def evaluate(self, js, url):
            assert "Promise.race" in js and str(hm_site.FETCH_GUARD_MS) in js
            self.evaluates += 1
            clk.t += hm_site.FETCH_GUARD_MS / 1000
            return {"status": 0, "error": "timeout"}

        def goto(self, *a, timeout=None, **k):
            self.gotos.append(timeout)
            clk.t += timeout / 1000                                # the reload hangs to its timeout too

        def wait_for_timeout(self, ms):
            clk.t += ms / 1000

    page = HangPage()
    b = hm_site.HMBrowser(pause=0.8)
    b.page = page
    with pytest.raises(hm_site.HMError) as ei:
        b.listing("/tr_tr/kadin/urune-gore-satin-al/view-all.html", 12)
    assert clk.at() <= hm_site.PAGE_LIMIT_S                          # not 14 min: within the per-page limit
    assert hm_site.PAGE_LIMIT_S <= 120
    assert "page given up after" in str(ei.value) and not isinstance(ei.value, hm_site.HMBlocked)
    assert all(t <= 60000 for t in page.gotos)


def test_a_normal_hm_page_read_is_unchanged(monkeypatch):
    class Page:
        def evaluate(self, js, url):
            return {"status": 200, "next": json.dumps({"props": {"pageProps": {"plpProps": {
                "productListingSectionProps": {"productListingData": {"hits": [{"articleCode": "1"}],
                                                                      "pagination": {"totalPages": 3}}}}}}})}
    monkeypatch.setattr(hm_site.time, "sleep", lambda s: None)
    b = hm_site.HMBrowser(pause=0)
    b.page = Page()
    assert b.listing("/x.html", 2) == ([{"articleCode": "1"}], 3)


# --- the fill check names a run that reached its end -------------------------------------------------------------

def test_the_fill_check_names_the_run_end():
    import health_new_products_fill_check as fill
    rec = {"state": "completed", "plan": {"left": 4, "total": 4}, "created": {"M&S/Underwear": 4},
           "run_end_reached": {"at": "07:40:01", "end": "07:40", "skipped": ["photo re-send"],
                               "shortened": ["price wait"]}}
    lines, problems = fill.check(rec, "2026-12-24")
    assert problems == []
    assert lines[0].endswith("; run end 07:40 reached (skipped photo re-send; shortened price wait)")
    rec.pop("run_end_reached")
    assert "run end" not in fill.check(rec, "2026-12-24")[0][0]
