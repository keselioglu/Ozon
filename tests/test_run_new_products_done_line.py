"""Task #370: the new-products job prints its Done line and records how its H&M reads went.

2026-12-09/10: after the M&S part every H&M product page answered HTTP 403 and the job read 1,817 / 1,384 of
them for hours. Task Scheduler's 4 h limit (PT4H) for OzonSales_DailyNewProducts ended only
run_new_products.bat's cmd.exe, so the log never got "Done." / "Finished with exit code 0" (log-new-products,
job-new-products failed). Task #367 stops the H&M part on a 403 block (10 -> fresh session -> 10 -> stop) and
after 60 min; task #369 ends all H&M reading 2h30m after the run started; task #372 renews the H&M session
every 30 product pages and stops after 3 products in a row still answer 403 (report["hm_blocked"]). On top of
them, task #370 adds:
  - main() prints "Done. New products <date>: ..." as its last line on exit code 0 (the log-new-products
    check's ^Done\\.); "Done (dry run). ..." for a dry run; none on exit 1 / 3;
  - report["hm_reads"] = {product_reads, failed, failed_403, session_resets} whenever the H&M reads ran
    (session_resets = #367's fresh sessions + #372's renewals);
  - every H&M stop's Telegram line starts "H&M stopped early" (the #372 one said "H&M stopped:"), one per
    message.

Offline only: fake H&M objects, a fake clock, no real sleeps, no Chrome, no Ozon.
"""
import json
import pathlib
import re
import sys
import time
import types

import pytest

import hm_catalog
import hm_chrome_lock
import hm_site
import run_new_products as rnp
from hm_site import HMBlocked, HMError
from ozon_mapping import TYPE_ID_PANTIES

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _checks():
    return {c["id"]: c for c in json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]}


def _done_pattern():
    return _checks()["log-new-products"]["must_match"][0]


# --- hm_candidates: fakes ----------------------------------------------------------------------------

@pytest.fixture
def setup(monkeypatch):
    """Every hit is an Underwear product with one sellable size, nothing on Ozon, no price limit, the
    category never covered (only a stop rule ends the reads). -> the job's log lines."""
    monkeypatch.setitem(sys.modules, "hm_inventory", types.SimpleNamespace(live_hm_articles=lambda: set()))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"], "type_id": TYPE_ID_PANTIES,
                                                                 "price_try": 100})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: None)
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1])
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 1000 * 1.5)
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    logs = []
    monkeypatch.setattr(rnp, "log", lambda msg="": logs.append(msg))
    return logs


class FakeHM:
    """H&M stand-in. outcome(k) for the k-th product read (0-based): "ok", "gone", or an Exception to
    raise. Listing pages of `per_page` hits, `pages` pages per section. Every call is recorded in order;
    each read (listing or product) moves the fake clock on by step_s."""

    def __init__(self, outcome=lambda k: "ok", per_page=36, pages=25, step_s=0.0, with_fresh=True):
        self.outcome, self.per_page, self.pages, self.step_s = outcome, per_page, pages, step_s
        self.calls = []
        self.now = 0.0
        self.home_state = {"status": 200, "title": "H&M", "blocked": False}
        if with_fresh:
            self.fresh_session = self._fresh

    def clock(self):
        return self.now

    def listing(self, path, page):
        self.calls.append(("listing", path.rsplit("/", 1)[-1], page))
        self.now += self.step_s
        tag = path.rsplit("/", 1)[-1].split(".")[0]
        return [{"article": f"{tag}-{page:03d}-{i:03d}"} for i in range(self.per_page)], self.pages

    def product(self, article):
        k = len(self.product_calls)
        self.calls.append(("product", article))
        self.now += self.step_s
        r = self.outcome(k)
        if isinstance(r, Exception):
            raise r
        return {"sizes": 1} if r == "ok" else None

    def _fresh(self, log=print):
        self.calls.append(("fresh",))
        return {"status": 200, "title": "H&M", "blocked": False}

    @property
    def product_calls(self):
        return [c for c in self.calls if c[0] == "product"]


def e403(k=0):
    return HMBlocked(f"/tr_tr/productpage.{k}.html: {{'status': 403}}", 403)


