"""Task #413: the new-products build translates up to TRANSLATE_WORKERS products at once, TRANSLATE_AHEAD
products ahead of the build loop (run_new_products.Translations), and the new-products-day-filled check names
H&M's shortfall and, for a run from before the slow read, the H&M pages it really requested.
- never more than 4 translations at once, and really more than one (counted, not timed)
- chosen / spares / skips are the same as one at a time (TRANSLATE_WORKERS = 1) for the same translations
- one translate() per article key in a run (a failed one and a second colour page included)
- nothing is started once the build deadline is reached; a failed translation keeps its "translation: ..." skip
- ozon_translations.py appends never overlap; a dry run starts no thread and makes no model call
No network, no real sleeps: translate / generate_translation, the item builders and Ozon reads are fakes."""
import threading
import time
from collections import Counter
from types import SimpleNamespace

import pytest

import anthropic
import auto_translate
import health_new_products_fill_check as fill
import hm_catalog
import ozon_translations
import run_new_products as rnp
import upload_to_ozon

FAIL = "Model output was not valid JSON: x"


def _hm(article, sizes=2):
    return {"rec": {"article": article, "title": "t"}, "detail": {"sizes": sizes}}


def _ms(article, url, sizes=2):
    return {"url": url, "name": "Kazak", "sizes": sizes,
            "rows": [{"ms_article_code": article, "specs_json": "{}"}]}


def _remaining(total):
    return {"total": total, "plan_total": total, "per_category": {}, "fill_remainder": False}


@pytest.fixture
def builds(monkeypatch):
    """Item builders and Ozon reads faked; offer_ids from the H&M article / the M&S page URL."""
    box = {"log": [], "built": []}
    monkeypatch.setattr(ozon_translations, "PRODUCT_TRANSLATIONS", {})
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")

    def hm_items(rec, det, tr, rate, dims):
        box["built"].append(rec["article"])
        return [{"offer_id": f"HM-{rec['article']}-{i}", "price": "1", "name": tr["name"], "_stock": 2}
                for i in range(det["sizes"])]
    monkeypatch.setattr(hm_catalog, "build_items", hm_items)

    def ms_items(p, translations, dry_run, dup):
        box["built"].append(p["url"])
        return [{"offer_id": f"MS-{p['url']}-{i}", "price": "1", "name": "x", "_stock": 2}
                for i in range(p["sizes"])], None
    monkeypatch.setattr(rnp, "ms_items_for", ms_items)
    monkeypatch.setattr(upload_to_ozon, "find_existing_offer_ids", lambda ids: set())
    monkeypatch.setattr(upload_to_ozon, "package_dimensions", lambda title: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_article_codes_by_prefix", lambda: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_offer_ids_by_article", lambda: {})
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: SimpleNamespace(fake=True))
    monkeypatch.setattr(rnp, "log", lambda msg="": box["log"].append(msg))
    return box


def _fake_translate(calls, fail=(), hold=None):
    """A translate() stand-in: records each article; an article in `fail` gets FAIL. hold = (article, event):
    in a translation thread that article waits until the event is set (a later one finishes first)."""
    lock = threading.Lock()

    def fake(brand, article, name, specs, dry_run, client_box, report=None, men=False):
        with lock:
            calls.append(article)
        if hold and article == hold[0] and threading.current_thread() is not threading.main_thread():
            hold[1].wait(timeout=10)
        return (None, FAIL) if article in fail else ({"name": f"n-{article}"}, None)
    return fake


# --- up to 4 at once, never more --------------------------------------------------------------------------------

def test_up_to_four_translations_run_at_once_and_never_more(builds, monkeypatch):
    assert rnp.TRANSLATE_WORKERS == 4 and rnp.TRANSLATE_AHEAD == 8
    state = {"active": 0, "max": 0, "calls": 0, "threads": set()}
    lock = threading.Lock()
    meet = threading.Barrier(rnp.TRANSLATE_WORKERS, timeout=10)   # the first 4 must be running together

    def fake(brand, article, name, specs, dry_run, client_box, report=None, men=False):
        with lock:
            state["active"] += 1
            state["calls"] += 1
            state["max"] = max(state["max"], state["active"])
            state["threads"].add(threading.current_thread().name)
            n = state["calls"]
        try:
            if n <= rnp.TRANSLATE_WORKERS:
                meet.wait()
            return {"name": article}, None
        finally:
            with lock:
                state["active"] -= 1
    monkeypatch.setattr(rnp, "translate", fake)
    report = {}
    chosen, spares = rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(20)]}, {("H&M", "Dress"): 40},
                                        set(), _remaining(40), False, report)
    assert state["max"] == rnp.TRANSLATE_WORKERS                 # really 4 at once, never more
    assert state["calls"] == 20 and len(chosen) == 20
    assert all(name.startswith("translate") for name in state["threads"])
    assert report["translations"] == {"workers": 4, "generated": 20, "failed": 0, "ahead_unused": 0}
    assert "Translations: 20 generated (up to 4 at a time), 0 failed, 0 translated ahead but not built " \
           "(kept for a later run)" in builds["log"]


