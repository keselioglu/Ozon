"""Task #369: the new-products job finishes inside its 4 h Task Scheduler limit.

2026-12-09/10: H&M's listing pages read fine but every product page answered 403 (~18 s each with the old
retries); the H&M part ran 7-10 h and at 07:00 Task Scheduler ended the 03:00 job at its PT4H limit
(result 0x41306). Task #367 (on main) already stops the H&M part on a block (10 blocked reads -> one fresh
session -> 10 more -> stop) and after 60 min of H&M reading. On top of that (#369):
  - all H&M reading ends HM_READ_UNTIL_S (2h30m) after the RUN started (hm_stopped reason
    "run_time_limit"); past it when the H&M part would start, H&M is skipped;
  - the H&M Chrome port wait and the H&M Chrome lock wait are bounded by the time left;
  - a blocked product page is counted as "product page blocked (403/429)", not "product page gone";
  - one Telegram line for the run_time_limit stop; the run ends as usual (exit 0).

Offline only: fake H&M objects, fake clocks, no Chrome, no network, no real sleeps.
"""
import inspect
import json
import os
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

RUN_LIMIT_LINE = "  H&M: stopping the H&M read, the run is 2h30m old (task time limit 4h); {k} section(s) not read"
SKIP_LINE = "H&M skipped: the run is already 2h30m old (task time limit 4h)"
BLOCKED_KEY = "product page blocked (403/429)"


class FakeHM:
    """H&M stand-in (like tests/test_run_new_products_hm_block.py). Reads are numbered in call order
    (0-based); answer(k, what) -> None (read fine), "403" (HMBlocked), "abort" (plain HMError), "gone"
    (product page 404 -> None). Every read moves the fake clock on by step_s."""

    def __init__(self, answer=lambda k, what: None, pages=3, hits=36, step_s=0):
        self.answer, self.pages, self.hits, self.step_s = answer, pages, hits, step_s
        self.now = 0.0
        self.reads = []
        self.fresh_calls = []
        self.home_state = {"status": 200, "title": "H&M", "blocked": False}
        self.sections = {}

    def clock(self):
        return self.now

    def _read(self, what):
        k = len(self.reads)
        self.reads.append(what)
        self.now += self.step_s
        a = self.answer(k, what)
        if a == "403":
            raise HMBlocked(f"{what[1]}: {{'status': 403}}", 403)
        if a == "abort":
            raise HMError(f"{what[1]}: {{'status': 0, 'error': 'AbortError'}}")
        return a

    def listing(self, path, page):
        self._read(("listing", path, page))
        sec = self.sections.setdefault(path, len(self.sections) + 10)
        return [{"article": f"{sec:02d}{page:03d}{i:05d}"} for i in range(self.hits)], self.pages

    def product(self, article):
        if self._read(("product", article)) == "gone":
            return None
        return {"sizes": 1}

    def fresh_session(self, log=print):
        self.fresh_calls.append(len(self.reads))
        return {"status": 200, "title": "H&M", "blocked": False}


@pytest.fixture
def logs(monkeypatch):
    monkeypatch.setitem(sys.modules, "hm_inventory", types.SimpleNamespace(live_hm_articles=lambda: set()))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"], "type_id": TYPE_ID_PANTIES,
                                                                 "price_try": 100})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: None)
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1])
    monkeypatch.setattr(rnp, "needed", lambda *a: 1000)     # never covered: only a stop ends the read
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    out = []
    monkeypatch.setattr(rnp, "log", lambda msg="": out.append(msg))
    return out


def run_hm(hm, labels=("Underwear",), deadline=None):
    report = {"hm_found": {}}
    out = rnp.hm_candidates(list(labels), {}, {}, report, hm, clock=hm.clock, deadline=deadline)
    return out, report


# --- constants and helpers ------------------------------------------------------------------------

