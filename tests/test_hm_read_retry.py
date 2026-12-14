"""Task #326/#328: the H&M stock job recovers from a temporary H&M block.

2026-12-05 02:00: H&M answered the first 234 product pages with "page 200 no __NEXT_DATA__", then
read fine. Nothing re-read them, so 27% failed -> ABORT -> 63% H&M cost -> 05:00 skipped H&M.
Now read_products() re-warms on the home page after 10 failures in a row and re-reads every
failed product in a retry pass.

Offline only: a scripted FakePage stands in for the Playwright page; playwright is never
imported, Ozon is never called and sleep is a no-op.
"""
import json
import sys
from collections import Counter

import pytest

import refresh_hm_stock as rh

BLOCKED = {"status": 200, "error": "no __NEXT_DATA__"}


def noop(*_a, **_k):
    return None


def ok_page(art):
    return {"status": 200, "variations": {art: [[art + "002", "S"], [art + "003", "M"]]},
            "prices": {art: 499.99}}


def ok_avail(pn, _n=0):
    return {"status": 200, "body": {"availability": [pn + "001002"], "fewPieceLeft": []}}


class FakePage:
    """Scripted stand-in for a Playwright page; records every call.

    page_fn(article, n) / avail_fn(pn, n): n = how often that article / pn was read before.
    A returned Exception instance is raised instead of returned."""

    def __init__(self, page_fn, avail_fn=ok_avail, goto_error=None):
        self.page_fn, self.avail_fn, self.goto_error = page_fn, avail_fn, goto_error
        self.calls = []
        self.page_reads = Counter()
        self.avail_reads = Counter()

    def evaluate(self, js, arg):
        if js == rh.JS_PAGE:
            n = self.page_reads[arg]
            self.page_reads[arg] += 1
            self.calls.append(("page", arg))
            r = self.page_fn(arg, n)
        elif js == rh.JS_AVAIL:
            n = self.avail_reads[arg]
            self.avail_reads[arg] += 1
            self.calls.append(("avail", arg))
            r = self.avail_fn(arg, n)
        else:
            raise AssertionError("unexpected script")
        if isinstance(r, Exception):
            raise r
        return r

    def goto(self, url, wait_until=None, timeout=None):
        self.calls.append(("goto", url, wait_until, timeout))
        if self.goto_error is not None:
            raise self.goto_error

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))

    @property
    def gotos(self):
        return [c for c in self.calls if c[0] == "goto"]

    @property
    def waits(self):
        return [c[1] for c in self.calls if c[0] == "wait"]

    def page_reads_before(self, nth_goto):
        """JS_PAGE evaluations before the nth (1-based) goto."""
        seen = reads = 0
        for c in self.calls:
            if c[0] == "goto":
                seen += 1
                if seen == nth_goto:
                    return reads
            elif c[0] == "page":
                reads += 1
        raise AssertionError(f"only {seen} goto(s)")


def first_n_page_reads_blocked(n):
    """The first n JS_PAGE evaluations of the run are blocked, every later one reads fine."""
    count = {"page": 0}

    def page_fn(art, _n):
        count["page"] += 1
        return BLOCKED if count["page"] <= n else ok_page(art)
    return page_fn


def make_products(n):
    return {f"{1000000 + i:07d}": [f"{1000000 + i:07d}001"] for i in range(n)}


def run(page, products):
    logs = []
    out, stats = rh.read_products(page, products, sleep=noop, log=logs.append)
    return out, stats, logs


def fail_share(out):
    """The share main() aborts on."""
    failed = [pn for pn, r in out.items() if "error" in r]
    return len(failed) / len(out)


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
    rh.READ_STATS.clear()


# --- constants (no threshold loosened) ------------------------------------------------------

def test_constants():
    assert rh.MAX_READ_FAIL_SHARE == 0.20
    assert rh.REWARM_AFTER_FAILS == 10
    assert rh.REWARM_WAIT_MS == 30000
    assert rh.MAX_REWARMS == 5
    assert rh.RETRY_STOP_AFTER_FAILS == 20