# --- the same picks as one at a time ----------------------------------------------------------------------------

def _scenario():
    ms = {"Top": [_ms("T1", "u1", 3), _ms("T1", "u2", 3), _ms(None, "u0", 2), _ms("T2", "u3", 2),
                  _ms("T3", "u4", 4), _ms("T4", "u5", 1), _ms("T5", "u6", 2)]}
    hm = {"Dress": [_hm("h0", 4), _hm("h1", 2), _hm("bad1", 2), _hm("h3", 3), _hm("bad1", 2), _hm("h5", 5),
                    _hm("h6", 1), _hm("h7", 2), _hm("h8", 3), _hm("h9", 2), _hm("h10", 2), _hm("h11", 1)],
          "Top": [_hm("t0", 2), _hm("t1", 3), _hm("t2", 2)],
          "Skirt": [_hm("s0", 2)]}                                  # no allocation, brand not open: never built
    want = {("H&M", "Dress"): 10, ("M&S", "Top"): 6, ("H&M", "Top"): 4}
    return ms, hm, want


def _run(monkeypatch, workers, fake):
    monkeypatch.setattr(rnp, "TRANSLATE_WORKERS", workers)
    monkeypatch.setattr(rnp, "translate", fake)
    ms, hm, want = _scenario()
    report = {}
    chosen, spares = rnp.pick_and_build(ms, hm, want, set(), _remaining(20), False, report)
    flat = lambda entries: [(b, l, [it["offer_id"] for it in items], src) for b, l, items, src in entries]  # noqa: E731
    return flat(chosen), flat(spares), report


def test_chosen_and_spares_are_the_same_as_one_at_a_time(builds, monkeypatch):
    calls1 = []
    one = _run(monkeypatch, 1, _fake_translate(calls1, fail={"bad1"}))
    calls4 = []
    later_first = threading.Event()
    fake4 = _fake_translate(calls4, fail={"bad1"}, hold=("h0", later_first))

    def fake(*a, **k):                                             # h0 finishes only after h3: out of order
        res = fake4(*a, **k)
        if a[1] == "h3":
            later_first.set()
        return res
    four = _run(monkeypatch, 4, fake)
    assert one[0] == four[0] and one[1] == four[1]                 # chosen, spares
    assert one[2]["skipped_at_build"] == four[2]["skipped_at_build"]
    assert one[2]["reserve"] == four[2]["reserve"]
    assert sum(len(e[2]) for e in four[0]) == 20
    # a failed translation keeps today's skip reason, for both pages of the article
    assert four[2]["skipped_at_build"][f"translation: {FAIL}"[:80]] == 2
    assert four[2]["skipped_at_build"]["translation: no article"] == 1
    # one translate() per article key, the failed one and the M&S article on two colour pages included
    assert max(Counter(calls1).values()) == 1 and max(Counter(calls4).values()) == 1
    assert set(calls1) <= set(calls4) and "s0" not in calls4
    assert one[2]["translations"]["workers"] == 1 and four[2]["translations"]["workers"] == 4
    t4 = four[2]["translations"]
    assert t4["failed"] == 1 and t4["generated"] == len(set(calls4)) - 1
    built_keys = {a for a in calls1}
    assert t4["ahead_unused"] == len(set(calls4) - built_keys)


def test_one_at_a_time_starts_no_thread(builds, monkeypatch):
    def no_pool(*a, **k):
        raise AssertionError("TRANSLATE_WORKERS 1 must not start a thread")
    monkeypatch.setattr(rnp, "ThreadPoolExecutor", no_pool)
    threads = []
    calls = []
    fake = _fake_translate(calls)

    def in_main(*a, **k):
        threads.append(threading.current_thread() is threading.main_thread())
        return fake(*a, **k)
    _chosen, _spares, report = _run(monkeypatch, 1, in_main)
    assert threads and all(threads)
    assert report["translations"]["ahead_unused"] == 0