def test_constants_and_signature():
    assert rnp.HM_READ_UNTIL_S == 9000
    assert rnp.hm_limit_text() == "2h30m"
    assert rnp.hm_limit_text(3600 + 5 * 60) == "1h05m"
    assert inspect.signature(rnp.hm_candidates).parameters["deadline"].default is None
    assert inspect.signature(rnp.HMBlockStop).parameters["deadline"].default is None
    # the #367 limits stay as they are
    assert rnp.HM_BLOCK_STREAK == 10 and rnp.HM_PART_MAX_MINUTES == 60


def test_hm_sections_in_label_order_each_once(monkeypatch):
    # 2026-12-14 (owner): every category reads the women's all-products section, once
    assert rnp.hm_sections(["Top", "T-Shirt", "Jacket"]) == ["/tr_tr/kadin/urune-gore-satin-al/view-all.html"]
    assert rnp.hm_sections(sorted(rnp.HM_SECTIONS_FOR)) == [rnp.HM_ALL_PRODUCTS_PATH]
    assert rnp.hm_sections([]) == [] and rnp.hm_sections(["Nope"]) == []
    # several sections: label order, each once
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Top", ["ust"])
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "T-Shirt", ["ust"])
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Jacket", ["ceket-kaban", "blazer-yelek"])
    assert rnp.hm_sections(["Top", "T-Shirt", "Jacket"]) == [
        "/tr_tr/kadin/urune-gore-satin-al/ust.html",
        "/tr_tr/kadin/urune-gore-satin-al/ceket-kaban.html",
        "/tr_tr/kadin/urune-gore-satin-al/blazer-yelek.html"]


# --- hm_candidates: the run's 2h30m mark ----------------------------------------------------------

def test_deadline_mid_section_stops_and_keeps_what_was_found(logs):
    hm = FakeHM(step_s=100)
    out, report = run_hm(hm, deadline=1000)
    # time is checked before each read: read k starts at 100*k s, so read 10 (at 1000 s) never happens
    assert len(hm.reads) == 10
    assert hm.reads[0][0] == "listing" and {r[0] for r in hm.reads[1:]} == {"product"}
    assert len(out["Underwear"]) == 9                       # found before the mark: kept
    assert report["hm_found"]["Underwear"] == {"products": 9, "offers_est": 9}
    st = report["hm_stopped"]
    assert st["reason"] == "run_time_limit" and st["blocked_reads"] == 0 and st["sections_not_read"] == 1
    assert isinstance(st["at"], str) and len(st["at"]) == 8
    assert report["hm_blocked_reads"] == 0
    assert RUN_LIMIT_LINE.format(k=1) in logs
    assert logs[-1] == "  H&M Underwear: 9 product(s) (~9 offer(s))"


def test_deadline_already_passed_reads_nothing(logs):
    labels = sorted(rnp.HM_SECTIONS_FOR)
    hm = FakeHM()
    out, report = run_hm(hm, labels, deadline=0)
    assert hm.reads == []
    assert report["hm_stopped"]["reason"] == "run_time_limit"
    assert report["hm_stopped"]["sections_not_read"] == len(rnp.hm_sections(labels))
    assert RUN_LIMIT_LINE.format(k=len(rnp.hm_sections(labels))) in logs
    assert all(out[lbl] == [] for lbl in labels)


def test_deadline_between_sections_leaves_the_rest_unread(logs, monkeypatch):
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Underwear", ["s0", "s1", "s2", "s3"])
    hm = FakeHM(pages=1, hits=1, step_s=50)                  # 2 reads per section, 50 s each
    _out, report = run_hm(hm, deadline=200)
    assert len(hm.reads) == 4                                # sections s0, s1; s2 / s3 never started
    assert report["hm_stopped"]["reason"] == "run_time_limit"
    assert report["hm_stopped"]["sections_not_read"] == 2
    assert not any("s2.html: read up to page" in m for m in logs)


def test_the_sixty_minute_cap_still_applies_before_the_run_mark(logs):
    hm = FakeHM(step_s=70)
    _out, report = run_hm(hm, deadline=10 ** 6)
    assert report["hm_stopped"]["reason"] == "time_limit"   # task #367's cap, unchanged
    assert len(hm.reads) == 52