def test_js_page_keeps_price_fields_and_returns_title():
    assert "whitePriceValue" in rh.JS_PAGE and "redPriceValue" in rh.JS_PAGE and "prices" in rh.JS_PAGE
    assert "no __NEXT_DATA__" in rh.JS_PAGE and "title" in rh.JS_PAGE and "slice(0, 80)" in rh.JS_PAGE


# --- the 2026-12-05 case ------------------------------------------------------------------

def test_234_blocked_at_start_all_recovered_no_abort():
    products = make_products(862)
    page = FakePage(first_n_page_reads_blocked(234))
    out, stats, logs = run(page, products)

    assert set(out) == set(products)
    assert [pn for pn, r in out.items() if "error" in r] == []
    assert stats["retried"] == 234 and stats["recovered"] == 234
    assert stats["rewarms"] == 6          # 5 in the first pass (capped) + 1 before the retry pass
    assert len(page.gotos) == 6
    assert fail_share(out) == 0 and not fail_share(out) > rh.MAX_READ_FAIL_SHARE
    assert "Retry pass: re-reading 234 failed H&M product(s)..." in logs
    assert "Retry pass: 234 of 234 read on the second try." in logs
    assert "  H&M: 10 reads failed in a row - re-warming on the home page (1/5)" in logs
    assert any("(5/5)" in m for m in logs) and not any("(6/5)" in m for m in logs)
    # every product has its cost again
    parsed = {f"HM-{a}-S": rh.parse_offer(f"HM-{a}-S") for arts in products.values() for a in arts}
    assert len(rh.hm_cost_rows(parsed, out, "2026-12-05")) == 862


def test_first_pass_log_lines_unchanged():
    products = make_products(30)
    page = FakePage(first_n_page_reads_blocked(2))
    _out, _stats, logs = run(page, products)
    first_pass = [m for m in logs if m.startswith("  [")]
    assert first_pass == ["  [1/30] 1000000: page 200 no __NEXT_DATA__",
                          "  [2/30] 1000001: page 200 no __NEXT_DATA__",
                          "  [25/30] 1000024: ok"]


# --- re-warm ------------------------------------------------------------------------------

def test_rewarm_after_10_failures_in_a_row():
    products = make_products(40)
    page = FakePage(first_n_page_reads_blocked(10))
    out, stats, _logs = run(page, products)
    assert page.page_reads_before(1) == 10           # home page right after the 10th failure
    assert page.gotos[0][1:] == (rh.HM_HOME, "domcontentloaded", 60000)
    assert page.waits[0] == rh.REWARM_WAIT_MS
    assert len(page.gotos) == 2                       # 1 re-warm + 1 before the retry pass
    assert stats == {"rewarms": 2, "retried": 10, "recovered": 10}
    assert not any("error" in r for r in out.values())


def test_streak_resets_on_a_good_read():
    # 9 fail, 1 ok, 9 fail, 1 ok, ...: never 10 in a row -> no first-pass re-warm
    count = {"page": 0}

    def page_fn(art, n):
        count["page"] += 1
        if n == 0 and count["page"] % 10 != 0:
            return BLOCKED
        return ok_page(art)
    products = make_products(50)
    page = FakePage(page_fn)
    out, stats, _logs = run(page, products)
    assert len(page.gotos) == 1                       # only the retry pass warm-up
    assert page.page_reads_before(1) == 50
    assert stats == {"rewarms": 1, "retried": 45, "recovered": 45}
    assert not any("error" in r for r in out.values())