LABELS = ["Underwear", "Dress", "Trousers"]   # 4 sections (ic-camasir, elbise, pantolon, jean)


def run_hm(hm, labels=LABELS, **kw):
    report = {"hm_found": {}}
    out = rnp.hm_candidates(list(labels), {}, {}, report, hm, clock=hm.clock, **kw)
    return out, report


# --- (a) every product read answers 403: at most 20 reads, 1 fresh session, hm_reads counts ----------

def test_a_all_403_stops_after_20_product_reads_with_hm_reads(setup):
    logs = setup
    hm = FakeHM(e403)
    out, report = run_hm(hm)
    assert len(hm.product_calls) == 20
    assert hm.calls.count(("fresh",)) == 1
    assert hm.calls[-1][0] == "product"                  # no listing or product call after the 20th read
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_reads"] == {"product_reads": 20, "failed": 20, "failed_403": 20, "session_resets": 1}
    assert report["hm_blocked_reads"] == 20
    assert not any(out.values())
    assert logs.count("  H&M: 10 reads in a row answered 403 - fresh session, cookies cleared") == 1
    assert sum("unreadable" in m and "{'status': 403}" in m for m in logs) == 20   # one line per read, as before


def test_a_products_found_before_the_block_are_kept(setup):
    hm = FakeHM(lambda k: "ok" if k < 3 else e403(k))
    out, report = run_hm(hm, labels=["Underwear"])
    assert len(out["Underwear"]) == 3
    assert report["hm_reads"] == {"product_reads": 23, "failed": 20, "failed_403": 20, "session_resets": 1}
    assert report["hm_stopped"]["reason"] == "blocked"


def test_a_hm_reads_without_a_block(setup, monkeypatch):
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 4 * 1.5)         # 6 offers wanted (x OVERSHOOT 1.5)
    hm = FakeHM(lambda k: "gone" if k == 1 else "ok")
    _out, report = run_hm(hm, labels=["Underwear"])
    assert report["hm_reads"] == {"product_reads": 7, "failed": 0, "failed_403": 0, "session_resets": 0}
    assert "hm_stopped" not in report


# --- (b) 9 x 403 then a good read: no fresh session, no stop -------------------------------------------

def test_b_a_good_read_every_10th_never_resets_or_stops(setup, monkeypatch):
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 20 * 1.5)        # 30 offers wanted: 30 good reads end it
    hm = FakeHM(lambda k: "ok" if k % 10 == 9 else e403(k))
    _out, report = run_hm(hm, labels=["Underwear"])
    assert "hm_stopped" not in report
    assert hm.calls.count(("fresh",)) == 0
    reads = report["hm_reads"]
    assert reads["session_resets"] == 0
    assert reads["failed_403"] == reads["failed"] == reads["product_reads"] - 30


# --- (c) other errors are failures, not 403s -------------------------------------------------------------

def test_c_non_403_errors_count_as_failed_only(setup, monkeypatch):
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 4 * 1.5)
    errors = [HMError("/x: {'status': 0, 'error': 'AbortError'}"), HMError("/x: {'status': 503}"),
              HMBlocked("/x: {'status': 429}", 429), RuntimeError("boom")]
    hm = FakeHM(lambda k: errors[k] if k < len(errors) else "ok")
    _out, report = run_hm(hm, labels=["Underwear"])
    assert report["hm_reads"]["failed"] == 4
    assert report["hm_reads"]["failed_403"] == 0
    assert report["hm_blocked_reads"] == 1               # the 429 is a block for task #367's stop rule
    assert "hm_stopped" not in report


# --- (d) an H&M object without fresh_session stops after the first 10 -----------------------------------

def test_d_home_already_blocked_stops_after_10_without_a_reset(setup):
    hm = FakeHM(e403)
    hm.home_state = {"status": 403, "title": "Access Denied", "blocked": True}   # open_home used its reset
    _out, report = run_hm(hm)
    assert len(hm.product_calls) == 10 and hm.calls.count(("fresh",)) == 0
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_reads"] == {"product_reads": 10, "failed": 10, "failed_403": 10, "session_resets": 0}