def test_run_mark_before_the_sixty_minute_cap_wins(logs):
    hm = FakeHM(step_s=70)
    _out, report = run_hm(hm, deadline=1400)
    assert report["hm_stopped"]["reason"] == "run_time_limit"
    assert len(hm.reads) == 20


def test_no_deadline_reads_everything(logs):
    hm = FakeHM(step_s=10)
    out, report = run_hm(hm, deadline=None)
    assert "hm_stopped" not in report
    assert len(out["Underwear"]) == 3 * 36


# --- the 2026-12-09/10 pattern: listing pages fine, every product page 403 -----------------------------

def test_listing_fine_product_pages_403_stops_after_20_product_reads(logs):
    hm = FakeHM(lambda k, what: "403" if what[0] == "product" else None)
    out, report = run_hm(hm, deadline=10 ** 6)
    products = [r for r in hm.reads if r[0] == "product"]
    assert len(products) == 20                               # 10, one fresh session, 10 more
    assert len(hm.fresh_calls) == 1
    assert hm.reads[-1][0] == "product"                      # no listing page read after the stop
    assert [r[0] for r in hm.reads].count("listing") == 1
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_skips"][BLOCKED_KEY] == 20
    assert "product page gone" not in report["hm_skips"]     # a refused page isn't a gone one
    assert out["Underwear"] == []


def test_gone_and_aborted_product_pages_still_count_as_gone(logs):
    hm = FakeHM(lambda k, what: {1: "gone", 2: "abort"}.get(k), pages=1, hits=4)
    out, report = run_hm(hm)
    assert report["hm_skips"]["product page gone"] == 2
    assert BLOCKED_KEY not in report["hm_skips"]
    assert len(out["Underwear"]) == 2


# --- run() / main(): skip, bounded waits, exit 0 ---------------------------------------------------------

def _entry(art, n=2):
    return ("M&S", "Underwear", [{"offer_id": f"MS-{art}-{i}", "type_id": TYPE_ID_PANTIES, "price": "1",
                                  "name": "x", "_stock": 3} for i in range(n)], f"https://m/{art}")


@pytest.fixture
def job(monkeypatch):
    """A whole real run (main([])) with every outside call stubbed. rec["ahead"] = seconds the run sees
    its clock past the real one (rnp.time.time / monotonic); a stub may move it on."""
    rec = {"telegram": [], "hm_found_arg": None, "port_waits": [], "browsers": [], "deadline_left": [],
           "ahead": 0.0, "port_takes": 0.0}
    remaining = {"total": 4, "plan_total": 4, "created_before": 0, "quota_left": 100, "per_category": {}}
    want = {("M&S", "Underwear"): 2, ("H&M", "Underwear"): 2}
    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(rnp, "targets_for_today", lambda t, n, o=None: (remaining, want, set()))
    monkeypatch.setattr(rnp, "ms_candidates", lambda *a: {"Underwear": [{"url": "https://m/T1", "rows": []}]})

    def pick(ms_found, hm_found, *a):
        rec["hm_found_arg"] = hm_found
        a[-1]["reserve"] = {"planned": 0, "built": 0, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [_entry("T1000001")], []
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    monkeypatch.setattr(rnp, "save_ms_rows", lambda p: None)
    monkeypatch.setattr(rnp, "log_new_items", lambda its, t: None)
    sent = []
    monkeypatch.setattr(rnp, "upload", lambda its: sent.append([i["offer_id"] for i in its]) or ["t"])
    monkeypatch.setattr(rnp, "wait_for_import", lambda tids: ({o: "imported" for o in sent[-1]}, {}))
    monkeypatch.setitem(sys.modules, "update_stocks", types.SimpleNamespace(push_stock_updates_for=lambda u: None))
    monkeypatch.setattr(rnp, "rejected_after_import", lambda ids: {})
    monkeypatch.setattr(rnp, "wait_for_prices", lambda ids: set(ids))
    monkeypatch.setattr(rnp, "telegram", lambda text: rec["telegram"].append(text))
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)
    real_time, real_mono = time.time, time.monotonic
    monkeypatch.setattr(rnp, "time", types.SimpleNamespace(
        time=lambda: real_time() + rec["ahead"], monotonic=lambda: real_mono() + rec["ahead"],
        sleep=lambda s: None))

    def port(max_wait_s=1800):
        rec["port_waits"].append(max_wait_s)
        rec["ahead"] += rec["port_takes"]
        return True
    monkeypatch.setattr(rnp, "wait_for_hm_port", port)

    class Browser:
        def __init__(self, pause=hm_site.PAUSE, lock_wait_s=None):
            rec["browsers"].append(lock_wait_s)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False
    monkeypatch.setattr(hm_site, "HMBrowser", Browser)

    def cands(labels, want, remaining, report, hm, clock=time.monotonic, deadline=None):
        rec["deadline_left"].append(deadline - rnp.time.monotonic())
        report["hm_found"]["Underwear"] = {"products": 3, "offers_est": 3}
        report["hm_blocked_reads"] = 20
        report["hm_stopped"] = {"reason": "blocked", "blocked_reads": 20, "sections_not_read": 1, "at": "04:10:00"}
        return {}
    monkeypatch.setattr(rnp, "hm_candidates", cands)
    return rec