def test_rewarms_capped_at_5_plus_1_and_retry_stops_after_20_when_still_blocked():
    products = make_products(100)
    page = FakePage(lambda art, n: BLOCKED)
    out, stats, logs = run(page, products)
    # first pass: re-warms after products 10, 20, 30, 40, 50 only; then 1 before the retry pass
    assert [page.page_reads_before(k) for k in range(1, 7)] == [10, 20, 30, 40, 50, 100]
    assert len(page.gotos) == 6
    assert page.waits == [rh.REWARM_WAIT_MS] * 6
    assert stats == {"rewarms": 6, "retried": 20, "recovered": 0}
    assert all("error" in r for r in out.values())
    assert any("retry pass stopped: H&M still not readable" in m for m in logs)
    assert "Retry pass: 0 of 100 read on the second try." in logs
    # retry pass gave up: only the first 20 failed products were read twice
    assert [page.page_reads[f"{1000000 + i:07d}001"] for i in range(100)] == [2] * 20 + [1] * 80
    assert fail_share(out) > rh.MAX_READ_FAIL_SHARE   # main() still aborts


def test_retry_streak_resets_on_a_recovered_read():
    products = make_products(45)

    def page_fn(art, n):
        if n == 0:
            return BLOCKED
        idx = int(art[:7]) - 1000000
        return ok_page(art) if idx in (19, 39) else BLOCKED   # 19 fail, ok, 19 fail, ok, 5 fail
    page = FakePage(page_fn)
    out, stats, logs = run(page, products)
    assert stats["retried"] == 45 and stats["recovered"] == 2
    assert not any("retry pass stopped" in m for m in logs)
    assert [pn for pn, r in out.items() if "error" not in r] == ["1000019", "1000039"]


def test_ok_products_never_read_again():
    products = make_products(30)
    bad = {"1000003001", "1000017001", "1000029001"}

    def page_fn(art, n):
        return BLOCKED if art in bad and n == 0 else ok_page(art)
    page = FakePage(page_fn)
    out, stats, _logs = run(page, products)
    for pn, arts in products.items():
        expected = 2 if arts[0] in bad else 1
        assert page.page_reads[arts[0]] == expected, pn
        assert page.avail_reads[pn] == 1, pn          # failed page read -> no availability read
    assert stats == {"rewarms": 1, "retried": 3, "recovered": 3}
    assert not any("error" in r for r in out.values())


def test_product_failing_twice_keeps_its_new_error():
    products = make_products(5)

    def page_fn(art, n):
        if art == "1000002001":
            return {"status": 403} if n == 0 else {"status": 429}
        return ok_page(art)
    page = FakePage(page_fn)
    out, stats, logs = run(page, products)
    assert out["1000002"] == {"error": "page 429"}
    assert stats == {"rewarms": 1, "retried": 1, "recovered": 0}
    assert "Retry pass: 0 of 1 read on the second try." in logs


def test_no_failures_no_retry_pass_no_rewarm():
    products = make_products(5)
    page = FakePage(lambda art, n: ok_page(art))
    out, stats, logs = run(page, products)
    assert page.gotos == [] and stats == {"rewarms": 0, "retried": 0, "recovered": 0}
    assert not any("Retry pass" in m for m in logs)
    assert out["1000000"]["avail"] == {"1000000001002"}


# --- warm_up ------------------------------------------------------------------------------

def test_warm_up_ok():
    page = FakePage(lambda art, n: ok_page(art))
    assert rh.warm_up(page, 1234, log=noop) is True
    assert page.calls == [("goto", rh.HM_HOME, "domcontentloaded", 60000), ("wait", 1234)]


def test_warm_up_goto_raises_is_caught():
    logs = []
    page = FakePage(lambda art, n: ok_page(art), goto_error=TimeoutError("Timeout 60000ms exceeded"))
    assert rh.warm_up(page, 1000, log=logs.append) is False
    assert any("warm-up failed" in m and "TimeoutError" in m for m in logs)
    assert page.waits == []


def test_read_products_survives_a_failing_warm_up():
    products = make_products(30)
    page = FakePage(first_n_page_reads_blocked(12), goto_error=RuntimeError("net::ERR_ABORTED"))
    out, stats, logs = run(page, products)
    assert len(page.gotos) == 2
    assert stats == {"rewarms": 2, "retried": 12, "recovered": 12}
    assert not any("error" in r for r in out.values())
    assert sum("warm-up failed" in m for m in logs) == 2