# --- the build deadline -----------------------------------------------------------------------------------------

def test_nothing_is_started_once_the_deadline_is_reached(monkeypatch):
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: SimpleNamespace(fake=True))
    monkeypatch.setattr(ozon_translations, "PRODUCT_TRANSLATIONS", {})
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")
    calls = []
    monkeypatch.setattr(rnp, "translate", _fake_translate(calls))
    ticks = iter(range(100))
    tr = rnp.Translations(False, {}, {}, workers=4, ahead=8, deadline=3, clock=lambda: next(ticks))
    order = [("H&M", "Dress", _hm(f"a{i}")) for i in range(10)]
    tr.prefetch(order, 0)                                          # clock 0, 1, 2: started; 3: the deadline
    assert sorted(tr.jobs) == [("H&M", "a0"), ("H&M", "a1"), ("H&M", "a2")]
    tr.prefetch(order, 3)
    assert len(tr.jobs) == 3
    out = tr.finish()                                              # jobs not started yet are dropped
    assert set(calls) <= {"a0", "a1", "a2"} and len(calls) == len(set(calls))
    assert out == {"workers": 4, "generated": len(calls), "failed": 0, "ahead_unused": len(calls)}


def test_the_build_stops_at_the_deadline_and_starts_nothing_after_it(builds, monkeypatch):
    calls = []
    monkeypatch.setattr(rnp, "translate", _fake_translate(calls))
    box = {"t": 0}
    real_items = hm_catalog.build_items

    def items(rec, det, tr, rate, dims):
        out = real_items(rec, det, tr, rate, dims)
        if len(builds["built"]) == 3:
            box["t"] = 100                                         # the deadline passes after the 3rd product
        return out
    monkeypatch.setattr(hm_catalog, "build_items", items)
    report = {}
    chosen, _spares = rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(30)]}, {("H&M", "Dress"): 60},
                                         set(), _remaining(60), False, report, deadline=100,
                                         clock=lambda: box["t"])
    assert [e[3] for e in chosen] == ["a0", "a1", "a2"] and report["build_stopped"]["reason"] == "run_time_limit"
    # windows of 8 before the builds of a0, a1, a2: a0..a9 at most, nothing after the deadline
    assert set(calls) <= {f"a{i}" for i in range(10)} and max(Counter(calls).values()) == 1
    assert report["translations"]["ahead_unused"] == len(set(calls) - {"a0", "a1", "a2"})


def test_a_deadline_already_reached_translates_nothing(builds, monkeypatch):
    calls = []
    monkeypatch.setattr(rnp, "translate", _fake_translate(calls))

    def no_pool(*a, **k):
        raise AssertionError("no translation may start after the deadline")
    monkeypatch.setattr(rnp, "ThreadPoolExecutor", no_pool)
    report = {}
    chosen, spares = rnp.pick_and_build({}, {"Dress": [_hm("a0"), _hm("a1")]}, {("H&M", "Dress"): 10}, set(),
                                        _remaining(10), False, report, deadline=5, clock=lambda: 5)
    assert chosen == [] and spares == [] and calls == [] and "build_stopped" in report


# --- the real translate(): one writer of ozon_translations.py at a time -----------------------------------------

def _entry(n=400):
    return {"name": "Платье", "description": "Я" * n, "material_id": None, "material_text": "Хлопок",
            "material_composition": "Состав: хлопок", "care_text": "Уход", "hashtags": "#a #b #c #d #e"}