def history():
    with open(rnp.HISTORY_FILE, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


OLD_KEYS = {"date", "dry_run", "started_at", "state", "ms_found", "hm_found", "created", "failed", "plan",
            "finished_at", "selected", "reserve"}


def test_run_skips_hm_past_the_mark_and_exits_0(job, capsys):
    job["ahead"] = 3 * 3600                       # the M&S part took 3 h
    assert rnp.main([]) == 0
    assert job["port_waits"] == [] and job["browsers"] == [] and job["deadline_left"] == []
    assert job["hm_found_arg"] == {}
    line = history()[-1]
    assert OLD_KEYS <= set(line)
    assert line["state"] == "completed" and line["created"] == {"M&S/Underwear": 2}
    assert "hm_error" not in line
    st = line["hm_stopped"]
    assert st["reason"] == "run_time_limit" and st["blocked_reads"] == 0
    assert st["sections_not_read"] == len(rnp.hm_sections(["Underwear"]))
    assert SKIP_LINE in capsys.readouterr().out
    text = job["telegram"][0]
    assert "\nH&M stopped early: the run reached 2h30m (task limit 4h) - 1 section(s) not read" in text
    with open(rnp.STATUS_FILE, encoding="utf-8") as f:
        assert json.load(f)["hm_stopped"]["reason"] == "run_time_limit"
    assert not os.path.exists(rnp.LOCK_FILE)


def test_run_bounds_the_port_and_lock_waits_by_the_time_left(job):
    job["ahead"] = 7800                           # 2h10m old: 20 min left for H&M
    assert rnp.main([]) == 0
    assert len(job["port_waits"]) == 1 and 1190 <= job["port_waits"][0] <= 1200
    assert len(job["browsers"]) == 1 and 1190 <= job["browsers"][0] <= 1200
    assert 1190 <= job["deadline_left"][0] <= 1200


def test_run_normal_waits_and_mark(job):
    assert rnp.main([]) == 0
    assert job["port_waits"] == [1800]
    assert job["browsers"] == [hm_chrome_lock.WAIT_S]
    assert rnp.HM_READ_UNTIL_S - 10 <= job["deadline_left"][0] <= rnp.HM_READ_UNTIL_S
    line = history()[-1]
    assert line["state"] == "completed" and line["hm_stopped"]["reason"] == "blocked"
    text = job["telegram"][0]
    assert "\nH&M stopped early: H&M answered 403 (20 read(s)) - 1 section(s) not read" in text
    assert text.count("H&M stopped early") == 1


def test_lock_wait_never_below_60_s(job):
    job["ahead"] = rnp.HM_READ_UNTIL_S - 10      # 10 s left
    assert rnp.main([]) == 0
    assert job["browsers"] == [60]


def test_port_wait_that_uses_up_the_time_skips_hm(job, capsys):
    job["ahead"] = rnp.HM_READ_UNTIL_S - 600     # 10 min left ...
    job["port_takes"] = 900                       # ... and the port wait takes 15
    assert rnp.main([]) == 0
    assert len(job["port_waits"]) == 1 and 590 <= job["port_waits"][0] <= 600
    assert job["browsers"] == [] and job["deadline_left"] == []
    line = history()[-1]
    assert line["hm_stopped"]["reason"] == "run_time_limit" and line["state"] == "completed"
    assert SKIP_LINE in capsys.readouterr().out


def test_busy_port_is_still_an_hm_error_with_its_wait_in_the_message(job, monkeypatch):
    job["ahead"] = 7800
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: False)
    assert rnp.main([]) == 0
    line = history()[-1]
    assert line["hm_error"].startswith("RuntimeError: H&M Chrome port still busy after 20 min")
    assert "hm_stopped" not in line and line["state"] == "completed"