# --- read_product keeps today's rules -----------------------------------------------------

def test_read_product_ok():
    page = FakePage(lambda art, n: {**ok_page(art), "prices": {art: 0}})
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert res == {"sizes": {"1000000001": {"S": "1000000001002", "M": "1000000001003"}},
                   "prices": {"1000000001": None}, "avail": {"1000000001002"}, "few": set()}


def test_read_product_404_tries_next_colour():
    sleeps = []
    page = FakePage(lambda art, n: {"status": 404} if art == "1000000001" else ok_page(art))
    res = rh.read_product(page, "1000000", ["1000000001", "1000000002"], sleep=sleeps.append)
    assert [c[1] for c in page.calls if c[0] == "page"] == ["1000000001", "1000000002"]
    assert sleeps == [rh.PAUSE]
    assert "error" not in res and "gone" not in res
    assert set(res["sizes"]) == {"1000000002"} and res["prices"] == {"1000000002": 499.99}


def test_read_product_gone():
    page = FakePage(lambda art, n: {"status": 404},
                    avail_fn=lambda pn, n: {"status": 200, "body": {"availability": ["9999999001002"]}})
    res = rh.read_product(page, "1000000", ["1000000001", "1000000002"], sleep=noop)
    assert res == {"sizes": {}, "prices": {}, "avail": {"9999999001002"}, "few": set(), "gone": True}


def test_read_product_gone_and_availability_404_is_gone():
    page = FakePage(lambda art, n: {"status": 404}, avail_fn=lambda pn, n: {"status": 404, "body": None})
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert res == {"sizes": {}, "prices": {}, "avail": set(), "few": set(), "gone": True}


def test_read_product_availability_500_is_error():
    page = FakePage(lambda art, n: ok_page(art), avail_fn=lambda pn, n: {"status": 500, "body": None})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "availability 500"}


def test_read_product_availability_404_on_a_live_page_is_error():
    page = FakePage(lambda art, n: ok_page(art), avail_fn=lambda pn, n: {"status": 404, "body": None})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "availability 404"}


def test_read_product_gone_but_stock_feed_lists_sizes_is_error():
    page = FakePage(lambda art, n: {"status": 404},
                    avail_fn=lambda pn, n: {"status": 200, "body": {"availability": ["1000000001002"]}})
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert res == {"error": "page gone but stock feed lists sizes"}


def test_read_product_exception_is_error():
    page = FakePage(lambda art, n: RuntimeError("Target page, context or browser has been closed " + "x" * 200))
    res = rh.read_product(page, "1000000", ["1000000001"], sleep=noop)
    assert res["error"].startswith("RuntimeError: Target page")
    assert len(res["error"]) == len("RuntimeError: ") + 120


def test_read_product_page_errors_and_title():
    page = FakePage(lambda art, n: {"status": 403})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "page 403"}
    assert page.avail_reads == Counter()          # no availability read after a failed page
    page = FakePage(lambda art, n: BLOCKED)
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "page 200 no __NEXT_DATA__"}
    page = FakePage(lambda art, n: {**BLOCKED, "title": "  Access\n Denied  "})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {
        "error": "page 200 no __NEXT_DATA__ (title: Access Denied)"}
    page = FakePage(lambda art, n: {"status": 200, "error": "parse: SyntaxError", "title": ""})
    assert rh.read_product(page, "1000000", ["1000000001"], sleep=noop) == {"error": "page 200 parse: SyntaxError"}


def test_page_error_text_caps_title_at_80():
    text = rh.page_error_text({"status": 200, "error": "no __NEXT_DATA__", "title": "T" * 200})
    assert text == "page 200 no __NEXT_DATA__ (title: " + "T" * 80 + ")"


