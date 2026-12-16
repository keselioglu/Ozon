"""Task #367: the new-products job stops reading H&M when H&M blocks it.

2026-12-09 14:54-00:11 the H&M part of run_new_products.py logged 1,817 products answered 403 (three
requests each: hm_site._next retried every 403), 2026-12-10 from 04:07 another 1,397; the 02:00 H&M stock
job then got blocked, aborted, and the Overview showed H&M stock and price 0. Now:
  - hm_site.HMBrowser._next raises HMBlocked (an HMError) after ONE request for 403/429;
  - hm_candidates: 10 blocked reads in a row -> one fresh session; 10 more -> stop the H&M part;
    open_home() already used its fresh session (home_state blocked) or the new session's home page is
    still blocked -> stop after the first 10; and a 60-minute cap on the H&M part.
Offline only: fake H&M objects, fake clock, no real sleep, no playwright or Chrome.
"""
import json
import sys
import time
import types

import pytest

import hm_catalog
import hm_site
import run_new_products as rnp
from hm_site import HMBlocked, HMError
from ozon_mapping import TYPE_ID_PANTIES

BLOCKED_403 = "{'status': 403}"


class FakeHM:
    """H&M stand-in. Every read (listing page or product page) is numbered in call order (0-based);
    answer(k, what) -> None (read fine), "403" / "429" (HMBlocked), "abort" (plain HMError).
    Listing pages: `pages` pages of `hits` products each; article ids are unique per section/page/hit."""

    def __init__(self, answer=lambda k, what: None, pages=3, hits=36, home_state=None, fresh_state=None,
                 now=None, step_s=0):
        self.answer, self.pages, self.hits = answer, pages, hits
        self.reads = []
        self.fresh_calls = []          # number of reads made when fresh_session() was called
        self.home_state = home_state
        self.fresh_state = fresh_state if fresh_state is not None else {"status": 200, "title": "H&M",
                                                                         "blocked": False}
        self.now = 0.0 if now is None else now
        self.step_s = step_s           # fake clock seconds per read
        self.sections = {}

    def clock(self):
        return self.now

    def _read(self, what):
        k = len(self.reads)
        self.reads.append(what)
        self.now += self.step_s
        a = self.answer(k, what)
        if a in ("403", "429"):
            raise HMBlocked(f"{what[1]}: {{'status': {a}}}", int(a))
        if a == "abort":
            raise HMError(f"{what[1]}: {{'status': 0, 'error': 'Error: Page.evaluate: AbortError'}}")

    def listing(self, path, page):
        self._read(("listing", path, page))
        sec = self.sections.setdefault(path, len(self.sections) + 10)
        return [{"article": f"{sec:02d}{page:03d}{i:05d}"} for i in range(self.hits)], self.pages

    def product(self, article):
        self._read(("product", article))
        return {"sizes": 1}

    def fresh_session(self, log=print):
        self.fresh_calls.append(len(self.reads))
        return dict(self.fresh_state)

    @property
    def product_reads(self):
        return [r for r in self.reads if r[0] == "product"]


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setitem(sys.modules, "hm_inventory", types.SimpleNamespace(live_hm_articles=lambda: set()))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"], "type_id": TYPE_ID_PANTIES,
                                                                 "price_try": 100})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: None)
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1])
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 1000 * 1.5)     # never covered: only the stop rule ends the read
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    logs = []
    monkeypatch.setattr(rnp, "log", lambda msg="": logs.append(msg))
    return logs


def many_sections(monkeypatch, n):
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Underwear", [f"sec{i:02d}" for i in range(n)])


def run_hm(hm, labels=("Underwear",)):
    report = {"hm_found": {}}
    out = rnp.hm_candidates(list(labels), {}, {}, report, hm, clock=hm.clock)
    return out, report


def blocked_from(first, status="403"):
    return lambda k, what: status if k >= first else None


FRESH_LINE = "  H&M: 10 reads in a row answered 403 - fresh session, cookies cleared"


def stop_line(n, k):
    return (f"  H&M: still answering 403 after a fresh session - stopping the H&M part ({n} read(s) answered "
            f"403, {k} section(s) not read)")


# --- the stop rule --------------------------------------------------------------------------------