def test_appends_to_ozon_translations_never_overlap(builds, monkeypatch):
    meet = threading.Barrier(rnp.TRANSLATE_WORKERS, timeout=10)
    state = {"gen": 0, "inside": 0, "overlaps": 0, "unlocked": 0, "appended": []}
    lock = threading.Lock()

    def fake_generate(article, name, specs_json, client=None, brand="M&S"):
        with lock:
            state["gen"] += 1
            n = state["gen"]
        if n <= rnp.TRANSLATE_WORKERS:
            meet.wait()                                            # 4 answers arrive together
        return _entry(300 + n), None

    def fake_append(article, entry, path="ozon_translations.py"):
        with lock:
            state["inside"] += 1
            state["overlaps"] += state["inside"] > 1
        state["unlocked"] += not rnp._TRANSLATION_LOCK.locked()
        for _ in range(50):
            time.sleep(0)                                          # yield: another thread may try to come in
        state["appended"].append(article)
        with lock:
            state["inside"] -= 1
    monkeypatch.setattr(auto_translate, "generate_translation", fake_generate)
    monkeypatch.setattr(auto_translate, "append_translation_to_file", fake_append)
    report = {}
    chosen, _spares = rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(12)]}, {("H&M", "Dress"): 24},
                                         set(), _remaining(24), False, report)
    assert len(chosen) == 12 and state["gen"] == 12
    assert state["overlaps"] == 0 and state["unlocked"] == 0
    assert sorted(state["appended"]) == sorted(f"a{i}" for i in range(12))
    assert set(ozon_translations.PRODUCT_TRANSLATIONS) == {f"a{i}" for i in range(12)}
    assert report["new_descriptions"] == {"generated": 12, "min_chars": 301, "max_chars": 312}
    assert report["translations"] == {"workers": 4, "generated": 12, "failed": 0, "ahead_unused": 0}


def test_the_anthropic_client_is_made_once_for_all_threads(monkeypatch):
    made = []
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: made.append(1) or SimpleNamespace(n=len(made)))
    box = {}
    meet = threading.Barrier(6, timeout=10)
    got = []

    def worker():
        meet.wait()
        got.append(rnp.anthropic_client(box))
    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(made) == 1 and len({id(c) for c in got}) == 1


# --- a dry run: no thread, no model call ------------------------------------------------------------------------