def test_d_without_fresh_session_no_reset_is_counted(setup):
    hm = FakeHM(e403, with_fresh=False)                 # an old-style H&M object: nothing to call
    _out, report = run_hm(hm)
    assert len(hm.product_calls) == 20                  # task #367's rule: the second 10 stop it
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_reads"]["session_resets"] == 0


# --- (e) task #369's deadline: no read once it has passed, hm_reads still there --------------------------

def test_e_deadline_passed_reads_nothing_and_counts_zero(setup):
    hm = FakeHM()
    hm.now = 100.0
    out, report = run_hm(hm, deadline=100.0)
    assert hm.calls == []
    assert report["hm_stopped"]["reason"] == "run_time_limit"
    assert report["hm_reads"] == {"product_reads": 0, "failed": 0, "failed_403": 0, "session_resets": 0}
    assert not any(out.values())


def test_e_deadline_mid_read_keeps_the_counts(setup):
    hm = FakeHM(step_s=10)
    _out, report = run_hm(hm, labels=["Underwear"], deadline=100.0)
    assert report["hm_stopped"]["reason"] == "run_time_limit"
    assert report["hm_reads"]["product_reads"] == 9           # 1 listing + 9 products = 100 s
    assert report["hm_reads"]["failed"] == 0


def test_no_labels_no_hm_reads_key():
    report = {"hm_found": {}}
    assert rnp.hm_candidates([], {}, {}, report, FakeHM()) == {}
    assert "hm_reads" not in report


# --- task #372's renewals count as session resets ---------------------------------------------------------

class RenewingHM(FakeHM):
    """A stand-in that, like hm_site.HMBrowser (task #372), counts its own new H&M sessions in `renewals`:
    one before every product read that answers 403."""

    def __init__(self, outcome, renewals=0, **kw):
        super().__init__(outcome, **kw)
        self.renewals = renewals

    def product(self, article):
        if isinstance(self.outcome(len(self.product_calls)), HMBlocked):
            self.renewals += 1
        return super().product(article)


def test_renewals_during_the_reads_count_as_session_resets(setup):
    hm = RenewingHM(e403, renewals=2)                    # 2 renewals before the reads: not counted
    _out, report = run_hm(hm)
    assert len(hm.product_calls) == 20 and hm.renewals == 22
    assert report["hm_reads"] == {"product_reads": 20, "failed": 20, "failed_403": 20, "session_resets": 21}


@pytest.mark.parametrize("renewals", [True, None, "3", 2.0])
def test_renewals_that_are_not_an_int_count_zero(setup, renewals):
    hm = FakeHM(e403)
    hm.renewals = renewals
    _out, report = run_hm(hm)
    assert report["hm_reads"]["session_resets"] == 1      # the #367 fresh session only


def test_hm_renewals_helper():
    assert rnp.hm_renewals(types.SimpleNamespace(renewals=4)) == 4
    assert rnp.hm_renewals(types.SimpleNamespace(renewals=False), 7) == 7
    assert rnp.hm_renewals(object()) == 0
    assert rnp.hm_renewals(object(), 5) == 5


# --- run(): the real hm_candidates on an all-403 H&M, then the dry-run Done line ----------------------

class FakeBrowser:
    def __init__(self, hm):
        self.hm = hm

    def __enter__(self):
        return self.hm

    def __exit__(self, *exc):
        return False