def test_constants():
    assert rnp.HM_BLOCK_STREAK == 10
    assert rnp.HM_PART_MAX_MINUTES == 240       # 60 until the slow read (owner 2026-12-16)


def test_everything_403_after_a_few_good_reads_stops_after_20_blocked_reads(setup):
    logs = setup
    hm = FakeHM(blocked_from(5))                     # listing p1 + 4 products fine, then 403 everywhere
    out, report = run_hm(hm)
    blocked = len(hm.reads) - 5
    assert blocked == 20 and len(hm.reads) == 25     # 10, one fresh session, 10 more, then nothing
    assert hm.fresh_calls == [15]
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_stopped"]["blocked_reads"] == 20
    assert report["hm_stopped"]["sections_not_read"] == 1
    assert isinstance(report["hm_stopped"]["at"], str) and len(report["hm_stopped"]["at"]) == 8
    assert report["hm_blocked_reads"] == 20
    assert len(out["Underwear"]) == 4                # found before the block: kept
    assert report["hm_found"]["Underwear"] == {"products": 4, "offers_est": 4}
    assert FRESH_LINE in logs
    assert stop_line(20, 1) in logs
    assert logs.index(FRESH_LINE) < logs.index(stop_line(20, 1))
    # each blocked read keeps its own one-line log entry (the new-products-hm-flood check counts them)
    unreadable = [m for m in logs if "unreadable" in m]
    assert len(unreadable) == 20 and all("! H&M product" in m and BLOCKED_403 in m for m in unreadable)
    # summary lines as before, after the stop line
    assert logs[-1] == "  H&M Underwear: 4 product(s) (~4 offer(s))"


def test_every_read_403_with_many_sections_reads_at_most_20(setup, monkeypatch):
    logs = setup
    many_sections(monkeypatch, 30)
    hm = FakeHM(lambda k, what: "403")
    out, report = run_hm(hm)
    assert len(hm.reads) == 20 and all(r[0] == "listing" for r in hm.reads)   # listing 403s count too
    assert hm.fresh_calls == [10]
    assert report["hm_stopped"] == {"reason": "blocked", "blocked_reads": 20, "sections_not_read": 11,
                                    "at": report["hm_stopped"]["at"]}
    assert report["hm_skips"]["listing page unreadable"] == 20
    assert out["Underwear"] == []
    assert stop_line(20, 11) in logs
    assert sum(1 for m in logs if "page 1 unreadable" in m and BLOCKED_403 in m) == 20


def test_every_read_403_with_the_real_sections_never_passes_20(setup):
    labels = sorted({lbl for lbl in rnp.HM_SECTIONS_FOR})
    hm = FakeHM(lambda k, what: "403")
    _out, report = run_hm(hm, labels)
    assert len(hm.reads) <= 2 * rnp.HM_BLOCK_STREAK
    assert report["hm_blocked_reads"] == len(hm.reads)
    assert len(hm.fresh_calls) <= 1


def test_listing_and_product_403s_count_in_the_same_streak(setup, monkeypatch):
    many_sections(monkeypatch, 5)
    # section 0: listing fine, its first 9 products 403 -> then section 0 page 1 products go on (403)
    hm = FakeHM(lambda k, what: None if k == 0 else "403", pages=1, hits=3)
    _out, report = run_hm(hm)
    kinds = [r[0] for r in hm.reads[1:]]
    assert kinds[:3] == ["product"] * 3 and set(kinds[3:]) == {"listing"}
    assert report["hm_blocked_reads"] == 7                  # 3 products + 4 listing pages
    assert hm.fresh_calls == []                             # 7 < 10: no fresh session, no stop
    assert "hm_stopped" not in report


def test_home_page_already_blocked_no_extra_fresh_session_stops_after_10(setup):
    logs = setup
    hm = FakeHM(blocked_from(1), home_state={"status": 403, "title": "Access Denied", "blocked": True})
    _out, report = run_hm(hm)
    assert len(hm.reads) == 11 and hm.fresh_calls == []
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_stopped"]["blocked_reads"] == 10
    assert FRESH_LINE not in logs
    assert stop_line(10, 1) in logs


def test_home_page_fine_on_enter_gets_the_fresh_session(setup):
    hm = FakeHM(blocked_from(1), home_state={"status": 200, "title": "H&M", "blocked": False})
    run_hm(hm)
    assert hm.fresh_calls == [11]


