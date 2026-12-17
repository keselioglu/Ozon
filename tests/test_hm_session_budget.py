"""Task #368: the H&M stock job learns H&M's per-session allowance and renews the session in time.

2026-12-10 02:00: every new H&M browser session read 42-43 product pages, then got "page 403" on
every read (sessions started at products 1, 54, 107, 167, 220, 272 and the retry pass). The job only
reacted after 10 failures in a row; after the 2nd flagged session the home page itself answered 403,
the 60 min wait budget ran out, the first pass stopped at 324, the retry pass at 62 -> 680/979
failed -> ABORT (exit 2, no 'Done.'). Now read_products() takes the good reads of a session that
then answered 10 x 403 as H&M's allowance and starts a new H&M session every 70% of it (43 -> 30).

Model used here: each H&M session (a new one = CDP Network.clearBrowserCookies or
context.clear_cookies) allows N product pages, then answers 403 until the next clear; the home page
answers 200 unless a case says otherwise. Offline only: playwright is never imported, Ozon is never
called, sleeps and waits are only recorded.
"""
import json
import sys
import types
from collections import Counter

import pytest

import refresh_hm_stock as rh

FORBIDDEN = {"status": 403}
CHALLENGE = {"status": 200, "error": "no __NEXT_DATA__"}
RW, CD, SW = rh.REWARM_WAIT_MS, rh.HARD_BLOCK_COOLDOWN_MS, rh.SESSION_RENEW_WAIT_MS
LEARN_43 = ("  H&M: this session read 43 product(s) before H&M answered 403 - a new H&M session every 30 "
            "product(s) from now on")
RESET_LINE = "  H&M: all 10 answered 403 - clearing the H&M session (cookies, site data) before the re-warm"
CAP_LINE = "  H&M: 50 session renewal(s) used - no more this run"


def noop(*_a, **_k):
    return None


def ok_page(art):
    return {"status": 200, "variations": {art: [[art + "002", "S"], [art + "003", "M"]]},
            "prices": {art: 499.99}}


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002"], "fewPieceLeft": []}}


class Resp:
    """Stand-in for a Playwright Response: only .status."""

    def __init__(self, status):
        self.status = status


class FakeCDP:
    def __init__(self, page):
        self.page = page

    def send(self, method, params=None):
        self.page.calls.append(("cdp", method, params))
        if method == "Network.clearBrowserCookies":
            self.page.new_session()

    def detach(self):
        self.page.calls.append(("detach",))


class FakeContext:
    def __init__(self, page):
        self.page = page

    def clear_cookies(self):            # task #340's fresh_session() for a blocked home page
        self.page.calls.append(("clear",))
        self.page.new_session()

    def new_cdp_session(self, pg):       # task #339's reset_hm_session()
        assert pg is self.page
        self.page.calls.append(("new_cdp_session",))
        return FakeCDP(self.page)


class SessionPage:
    """Scripted Playwright page with H&M's per-session allowance; records every call in order.

    allow: product pages one session allows (None = no limit), or allow(k) for the k-th session
    (0-based). A page read over the allowance answers 403 until the next session; otherwise
    page_fn(art, n) (n = earlier reads of that article) answers, default ok_page. home_status: an int,
    None (goto returns None) or home_status(k) for the k-th home load (0-based)."""

    def __init__(self, allow, home_status=200, page_fn=None):
        self.allow = allow if callable(allow) else (lambda _k: allow)
        self.home_status, self.page_fn = home_status, page_fn
        self.calls = []
        self.page_reads, self.avail_reads = Counter(), Counter()
        self.session, self.session_reads = 0, 0
        self.session_sizes = [0]          # product pages requested in each session
        self.forbidden = 0                # 403 answers to product pages
        self.home_loads = 0
        self._title = ""

    @property
    def context(self):
        return FakeContext(self)

    def new_session(self):
        self.session += 1
        self.session_reads = 0
        self.session_sizes.append(0)

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            n = self.page_reads[arg]
            self.page_reads[arg] += 1
            self.calls.append(("page", arg))
            self.session_reads += 1
            self.session_sizes[-1] += 1
            limit = self.allow(self.session)
            if limit is not None and self.session_reads > limit:
                self.forbidden += 1
                return dict(FORBIDDEN)
            return self.page_fn(arg, n) if self.page_fn is not None else ok_page(arg)
        if js == rh.JS_AVAIL:
            n = self.avail_reads[arg]
            self.avail_reads[arg] += 1
            self.calls.append(("avail", arg))
            return ok_avail(arg, n)
        raise AssertionError("unexpected script")

    def goto(self, url, wait_until=None, timeout=None):
        assert (url, wait_until, timeout) == (rh.HM_HOME, "domcontentloaded", 60000)
        self.calls.append(("goto", url, wait_until, timeout))
        k = self.home_loads
        self.home_loads += 1
        status = self.home_status(k) if callable(self.home_status) else self.home_status
        self._title = "Access Denied" if status == 403 else "H&M"
        return None if status is None else Resp(status)

    def title(self):
        return self._title

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    @property
    def waits(self):
        return [c[1] for c in self.calls if c[0] == "wait"]

    @property
    def gotos(self):
        return [c for c in self.calls if c[0] == "goto"]