def test_run_all_403_records_hm_reads_and_the_dry_run_done_line(setup, monkeypatch, capsys):
    remaining = {"total": 50, "plan_total": 50, "created_before": 0, "quota_left": 100, "per_category": {}}
    want = {("M&S", "Underwear"): 25, ("H&M", "Underwear"): 25}
    monkeypatch.setattr(rnp, "targets_for_today", lambda t, n, o=None: (remaining, want, set()))
    ms = {"Underwear": [{"url": "https://ms/1", "name": "x", "rows": []}]}
    monkeypatch.setattr(rnp, "ms_candidates", lambda *a: ms)
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: True)
    hm = FakeHM(e403)
    monkeypatch.setattr(rnp, "hm_candidates",
                        lambda labels, want, remaining, report, h, _real=rnp.hm_candidates, **kw:
                        _real(labels, want, remaining, report, h, clock=hm.clock))
    monkeypatch.setattr(hm_site, "HMBrowser", lambda **_kw: FakeBrowser(hm))
    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)

    def pick(ms_found, hm_found, want, open_brands, remaining, dry_run, report):
        report["reserve"] = {"planned": 0, "built": 0, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [], []
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    assert rnp.main(["--dry-run", "--date", "2026-12-11"]) == 0
    # owner 2026-12-16, the slow read (SlowHM): a 403 ends its group, the next group starts after a rest in a
    # new browser; 3 blocked groups in a row end the H&M part -- 3 blocked requests instead of 20
    assert len(hm.product_calls) == 3 and hm.calls.count(("fresh",)) == 0
    with open(rnp.DRYRUN_FILE, encoding="utf-8") as f:
        rep = json.load(f)
    assert rep["hm_reads"] == {"product_reads": 3, "failed": 3, "failed_403": 3, "session_resets": 2}
    assert "hm_stopped" not in rep and rep["hm_blocked"].startswith("H&M answered 403 in 3 groups in a row")
    assert rep["hm_slow"] == {"groups": 3, "product_pages": 3}
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last == ("Done (dry run). New products 2026-12-11: dry_run_ok, created 0 offer(s), not imported 0; "
                    "H&M stopped early (blocked: H&M answered 403).")
    assert not re.match(_done_pattern(), last)               # a dry run doesn't count for the check


# --- (i) main(): the Done line -------------------------------------------------------------------------

NOW = time.time()


@pytest.fixture
def job(monkeypatch):
    """main() with a fake run (same style as test_run_new_products_lock.py)."""
    box = {"report": {"date": "2026-12-11", "dry_run": False, "state": "completed",
                      "started_at": "2026-12-11T03:00:00", "created": {"M&S/Pajama": 40, "H&M/Dress": 2},
                      "failed": {"MS-1": {}}},
           "texts": []}

    def fake_run(dry_run=False, today=None, test_products=None, test_offers=None):
        if isinstance(box["report"], Exception):
            raise box["report"]
        return dict(box["report"], dry_run=dry_run)

    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(rnp, "run", fake_run)
    monkeypatch.setattr(rnp, "telegram", lambda text: box["texts"].append(text))
    monkeypatch.setattr(hm_chrome_lock, "last_boot_ts", lambda: NOW - 3600)
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: True)
    return box


BLOCKED = {"reason": "blocked", "blocked_reads": 20, "sections_not_read": 7, "at": "04:10:00"}
RUN_LIMIT = {"reason": "run_time_limit", "blocked_reads": 0, "sections_not_read": 3, "at": "05:30:00"}
PART_LIMIT = {"reason": "time_limit", "blocked_reads": 0, "sections_not_read": 2, "at": "04:30:00"}
DONE = "Done. New products 2026-12-11: completed, created 42 offer(s), not imported 1"


def _last(capsys):
    return capsys.readouterr().out.strip().splitlines()[-1]


def test_i_done_line_matches_the_health_check(job, capsys):
    assert rnp.main([]) == 0
    out = capsys.readouterr().out
    pattern = _done_pattern()
    assert pattern == "^Done\\."
    last = out.strip().splitlines()[-1]
    assert last == DONE + "."
    assert last.startswith("Done. New products")
    assert re.match(pattern, last)
    assert len(re.findall(pattern, out, re.M)) == 1


def test_i_done_line_3_offers_matches_the_check_pattern(job, capsys):
    job["report"] = {"date": "2026-12-11", "dry_run": False, "state": "completed",
                     "started_at": "2026-12-11T03:00:00", "created": {"M&S/Underwear": 3}, "failed": {}}
    assert rnp.main([]) == 0
    out = capsys.readouterr().out
    last = out.strip().splitlines()[-1]
    assert last.startswith("Done. New products 2026-12-11: completed, created 3 offer(s), not imported 0")
    assert re.match(_done_pattern(), last)
    assert re.findall(_done_pattern(), out, re.M) == ["Done."]