def test_fresh_session_home_page_still_blocked_stops_right_after_the_first_10(setup):
    logs = setup
    hm = FakeHM(blocked_from(1), fresh_state={"status": 403, "title": "Access Denied", "blocked": True})
    _out, report = run_hm(hm)
    assert len(hm.reads) == 11 and hm.fresh_calls == [11]
    assert report["hm_stopped"]["reason"] == "blocked"
    assert report["hm_stopped"]["blocked_reads"] == 10
    assert FRESH_LINE in logs and stop_line(10, 1) in logs


def test_a_good_read_resets_the_streak(setup):
    # listing fine, 9 x 403, 1 product fine, 9 x 403, then fine
    answers = {k: "403" for k in list(range(1, 10)) + list(range(11, 20))}
    hm = FakeHM(lambda k, what: answers.get(k))
    out, report = run_hm(hm)
    assert hm.fresh_calls == []
    assert "hm_stopped" not in report
    assert report["hm_blocked_reads"] == 18
    assert len(hm.product_reads) == 3 * 36             # every product of the 3 pages was read
    assert len(out["Underwear"]) == 3 * 36 - 18


def test_a_gone_product_404_resets_the_streak(setup, monkeypatch):
    hm = FakeHM(lambda k, what: "403" if 1 <= k <= 9 or 11 <= k <= 19 else None)
    real_product = hm.product

    def product(article):
        real_product(article)
        return None if len(hm.reads) == 11 else {"sizes": 1}   # read 10: page gone (404 -> None)
    hm.product = product
    _out, report = run_hm(hm)
    assert hm.fresh_calls == [] and "hm_stopped" not in report


def test_fresh_session_clears_the_block_and_reading_goes_on(setup):
    logs = setup
    hm = FakeHM(lambda k, what: "403" if 1 <= k <= 10 else None)
    out, report = run_hm(hm)
    assert hm.fresh_calls == [11]
    assert "hm_stopped" not in report
    assert report["hm_blocked_reads"] == 10
    assert len(hm.product_reads) == 3 * 36
    assert len(out["Underwear"]) == 3 * 36 - 10
    assert FRESH_LINE in logs
    assert not any("stopping the H&M part" in m for m in logs)


def test_after_the_fresh_session_a_new_streak_of_10_stops(setup):
    # 10 x 403 -> fresh session -> 5 fine -> 10 x 403 -> stop (the second streak needs 10 again)
    hm = FakeHM(lambda k, what: "403" if 1 <= k <= 10 or 16 <= k <= 25 else None)
    _out, report = run_hm(hm)
    assert hm.fresh_calls == [11]
    assert len(hm.reads) == 26
    assert report["hm_stopped"]["reason"] == "blocked" and report["hm_stopped"]["blocked_reads"] == 20


def test_429_counts_like_403(setup):
    logs = setup
    hm = FakeHM(blocked_from(1, "429"))
    _out, report = run_hm(hm)
    assert len(hm.reads) == 21
    assert report["hm_stopped"]["reason"] == "blocked"
    assert "  H&M: 10 reads in a row answered 429 - fresh session, cookies cleared" in logs


def test_sixty_minute_limit_stops_with_reason_time_limit(setup, monkeypatch):
    logs = setup
    monkeypatch.setattr(rnp, "HM_PART_MAX_MINUTES", 60)   # the cap as task #367 set it (240 since the slow read)
    hm = FakeHM(step_s=70)                              # every read takes 70 s (fake clock)
    out, report = run_hm(hm)
    # time_up is checked before each read: read n starts at 70*n s; 70*52 = 3640 s > 3600 s
    assert len(hm.reads) == 52
    assert report["hm_stopped"]["reason"] == "time_limit"
    assert report["hm_stopped"]["blocked_reads"] == 0
    assert report["hm_stopped"]["sections_not_read"] == 1
    assert report["hm_blocked_reads"] == 0
    assert "  H&M: the H&M part has run 60 min - stopping (1 section(s) not read)" in logs
    assert len(out["Underwear"]) == 52 - 2             # two listing pages among the reads