def recording_reset(page, effect=None, result=None):
    """A reset_session that records ("reset",) in the page's call list (effect: page.new_session)."""
    def reset(pg):
        assert pg is page
        page.calls.append(("reset",))
        if effect is not None:
            effect()
        return result
    return reset


def tokens(page):
    """The page's calls as short tokens: P page read, A availability read, R reset, G goto, W<ms> wait,
    C context.clear_cookies() (task #340's fresh session)."""
    out = []
    for c in page.calls:
        out.append({"page": "P", "avail": "A", "reset": "R", "goto": "G", "clear": "C"}.get(c[0])
                   or (f"W{c[1]}" if c[0] == "wait" else c[0]))
    return out


def make_products(n):
    return {f"{1000000 + i:07d}": [f"{1000000 + i:07d}001"] for i in range(n)}


def run(page, products, **kw):
    logs, sleeps = [], []
    out, stats = rh.read_products(page, products, sleep=sleeps.append, log=logs.append, **kw)
    return out, stats, logs, sleeps


def errors(out):
    return [pn for pn, r in out.items() if "error" in r]


def renewal_lines(logs):
    return [m for m in logs if m.startswith("  H&M: new H&M session after ")]


def learn_lines(logs):
    return [m for m in logs if m.startswith("  H&M: this session read ")]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # playwright must never be imported here; Ozon must never be called
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)

    def no_ozon(*_a, **_k):
        raise AssertionError("Ozon called in an offline test")
    import archive_helpers
    import ozon_client
    import refresh_live_stock
    import warehouse_routing
    for mod in (ozon_client, rh, refresh_live_stock, warehouse_routing, archive_helpers):
        monkeypatch.setattr(mod, "call", no_ozon)
    for stats in (rh.READ_STATS, rh.BLOCK_STATS, rh.HARD_BLOCK_STATS, rh.SESSION_STATS):
        stats.clear()
    yield
    for stats in (rh.READ_STATS, rh.BLOCK_STATS, rh.HARD_BLOCK_STATS, rh.SESSION_STATS):
        stats.clear()


# (k) the new constants; the old ones are unchanged ---------------------------------------------

def test_k_constants():
    assert rh.MIN_SESSION_READS == 10
    assert rh.SESSION_BUDGET_SHARE == 0.7
    assert rh.SESSION_RENEW_WAIT_MS == 10000
    assert rh.MAX_SESSION_RENEWALS == 50
    assert isinstance(rh.SESSION_STATS, dict)
    assert (rh.MAX_READ_FAIL_SHARE, rh.REWARM_AFTER_FAILS, rh.REWARM_WAIT_MS, rh.MAX_REWARMS,
            rh.RETRY_STOP_AFTER_FAILS, rh.PAUSE) == (0.20, 10, 30000, 5, 20, 0.8)
    assert (rh.BLOCK_PROBE_WAIT_MS, rh.BLOCK_WAIT_MAX_MS) == (600000, 3600000)
    assert (rh.HARD_BLOCK_COOLDOWN_MS, rh.MAX_HARD_BLOCK_COOLDOWNS) == (900000, 4)
    # 43 -> every 30, 20 -> every 14, 12 -> never under MIN_SESSION_READS
    assert int(43 * rh.SESSION_BUDGET_SHARE) == 30 and int(20 * rh.SESSION_BUDGET_SHARE) == 14
    assert max(rh.MIN_SESSION_READS, int(12 * rh.SESSION_BUDGET_SHARE)) == 10


