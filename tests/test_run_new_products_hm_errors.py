"""A broken H&M page must not kill the daily run (2026-11-27 03:00 crash).

Task #372: once hm_site.HMBrowser sets product_pages_blocked (3 products in a row still 403 right after a
new H&M session), hm_candidates stops the H&M part (no further listing or product read), keeps what it
found, counts the skip and sets report["hm_blocked"]; main() adds "H&M stopped early: ..." to the Telegram text
(task #370: every H&M stop's Telegram line starts "H&M stopped early")."""
import json
import sys
import types

import pytest

import hm_catalog
import run_new_products as rnp
from hm_site import HMBlocked, HMError
from ozon_mapping import TYPE_ID_PANTIES


class FakeHM:
    def __init__(self, broken_paths=(), broken_products=()):
        self.broken_paths, self.broken_products, self.calls = broken_paths, broken_products, []

    def listing(self, path, page):
        self.calls.append((path, page))
        if any(b in path for b in self.broken_paths) and page == 2:
            raise HMError(f"{path}?page=2: AbortError")
        return [{"article": f"{abs(hash(path)) % 10**6:06d}{page}{i:03d}"} for i in range(2)], 3

    def product(self, article):
        if article in self.broken_products:
            raise HMError("product page aborted")
        return {"sizes": 1}


def _setup(monkeypatch):
    monkeypatch.setitem(sys.modules, "hm_inventory", types.SimpleNamespace(live_hm_articles=lambda: set()))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"], "type_id": TYPE_ID_PANTIES,
                                                                 "price_try": 100})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: None)
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1])
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 100 * 1.5)
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    # these tests were written for the per-category sections (before 2026-12-14 every category reads the one
    # view-all section); they test the error handling, so they keep their own sections
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Underwear", ["ic-camasir"])
    monkeypatch.setitem(rnp.HM_SECTIONS_FOR, "Pajama", ["ev-kiyafetleri", "gecelik"])


def test_unreadable_listing_page_skips_section_not_run(monkeypatch):
    _setup(monkeypatch)
    hm = FakeHM(broken_paths=("ic-camasir",))
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, hm)
    assert len(out["Underwear"]) == 2                       # page 1 kept, rest of section skipped
    assert report["hm_skips"]["listing page unreadable"] == 1


class DeepHM(FakeHM):
    """30-page sections whose first 6 pages are already on Ozon (test run 2026-11-27 came up 96/100)."""
    def listing(self, path, page):
        self.calls.append((path, page))
        return [{"article": f"{abs(hash(path)) % 10**4:04d}{page:03d}{i:03d}", "old": page <= 6}
                for i in range(2)], 30


def test_reads_past_page_6_while_short_and_stops_when_covered(monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"], "type_id": TYPE_ID_PANTIES,
                                                                 "price_try": 100, "old": h["old"]})
    monkeypatch.setattr(hm_catalog, "skip_reason", lambda rec, live: "already on Ozon" if rec["old"] else None)
    monkeypatch.setattr(rnp, "hm_goal", lambda *a: 4 * 1.5)          # goal 4 * OVERSHOOT offers
    hm = DeepHM()
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, hm)
    goal = 4 * rnp.OVERSHOOT
    assert len(out["Underwear"]) >= goal
    assert max(p for _s, p in hm.calls) <= 6 + -(-goal // 2) + 1     # stopped soon after covering it
    assert max(p for _s, p in hm.calls) > 6


def test_unreadable_product_page_is_skipped(monkeypatch):
    _setup(monkeypatch)
    hm = FakeHM()
    first = f"{abs(hash('/tr_tr/kadin/urune-gore-satin-al/ic-camasir.html')) % 10**6:06d}1000"
    hm.broken_products = (first,)
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, hm)
    arts = [p["rec"]["article"] for p in out["Underwear"]]
    assert first not in arts and len(arts) == 5


# --- task #372: H&M product pages blocked even after a new session -----------------------------------------

class BlockingHM(FakeHM):
    """Product pages read fine for the first `ok` products, then answer 403; like hm_site.HMBrowser,
    product_pages_blocked is set on the 3rd blocked product in a row and later product() calls raise
    HMBlocked without a request."""

    def __init__(self, ok):
        super().__init__()
        self.ok, self.events, self.blocked_in_row = ok, [], 0
        self.product_pages_blocked = False

    def listing(self, path, page):
        self.events.append(("listing", path, page))
        return super().listing(path, page)

    def product(self, article):
        if self.product_pages_blocked:
            self.events.append(("product-not-sent", article))
            raise HMBlocked("H&M product pages blocked (403) - not read", 403)
        self.events.append(("product", article))
        if sum(1 for e in self.events if e[0] == "product") <= self.ok:
            self.blocked_in_row = 0
            return {"sizes": 1}
        self.blocked_in_row += 1
        if self.blocked_in_row >= 3:
            self.product_pages_blocked = True
        raise HMBlocked(f"/tr_tr/productpage.{article}.html: {{'status': 403}}", 403)


@pytest.fixture
def logs(monkeypatch):
    got = []
    monkeypatch.setattr(rnp, "log", lambda msg="": got.append(msg))
    return got