def test_i_done_line_blocked(job, capsys):
    job["report"] = dict(job["report"], hm_stopped=BLOCKED)
    assert rnp.main([]) == 0
    assert _last(capsys) == DONE + "; H&M stopped early (blocked: H&M answered 403)."


def test_i_done_line_product_pages_blocked(job, capsys):
    """Task #372's stop (hm_site: 3 products in a row still 403) sets hm_blocked, not hm_stopped."""
    job["report"] = dict(job["report"], hm_blocked=rnp.HM_PRODUCT_PAGES_BLOCKED, hm_blocked_reads=3)
    assert rnp.main([]) == 0
    assert _last(capsys) == DONE + "; H&M stopped early (blocked: H&M answered 403)."


def test_i_done_line_hm_stopped_and_hm_blocked_one_note(job, capsys):
    job["report"] = dict(job["report"], hm_stopped=RUN_LIMIT, hm_blocked=rnp.HM_PRODUCT_PAGES_BLOCKED)
    assert rnp.main([]) == 0
    last = _last(capsys)
    assert last == DONE + "; H&M stopped early (time limit)."
    assert last.count("H&M stopped early") == 1


def test_i_done_line_run_time_limit(job, capsys):
    """Task #369's stop (2h30m after the run started) reads as a time limit, not as its key."""
    job["report"] = dict(job["report"], hm_stopped=RUN_LIMIT)
    assert rnp.main([]) == 0
    last = _last(capsys)
    assert last == DONE + "; H&M stopped early (time limit)."
    assert "run_time_limit" not in last


def test_i_done_line_part_time_limit(job, capsys):
    job["report"] = dict(job["report"], hm_stopped=PART_LIMIT)
    assert rnp.main([]) == 0
    assert _last(capsys) == DONE + "; H&M stopped early (time limit)."


def test_i_done_line_hm_skipped(job, capsys):
    job["report"] = dict(job["report"], hm_error="ChromeBusy: H&M Chrome still in use\nby x" + "y" * 300)
    assert rnp.main([]) == 0
    last = _last(capsys)
    assert last.startswith(DONE + "; H&M skipped (ChromeBusy: H&M Chrome still in use by xyy")
    assert last.endswith(").") and len(last) < 260


def test_i_hm_stop_reasons_cover_every_reason():
    assert set(rnp.HM_STOP_REASONS) == {"blocked", "time_limit", "run_time_limit"}


def test_i_nothing_planned_still_done(job, capsys):
    job["report"] = {"date": "2026-12-11", "state": "nothing_planned", "created": {}, "failed": {}}
    assert rnp.main([]) == 0
    assert _last(capsys) == "Done. New products 2026-12-11: nothing_planned, created 0 offer(s), not imported 0."
    assert job["texts"] == []


def test_i_failed_run_prints_no_done_line(job, capsys):
    job["report"] = RuntimeError("Ozon down")
    assert rnp.main([]) == 1
    out = capsys.readouterr().out
    assert "FAILED: RuntimeError: Ozon down" in out
    assert not re.search(_done_pattern(), out, re.M)
    assert "Done" not in out


def test_i_lock_held_prints_no_done_line(job, capsys):
    with open(rnp.LOCK_FILE, "w") as f:
        f.write("4321")
    assert rnp.main([]) == 3
    assert not re.search(_done_pattern(), capsys.readouterr().out, re.M)


def test_i_dry_run_done_line_does_not_match(job, capsys):
    assert rnp.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    last = out.strip().splitlines()[-1]
    assert last == "Done (dry run). New products 2026-12-11: completed, created 42 offer(s), not imported 1."
    assert not re.search(_done_pattern(), out, re.M)


@pytest.mark.parametrize("report", [{}, {"created": {"x": "y"}, "failed": None}, {"created": 5},
                                    {"hm_stopped": {"reason": ["odd"]}}])
def test_i_done_line_never_raises(report):
    assert rnp.done_line(report).startswith("Done. New products ")
    assert rnp.done_line(report, dry_run=True).startswith("Done (dry run). New products ")