# (j) the H&M Chrome lock's worst case stays under STALE_S - 30 min -----------------------------

def test_j_worst_case_with_renewals_stays_under_the_lock_stale_limit():
    import hm_chrome_lock
    worst_ms = (5000 + 7 * rh.REWARM_WAIT_MS + rh.BLOCK_WAIT_MAX_MS + 65 * 60 * 1000
                + 2 * (rh.MAX_REWARMS + 1) * rh.REWARM_WAIT_MS
                + rh.MAX_SESSION_RENEWALS * rh.SESSION_RENEW_WAIT_MS)
    assert worst_ms / 1000 < hm_chrome_lock.STALE_S - 30 * 60
    assert rh.MAX_SESSION_RENEWALS * rh.SESSION_RENEW_WAIT_MS <= 9 * 60 * 1000      # ~8 min


# (a) the 2026-12-10 replay: 979 products, 43 product pages per session -------------------------

def test_a_replay_2026_12_10_through_read_all_reads_every_product():
    products = make_products(979)
    page = SessionPage(43)
    logs, sleeps = [], []
    out, stats = rh.read_all(page, products, sleep=sleeps.append, log=logs.append)

    assert len(out) == 979 and errors(out) == []
    assert page.forbidden == 10                           # one 10 x 403 streak, then never again
    assert logs[0] == "H&M home page: HTTP 200"
    assert logs.count(LEARN_43) == 1 and len(learn_lines(logs)) == 1
    assert logs.count(RESET_LINE) == 1                    # the #339 re-warm after the streak, unchanged
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs
    # learned at the streak, before the #339 re-warm
    assert logs.index(LEARN_43) < logs.index("  H&M: 10 reads failed in a row - re-warming on the home page (1/5)")
    assert rh.SESSION_STATS == {"budget": 43, "renew_every": 30, "renewals": 31}
    lines = renewal_lines(logs)
    assert len(lines) == 31
    assert lines[0] == "  H&M: new H&M session after 30 product read(s) (renewal 1/50)"
    assert lines[-1] == "  H&M: new H&M session after 30 product read(s) (renewal 31/50)"
    assert not any(CAP_LINE in m for m in logs)
    # sessions: the first read 53 (43 + 10 x 403), every later one at most 30
    assert page.session_sizes[0] == 53
    assert max(page.session_sizes[1:]) <= 30
    assert sum(page.page_reads.values()) == 979 + 10      # + the 10 failed ones in the retry pass
    # the CDP reset went through reset_hm_session(): 1 #339 reset + 31 renewals
    assert sum(1 for c in page.calls if c == ("cdp", "Network.clearBrowserCookies", None)) == 32
    assert page.waits.count(SW) == 31 and CD not in page.waits and rh.BLOCK_PROBE_WAIT_MS not in page.waits
    # renewals are not re-warms, not session resets, not cool-downs
    assert stats == {"rewarms": 2, "retried": 10, "recovered": 10}
    assert rh.HARD_BLOCK_STATS == {"session_resets": 1, "block_cooldowns": 0, "not_read_blocked": 0,
                                   "home_status": 200, "hard_block": True}
    assert rh.BLOCK_STATS["fresh_sessions"] == 0 and rh.BLOCK_STATS["hard_block"] is False
    assert "Retry pass: 10 of 10 read on the second try." in logs
    assert len(sleeps) == 989 and all(s == rh.PAUSE for s in sleeps)


# main() through the real read_hm() with a fake Chrome / playwright (test_hm_hard_block pattern) ----