def test_product_pages_blocked_stops_the_hm_part(monkeypatch, logs):
    _setup(monkeypatch)
    hm = BlockingHM(ok=5)
    report = {"hm_found": {}}
    # Underwear: ic-camasir (3 pages x 2 products); Pajama: ev-kiyafetleri, gecelik
    out = rnp.hm_candidates(["Underwear", "Pajama"], {}, {}, report, hm)
    # products 1-5 fine, 6-8 blocked -> stop right after product 8: no further listing or product read
    assert hm.events[-1][0] == "product" and sum(1 for e in hm.events if e[0] == "product") == 8
    assert not any(e[0] == "product-not-sent" for e in hm.events)
    assert [e for e in hm.events if e[0] == "listing"] == [
        ("listing", "/tr_tr/kadin/urune-gore-satin-al/ic-camasir.html", 1),
        ("listing", "/tr_tr/kadin/urune-gore-satin-al/ic-camasir.html", 2),
        ("listing", "/tr_tr/kadin/urune-gore-satin-al/ic-camasir.html", 3),
        ("listing", "/tr_tr/kadin/urune-gore-satin-al/ev-kiyafetleri.html", 1)]
    assert report["hm_blocked"] == rnp.HM_PRODUCT_PAGES_BLOCKED == (
        "H&M product pages answered 403 even after a new session - H&M part stopped")
    assert report["hm_skips"]["product pages blocked (403)"] == 1
    assert report["hm_blocked_reads"] == 3 and "hm_stopped" not in report
    # products found before the block are kept, the per-label summary is still written
    assert len(out["Underwear"]) == 5 and out["Pajama"] == []
    assert report["hm_found"] == {"Underwear": {"products": 5, "offers_est": 5},
                                  "Pajama": {"products": 0, "offers_est": 0}}
    stop = "  ! H&M product pages blocked (403): H&M part stopped, 5 product(s) found before the block"
    assert logs.count(stop) == 1
    assert logs[-2:] == ["  H&M Underwear: 5 product(s) (~5 offer(s))", "  H&M Pajama: 0 product(s) (~0 offer(s))"]


def test_blocked_products_without_the_flag_go_on_as_before(monkeypatch, logs):
    _setup(monkeypatch)
    hm = FakeHM()
    first = f"{abs(hash('/tr_tr/kadin/urune-gore-satin-al/ic-camasir.html')) % 10**6:06d}1000"
    hm.broken_products = (first,)
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {}, {}, report, hm)
    assert len(out["Underwear"]) == 5
    assert "hm_blocked" not in report and "product pages blocked (403)" not in report["hm_skips"]
    assert not any("product pages blocked" in m for m in logs)


def test_flag_must_be_true_not_just_truthy(monkeypatch, logs):
    _setup(monkeypatch)
    hm = BlockingHM(ok=2)
    hm.product_pages_blocked = "no"      # never set by hm_site: only a real True stops the part
    hm.product = lambda article: (_ for _ in ()).throw(HMBlocked("x: {'status': 403}", 403))
    report = {"hm_found": {}}
    rnp.hm_candidates(["Underwear"], {}, {}, report, hm)
    assert "hm_blocked" not in report


# --- main(): the Telegram line -------------------------------------------------------------------------

def _main_with(monkeypatch, report_extra):
    sent = []

    def fake_run(dry_run=False, today=None, test_products=None, test_offers=None):
        rep = {"date": "2026-12-11", "dry_run": dry_run, "state": "completed", "started_at": "2026-12-11T03:00:00",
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


def test_main_telegram_has_the_hm_stopped_line_when_product_pages_were_blocked(monkeypatch, logs):
    line, sent = _main_with(monkeypatch, {"hm_blocked": rnp.HM_PRODUCT_PAGES_BLOCKED, "hm_blocked_reads": 3})
    assert len(sent) == 1
    assert ("\nH&M stopped early: H&M product pages answered 403 even after a new session - H&M part stopped"
            in sent[0])
    assert sent[0].count("H&M stopped early") == 1
    assert line["hm_blocked"] == rnp.HM_PRODUCT_PAGES_BLOCKED       # history line, through the report


def test_main_telegram_hm_stopped_line_is_cut_at_200(monkeypatch, logs):
    _line, sent = _main_with(monkeypatch, {"hm_blocked": "x" * 500})
    assert "\nH&M stopped early: " + "x" * 200 in sent[0] and "x" * 201 not in sent[0]


@pytest.mark.parametrize("extra", [
    {},
    {"hm_blocked_reads": 0},
    {"hm_blocked": ""},
    {"hm_blocked_reads": 20, "hm_stopped": {"reason": "blocked", "blocked_reads": 20, "sections_not_read": 7,
                                            "at": "04:12:00"}},
])
def test_main_telegram_no_hm_stopped_line_without_hm_blocked(monkeypatch, logs, extra):
    _line, sent = _main_with(monkeypatch, extra)
    assert len(sent) == 1 and "H&M stopped:" not in sent[0]
    assert rnp.HM_PRODUCT_PAGES_BLOCKED not in sent[0]