# --- main(): the 20% rule uses the final results; history keys only grow ------------------

OLD_HISTORY_KEYS = {"date", "offers_live", "skipped_not_created", "products_read", "products_read_failed",
                    "decisions", "routing_skipped", "push_rows_ok", "push_rows_failed",
                    "products_push_failed", "stock_changed", "archived_gone", "archive_refused",
                    "hm_cost_captured", "hm_cost_share", "examples"}
NEW_HISTORY_KEYS = {"read_rewarms", "read_retried", "read_recovered",
                    # task #327 (same incident), also additive
                    "products_retried", "products_recovered_on_retry", "block_pauses",
                    # task #339 (HTTP 403 hard block), also additive
                    "session_resets", "block_cooldowns", "not_read_blocked", "home_status",
                    # task #368, additive
                    "session_budget", "session_renew_every", "session_renewals",
                    # task #394 (stock on Ozon only 0, 1 or 2), additive
                    "stock_cap", "stock_levels", "max_stock_pushed"}


def _setup_main(monkeypatch, tmp_path, n_products, page, argv):
    monkeypatch.chdir(tmp_path)               # detail, history and cost files go to tmp_path
    products = make_products(n_products)
    offers = [f"HM-{a}-S" for arts in products.values() for a in arts]
    monkeypatch.setattr(rh, "live_hm_offer_ids", lambda: list(offers))

    def fake_read_hm(prods):               # read_hm() without Chrome: same READ_STATS handling
        rh.READ_STATS.clear()
        out, stats = rh.read_products(page, prods, sleep=noop, log=noop)
        rh.READ_STATS.update(stats)
        return out
    monkeypatch.setattr(rh, "read_hm", fake_read_hm)
    monkeypatch.setattr(sys, "argv", argv)
    return offers


def test_main_dry_run_234_blocked_no_abort(monkeypatch, tmp_path, capsys):
    offers = _setup_main(monkeypatch, tmp_path, 862, FakePage(first_n_page_reads_blocked(234)),
                         ["refresh_hm_stock.py"])
    assert rh.main() == 0
    out = capsys.readouterr().out
    assert "ABORT" not in out and "DRY RUN" in out
    assert "Read 862 of 862 H&M product(s); 0 failed." in out
    detail = json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))
    assert detail["read_failed_products"] == [] and len(detail["decisions"]) == len(offers)
    assert len((tmp_path / "hm_price_history.jsonl").read_text(encoding="utf-8").splitlines()) == 862
    assert not (tmp_path / rh.HISTORY_FILE).exists()      # dry run: no history line


def test_main_still_aborts_when_h_and_m_stays_blocked(monkeypatch, tmp_path, capsys):
    _setup_main(monkeypatch, tmp_path, 50, FakePage(lambda art, n: BLOCKED), ["refresh_hm_stock.py", "--apply"])
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: pytest.fail("pushed after ABORT"))
    assert rh.main() == 2
    out = capsys.readouterr().out
    assert "ABORT: 50/50 products could not be read" in out
    assert not (tmp_path / rh.HISTORY_FILE).exists()