OLD_HISTORY_KEYS = {"date", "offers_live", "skipped_not_created", "products_read", "products_read_failed",
                    "decisions", "routing_skipped", "push_rows_ok", "push_rows_failed",
                    "products_push_failed", "stock_changed", "archived_gone", "archive_refused",
                    "hm_cost_captured", "hm_cost_share", "examples",
                    "read_rewarms", "read_retried", "read_recovered",
                    "products_retried", "products_recovered_on_retry", "block_pauses",
                    "session_resets", "block_cooldowns", "not_read_blocked", "home_status"}
NEW_HISTORY_KEYS = {"session_budget", "session_renew_every", "session_renewals",
                    # task #394 (stock on Ozon only 0, 1 or 2), additive
                    "stock_cap", "stock_levels", "max_stock_pushed"}


class FakeBrowser:
    def __init__(self, page):
        self.contexts = [types.SimpleNamespace(pages=[page])]
        self.closed = False

    def close(self):
        self.closed = True


class FakePlaywright:
    def __init__(self, page, record):
        def connect(url):
            record["cdp_url"] = url
            record["browser"] = FakeBrowser(page)
            return record["browser"]
        self.chromium = types.SimpleNamespace(connect_over_cdp=connect)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _setup_main(monkeypatch, tmp_path, page, n_products):
    """main() --apply with read_hm() itself: Chrome, the lock, the debug-port probe and playwright
    are fakes; the Ozon reads / pushes are fakes that record what was pushed."""
    import urllib.request
    import hm_chrome_lock
    monkeypatch.chdir(tmp_path)
    record = {"sleeps": [], "lock": [], "pushed": []}
    products = make_products(n_products)
    offers = [f"HM-{a}-S" for arts in products.values() for a in arts]
    monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: list(offers))
    monkeypatch.setattr(rh, "NOT_CREATED_SKIPPED", set())
    monkeypatch.setattr(rh, "PROFILE", tmp_path / "hm_chrome_profile")
    monkeypatch.setattr(hm_chrome_lock, "acquire", lambda name: record["lock"].append(("acquire", name)))
    monkeypatch.setattr(hm_chrome_lock, "release", lambda: record["lock"].append(("release",)))

    class FakeProc:
        def __init__(self, args, **kwargs):   # task #422: hidden launch kwargs (startupinfo)
            record["chrome_args"] = args
            record["chrome_kwargs"] = kwargs

        def terminate(self):
            record["terminated"] = True

    monkeypatch.setattr(rh.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: types.SimpleNamespace(close=noop))
    monkeypatch.setattr(rh.time, "sleep", record["sleeps"].append)
    real_read_all = rh.read_all
    monkeypatch.setattr(rh, "read_all",
                        lambda pg, prods: real_read_all(pg, prods, sleep=record["sleeps"].append))
    fake_api = types.ModuleType("playwright.sync_api")
    fake_api.sync_playwright = lambda: FakePlaywright(page, record)
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_api)
    monkeypatch.setattr(sys, "argv", ["refresh_hm_stock.py", "--apply"])
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates",
                        lambda routed: (record["pushed"].append(routed), (len(routed), 0))[1])

    def nothing_gone(*_a, **_k):
        raise AssertionError("nothing is gone in this replay")
    monkeypatch.setattr(rh, "archive_offer_ids", nothing_gone)
    monkeypatch.setattr(rh, "archive_offer_ids_individually", nothing_gone)
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
    return record, offers