def test_i_history_line_gains_hm_reads(job):
    reads = {"product_reads": 20, "failed": 20, "failed_403": 20, "session_resets": 1}
    job["report"] = dict(job["report"], hm_stopped=BLOCKED, hm_blocked_reads=20, hm_reads=reads)
    assert rnp.main([]) == 0
    with open(rnp.HISTORY_FILE, encoding="utf-8") as f:
        line = json.loads(f.read().strip().splitlines()[-1])
    assert line["hm_stopped"] == BLOCKED and line["hm_reads"] == reads and line["hm_blocked_reads"] == 20
    for key in ("date", "state", "created", "failed", "finished_at"):
        assert key in line


# --- (j) Telegram: #367's and #369's lines reach the message ------------------------------------------------

def test_j_telegram_blocked_line(job):
    job["report"] = dict(job["report"], hm_stopped=BLOCKED)
    assert rnp.main([]) == 0
    assert "H&M stopped early: H&M answered 403 (20 read(s)) - 7 section(s) not read" in job["texts"][-1].splitlines()


def test_j_telegram_run_time_limit_line(job):
    job["report"] = dict(job["report"], hm_stopped=RUN_LIMIT)
    assert rnp.main([]) == 0
    assert ("H&M stopped early: the run reached 4h20m (task limit 7h50m) - 3 section(s) not read"
            in job["texts"][-1].splitlines())
    assert job["texts"][-1].count("H&M stopped early") == 1


def test_j_telegram_without_a_stop_has_no_such_line(job):
    assert rnp.main([]) == 0
    assert "H&M stopped early" not in job["texts"][-1]
    assert "H&M stopped" not in job["texts"][-1]


def _stopped_lines(text):
    return [ln for ln in text.splitlines() if ln.startswith("H&M stopped")]


def test_j_telegram_product_pages_blocked_line(job):
    """Task #372's stop: the owner's check looks for a line starting "H&M stopped early"."""
    job["report"] = dict(job["report"], hm_blocked=rnp.HM_PRODUCT_PAGES_BLOCKED, hm_blocked_reads=3)
    assert rnp.main([]) == 0
    assert _stopped_lines(job["texts"][-1]) == [
        "H&M stopped early: H&M product pages answered 403 even after a new session - H&M part stopped"]
    assert ("\nH&M stopped early: H&M product pages answered 403 even after a new session - H&M part stopped"
            in job["texts"][-1])


@pytest.mark.parametrize("stopped, line", [
    (BLOCKED, "H&M stopped early: H&M answered 403 (20 read(s)) - 7 section(s) not read"),
    (RUN_LIMIT, "H&M stopped early: the run reached 4h20m (task limit 7h50m) - 3 section(s) not read"),
    (PART_LIMIT, "H&M stopped early: 240 min limit - 2 section(s) not read"),
])
def test_j_telegram_hm_stopped_and_hm_blocked_one_line(job, stopped, line):
    job["report"] = dict(job["report"], hm_stopped=stopped, hm_blocked=rnp.HM_PRODUCT_PAGES_BLOCKED)
    assert rnp.main([]) == 0
    assert _stopped_lines(job["texts"][-1]) == [line]
    assert rnp.HM_PRODUCT_PAGES_BLOCKED not in job["texts"][-1]


@pytest.mark.parametrize("stopped", [BLOCKED, RUN_LIMIT, PART_LIMIT])
def test_j_telegram_every_stop_starts_hm_stopped_early(job, stopped):
    job["report"] = dict(job["report"], hm_stopped=stopped)
    assert rnp.main([]) == 0
    lines = _stopped_lines(job["texts"][-1])
    assert len(lines) == 1 and lines[0].startswith("H&M stopped early: ")


# --- what stays as it was ------------------------------------------------------------------------------

def test_health_check_and_bat_unchanged():
    checks = _checks()
    assert checks["log-new-products"]["must_match"] == ["^Done\\.", "Finished with exit code 0\\s*$"]
    assert checks["log-new-products"]["glob"] == "new_products_daily_{date}.log"
    assert checks["job-new-products"]["task"] == "OzonSales_DailyNewProducts"
    bat = (ROOT / "run_new_products.bat").read_text(encoding="utf-8")
    assert "run_new_products.py" in bat