def test_time_limit_before_a_new_section_counts_the_rest_as_not_read(setup, monkeypatch):
    logs = setup
    monkeypatch.setattr(rnp, "HM_PART_MAX_MINUTES", 60)
    many_sections(monkeypatch, 4)
    hm = FakeHM(pages=1, hits=1, step_s=1900)          # 2 reads per section, 1900 s each
    _out, report = run_hm(hm)
    assert len(hm.reads) == 2                          # 3800 s after section 0 -> sections 1-3 never started
    assert report["hm_stopped"]["reason"] == "time_limit"
    assert report["hm_stopped"]["sections_not_read"] == 3
    assert not any("sec01.html: read up to page" in m for m in logs)


def test_within_the_time_limit_nothing_stops(setup):
    hm = FakeHM(step_s=10)                             # 3 pages x 37 reads x 10 s = 1,110 s
    _out, report = run_hm(hm)
    assert "hm_stopped" not in report and report["hm_blocked_reads"] == 0


def test_default_clock_is_monotonic():
    import inspect
    assert inspect.signature(rnp.hm_candidates).parameters["clock"].default is time.monotonic


# --- other errors behave as before ----------------------------------------------------------------

def test_abort_errors_neither_count_nor_reset(setup):
    logs = setup
    hm = FakeHM(lambda k, what: "abort" if what[0] == "product" else None)
    out, report = run_hm(hm)
    assert len(hm.product_reads) == 3 * 36             # every product tried, exactly as today
    assert report["hm_blocked_reads"] == 0 and "hm_stopped" not in report
    assert hm.fresh_calls == []
    assert out["Underwear"] == []
    assert report["hm_skips"]["product page gone"] == 3 * 36
    assert sum(1 for m in logs if "unreadable" in m and "AbortError" in m) == 3 * 36


def test_abort_errors_between_403s_do_not_reset_the_streak(setup):
    seq = {k: "403" for k in range(1, 6)}
    seq.update({k: "abort" for k in range(6, 9)})
    seq.update({k: "403" for k in range(9, 14)})
    hm = FakeHM(lambda k, what: seq.get(k))
    _out, report = run_hm(hm)
    assert hm.fresh_calls == [14]                      # 5 + 5 blocked reads in a row (aborts in between)
    assert report["hm_blocked_reads"] == 10 and "hm_stopped" not in report


def test_no_block_no_stop_keys_but_blocked_reads_zero(setup):
    _out, report = run_hm(FakeHM())
    assert report["hm_blocked_reads"] == 0
    assert "hm_stopped" not in report


def test_old_style_hm_without_fresh_session_or_home_state(setup):
    class Plain(FakeHM):
        fresh_session = None
    hm = Plain(blocked_from(1))
    del hm.home_state
    _out, report = run_hm(hm)
    assert len(hm.reads) == 21                         # no fresh session to call: 10 + 10, then stop
    assert report["hm_stopped"]["reason"] == "blocked"


def test_fresh_session_raising_is_logged_and_reading_goes_on(setup):
    logs = setup
    hm = FakeHM(lambda k, what: "403" if 1 <= k <= 10 else None)

    def boom(log=print):
        raise RuntimeError("CDP closed")
    hm.fresh_session = boom
    _out, report = run_hm(hm)
    assert "hm_stopped" not in report
    assert any("fresh session failed: RuntimeError: CDP closed" in m for m in logs)


# --- run() and main(): the M&S part goes on, history and Telegram -----------------------------------

class FakeBrowser:
    entered = exited = 0

    def __init__(self, hm):
        self.hm = hm

    def __enter__(self):
        FakeBrowser.entered += 1
        return self.hm

    def __exit__(self, *exc):
        FakeBrowser.exited += 1
        return False