def _history(tmp_path):
    lines = (tmp_path / rh.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def test_a_main_replay_2026_12_10_finishes_with_done(monkeypatch, tmp_path, capsys):
    page = SessionPage(43)
    record, offers = _setup_main(monkeypatch, tmp_path, page, 979)
    assert rh.main() == 0
    lines = capsys.readouterr().out.splitlines()

    read_line = "Read 979 of 979 H&M product(s); 0 failed. (after 2 re-warm(s) and a retry pass: 10 of 10 re-read ok)"
    assert read_line in lines
    assert lines[lines.index(read_line) + 1] == ("H&M sessions: H&M answered 403 after 43 product(s) in one "
                                                 "session; 31 new session(s), one every 30 product(s).")
    assert LEARN_43 in lines
    assert any(line.startswith("Done.") for line in lines)
    assert not any(line.startswith(("ABORT", "H&M block:", "H&M blocked us")) for line in lines)
    assert len(record["pushed"]) == 1 and len(record["pushed"][0]) == len(offers) == 979

    h = _history(tmp_path)
    assert set(h) == OLD_HISTORY_KEYS | NEW_HISTORY_KEYS
    assert (h["session_budget"], h["session_renew_every"], h["session_renewals"]) == (43, 30, 31)
    assert h["session_renewals"] >= 30
    assert h["products_read"] == 979 and h["products_read_failed"] == 0
    assert (h["read_rewarms"], h["read_retried"], h["read_recovered"]) == (2, 10, 10)
    assert (h["session_resets"], h["block_cooldowns"], h["not_read_blocked"], h["home_status"]) == (1, 0, 0, 200)
    assert h["hm_cost_captured"] == 979
    detail = json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))
    assert detail["pushed"] is True and detail["read_failed_products"] == []
    assert record["lock"] == [("acquire", "refresh_hm_stock"), ("release",)] and record["terminated"]
    assert record["browser"].closed
    assert all(s == rh.PAUSE for s in record["sleeps"])


# (b) a site with no per-session limit: nothing changes ----------------------------------------

def test_b_no_limit_no_renewal_no_learning_same_calls(monkeypatch):
    products = make_products(979)
    page = SessionPage(None)
    sess = {}
    out, stats, logs, sleeps = run(page, products, reset_session=recording_reset(page, page.new_session),
                                   session_stats=sess)

    # session tracking off: no reset_session (no renewal possible) and learning out of reach
    monkeypatch.setattr(rh, "MIN_SESSION_READS", 10 ** 9)
    plain = SessionPage(None)
    out0, stats0, logs0, sleeps0 = run(plain, products)

    assert (out, stats, logs, sleeps, page.calls) == (out0, stats0, logs0, sleeps0, plain.calls)
    assert errors(out) == [] and page.gotos == [] and page.waits == []
    assert "R" not in tokens(page)
    assert renewal_lines(logs) == [] and learn_lines(logs) == []
    assert sess == {"budget": None, "renew_every": None, "renewals": 0}
    assert stats == {"rewarms": 0, "retried": 0, "recovered": 0}


def test_b_main_no_limit_has_no_sessions_line(monkeypatch, tmp_path, capsys):
    page = SessionPage(None)
    _setup_main(monkeypatch, tmp_path, page, 979)
    assert rh.main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert "Read 979 of 979 H&M product(s); 0 failed." in lines
    assert not any(line.startswith("H&M sessions:") for line in lines)
    assert not any("new H&M session" in line or "this session read" in line for line in lines)
    h = _history(tmp_path)
    assert set(h) == OLD_HISTORY_KEYS | NEW_HISTORY_KEYS
    assert (h["session_budget"], h["session_renew_every"], h["session_renewals"]) == (None, None, 0)
    assert not any(c[0] in ("new_cdp_session", "cdp") for c in page.calls)


def test_b_a_challenge_streak_after_good_reads_learns_nothing():
    # 30 good, then 10 x "page 200 no __NEXT_DATA__": today's plain re-warm, no learning, no renewal
    def page_fn(art, n):
        idx = int(art[:7]) - 1000000
        return CHALLENGE if 30 <= idx < 40 and n == 0 else ok_page(art)
    page = SessionPage(None, page_fn=page_fn)
    sess = {}
    out, stats, logs, _sleeps = run(page, make_products(100),
                                    reset_session=recording_reset(page, page.new_session), session_stats=sess)
    assert errors(out) == []
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs
    assert learn_lines(logs) == [] and renewal_lines(logs) == [] and "R" not in tokens(page)
    assert sess == {"budget": None, "renew_every": None, "renewals": 0}


# (c) an allowance that shrinks mid-run: 43, then 20 -> every 14 -------------------------------

