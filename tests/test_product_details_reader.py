"""Offline tests for product_details_reader.py (task #438): the slow detail reader. The sites are faked (a fake
crawler.extract_product and a fake H&M browser); the database is a tmp product_db.sqlite built through
product_db's own sync (conftest points every file of the reader at tmp_path and sets the pauses to 0)."""
import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import hm_chrome_lock
import product_db as pdb
import product_details_reader as pdr
import product_register
from hm_site import HMBlocked, HMError

ROOT = Path(__file__).resolve().parent.parent
BUILT = "2026-12-19T00:30:00"
DONE_RE = re.compile(r"^Done\. Product details \d{4}-\d\d-\d\d \d\d:\d\d: M&S read \d+ \(failed \d+\), H&M read \d+ "
                     r"\(failed \d+, blocked (yes|no)\); still waiting: M&S \d+, H&M \d+\.$")
SKIP_RE = re.compile(r"^Done\. Product details \d{4}-\d\d-\d\d \d\d:\d\d skipped \(.+\)\.$")


class Clock:
    def __init__(self, at):
        self.t, self.sleeps = datetime.fromisoformat(at), []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)


def ms_entry(n, label="Dress", **kw):
    e = {"brand": "M&S", "url": f"https://www.marksandspencer.com.tr/urun-{n}/", "article": f"T4100{n:04d}",
         "sku": f"90000{n:04d}", "name": f"Elbise {n}", "department": "Women", "category": label, "label": label,
         "supported": True, "on_ozon": False, "price_try": 999.0, "sizes": 3, "offers": 2, "source": "tum-urunler"}
    e["key"] = e["url"]
    e.update(kw)
    return e


def hm_entry(n, label="Dress", **kw):
    art = f"13{n:05d}001"
    e = {"brand": "H&M", "key": art, "article": art, "sku": None, "name": f"H&M Elbise {n}",
         "url": f"https://www2.hm.com/tr_tr/productpage.{art}.html", "department": "Women", "category": label,
         "label": label, "supported": True, "on_ozon": False, "price_try": 799.0, "sizes": 4, "offers": 3,
         "source": "view-all"}
    e.update(kw)
    return e


def make_db(entries, built=BUILT):
    result, err = pdb.sync_from_site_products({"built_at": built, "sources": {}, "products": entries}, now=built)
    assert err is None, err
    return pdb.db_path()


def ms_rows(entry, code=None, sizes=(("8 (UK 8)", 3), ("10 (UK 10)", 0))):
    specs = {"Renk": "Lacivert", "Ürün Açıklaması": "Yumuşak pamuklu örme elbise.",
             "Ürün Detayı": ["Bisiklet yaka", "Uzun kollu"], "Kumaş İçeriği": "%100 pamuk",
             "Bakım Talimatları": ["30°C'de yıkayınız"], "Kalıp": "Regular"}
    base = {"url": entry["url"], "parent_sku": entry["sku"],
            "ms_article_code": entry["article"] if code is None else (code or None),
            "ms_article_code_source": "unique_product_id", "gtin": None, "name": entry["name"], "brand": "M&S",
            "description": "kısa", "color": "Lacivert", "price": "1299.95", "currency": "TRY",
            "availability": "InStock", "rating_value": None, "review_count": None,
            "image_urls": "https://img/a.jpg | https://img/b.jpg",
            "specs_json": json.dumps(specs, ensure_ascii=False)}
    return [{**base, "variant_sku": f"{entry['sku']}{i}", "size_value": label.split()[0], "size_label": label,
             "stock_count": stock, "in_stock": bool(stock)} for i, (label, stock) in enumerate(sizes)]