def test_run_blocked_hm_part_keeps_the_ms_part_and_reaches_pick(setup, monkeypatch):
    remaining = {"total": 50, "plan_total": 50, "created_before": 0, "quota_left": 100, "per_category": {}}
    want = {("M&S", "Underwear"): 25, ("H&M", "Underwear"): 25}
    monkeypatch.setattr(rnp, "targets_for_today", lambda t, n, o=None: (remaining, want, set()))
    ms = {"Underwear": [{"url": "https://ms/1", "name": "x", "rows": []}]}
    monkeypatch.setattr(rnp, "ms_candidates", lambda *a: ms)
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: True)
    hm = FakeHM(blocked_from(3))
    monkeypatch.setattr(rnp, "hm_candidates",
                        lambda labels, want, remaining, report, h, _real=rnp.hm_candidates, **_kw:
                        _real(labels, want, remaining, report, h, clock=hm.clock))
    monkeypatch.setattr(hm_site, "HMBrowser", lambda **_kw: FakeBrowser(hm))
    FakeBrowser.entered = FakeBrowser.exited = 0
    picked = {}

    def pick(ms_found, hm_found, want, open_brands, remaining, dry_run, report):
        picked.update(ms=ms_found, hm=hm_found)
        report["reserve"] = {"planned": 0, "built": 0, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [], []
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    rep = rnp.run(dry_run=True, today="2026-12-10")
    assert rep["state"] == "dry_run_ok"
    assert picked["ms"] is ms                                   # the M&S part goes on
    assert len(picked["hm"]["Underwear"]) == 2                  # H&M found before the block: kept
    # owner 2026-12-16, the slow read: each 403 ends its group (browser closed, H&M Chrome lock released),
    # and 3 blocked groups in a row end the H&M part
    assert "hm_stopped" not in rep and rep["hm_blocked_reads"] == 3
    assert rep["hm_blocked"].startswith("H&M answered 403 in 3 groups in a row")
    assert "hm_error" not in rep
    assert FakeBrowser.entered == 3 and FakeBrowser.exited == 3


def _main_with(monkeypatch, report_extra):
    sent = []

    def fake_run(dry_run=False, today=None, test_products=None, test_offers=None):
        rep = {"date": "2026-12-10", "dry_run": dry_run, "state": "completed", "started_at": "2026-12-10T03:00:00",
               "created": {"M&S/Underwear": 3}, "failed": {}}
        rep.update(report_extra)
        return rep
    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(rnp, "run", fake_run)
    monkeypatch.setattr(rnp, "telegram", sent.append)
    import hm_chrome_lock
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)
    assert rnp.main([]) == 0
    with open(rnp.HISTORY_FILE, encoding="utf-8") as f:
        line = json.loads(f.read().splitlines()[-1])
    return line, sent


def test_main_history_and_telegram_when_stopped(setup, monkeypatch):
    stopped = {"reason": "blocked", "blocked_reads": 20, "sections_not_read": 7, "at": "04:12:00"}
    line, sent = _main_with(monkeypatch, {"hm_blocked_reads": 20, "hm_stopped": stopped})
    assert line["hm_blocked_reads"] == 20 and line["hm_stopped"] == stopped
    assert len(sent) == 1
    assert "\nH&M stopped early: H&M answered 403 (20 read(s)) - 7 section(s) not read" in sent[0]


def test_main_telegram_time_limit_line(setup, monkeypatch):
    stopped = {"reason": "time_limit", "blocked_reads": 0, "sections_not_read": 2, "at": "05:07:00"}
    _line, sent = _main_with(monkeypatch, {"hm_blocked_reads": 0, "hm_stopped": stopped})
    assert "\nH&M stopped early: 240 min limit - 2 section(s) not read" in sent[0]


def test_main_no_stop_no_telegram_line(setup, monkeypatch):
    line, sent = _main_with(monkeypatch, {"hm_blocked_reads": 3})
    assert line["hm_blocked_reads"] == 3 and "hm_stopped" not in line
    assert "H&M stopped early" not in sent[0]


@pytest.mark.parametrize("value", [None, "x", [], 5])
def test_hm_stopped_text_ignores_anything_else(value):
    assert rnp.hm_stopped_text(value) == ""


# --- hm_site._next: 403/429 are never retried ---------------------------------------------------------

class EvalPage:
    """evaluate() answers results[k] for the k-th call (the last one repeats)."""

    def __init__(self, *results):
        self.results, self.evaluates, self.gotos = results, 0, 0

    def evaluate(self, _js, _url):
        r = self.results[min(self.evaluates, len(self.results) - 1)]
        self.evaluates += 1
        if isinstance(r, Exception):
            raise r
        return dict(r)

    def goto(self, *_a, **_k):
        self.gotos += 1

    def wait_for_timeout(self, _ms):
        pass