def test_c_shrinking_allowance_is_learned_again():
    products = make_products(300)
    page = SessionPage(lambda k: 43 if k < 4 else 20)
    sess, block = {}, {}
    out, stats, logs, _sleeps = run(page, products, reset_session=recording_reset(page, page.new_session),
                                    session_stats=sess, block_stats=block)

    assert errors(out) == []
    assert learn_lines(logs) == [
        LEARN_43,
        "  H&M: this session read 20 product(s) before H&M answered 403 - a new H&M session every 14 "
        "product(s) from now on"]
    assert sess == {"budget": 20, "renew_every": 14, "renewals": sess["renewals"]}
    assert page.forbidden == 20                          # two 10 x 403 streaks, then none
    # sessions 1-3 renewed after 30, session 4 (allowance 20) hit 403 at 21-30, then every 14
    assert page.session_sizes[:5] == [53, 30, 30, 30, 30]
    assert max(page.session_sizes[5:]) <= 14
    assert block["session_resets"] == 2 and block["block_cooldowns"] == 0
    assert stats == {"rewarms": 3, "retried": 20, "recovered": 20}
    assert renewal_lines(logs)[:3] == [f"  H&M: new H&M session after 30 product read(s) (renewal {k}/50)"
                                       for k in (1, 2, 3)]
    assert renewal_lines(logs)[3] == "  H&M: new H&M session after 14 product read(s) (renewal 4/50)"


# (d) the 2026-12-08 permanent 403 from the first read: exactly task #339's behaviour ------------

def test_d_permanent_403_from_the_first_read_is_unchanged():
    products = make_products(946)
    page = SessionPage(0, home_status=None)              # every product page 403, goto returns None
    sess, block = {}, {}
    out, stats, logs, sleeps = run(page, products, reset_session=recording_reset(page, page.new_session),
                                   block_stats=block, session_stats=sess)

    # test_hm_hard_block.test_a's exact order: 5 re-warms (reset first), 4 cool-downs, stop, retry pass
    expected = []
    for _ in range(5):
        expected += ["P"] * 10 + ["R", "G", f"W{RW}"]
    for _ in range(4):
        expected += ["P"] * 10 + [f"W{CD}", "R", "G", f"W{RW}"]
    expected += ["P"] * 10
    expected += ["G", f"W{RW}"] + ["P"] * 20
    assert tokens(page) == expected
    assert sum(page.page_reads.values()) == 120
    assert {k: block[k] for k in ("session_resets", "block_cooldowns", "not_read_blocked")} == {
        "session_resets": 9, "block_cooldowns": 4, "not_read_blocked": 846}
    assert stats == {"rewarms": 6, "retried": 20, "recovered": 0}
    assert len(sleeps) == 120
    assert learn_lines(logs) == [] and renewal_lines(logs) == []
    assert sess == {"budget": None, "renew_every": None, "renewals": 0}
    assert len(errors(out)) / len(out) > rh.MAX_READ_FAIL_SHARE         # main() still aborts


# (e) the MAX_SESSION_RENEWALS cap ------------------------------------------------------------

def test_e_renewals_stop_at_the_cap_with_one_line():
    products = make_products(1600)
    page = SessionPage(43)
    sess = {}
    out, _stats, logs, _sleeps = run(page, products, reset_session=recording_reset(page, page.new_session),
                                     session_stats=sess)

    lines = renewal_lines(logs)
    assert len(lines) == rh.MAX_SESSION_RENEWALS == 50
    assert lines[-1] == "  H&M: new H&M session after 30 product read(s) (renewal 50/50)"
    assert sess["renewals"] == 50 and sess["budget"] == 43 and sess["renew_every"] == 30
    assert logs.count(CAP_LINE) == 1
    cap_at = logs.index(CAP_LINE)
    assert logs.index(lines[-1]) < cap_at
    assert not any(m.startswith("  H&M: new H&M session after ") for m in logs[cap_at:])
    assert page.waits.count(SW) == 50
    # after the cap the session runs into H&M's allowance again (first pass and retry pass)
    assert page.session_sizes[51] > 43
    assert len(errors(out)) / len(out) <= rh.MAX_READ_FAIL_SHARE


# (f) a renewal whose home page answers 403 goes through BlockGuard -----------------------------