def test_main_apply_history_keys_are_additive(monkeypatch, tmp_path, capsys):
    _setup_main(monkeypatch, tmp_path, 30, FakePage(first_n_page_reads_blocked(12)),
                ["refresh_hm_stock.py", "--apply"])
    pushed = []
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: (pushed.append(routed), (len(routed), 0))[1])
    monkeypatch.setattr(rh, "archive_offer_ids", lambda *a, **k: pytest.fail("nothing is gone"))
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
    assert rh.main() == 0
    assert len(pushed) == 1 and len(pushed[0]) == 30
    line = json.loads((tmp_path / rh.HISTORY_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert set(line) == OLD_HISTORY_KEYS | NEW_HISTORY_KEYS
    assert line["products_read"] == 30 and line["products_read_failed"] == 0
    assert line["stock_changed"] == 30 and line["offers_live"] == 30
    assert (line["read_rewarms"], line["read_retried"], line["read_recovered"]) == (2, 12, 12)
    assert (line["products_retried"], line["products_recovered_on_retry"], line["block_pauses"]) == (12, 12, 1)
    out = capsys.readouterr().out
    assert "Read 30 of 30 H&M product(s); 0 failed." in out and "Done." in out


# --- task #329: hm_stock_last_run.json says whether the run pushed ---------------------------------

def _detail(tmp_path):
    return json.loads((tmp_path / rh.DETAIL_FILE).read_text(encoding="utf-8"))


def test_detail_payload_keeps_old_keys_and_adds_apply_pushed():
    from datetime import datetime
    now = datetime(2026, 12, 5, 2, 40, 1, 999)
    decisions = {"HM-1000000001-S": {"stock": 5, "why": "in_stock"}}
    p = rh.detail_payload(decisions, ["1000001"], apply=True, pushed=False, now=now)
    assert p == {"date": "2026-12-05T02:40:01", "decisions": decisions,
                 "read_failed_products": ["1000001"], "apply": True, "pushed": False}
    p = rh.detail_payload({}, [], apply=0, pushed=1, now=now)
    assert p["apply"] is False and p["pushed"] is True
    assert isinstance(rh.detail_payload({}, [], False, False)["date"], str)   # now defaults to datetime.now()


def test_main_dry_run_detail_is_not_pushed(monkeypatch, tmp_path, capsys):
    offers = _setup_main(monkeypatch, tmp_path, 5, FakePage(lambda art, n: ok_page(art)), ["refresh_hm_stock.py"])
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: pytest.fail("dry run pushed"))
    assert rh.main() == 0
    detail = _detail(tmp_path)
    assert (detail["apply"], detail["pushed"]) == (False, False)
    assert set(detail) == {"date", "decisions", "read_failed_products", "apply", "pushed"}
    assert len(detail["decisions"]) == len(offers) and detail["read_failed_products"] == []


def test_main_abort_detail_is_not_pushed(monkeypatch, tmp_path, capsys):
    _setup_main(monkeypatch, tmp_path, 50, FakePage(lambda art, n: BLOCKED), ["refresh_hm_stock.py", "--apply"])
    monkeypatch.setattr(rh, "push_stock_updates", lambda routed: pytest.fail("pushed after ABORT"))
    assert rh.main() == 2
    detail = _detail(tmp_path)
    assert (detail["apply"], detail["pushed"]) == (True, False)
    assert len(detail["read_failed_products"]) == 50


def test_main_apply_detail_is_pushed_only_after_the_push(monkeypatch, tmp_path, capsys):
    offers = _setup_main(monkeypatch, tmp_path, 5, FakePage(lambda art, n: ok_page(art)),
                         ["refresh_hm_stock.py", "--apply"])
    seen_at_push = []

    def fake_push(routed):
        seen_at_push.append(_detail(tmp_path))
        return len(routed), 0
    monkeypatch.setattr(rh, "build_routed_stock_updates", lambda stock_map: (dict(stock_map), []))
    monkeypatch.setattr(rh, "snapshot_ozon_stock", lambda ids: {o: 0 for o in ids})
    monkeypatch.setattr(rh, "push_stock_updates", fake_push)
    monkeypatch.setattr(rh, "archive_offer_ids", lambda *a, **k: pytest.fail("nothing is gone"))
    monkeypatch.setattr(rh, "FAILED_OFFER_IDS", set())
    assert rh.main() == 0
    assert len(seen_at_push) == 1 and seen_at_push[0]["pushed"] is False   # before the push: not yet
    detail = _detail(tmp_path)
    assert (detail["apply"], detail["pushed"]) == (True, True)
    before = seen_at_push[0]
    for key in ("date", "decisions", "read_failed_products"):
        assert detail[key] == before[key]
    assert len(detail["decisions"]) == len(offers)