def test_busy_port_message_unchanged_on_a_normal_run(job, monkeypatch):
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: False)
    assert rnp.main([]) == 0
    assert history()[-1]["hm_error"] == "RuntimeError: H&M Chrome port still busy after 30 min"


# --- Telegram text ----------------------------------------------------------------------------------

def test_hm_stopped_text_run_time_limit():
    st = {"reason": "run_time_limit", "blocked_reads": 0, "sections_not_read": 12, "at": "05:30:00"}
    assert rnp.hm_stopped_text(st) == "\nH&M stopped early: the run reached 2h30m (task limit 4h) - 12 section(s) not read"
    # #367's lines are unchanged
    assert rnp.hm_stopped_text({"reason": "time_limit", "sections_not_read": 2}) == \
        "\nH&M stopped early: 60 min limit - 2 section(s) not read"


# --- hm_site.HMBrowser(lock_wait_s=...) -----------------------------------------------------------------

@pytest.fixture
def browser_env(monkeypatch, tmp_path):
    rec = {"acquire": [], "released": 0}

    class Browser:
        contexts = [types.SimpleNamespace(pages=["PAGE"])]

        def close(self):
            pass

    class PW:
        chromium = types.SimpleNamespace(connect_over_cdp=lambda url: Browser())

        def stop(self):
            pass

    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = lambda: types.SimpleNamespace(start=lambda: PW())
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    monkeypatch.setattr(hm_site.subprocess, "Popen", lambda *a, **k: types.SimpleNamespace(terminate=lambda: None))
    monkeypatch.setattr(hm_site.urllib.request, "urlopen", lambda *a, **k: types.SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(hm_site, "PROFILE", tmp_path / "hm_chrome_profile")
    monkeypatch.setattr(hm_site, "open_home", lambda page, log=print: {"status": 200, "title": "H&M",
                                                                       "blocked": False})
    monkeypatch.setattr(hm_chrome_lock, "acquire", lambda name, **k: rec["acquire"].append((name, k)))
    monkeypatch.setattr(hm_chrome_lock, "release", lambda *a, **k: rec.__setitem__("released", rec["released"] + 1))
    return rec


def test_lock_wait_is_passed_to_the_lock(browser_env):
    with hm_site.HMBrowser(lock_wait_s=1200) as hm:
        assert hm.home_state == {"status": 200, "title": "H&M", "blocked": False}
    assert browser_env["acquire"] == [("hm_site.HMBrowser", {"wait_s": 1200})]
    assert browser_env["released"] == 1


def test_default_lock_wait_is_unchanged(browser_env):
    with hm_site.HMBrowser():
        pass
    assert browser_env["acquire"] == [("hm_site.HMBrowser", {"wait_s": hm_chrome_lock.WAIT_S})]
    assert hm_site.HMBrowser().lock_wait_s is None