def test_f_renewal_with_a_blocked_home_page_waits_inside_the_guard_budget():
    # home loads: 0 = read_all's first warm-up, 1 = the #339 re-warm, 2 = renewal 1, 3 = renewal 2
    # (blocked), 4 = its first fresh session (still blocked), 5 = the second fresh session (readable)
    page = SessionPage(43, home_status=lambda k: 403 if k in (3, 4) else 200)
    logs = []
    out, stats = rh.read_all(page, make_products(979), sleep=noop, log=logs.append)

    assert errors(out) == []
    assert "  H&M: new H&M session after 30 product read(s) (renewal 2/50)" in logs
    assert "  H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared (1)" in logs
    assert "  H&M: still blocked - waiting 10 min (10 of 60 min used)" in logs
    assert "  H&M: home page readable again (fresh sessions 2, waited 10 min)" in logs
    # renewal 2: reset, its blocked home page, fresh session, 10 min wait, fresh session, readable
    t = tokens(page)
    second = [i for i, c in enumerate(page.calls) if c == ("cdp", "Network.clearBrowserCookies", None)][2]
    after = [x for x in t[second:] if x not in ("new_cdp_session", "cdp", "detach")]
    assert after[:9] == ["G", f"W{SW}", "C", "G", f"W{RW}", f"W{rh.BLOCK_PROBE_WAIT_MS}", "C", "G", f"W{RW}"]
    assert after[9] == "P"
    assert rh.BLOCK_STATS["fresh_sessions"] == 2 and rh.BLOCK_STATS["waited_min"] == 10
    assert rh.BLOCK_STATS["hard_block"] is False
    assert page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 1
    assert rh.SESSION_STATS["renewals"] >= 30 and page.forbidden == 10
    assert stats == {"rewarms": 2, "retried": 10, "recovered": 10}


def test_f_renewal_home_page_blocked_for_good_never_waits_past_60_min():
    # from renewal 2 on the home page stays 403; the product pages still follow the 43 allowance
    page = SessionPage(43, home_status=lambda k: 403 if k >= 3 else 200)
    logs = []
    out, _stats = rh.read_all(page, make_products(979), sleep=noop, log=logs.append)

    assert page.waits.count(rh.BLOCK_PROBE_WAIT_MS) * rh.BLOCK_PROBE_WAIT_MS <= rh.BLOCK_WAIT_MAX_MS
    assert page.waits.count(rh.BLOCK_PROBE_WAIT_MS) == 6
    assert rh.BLOCK_STATS["hard_block"] is True and rh.BLOCK_STATS["waited_min"] == 60
    # each probe after a hard block read fine (cookies were cleared): reading went on
    assert errors(out) == [] and rh.BLOCK_STATS["not_read"] == 0
    assert not any("stopping" in m for m in logs)


# (g) learning and renewal in the retry pass ---------------------------------------------------

def test_g_retry_pass_learns_and_renews_at_once():
    # first pass: every 2nd product gets the challenge once (isolated, no streak); 40 reads in the
    # session. Retry pass: reads 41-45 fine, 46-55 answer 403 (allowance 45) -> learn 25, renew now.
    def page_fn(art, n):
        idx = int(art[:7]) - 1000000
        return CHALLENGE if idx % 2 and n == 0 else ok_page(art)
    page = SessionPage(45, page_fn=page_fn)
    sess = {}
    out, stats, logs, _sleeps = run(page, make_products(40),
                                    reset_session=recording_reset(page, page.new_session), session_stats=sess)

    assert learn_lines(logs) == ["  H&M: this session read 25 product(s) before H&M answered 403 - a new H&M "
                                 "session every 17 product(s) from now on"]
    assert renewal_lines(logs) == ["  H&M: new H&M session after 55 product read(s) (renewal 1/50)"]
    assert logs.index(learn_lines(logs)[0]) > logs.index("Retry pass: re-reading 20 failed H&M product(s)...")
    assert sess == {"budget": 25, "renew_every": 17, "renewals": 1}
    assert not any("retry pass stopped" in m for m in logs)
    assert stats == {"rewarms": 1, "retried": 20, "recovered": 10}
    assert len(errors(out)) == 10 and all(out[pn] == {"error": "page 403"} for pn in errors(out))
    assert page.session_sizes == [55, 5]
    assert "Retry pass: 10 of 20 read on the second try." in logs