@pytest.fixture
def sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(hm_site.time, "sleep", slept.append)
    return slept


def browser(page, pause=0.8):
    b = hm_site.HMBrowser(pause=pause)
    b.page = page
    return b


@pytest.mark.parametrize("status", [403, 429])
def test_next_block_status_one_request_then_hmblocked(sleeps, status):
    page = EvalPage({"status": status})
    with pytest.raises(HMBlocked) as ei:
        browser(page)._next("/tr_tr/productpage.1234567001.html")
    assert page.evaluates == 1 and page.gotos == 0
    assert sleeps == [0.8]                                     # the normal pause only, no back-off
    assert ei.value.status == status
    assert isinstance(ei.value, HMError)
    assert str(ei.value) == f"/tr_tr/productpage.1234567001.html: {{'status': {status}}}"


def test_hmblocked_is_an_hmerror():
    assert issubclass(HMBlocked, HMError)
    assert hm_site.BLOCK_STATUSES == (403, 429)
    assert HMBlocked("x").status is None


def test_next_status_0_still_retried_three_times(sleeps):
    page = EvalPage(RuntimeError("Page.evaluate: AbortError"))
    with pytest.raises(HMError) as ei:
        browser(page)._next("/x.html")
    assert not isinstance(ei.value, HMBlocked)
    assert page.evaluates == 3 and page.gotos == 2             # tab reloaded before each retry, as before
    assert sleeps == [0.8, 2, 0.8, 5, 0.8, 8]


def test_next_200_without_next_data_still_retried(sleeps):
    page = EvalPage({"status": 200, "error": "no __NEXT_DATA__"})
    with pytest.raises(HMError) as ei:
        browser(page)._next("/x.html")
    assert not isinstance(ei.value, HMBlocked)
    assert page.evaluates == 3


def test_next_other_status_still_retried(sleeps):
    page = EvalPage({"status": 503})
    with pytest.raises(HMError) as ei:
        browser(page)._next("/x.html")
    assert not isinstance(ei.value, HMBlocked)
    assert page.evaluates == 3


def test_next_404_is_none(sleeps):
    page = EvalPage({"status": 404})
    assert browser(page)._next("/x.html") is None
    assert page.evaluates == 1


def test_next_block_after_an_abort_stops_at_once(sleeps):
    page = EvalPage(RuntimeError("AbortError"), {"status": 403})
    with pytest.raises(HMBlocked):
        browser(page)._next("/x.html")
    assert page.evaluates == 2


def test_listing_and_product_raise_hmblocked(sleeps):
    with pytest.raises(HMBlocked):
        browser(EvalPage({"status": 403})).listing("/tr_tr/kadin/urune-gore-satin-al/ust.html", 2)
    with pytest.raises(HMBlocked):
        browser(EvalPage({"status": 403})).product("1234567001")


def test_next_ok_page(sleeps):
    page = EvalPage({"status": 200, "next": json.dumps({"a": 1})})
    assert browser(page)._next("/x.html") == {"a": 1}


# --- HMBrowser.fresh_session / home_state ------------------------------------------------------------

def test_browser_fresh_session_uses_refresh_hm_stock_and_keeps_the_state(monkeypatch):
    calls = []
    state = {"status": 403, "title": "Access Denied", "blocked": True}
    monkeypatch.setattr(hm_site, "fresh_session", lambda page, log=print: calls.append(page) or dict(state))
    b = browser(object())
    assert b.home_state is None
    logs = []
    assert b.fresh_session(log=logs.append) == state
    assert calls == [b.page] and b.home_state == state


@pytest.mark.parametrize("result", [RuntimeError("CDP\nclosed"), None, "x"])
def test_browser_fresh_session_never_raises(monkeypatch, result):
    def fs(page, log=print):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(hm_site, "fresh_session", fs)
    logs = []
    b = browser(object())
    assert b.fresh_session(log=logs.append) == {"status": None, "title": "", "blocked": False}
    if isinstance(result, Exception):
        assert logs == ["  H&M: fresh session failed: RuntimeError: CDP"]


def test_enter_keeps_open_homes_state():
    import inspect
    src = inspect.getsource(hm_site.HMBrowser.__enter__)
    assert "self.home_state = open_home(self.page)" in src