class FakeMS:
    """A fake crawler.extract_product: {url: rows | None | Exception | [answers in order]}."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url):
        self.calls.append(url)
        val = self.pages.get(url)
        if isinstance(val, tuple):          # answers in order (the last one repeats)
            n = self.calls.count(url)
            val = val[min(n, len(val)) - 1]
        if isinstance(val, Exception):
            raise val
        return val


class HTTPErr(Exception):
    def __init__(self, status):
        super().__init__(f"{status} Client Error")
        self.response = type("R", (), {"status_code": status})()


def hm_detail(article, **kw):
    v = {"name": "Koyu kırmızı", "description": "Rahat kesim örme elbise.",
         "compositions": ["Pamuk %95, Elastan %5"], "careInstructions": ["40°C'de makinede yıkayın"],
         "sizes": [{"sizeCode": f"{article}001", "name": "S"}, {"sizeCode": f"{article}002", "name": "M"}],
         "whitePriceValue": "999.00", "redPriceValue": "699.00", "priceCurrency": "TRY",
         "images": [{"baseUrl": "https://image.hm.com/1.jpg"}, {"baseUrl": "https://image.hm.com/2.jpg"},
                    {"baseUrl": "http://not-https/x.jpg"}],
         "productAttributes": {"fits": ["Regular fit"], "sleeveLength": ["Uzun kollu"]}}
    v.update(kw)
    return {"details": {"productName": "Örme Elbise", "variations": {article: v}, "productAttributes": {}},
            "variation": v}


class FakeHM:
    """A fake hm_site.HMBrowser: product() answers from {article: detail | None | Exception}; any other
    article gets a normal detail."""

    def __init__(self, pages=None, busy=False, home_blocked=False):
        self.pages, self.busy = pages or {}, busy
        self.home_state = {"status": 403 if home_blocked else 200, "title": "", "blocked": home_blocked}
        self.product_pages_blocked = False
        self.renewals = 0
        self.window_stats = None
        self.opened = self.closed = 0
        self.calls = []

    def __enter__(self):
        if self.busy:
            raise hm_chrome_lock.ChromeBusy("H&M Chrome still in use by hm_rolling_stock")
        self.opened += 1
        return self

    def __exit__(self, *exc):
        self.closed += 1
        self.window_stats = {"mode": "hidden", "foreground_taken": False}
        return False

    def product(self, article):
        self.calls.append(article)
        val = self.pages.get(article, "ok")
        if isinstance(val, Exception):
            raise val
        return hm_detail(article) if val == "ok" else val


def go(argv=(), at="2026-12-20T10:20:00", ms=None, hm=None, clock=None):
    clock = clock or Clock(at)
    lines = []
    ms = ms if ms is not None else FakeMS({})
    hm = hm if hm is not None else FakeHM()
    code = pdr.run(list(argv), now=clock.now, sleep=clock.sleep, gap=lambda a, b: b,
                   open_browser=lambda log: hm, fetch_ms=ms, log=lines.append)
    return code, lines, clock


def detail_row(brand, key):
    conn = pdb.connect(pdb.db_path(), readonly=True)
    try:
        d = conn.execute("SELECT * FROM product_details WHERE brand = ? AND product_key = ?", (brand, key)).fetchone()
        p = conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?", (brand, key)).fetchone()
        return (dict(d) if d else None), dict(p)
    finally:
        conn.close()


def set_product(brand, key, **cols):
    conn = pdb.connect(pdb.db_path())
    try:
        assert pdb.migrate(conn) is None
        conn.execute(f"UPDATE products SET {', '.join(c + ' = ?' for c in cols)} WHERE brand = ? AND "
                     f"product_key = ?", list(cols.values()) + [brand, key])
    finally:
        conn.close()


def history():
    return pdr.read_history()


# --- the queue and the dry run ------------------------------------------------------------------------------

def test_dry_run_lists_urgent_first_skips_never_and_touches_nothing():
    a, b, c, d = ms_entry(1, "Dress"), ms_entry(2, "Skirt"), ms_entry(3, "Socks"), ms_entry(4, "Dress")
    on_ozon, kids = ms_entry(5, on_ozon=True), ms_entry(6, supported=False, department="Kids")
    make_db([a, b, c, d, on_ozon, kids, hm_entry(1)])
    with open(pdr.RULES_FILE, "w", encoding="utf-8") as f:
        json.dump({"priorities": {"M&S/Skirt": "urgent", "M&S/Socks": "never"}}, f)
    before = os.path.getmtime(pdb.db_path())
    ms, hm = FakeMS({}), FakeHM()
    code, lines, _ = go(["--dry-run"], ms=ms, hm=hm)
    assert code == 0 and ms.calls == [] and hm.opened == 0 and hm.calls == []
    listed = [ln.split()[3] for ln in lines if ln.startswith("  M&S ")]
    assert listed == [b["sku"], a["sku"], d["sku"]]          # urgent Skirt first, never Socks not listed
    assert any("1 in categories set to never (not read)" in ln for ln in lines if ln.startswith("M&S:"))
    assert lines[-1].startswith("Done (dry run). Product details 2026-12-20 10:20: would read M&S 3, H&M 1; "
                                "waiting: M&S 3, H&M 1.")
    assert not os.path.exists(pdr.HISTORY_FILE) and not os.path.exists(pdr.STATE_FILE)
    assert not os.path.exists(pdr.LOCK_FILE) and os.path.getmtime(pdb.db_path()) == before


def test_dry_run_without_a_database_and_night_note():
    code, lines, _ = go(["--dry-run"])
    assert code == 0 and "nothing to read (no product database)" in lines[-1]
    make_db([ms_entry(1), hm_entry(1)])
    code, lines, _ = go(["--dry-run"], at="2026-12-20T02:20:00")
    text = "\n".join(lines)
    assert "would read no M&S page: quiet hours 00:05-07:00" in text
    assert "would read no H&M page: quiet hours 00:05-05:00" in text


def test_never_read_before_tried_before_oldest_read():
    old, older, never, tried = ms_entry(1), ms_entry(2), ms_entry(3), ms_entry(4)
    make_db([old, older, never, tried])
    set_product("M&S", old["sku"], details_read_at="2026-12-04T10:00:00")
    set_product("M&S", older["sku"], details_read_at="2026-12-01T10:00:00")
    now = datetime(2026, 12, 20, 10, 20)
    conn = pdb.connect(pdb.db_path())
    pdr.store_fail(conn, dict(brand="M&S", product_key=tried["sku"], url="u"), "unreadable", "x",
                   now - timedelta(hours=1))
    q = pdr.build_queue(conn, now)
    conn.close()
    assert [r["product_key"] for r in q["ready"]["M&S"]] == [never["sku"], tried["sku"], older["sku"], old["sku"]]


def test_a_15_day_old_read_is_due_again_a_13_day_old_one_is_not():
    a, b = ms_entry(1), ms_entry(2)
    make_db([a, b])
    set_product("M&S", a["sku"], details_read_at="2026-12-05T10:00:00")     # 15 days
    set_product("M&S", b["sku"], details_read_at="2026-12-07T10:30:00")     # 13 days
    ms = FakeMS({a["url"]: ms_rows(a), b["url"]: ms_rows(b)})
    code, lines, _ = go(["--brand", "M&S"], ms=ms)
    assert code == 0 and ms.calls == [a["url"]]
    assert detail_row("M&S", a["sku"])[1]["details_read_at"] == "2026-12-20T10:20:00"


# --- M&S ----------------------------------------------------------------------------------------------------

def test_ms_details_are_stored_and_the_status_recomputed():
    a = ms_entry(1)
    make_db([a])
    code, lines, _ = go(ms=FakeMS({a["url"]: ms_rows(a)}))
    assert code == 0
    d, p = detail_row("M&S", a["sku"])
    assert d["result"] == "ok" and d["attempts"] == 0 and d["read_at"] == "2026-12-20T10:20:00"
    assert d["name"] == "Elbise 1" and d["article_code"] == a["article"] and d["source_url"] == a["url"]
    assert json.loads(d["sizes_json"]) == [
        {"label": "8 (UK 8)", "value": "8", "stock": 3, "in_stock": True, "sku": a["sku"] + "0"},
        {"label": "10 (UK 10)", "value": "10", "stock": 0, "in_stock": False, "sku": a["sku"] + "1"}]
    assert json.loads(d["colours_json"]) == [{"name": "Lacivert", "code": a["sku"]}]
    assert d["price"] == 1299.95 and d["sale_price"] is None and d["currency"] == "TRY"
    assert json.loads(d["photos_json"]) == ["https://img/a.jpg", "https://img/b.jpg"]
    assert d["description"] == "Yumuşak pamuklu örme elbise."
    facts = json.loads(d["facts_json"])
    assert facts["details"] == ["Bisiklet yaka", "Uzun kollu"]
    assert json.loads(d["composition_json"]) == "%100 pamuk"
    assert json.loads(d["care_json"]) == ["30°C'de yıkayınız"]
    assert json.loads(d["attributes_json"]) == {"Kalıp": "Regular"}
    assert pdr.rows_from_raw(d["raw_json"]) == ms_rows(a)          # the crawler rows, specs_json unchanged
    assert (p["details_read_at"], p["status"]) == ("2026-12-20T10:20:00", "needs_mapping")
    assert DONE_RE.match(lines[-1]) and lines[-1].endswith("M&S read 1 (failed 0), H&M read 0 (failed 0, "
                                                           "blocked no); still waiting: M&S 0, H&M 0.")
    assert any(ln.startswith("Still waiting: M&S 0, H&M 0") for ln in lines)


def test_restart_continues_without_reading_again():
    entries = [ms_entry(n) for n in range(1, 5)]
    make_db(entries)
    ms = FakeMS({e["url"]: ms_rows(e) for e in entries})
    code, lines, _ = go(["--limit", "2"], ms=ms)
    assert code == 0 and "M&S read 2 (failed 0)" in lines[-1] and "still waiting: M&S 2" in lines[-1]
    code, lines, _ = go(ms=ms, at="2026-12-20T10:50:00")
    assert sorted(ms.calls) == sorted(e["url"] for e in entries) and len(ms.calls) == 4     # each page once
    assert "M&S read 2 (failed 0)" in lines[-1] and "still waiting: M&S 0" in lines[-1]
    code, lines, _ = go(ms=ms, at="2026-12-20T11:20:00")
    assert len(ms.calls) == 4 and SKIP_RE.match(lines[-1]) and "nothing due" in lines[-1]


def test_a_crash_mid_run_keeps_what_was_read(monkeypatch):
    a, b = ms_entry(1), ms_entry(2)
    make_db([a, b])
    ms = FakeMS({a["url"]: ms_rows(a), b["url"]: ms_rows(b)})
    real, n = pdr.store_ok, []

    def flaky(conn, row, data, now):
        n.append(1)
        if len(n) == 2:
            raise RuntimeError("disk full")
        return real(conn, row, data, now)
    monkeypatch.setattr(pdr, "store_ok", flaky)
    code, lines, _ = go(ms=ms)
    assert code == 1 and lines[-1].startswith("ERROR: product details run failed: RuntimeError: disk full")
    assert not any(ln.startswith("Done.") for ln in lines)
    assert history()[-1]["error"] == "RuntimeError: disk full" and not os.path.exists(pdr.LOCK_FILE)
    assert detail_row("M&S", a["sku"])[0]["result"] == "ok"            # committed before the crash
    monkeypatch.setattr(pdr, "store_ok", real)
    code, lines, _ = go(ms=ms, at="2026-12-20T10:50:00")
    assert code == 0 and ms.calls.count(a["url"]) == 1 and "M&S read 1" in lines[-1]


def test_identity_other_product_missing_code_and_gone():
    other, nocode, gone, flaky, numeric = ms_entry(1), ms_entry(2), ms_entry(3), ms_entry(4), ms_entry(5, article="013")
    make_db([other, nocode, gone, flaky, numeric])
    ms = FakeMS({other["url"]: ms_rows(other, code="T99999999"),
                 nocode["url"]: ms_rows(nocode, code=""),
                 gone["url"]: HTTPErr(404),
                 flaky["url"]: (ms_rows(flaky, code=""), ms_rows(flaky)),        # the code is there on the re-read
                 numeric["url"]: [dict(r, parent_sku="111") for r in ms_rows(numeric)]})
    code, lines, clock = go(ms=ms)
    assert code == 0
    d, p = detail_row("M&S", other["sku"])
    assert d["result"] == "other_product" and d["read_at"] is None and d["sizes_json"] is None
    assert "T99999999" in d["last_error"] and p["details_read_at"] is None and p["status"] == "needs_details"
    d, p = detail_row("M&S", nocode["sku"])
    assert d["result"] == "unreadable" and d["attempts"] == 1 and p["details_read_at"] is None
    assert ms.calls.count(nocode["url"]) == 2                                   # one re-fetch, no more
    d, p = detail_row("M&S", gone["sku"])
    assert d["result"] == "gone" and p["gone_at"] == "2026-12-20T10:20:00" and p["status"] == "gone"
    assert detail_row("M&S", flaky["sku"])[0]["result"] == "ok" and ms.calls.count(flaky["url"]) == 2
    assert detail_row("M&S", numeric["sku"])[0]["result"] == "other_product"   # no T-code: checked by page SKU
    assert "M&S read 2 (failed 3)" in lines[-1] and "still waiting: M&S 3" in lines[-1]
    h = history()[-1]["ms"]
    assert (h["ok"], h["gone"], h["unreadable"], h["other_product"]) == (1, 1, 1, 2)


def test_a_failed_read_keeps_the_earlier_details_and_backs_off():
    a = ms_entry(1)
    make_db([a])
    go(ms=FakeMS({a["url"]: ms_rows(a)}), at="2026-12-01T10:20:00")
    bad = FakeMS({a["url"]: None})
    for i, at in enumerate(("2026-12-20T10:20:00", "2026-12-20T10:50:00", "2026-12-20T11:20:00")):
        go(ms=bad, at=at)
        d, p = detail_row("M&S", a["sku"])
        assert (d["result"], d["attempts"]) == ("unreadable", i + 1)
        assert d["read_at"] == "2026-12-01T10:20:00" and d["price"] == 1299.95 and json.loads(d["sizes_json"])
    assert len(bad.calls) == 3
    code, lines, _ = go(ms=bad, at="2026-12-20T11:50:00")             # 3 failures in a row: waits 24 h
    assert len(bad.calls) == 3 and SKIP_RE.match(lines[-1])
    go(ms=FakeMS({a["url"]: ms_rows(a)}), at="2026-12-21T11:30:00")
    d, _ = detail_row("M&S", a["sku"])
    assert (d["result"], d["attempts"], d["read_at"]) == ("ok", 0, "2026-12-21T11:30:00")


def test_ms_pace_caps_and_stop_after_unreadable_pages(monkeypatch):
    entries = [ms_entry(n) for n in range(1, 13)]
    make_db(entries)
    monkeypatch.setattr(pdr, "MS_PAUSE_S", (1.0, 2.0))
    monkeypatch.setattr(pdr, "MS_MAX_PAGES", 4)
    ms = FakeMS({e["url"]: ms_rows(e) for e in entries})
    code, lines, clock = go(ms=ms)
    assert len(ms.calls) == 4 and clock.sleeps == [2.0, 2.0, 2.0]       # a pause between pages, 4 a run
    monkeypatch.setattr(pdr, "MS_MAX_PAGES", 300)
    bad = FakeMS({})
    code, lines, _ = go(ms=bad, at="2026-12-20T10:50:00")
    assert len(bad.calls) == pdr.MS_FAILS_STOP and any("stopped: 5 unreadable pages in a row" in ln for ln in lines)
    blocked = FakeMS({e["url"]: HTTPErr(403) for e in entries})
    code, lines, _ = go(ms=blocked, at="2026-12-20T11:20:00")
    assert code == 0 and len(blocked.calls) == 1 and history()[-1]["ms"]["blocked"] is True
    monkeypatch.setattr(pdr, "MS_MAX_MINUTES", 0.05)                     # 3 s a run
    slow = FakeMS({e["url"]: ms_rows(e) for e in entries})
    code, lines, _ = go(ms=slow, at="2026-12-20T11:50:00")
    assert len(slow.calls) == 3 and history()[-1]["ms"]["stopped"].endswith("min a run")


# --- H&M ----------------------------------------------------------------------------------------------------

def test_hm_details_are_stored_with_listing_stock():
    e, gone = hm_entry(1), hm_entry(2)
    art = e["article"]
    make_db([e, gone])
    with open(pdr.HM_PAGES_FILE, "w", encoding="utf-8") as f:
        json.dump({"paths": {"/view-all.html": {"total": 1, "pages": {"1": [
            {"articleCode": art, "sizes": [{"name": "S", "stock": 2}, {"name": "M", "stock": 0}]}]}}}}, f)
    hm = FakeHM({gone["article"]: None})
    code, lines, _ = go(hm=hm)
    assert code == 0 and hm.opened == 1 and hm.closed == 1 and hm.calls == [art, gone["article"]]
    d, p = detail_row("H&M", art)
    assert d["result"] == "ok" and d["read_at"] == "2026-12-20T10:20:00" and d["article_code"] == art
    assert json.loads(d["sizes_json"]) == [{"label": "S", "sizeCode": art + "001", "stock": 2},
                                           {"label": "M", "sizeCode": art + "002", "stock": 0}]
    assert d["stock_source"] == "listing"
    assert json.loads(d["colours_json"]) == [{"name": "Koyu kırmızı", "code": "001"}]
    assert (d["price"], d["sale_price"], d["currency"]) == (999.0, 699.0, "TRY")
    assert json.loads(d["photos_json"]) == ["https://image.hm.com/1.jpg", "https://image.hm.com/2.jpg"]
    assert d["description"] == "Rahat kesim örme elbise."
    assert json.loads(d["composition_json"]) == ["Pamuk %95, Elastan %5"]
    assert json.loads(d["care_json"]) == ["40°C'de makinede yıkayın"]
    assert json.loads(d["attributes_json"])["fits"] == "Regular fit"
    raw = json.loads(d["raw_json"])
    assert raw["variation"]["name"] == "Koyu kırmızı" and "variations" not in raw["details"]
    assert p["status"] == "needs_mapping"
    d, p = detail_row("H&M", gone["article"])
    assert d["result"] == "gone" and p["status"] == "gone" and p["gone_at"]
    assert lines[-1].endswith("H&M read 2 (failed 0, blocked no); still waiting: M&S 0, H&M 0.")
    h = history()[-1]["hm"]
    assert h["group"] == 1 and h["chrome_window"] == {"mode": "hidden", "foreground_taken": False}


def test_quiet_hours_no_hm_page_at_night_and_ms_from_07_00():
    m, h = ms_entry(1), hm_entry(1)
    make_db([m, h])
    ms, hm = FakeMS({m["url"]: ms_rows(m)}), FakeHM()
    code, lines, _ = go(ms=ms, hm=hm, at="2026-12-20T02:20:00")        # both quiet
    assert code == 0 and hm.opened == 0 and ms.calls == [] and SKIP_RE.match(lines[-1])
    assert "M&S: quiet hours 00:05-07:00" in lines[-1] and "H&M: quiet hours 00:05-05:00" in lines[-1]
    assert history()[-1]["skipped"] is True
    code, lines, _ = go(ms=ms, hm=hm, at="2026-12-20T00:20:00")
    assert hm.opened == 0 and ms.calls == []
    code, lines, _ = go(ms=ms, hm=hm, at="2026-12-20T05:20:00")        # H&M reads again, M&S still quiet
    assert hm.calls == [h["article"]] and ms.calls == [] and DONE_RE.match(lines[-1])
    assert any(ln.startswith("M&S: due 1, not read this run (quiet hours") for ln in lines)
    code, lines, _ = go(ms=ms, hm=hm, at="2026-12-20T07:20:00")
    assert ms.calls == [m["url"]]
    assert pdr.HM_QUIET == product_register.quiet_minutes(
        product_register.DEFAULT_SETTINGS["H&M"]["stock"]["quiet_hours"])      # = the rolling job's quiet hours


def test_hm_chrome_in_use_skips_hm_and_ms_still_reads():
    m, h = ms_entry(1), hm_entry(1)
    make_db([m, h])
    ms, hm = FakeMS({m["url"]: ms_rows(m)}), FakeHM(busy=True)
    code, lines, _ = go(ms=ms, hm=hm)
    assert code == 0 and hm.calls == [] and ms.calls == [m["url"]]
    assert any(ln == "H&M: due 1, not read this run (the H&M Chrome is in use by another job)" for ln in lines)
    assert lines[-1].endswith("M&S read 1 (failed 0), H&M read 0 (failed 0, blocked no); still waiting: M&S 0, "
                              "H&M 1.")
    st = json.load(open(pdr.STATE_FILE, encoding="utf-8")) if os.path.exists(pdr.STATE_FILE) else None
    assert st is None or st["hm"]["blocked_groups_in_row"] == 0        # in use is not a block


def test_a_403_ends_the_group_rests_and_three_blocked_groups_stop_the_day():
    entries = [hm_entry(n) for n in range(1, 8)]
    make_db(entries)
    first = entries[0]["article"]
    blocked = FakeHM({first: HMBlocked("403", 403)})
    code, lines, _ = go(hm=blocked, at="2026-12-20T10:20:00")
    assert code == 0 and blocked.calls == [first] and blocked.closed == 1      # ONE blocked request
    assert lines[-1].endswith("H&M read 0 (failed 0, blocked yes); still waiting: M&S 0, H&M 7.")
    d, _ = detail_row("H&M", first)
    assert (d["result"], d["attempts"]) == ("blocked", 0)
    st = json.load(open(pdr.STATE_FILE, encoding="utf-8"))["hm"]
    assert st["blocked_groups_in_row"] == 1 and st["rest_until"] == "2026-12-20T10:50:00"
    # a run inside the 30 min rest opens no browser (a real block comes some time after :20, so the :50 run
    # is inside the rest)
    hm2 = FakeHM()
    code, lines, _ = go(hm=hm2, at="2026-12-20T10:49:00")
    assert hm2.opened == 0 and "resting after a blocked group until 10:50" in lines[-1]
    at = datetime(2026, 12, 20, 10, 50)
    assert pdr.hm_skip_reason(at, pdr.load_state(at)) is None
    # a blocked home page: a blocked group without a product request
    home = FakeHM(home_blocked=True)
    code, lines, _ = go(hm=home, at="2026-12-20T11:20:00")
    assert home.opened == 1 and home.calls == [] and "blocked yes" in lines[-1]
    # the third in a row stops H&M for the day
    third = FakeHM({first: HMBlocked("429", 429)})
    code, lines, _ = go(hm=third, at="2026-12-20T12:20:00")
    assert third.calls == [first] and any("blocked group 3 of 3, no more H&M today" in ln for ln in lines)
    assert history()[-1]["hm"]["stopped_today"] is True
    later = FakeHM()
    code, lines, _ = go(hm=later, at="2026-12-20T18:20:00")
    assert later.opened == 0 and "no more H&M until tomorrow" in lines[-1]
    # the next day it reads again, and a good group resets the count
    code, lines, _ = go(hm=later, at="2026-12-21T05:20:00")
    assert later.opened == 1 and len(later.calls) == 7 and "blocked no" in lines[-1]
    st = json.load(open(pdr.STATE_FILE, encoding="utf-8"))["hm"]
    assert (st["day"], st["blocked_groups_in_row"], st["stopped_today"]) == ("2026-12-21", 0, False)


def test_a_good_group_resets_the_blocked_count_and_product_pages_blocked_ends_it():
    entries = [hm_entry(n) for n in range(1, 5)]
    make_db(entries)
    a = entries[0]["article"]
    go(hm=FakeHM({a: HMBlocked("403", 403)}), at="2026-12-20T10:20:00")
    go(hm=FakeHM({a: HMBlocked("403", 403)}), at="2026-12-20T11:20:00")
    assert json.load(open(pdr.STATE_FILE, encoding="utf-8"))["hm"]["blocked_groups_in_row"] == 2
    go(["--limit", "1"], hm=FakeHM(), at="2026-12-20T12:20:00")
    assert json.load(open(pdr.STATE_FILE, encoding="utf-8"))["hm"]["blocked_groups_in_row"] == 0
    hm = FakeHM()
    real = hm.product

    def product(article):
        hm.product_pages_blocked = True          # hm_site's own stop (#372)
        return real(article)
    hm.product = product
    code, lines, _ = go(hm=hm, at="2026-12-20T13:20:00")
    assert len(hm.calls) == 1 and "blocked yes" in lines[-1]


def test_hm_unreadable_pages_are_not_blocks():
    entries = [hm_entry(n) for n in range(1, 4)]
    make_db(entries)
    hm = FakeHM({entries[0]["article"]: HMError("page: status 0")})
    code, lines, _ = go(hm=hm)
    assert len(hm.calls) == 3 and lines[-1].endswith("H&M read 2 (failed 1, blocked no); still waiting: M&S 0, "
                                                     "H&M 1.")
    assert detail_row("H&M", entries[0]["article"])[0]["attempts"] == 1


def test_hm_group_is_15_pages_slow_and_ends_with_its_slot(monkeypatch):
    make_db([hm_entry(n) for n in range(1, 31)])
    monkeypatch.setattr(pdr, "HM_PAGE_GAP_S", (20, 30))
    hm = FakeHM()
    code, lines, clock = go(hm=hm, at="2026-12-20T10:20:00")
    assert len(hm.calls) == pdr.HM_GROUP_PAGES == 15 and clock.sleeps == [30] * 14     # 20-30 s apart
    assert clock.t <= datetime(2026, 12, 20, 10, 31) and "still waiting: M&S 0, H&M 15." in lines[-1]
    # a slower group: no page starts after minute :30 (the rolling stock job starts at :35)
    monkeypatch.setattr(pdr, "HM_PAGE_GAP_S", (90, 90))
    hm = FakeHM()
    code, lines, clock = go(hm=hm, at="2026-12-20T10:50:00")
    assert len(hm.calls) == 8 and history()[-1]["hm"]["stopped"] == "the H&M slot ended"   # 10:50:00 to 11:00:30
    # a run started outside the slot (a late start) reads no H&M page
    hm = FakeHM()
    code, lines, _ = go(hm=hm, at="2026-12-20T11:35:00")
    assert hm.opened == 0 and "outside its slot" in lines[-1]
    hm = FakeHM()
    go(["--ignore-quiet-hours", "--limit", "2"], hm=hm, at="2026-12-20T11:35:00")
    assert len(hm.calls) == 2
    assert [pdr.hm_slot_open(datetime(2026, 12, 20, 10, m)) for m in (19, 20, 29, 30, 31, 49, 50, 59, 0, 1)] == \
        [False, True, True, True, False, False, True, True, True, False]


# --- the run ------------------------------------------------------------------------------------------------

def test_run_lock_held_is_a_skipped_run():
    make_db([ms_entry(1)])
    with open(pdr.LOCK_FILE, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "name": "product_details_reader", "started": "x",
                   "started_ts": time.time()}, f)
    ms = FakeMS({})
    code, lines, _ = go(ms=ms)
    assert code == 0 and ms.calls == []
    assert lines[-1] == "Done. Product details 2026-12-20 10:20 skipped (a run is still going)."
    assert history()[-1]["skip_reason"] == "a run is still going" and os.path.exists(pdr.LOCK_FILE)


def test_no_database_is_a_skipped_run_and_brand_filter():
    code, lines, _ = go()
    assert code == 0 and SKIP_RE.match(lines[-1]) and "product_db.sqlite missing" in lines[-1]
    m, h = ms_entry(1), hm_entry(1)
    make_db([m, h])
    ms, hm = FakeMS({m["url"]: ms_rows(m)}), FakeHM()
    code, lines, _ = go(["--brand", "H&M"], ms=ms, hm=hm)
    assert ms.calls == [] and hm.calls == [h["article"]] and history()[-1]["brands"] == ["H&M"]
    assert lines[-1].endswith("M&S read 0 (failed 0), H&M read 1 (failed 0, blocked no); still waiting: M&S 1, "
                              "H&M 0.")


def test_history_line_and_the_days_left_estimate():
    entries = [ms_entry(n) for n in range(1, 4)] + [hm_entry(n) for n in range(1, 41)]
    make_db(entries)
    code, lines, _ = go(["--limit", "1"], ms=FakeMS({e["url"]: ms_rows(e) for e in entries[:3]}))
    h = history()[-1]
    assert set(h) == {"date", "at", "finished_at", "skipped", "skip_reason", "brands", "ms", "hm", "waiting",
                      "never_skipped", "error"}
    assert h["date"] == "2026-12-20" and h["waiting"] == {"M&S": 2, "H&M": 39} and h["skipped"] is False
    waiting = [ln for ln in lines if ln.startswith("Still waiting:")][0]
    assert waiting == ("Still waiting: M&S 2 (about 1 day(s) at ~10,200 pages a day), H&M 39 (about 1 day(s) at "
                       "~570 pages a day)")
    assert pdr.nominal_per_day("H&M") == 570
    past = [{"at": "2026-12-18T10:20:00", "hm": {"ok": 100, "gone": 0}}, {"at": "2026-12-19T10:20:00", "hm": {"ok": 100}}]
    assert pdr.pages_per_day("H&M", past, datetime(2026, 12, 20, 10, 20)) == 100.0


def test_no_ozon_and_slow_constants():
    src = (ROOT / "product_details_reader.py").read_text(encoding="utf-8")
    assert "ozon_client" not in src and "import requests" not in src
    assert pdr.HM_GROUP_PAGES <= 15 and pdr.HM_PAGE_GAP_S == (20, 30) or pdr.HM_PAGE_GAP_S == (0, 0)
    assert pdr.HM_BLOCK_REST_S >= 30 * 60 and pdr.HM_BLOCKED_GROUPS_STOP == 3 and pdr.HM_LOCK_WAIT_S <= 60
    bat = (ROOT / "run_product_details.bat").read_text(encoding="utf-8")
    assert "product_details_%D%.log" in bat and "product_details_reader.py >> %LOG% 2>&1" in bat
    assert "Finished with exit code %RC%" in bat and "exit /b %RC%" in bat


# --- task #449: warm-up category page and H&M's challenge page ------------------------------------------------

CHALLENGE_ERR = HMError("/tr_tr/productpage.x.html: {'status': 200, 'error': 'no __NEXT_DATA__', "
                        "'title': 'Bir dakika', 'size': 2345}")


class WarmHM(FakeHM):
    """FakeHM with listing() and rewarm(), recording everything in one ordered list; a page value may be a tuple
    of answers in order (the last one repeats)."""

    def __init__(self, pages=None, listing_answer=None, rewarm_blocked=False, clock=None, rewarm_s=0):
        super().__init__(pages)
        self.events, self.listing_answer, self.rewarm_blocked = [], listing_answer, rewarm_blocked
        self.clock, self.rewarm_s, self.rewarms = clock, rewarm_s, []

    def listing(self, path, page=1):
        self.events.append(("listing", path))
        if isinstance(self.listing_answer, Exception):
            raise self.listing_answer
        return [{"articleCode": "x"}] * 36, 277

    def rewarm(self, wait_ms=30000, log=None):
        self.events.append(("rewarm", wait_ms))
        self.rewarms.append(wait_ms)
        if self.clock:
            self.clock.t += timedelta(seconds=self.rewarm_s)
        self.home_state = {"status": 403 if self.rewarm_blocked else 200, "title": "",
                           "blocked": self.rewarm_blocked}
        return self.home_state

    def product(self, article):
        self.events.append(("product", article))
        self.calls.append(article)
        val = self.pages.get(article, "ok")
        if isinstance(val, tuple):
            n = self.calls.count(article)
            val = val[min(n, len(val)) - 1]
        if isinstance(val, Exception):
            raise val
        return hm_detail(article) if val == "ok" else val


def test_warm_up_path_is_the_rolling_jobs_first_category_page():
    import hm_rolling_stock
    assert pdr.HM_WARMUP_PATH == hm_rolling_stock.HM_STOCK_LISTING_PATHS[0]


def test_warm_up_category_page_is_read_once_before_the_product_pages():
    entries = [hm_entry(n) for n in range(1, 4)]
    make_db(entries)
    hm = WarmHM()
    code, lines, _ = go(hm=hm)
    assert code == 0
    assert hm.events[0] == ("listing", pdr.HM_WARMUP_PATH)
    assert [e for e in hm.events if e[0] == "listing"] == [("listing", pdr.HM_WARMUP_PATH)]
    assert [e[0] for e in hm.events[1:]] == ["product"] * 3 and hm.rewarms == []
    assert any("warm-up category page read (36 product(s), 277 page(s))" in ln for ln in lines)
    assert history()[-1]["hm"]["ok"] == 3 and history()[-1]["hm"]["challenge"] == 0


def test_warm_up_failure_is_one_line_and_the_group_goes_on():
    entries = [hm_entry(n) for n in range(1, 3)]
    make_db(entries)
    hm = WarmHM(listing_answer=HMError("listing: {'status': 0}"))
    code, lines, _ = go(hm=hm)
    assert code == 0 and len(hm.calls) == 2 and history()[-1]["hm"]["ok"] == 2
    assert sum("warm-up category page not read" in ln for ln in lines) == 1


def test_warm_up_answering_403_is_a_block_and_reads_no_product_page():
    entries = [hm_entry(n) for n in range(1, 3)]
    make_db(entries)
    hm = WarmHM(listing_answer=HMBlocked("403", 403))
    code, lines, _ = go(hm=hm)
    assert code == 0 and hm.calls == [] and "blocked yes" in lines[-1]
    h = history()[-1]["hm"]
    assert h["blocked"] is True and h["block"] == "category page answered 403"
    assert json.load(open(pdr.STATE_FILE, encoding="utf-8"))["hm"]["blocked_groups_in_row"] == 1


def test_one_challenge_rewarms_once_retries_once_and_later_pages_are_stored():
    entries = [hm_entry(n) for n in range(1, 5)]
    make_db(entries)
    first = entries[0]["article"]
    hm = WarmHM({first: (CHALLENGE_ERR, "ok")})
    code, lines, _ = go(hm=hm)
    assert code == 0
    assert hm.rewarms == [pdr.HM_CHALLENGE_REWARM_WAIT_S * 1000]
    assert hm.calls == [first, first] + [e["article"] for e in entries[1:]]
    kinds = [e[0] for e in hm.events]
    assert kinds == ["listing", "product", "rewarm", "product", "product", "product", "product"]
    for e in entries:
        d, _p = detail_row("H&M", e["article"])
        assert d["result"] == "ok" and d["attempts"] == 0
    h = history()[-1]["hm"]
    assert h["ok"] == 4 and h["challenge"] == 1 and h["blocked"] is False and h["stopped"] is None
    assert h["unreadable"] == 0
    assert lines[-1].endswith("H&M read 4 (failed 0, blocked no); still waiting: M&S 0, H&M 0.")
    assert any("re-warming the session" in ln and "Bir dakika" in ln for ln in lines)


def test_second_challenge_ends_the_group_without_attempts_or_a_block():
    entries = [hm_entry(n) for n in range(1, 5)]
    make_db(entries)
    first = entries[0]["article"]
    hm = WarmHM({first: CHALLENGE_ERR})
    code, lines, _ = go(hm=hm)
    assert code == 0 and hm.calls == [first, first] and hm.rewarms == [30000]
    d, p = detail_row("H&M", first)
    assert d["result"] == "unreadable" and d["attempts"] == 0 and "challenge" in d["last_error"]
    assert p["status"] == "needs_details"
    h = history()[-1]["hm"]
    assert h["stopped"] == pdr.HM_CHALLENGE_STOP and h["challenge"] == 2 and h["blocked"] is False
    assert h["read"] == 0 and h["unreadable"] == 0
    assert "blocked no" in lines[-1]
    st = json.load(open(pdr.STATE_FILE, encoding="utf-8"))["hm"]
    assert st["blocked_groups_in_row"] == 0 and st["rest_until"] is None and not st["stopped_today"]


def test_a_later_challenge_after_the_rewarm_ends_the_group():
    entries = [hm_entry(n) for n in range(1, 5)]
    make_db(entries)
    a, b, c = (e["article"] for e in entries[:3])
    hm = WarmHM({a: (CHALLENGE_ERR, "ok"), c: CHALLENGE_ERR})
    code, lines, _ = go(hm=hm)
    assert hm.calls == [a, a, b, c] and hm.rewarms == [30000]           # one re-warm per group, never two
    assert detail_row("H&M", a)[0]["result"] == "ok" and detail_row("H&M", b)[0]["result"] == "ok"
    assert detail_row("H&M", c)[0]["attempts"] == 0
    assert detail_row("H&M", entries[3]["article"])[0] is None
    h = history()[-1]["hm"]
    assert h["ok"] == 2 and h["challenge"] == 2 and h["stopped"] == pdr.HM_CHALLENGE_STOP and not h["blocked"]


def test_challenge_rewarm_that_runs_past_the_slot_ends_the_group():
    entries = [hm_entry(n) for n in range(1, 3)]
    make_db(entries)
    clock = Clock("2026-12-20T10:30:50")
    hm = WarmHM({entries[0]["article"]: (CHALLENGE_ERR, "ok")}, clock=clock, rewarm_s=30)
    code, lines, _ = go(hm=hm, clock=clock)
    assert hm.calls == [entries[0]["article"]] and history()[-1]["hm"]["stopped"] == "the H&M slot ended"
    assert detail_row("H&M", entries[0]["article"])[0]["attempts"] == 0


def test_challenge_rewarm_with_a_blocked_home_page_is_a_block():
    entries = [hm_entry(n) for n in range(1, 3)]
    make_db(entries)
    hm = WarmHM({entries[0]["article"]: CHALLENGE_ERR}, rewarm_blocked=True)
    code, lines, _ = go(hm=hm)
    assert hm.calls == [entries[0]["article"]] and "blocked yes" in lines[-1]
    assert history()[-1]["hm"]["block"].startswith("home page blocked after a re-warm")


def test_403_still_ends_the_group_as_a_block_with_the_warm_up():
    entries = [hm_entry(n) for n in range(1, 4)]
    make_db(entries)
    hm = WarmHM({entries[1]["article"]: HMBlocked("403", 403)})
    code, lines, _ = go(hm=hm)
    assert len(hm.calls) == 2 and hm.rewarms == [] and "blocked yes" in lines[-1]
    h = history()[-1]["hm"]
    assert h["block"] == "product page answered 403" and h["challenge"] == 0
    assert detail_row("H&M", entries[1]["article"])[0]["attempts"] == 0


def test_other_unreadable_errors_still_stop_at_hm_fails_stop_without_a_rewarm():
    entries = [hm_entry(n) for n in range(1, 9)]
    make_db(entries)
    hm = WarmHM({e["article"]: HMError("page: {'status': 0}") for e in entries})
    code, lines, _ = go(hm=hm)
    assert len(hm.calls) == pdr.HM_FAILS_STOP and hm.rewarms == []
    h = history()[-1]["hm"]
    assert h["stopped"] == f"{pdr.HM_FAILS_STOP} unreadable pages in a row" and h["unreadable"] == 5
    assert all(detail_row("H&M", e["article"])[0]["attempts"] == 1 for e in entries[:5])


def test_reader_browser_asks_hm_site_not_to_retry_challenge_pages(monkeypatch):
    import hm_site
    seen = {}

    class Rec:
        def __init__(self, **kw):
            seen.update(kw)
    monkeypatch.setattr(hm_site, "HMBrowser", Rec)
    pdr._default_open_browser(print)
    assert seen["retry_challenge"] is False and seen["renew"] is False and seen["hidden"] is True
    assert pdr.is_challenge(CHALLENGE_ERR) and not pdr.is_challenge(HMError("x: {'status': 0}"))
    assert not pdr.is_challenge(HMBlocked("no __NEXT_DATA__ 403", 403))