def test_g_retry_pass_without_enough_good_reads_keeps_the_20_stop():
    # first pass: 5 good, then 25 challenges (two plain re-warms); the retry pass gets 403 at once
    def page_fn(art, n):
        idx = int(art[:7]) - 1000000
        return CHALLENGE if idx >= 5 and n == 0 else ok_page(art)
    page = SessionPage(30, page_fn=page_fn)
    sess = {}
    out, stats, logs, _sleeps = run(page, make_products(30),
                                    reset_session=recording_reset(page, page.new_session), session_stats=sess)

    assert "  retry pass stopped: H&M still not readable (20 failed in a row; 5 product(s) not retried)" in logs
    assert learn_lines(logs) == [] and renewal_lines(logs) == [] and "R" not in tokens(page)
    assert sess == {"budget": None, "renew_every": None, "renewals": 0}
    assert stats == {"rewarms": 3, "retried": 20, "recovered": 0}


# (h) reset_session=None: no renewal -------------------------------------------------------------

def test_h_without_reset_session_no_renewal():
    page = SessionPage(43)
    sess, block = {}, {}
    out, stats, logs, _sleeps = run(page, make_products(200), session_stats=sess, block_stats=block)

    assert renewal_lines(logs) == [] and "R" not in tokens(page)
    assert SW not in page.waits
    # the allowance is still noted (once: the session is never renewed), the #339 path runs as before
    assert learn_lines(logs) == [LEARN_43]
    assert sess == {"budget": 43, "renew_every": 30, "renewals": 0}
    assert block["session_resets"] == 0 and block["block_cooldowns"] == 4
    assert stats["rewarms"] == 6


def test_h_failing_renewal_reset_is_logged_and_reading_goes_on():
    page = SessionPage(43)
    state = {"n": 0}

    def reset(pg):
        state["n"] += 1
        if state["n"] == 1:              # the #339 reset works
            pg.new_session()
            return True
        raise RuntimeError("Target closed\n    at CDPSession.send (stack)")

    sess = {}
    out, _stats, logs, _sleeps = run(page, make_products(120), reset_session=reset, session_stats=sess)
    assert "  H&M: clearing the H&M session failed: RuntimeError: Target closed" in logs
    assert sess["renewals"] >= 1
    assert len(out) == 120                              # never raises


# (i) session_counts() / the "H&M sessions:" line --------------------------------------------------

def test_i_session_counts():
    empty = {"session_budget": None, "session_renew_every": None, "session_renewals": 0}
    assert rh.session_counts({}) == empty
    assert rh.session_counts(None) == empty
    assert rh.session_counts([1, 2]) == empty
    assert rh.session_counts("x") == empty
    assert rh.session_counts({"budget": True, "renew_every": False, "renewals": True}) == empty
    assert rh.session_counts({"budget": "43", "renew_every": 30.0, "renewals": -1}) == empty
    assert rh.session_counts({"budget": 0, "renew_every": -5, "renewals": None}) == empty
    assert rh.session_counts({"budget": 43, "renew_every": 30, "renewals": 31}) == {
        "session_budget": 43, "session_renew_every": 30, "session_renewals": 31}
    assert rh.session_counts({"budget": 43}) == {"session_budget": 43, "session_renew_every": None,
                                                 "session_renewals": 0}

    class Broken(dict):
        def get(self, *_a, **_k):
            raise RuntimeError("broken")
    assert rh.session_counts(Broken()) == empty          # never raises


def test_i_session_line():
    assert rh.session_line({}) is None
    assert rh.session_line(None) is None
    assert rh.session_line({"budget": None, "renew_every": None, "renewals": 0}) is None
    assert rh.session_line({"budget": 43, "renew_every": 30, "renewals": 31}) == (
        "H&M sessions: H&M answered 403 after 43 product(s) in one session; 31 new session(s), "
        "one every 30 product(s).")


def test_read_all_resets_session_stats():
    rh.SESSION_STATS.update({"budget": 7, "renew_every": 10, "renewals": 3, "stale": True})
    page = SessionPage(None)
    rh.read_all(page, make_products(5), sleep=noop, log=noop)
    assert rh.SESSION_STATS == {"budget": None, "renew_every": None, "renewals": 0}