def test_a_dry_run_starts_no_thread_and_makes_no_model_call(builds, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("a dry run must not start a thread or call the model")
    monkeypatch.setattr(rnp, "ThreadPoolExecutor", forbidden)
    monkeypatch.setattr(auto_translate, "generate_translation", forbidden)
    monkeypatch.setattr(anthropic, "Anthropic", forbidden)
    before = threading.active_count()
    report = {}
    chosen, _spares = rnp.pick_and_build({}, {"Dress": [_hm(f"a{i}") for i in range(10)]}, {("H&M", "Dress"): 20},
                                         set(), _remaining(20), True, report)
    assert len(chosen) == 10 and threading.active_count() == before
    assert report["translations"] == {"workers": 1, "generated": 0, "failed": 0, "ahead_unused": 0}
    assert "new_descriptions" not in report


# --- the fill check: H&M's shortfall, and a run from before the slow read ---------------------------------------

def _line_2026_12_16(**kw):
    """The relevant keys of the real 2026-12-16 history line (03:00 run, the code from before the slow read)."""
    rec = {
        "date": "2026-12-16", "dry_run": False, "state": "completed_with_errors",
        "plan": {"total": 1800, "left": 1800, "created_before": 0, "quota_left": 2000, "allocations": {
            "H&M/Men Pajama": 48, "H&M/Men Underwear": 13, "H&M/Men Underwear Set": 208, "H&M/Nightgown": 13,
            "H&M/Pajama": 22, "H&M/Poncho": 18, "H&M/Windbreaker": 20, "H&M/Blouse": 49, "H&M/Clothing Set": 43,
            "H&M/Dress": 43, "H&M/Jacket": 43, "H&M/Men Trousers": 43, "H&M/Shirt": 43, "H&M/Shorts": 43,
            "H&M/Skirt": 43, "H&M/Socks": 43, "H&M/Sweater": 43, "H&M/T-Shirt": 42, "H&M/Top": 42,
            "H&M/Trousers": 42, "H&M/Underwear": 24, "H&M/Underwear Set": 17, "M&S/Hoodie": 8,
            "M&S/Nightgown": 198, "M&S/Pajama": 4, "M&S/Underwear Set": 22, "M&S/Blouse": 42, "M&S/Coat": 42,
            "M&S/Dress": 42, "M&S/Jacket": 42, "M&S/Parka": 11, "M&S/Shirt": 42, "M&S/Shorts": 42,
            "M&S/Skirt": 42, "M&S/Socks": 42, "M&S/Sweater": 42, "M&S/Sweatshirt": 17, "M&S/T-Shirt": 42,
            "M&S/Tank Top": 40, "M&S/Top": 41, "M&S/Trousers": 41, "M&S/Underskirt": 36, "M&S/Underwear": 17},
            "open_brands": []},
        "created": {"M&S/Hoodie": 7, "M&S/Nightgown": 202, "M&S/Pajama": 4, "M&S/Underwear Set": 10,
                    "H&M/Pajama": 40, "H&M/Underwear Set": 176, "H&M/Underwear": 13, "H&M/Poncho": 16,
                    "H&M/Windbreaker": 18, "H&M/Nightgown": 9, "M&S/Blouse": 79, "M&S/Coat": 53, "M&S/Dress": 74,
                    "M&S/Jacket": 73, "M&S/Parka": 5, "M&S/Shirt": 78, "M&S/Shorts": 48, "M&S/Skirt": 77,
                    "M&S/Socks": 46, "M&S/Sweater": 73, "M&S/Sweatshirt": 17, "M&S/T-Shirt": 24,
                    "M&S/Tank Top": 57, "M&S/Top": 69, "M&S/Trousers": 38, "M&S/Underskirt": 5,
                    "M&S/Underwear": 12},
        "hm_blocked": "H&M product pages answered 403 even after a new session - H&M part stopped",
        "hm_reads": {"product_reads": 102, "failed": 13, "failed_403": 4, "session_resets": 8},
        "skipped_at_build": {
            "no size/colour could be mapped": 46,
            "translation: Model output was not valid JSON: Unterminated string starting at: l": 10,
            "offer_id already exists on Ozon": 3,
            "translation: Generated translation failed policy validation: description contain": 1,
            "variant clash with an item already built in this run": 2,
            "translation: No text content in model response.": 1,
            "translation: Model output was not valid JSON: Expecting value: line 1 column 551": 1,
            "translation: Model output was not valid JSON: Expecting value: line 1 column 773": 1}}
    rec.update(kw)
    return rec


def test_fill_check_names_hms_shortfall_and_the_pages_a_run_from_before_the_slow_read_requested():
    lines, problems = fill.check(_line_2026_12_16(), "2026-12-16")
    assert lines == ["New products 2026-12-16: completed_with_errors, created 1,323 of 1,800 (74%) - M&S 1,051, "
                     "H&M 272"]
    assert problems == [
        "PROBLEM: the run created 1,323 of the day's 1,800 offers, under 85% (H&M delivered 272 of its 945, nothing "
        "made up for it; dropped at build: no size/colour could be mapped 46, translation: Model output was not "
        "valid JSON: Unterminated string starting at: l 10, offer_id already exists on Ozon 3)",
        "PROBLEM: H&M blocked the read: H&M product pages answered 403 even after a new session - H&M part stopped "
        "(102 product page(s) requested, run from before the slow read)"]


def test_fill_check_says_what_the_ms_top_up_added():
    rec = _line_2026_12_16(ms_top_up={"hm_short": 673, "added": {"Top": 120, "Dress": 80}},
                           build_stopped={"reason": "run_time_limit", "at": "06:50:00"})
    problems = fill.check(rec, "2026-12-16")[1]
    assert problems[0].startswith("PROBLEM: the run created 1,323 of the day's 1,800 offers, under 85% (H&M "
                                  "delivered 272 of its 945, M&S top-up added 200; building stopped at the time "
                                  "limit; dropped at build: ")


def test_fill_check_no_hm_reason_when_hm_delivered_its_part_or_had_none():
    created = dict(_line_2026_12_16()["created"], **{"H&M/Underwear Set": 900})       # H&M 996 of its 945
    rec = _line_2026_12_16(created={k: v for k, v in created.items() if k.startswith("H&M/")})
    assert "H&M delivered" not in fill.check(rec, "2026-12-16")[1][0]
    no_allocations = _line_2026_12_16(plan={"total": 1800, "left": 1800})
    assert "H&M delivered" not in fill.check(no_allocations, "2026-12-16")[1][0]


def test_fill_check_slow_read_lines_keep_their_wording():
    rec = _line_2026_12_16(hm_slow={"groups": 3, "product_pages": 41})
    assert fill.check(rec, "2026-12-16")[1][1] == (
        "PROBLEM: H&M stopped the slow read: H&M product pages answered 403 even after a new session - H&M part "
        "stopped (41 product page(s) read before)")
    no_reads = _line_2026_12_16()
    del no_reads["hm_reads"]
    assert fill.check(no_reads, "2026-12-16")[1][1].endswith(
        "(0 product page(s) requested, run from before the slow read)")
