"""Offline tests for the new products job's product-database path (task #441, epic #435 phase 6): with a
usable product_db.sqlite the 00:10 job picks ready products (product_rules.db_plan), refreshes only the picked
products' price and stock (M&S: product page, H&M: the product list's saved listing hits, no H&M request),
replaces sold-out / gone picks from the reserve, builds through pick_and_build, uploads through the existing
path and marks the created products on Ozon in the database; anything else falls back to the site read.
The sites, Ozon, Claude and Telegram are faked; conftest points product_db.DB_PATH at a tmp file."""
import json
import sys
import types
from collections import Counter
from datetime import datetime, timedelta

import pytest

import daily_plan
import health_new_products_fill_check as fill
import hm_catalog
import ozon_mapping as om
import planner_ui as ui
import product_db as pdb
import product_details_reader as pdr
import product_rules as pr
import ru_size_rules
import run_new_products as rnp
import upload_to_ozon

DRESS = om.TYPE_ID_DRESS
TOP_LABEL = "Top"


# --- a tmp database with ready products ----------------------------------------------------------

def ms_entry(n, label="Dress"):
    return {"brand": "M&S", "url": f"https://www.marksandspencer.com.tr/urun-{n}/", "article": f"T4100{n:04d}",
            "sku": f"90000{n:04d}", "name": f"Elbise {n}", "department": "Women", "category": label, "label": label,
            "supported": True, "on_ozon": False, "price_try": 999.0, "sizes": 3, "offers": 2,
            "source": "tum-urunler", "key": f"https://www.marksandspencer.com.tr/urun-{n}/"}


def hm_entry(n, label="Dress"):
    art = f"13{n:05d}001"
    return {"brand": "H&M", "key": art, "article": art, "sku": None, "name": f"H&M Elbise {n}",
            "url": f"https://www2.hm.com/tr_tr/productpage.{art}.html", "department": "Women", "category": label,
            "label": label, "supported": True, "on_ozon": False, "price_try": 799.0, "sizes": 4, "offers": 3,
            "source": "view-all"}


def ms_rows(entry, sizes=(("8 (UK 8)", 3), ("10 (UK 10)", 1)), code=None, price="1299.95"):
    base = {"url": entry["url"], "parent_sku": entry["sku"], "ms_article_code": code or entry["article"],
            "ms_article_code_source": "unique_product_id", "gtin": None, "name": entry["name"], "brand": "M&S",
            "description": "kısa", "color": "Lacivert", "price": price, "currency": "TRY",
            "availability": "InStock", "rating_value": None, "review_count": None,
            "image_urls": "https://img/a.jpg | https://img/b.jpg",
            "specs_json": json.dumps({"Renk": "Lacivert", "Ürün Açıklaması": "Pamuklu elbise."}, ensure_ascii=False)}
    return [{**base, "variant_sku": f"{entry['sku']}{i}", "size_value": label.split()[0], "size_label": label,
             "stock_count": stock, "in_stock": bool(stock)} for i, (label, stock) in enumerate(sizes)]


def hm_detail(article):
    v = {"name": "Siyah", "description": "Rahat kesim örme elbise.", "compositions": ["Pamuk %100"],
         "careInstructions": ["40°C"], "sizes": [{"sizeCode": f"{article}001", "name": "XS"},
                                                 {"sizeCode": f"{article}002", "name": "S"}],
         "whitePriceValue": "999.00", "priceCurrency": "TRY", "images": [{"baseUrl": "https://image.hm.com/1.jpg"}]}
    return {"details": {"productName": "Örme Elbise", "variations": {article: v}}, "variation": v}


def hm_hit(entry, stock=(2, 1), price=899):
    return {"articleCode": entry["article"], "title": "Lastik Örgülü Elbise", "category": "ladies_dresses",
            "productColor": {"colorName": "Siyah"}, "prices": [{"price": price}],
            "sizes": [{"name": "XS", "stock": stock[0]}, {"name": "S", "stock": stock[1]}]}


def make_db(entries, synced=None, ready=True):
    """The list synced into the tmp database, every product with stored details and (ready) status ready with
    2 mappable in-stock sizes."""
    now = synced or datetime.now()
    now_s = now.isoformat(timespec="seconds")
    result, err = pdb.sync_from_site_products({"built_at": now_s, "sources": {}, "products": entries}, now=now_s)
    assert err is None, err
    conn = pdb.connect()
    for e in entries:
        key = e["sku"] if e["brand"] == "M&S" else e["article"]
        row, _d = pdb.product_with_details(conn, e["brand"], key)
        assert row, (e["brand"], key)
        data = pdr.ms_details(row, ms_rows(e)) if e["brand"] == "M&S" else pdr.hm_details(row, hm_detail(key))
        pdr.store_ok(conn, row, data, now)
        if ready:
            conn.execute("UPDATE products SET status = 'ready', status_reason = NULL, category_map_status = 'ok', "
                         "size_map_status = 'ok', colour_map_status = 'ok', price_block = NULL, size_map_detail = ? "
                         "WHERE brand = ? AND product_key = ?",
                         (json.dumps({"mapped": ["a", "b"], "unmapped": []}), e["brand"], key))
            conn.commit()
    conn.close()
    return pdb.db_path()


def status_of(brand, key):
    conn = pdb.open_readonly()
    try:
        row, _d = pdb.product_with_details(conn, brand, key)
        return row["status"], row["on_ozon"]
    finally:
        conn.close()


def rules(daily=8, hm=None, **priorities):
    r = pr.default_rules()
    r.update(daily_offers=daily, hm_daily_offers=hm, min_sale_usd=0, max_sale_usd=0,
             priorities={k.replace("__", "/"): v for k, v in priorities.items()})
    return r


class FakeMS:
    """A fake crawler.extract_product: {url: rows | Exception}; an unknown url raises (a page the job must
    not read)."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url):
        self.calls.append(url)
        val = self.pages[url]
        if isinstance(val, Exception):
            raise val
        return val


class HTTPErr(Exception):
    def __init__(self, status):
        super().__init__(f"{status} Client Error")
        self.response = type("R", (), {"status_code": status})()


def _never(name):
    def fn(*a, **k):
        raise AssertionError(f"{name} must not be called on the product-database path")
    return fn


@pytest.fixture
def world(monkeypatch):
    """Everything around the database path faked: the rules, Ozon (quota, upload, import, stock, rejects), the
    builders (one item per in-stock size), the translation, the saved H&M listing pages."""
    import crawler
    import site_products
    rec = {"log": [], "sent": [], "rules": rules(), "hits": [], "pages": None, "marked": None}
    monkeypatch.setattr(rnp, "log", lambda msg="": rec["log"].append(str(msg)))
    monkeypatch.setattr(pr, "rules_exist", lambda path=pr.RULES_FILE: True)
    monkeypatch.setattr(pr, "load_rules", lambda path=pr.RULES_FILE: dict(rec["rules"]))
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: {"daily_create": {"limit": 2000, "usage": 0}})
    monkeypatch.setattr(daily_plan, "created_today", lambda *a, **k: (0, Counter()))
    monkeypatch.setattr(site_products, "pages_for_job",
                        lambda *a, **k: ({("/view-all", 1): (list(rec["hits"]), 1)} if rec["hits"] else {},
                                         "2026-12-20T00:30:00"))
    monkeypatch.setattr(rnp, "ms_offer_counter", lambda: rnp._in_stock_count)
    monkeypatch.setattr(rnp, "DB_MS_PAUSE_S", (0, 0))
    monkeypatch.setattr(hm_catalog, "_load_size_dict", lambda: {"40": 1, "42": 2, "44": 3, "46": 4})
    monkeypatch.setattr(hm_catalog, "_load_color_dict", lambda: {"black": 1})
    # the site read and every H&M browser are forbidden unless a test allows them
    for name in ("scan_listings", "hm_candidates", "ms_candidates", "ms_top_up", "open_hm_browser", "SlowHM"):
        monkeypatch.setattr(rnp, name, _never(name))
    rec["ms"] = FakeMS({})
    monkeypatch.setattr(crawler, "extract_product", lambda url: rec["ms"](url))
    # the build: one item per in-stock size, in today's item shape as far as the run reads it
    monkeypatch.setattr(rnp, "translate", lambda *a, **k: ({"name": "x"}, None))
    monkeypatch.setattr(hm_catalog, "specs_for_translation", lambda det: "{}")
    monkeypatch.setattr(upload_to_ozon, "find_existing_offer_ids", lambda ids: set())
    monkeypatch.setattr(upload_to_ozon, "package_dimensions", lambda title: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_article_codes_by_prefix", lambda: {})
    monkeypatch.setattr(upload_to_ozon, "fetch_live_offer_ids_by_article", lambda: {})

    def ms_items(product, translations, dry_run, dup_checks):
        return [{"offer_id": f"MS-{r['ms_article_code']}-NAVY-{r['size_value']}", "type_id": DRESS, "price": "50",
                 "name": "x", "_stock": r["stock_count"], "images": ["https://img/a.jpg"],
                 "primary_image": "https://img/a.jpg", "attributes": []}
                for r in product["rows"] if r["stock_count"] > 0], None
    monkeypatch.setattr(rnp, "ms_items_for", ms_items)
    monkeypatch.setattr(hm_catalog, "build_items", lambda r, det, tr, rate, dims: [
        {"offer_id": f"HM-{r['article']}-{s['token']}", "type_id": DRESS, "price": "40", "name": "x",
         "_stock": s["stock"], "images": [det["variation"]["images"][0]["baseUrl"]], "attributes": []}
        for s in hm_catalog.sellable_sizes(r)])
    monkeypatch.setattr(rnp, "save_ms_rows", lambda p: None)
    monkeypatch.setattr(rnp, "log_new_items", lambda its, t: None)
    monkeypatch.setattr(rnp, "upload", lambda its: rec["sent"].append([i["offer_id"] for i in its]) or ["t"])
    monkeypatch.setattr(rnp, "wait_for_import", lambda tids: ({o: "imported" for o in rec["sent"][-1]}, {}))
    monkeypatch.setitem(sys.modules, "update_stocks", types.SimpleNamespace(push_stock_updates_for=lambda u: None))
    monkeypatch.setattr(rnp, "rejected_after_import", lambda ids: {})
    monkeypatch.setattr(rnp, "wait_for_prices", lambda ids: set(ids))
    return rec


def text(rec):
    return "\n".join(rec["log"])


# --- the pick, the refresh, the upload -------------------------------------------------------------

@pytest.fixture
def night(world):
    """M&S Dress d1..d6 and H&M Dress h1..h4 (medium, 2 offers each), M&S Top t1..t2 (never). Day 8 -> 4 + 4.
    Tonight: d1 sold out, d3 gone (404), h2 sold out on the listing, h4 not on the saved listing pages."""
    d = [ms_entry(i) for i in range(1, 7)]
    h = [hm_entry(i) for i in range(1, 5)]
    t = [ms_entry(i, TOP_LABEL) for i in (11, 12)]
    make_db(d + h + t)
    world["rules"] = rules(8, **{"M&S__Top": "never"})
    pages = {e["url"]: ms_rows(e) for e in d}
    pages[d[0]["url"]] = ms_rows(d[0], sizes=(("8 (UK 8)", 0), ("10 (UK 10)", 0)))
    pages[d[2]["url"]] = HTTPErr(404)
    world["ms"] = FakeMS(pages)
    world["hits"] = [hm_hit(h[0]), hm_hit(h[1], stock=(0, 0)), hm_hit(h[2])]
    world.update(d=d, h=h, t=t)
    return world


def test_the_db_path_picks_ready_products_refreshes_them_and_fills_the_day(night):
    d, h = night["d"], night["h"]
    rep = rnp.run(today="2026-12-20")
    assert rep["source"] == "product_db" and "db_fallback" not in rep and rep["state"] == "completed"
    # the plan: the saved priorities over the ready products (Top is never), the day's number
    assert rep["plan"]["allocations"] == {"M&S/Dress": 4, "H&M/Dress": 4} and rep["plan"]["left"] == 8
    db = rep["db"]
    assert db["ready_before"] == 12 and db["picked"] == 4 and db["reserve_picked"] == 4   # the reserve target: 100% of 8 offers
    # sold out / gone picks were replaced from their category's reserve
    assert db["dropped_at_refresh"] == {"sold out": 2, "gone": 1, "no listing data": 1}
    assert db["replaced_from_reserve"] == 2 and db["refreshed"] == 4 and db["ran_out"] == []
    # M&S: only picked / reserve product pages were read, never a 'never' category's; no H&M request at all
    assert set(night["ms"].calls) == {e["url"] for e in d[:4]}
    assert len(night["ms"].calls) == 4
    # the upload: the day's number, never more
    sent = [o for batch in night["sent"] for o in batch]
    assert len(sent) == 8 and rep["created"] == {"M&S/Dress": 4, "H&M/Dress": 4}
    assert {o.split("-")[1] for o in sent} == {d[1]["article"], d[3]["article"], h[0]["article"], h[2]["article"]}
    # the database: created products are on Ozon, dropped ones are no longer ready, the rest is untouched
    for e in (d[1], d[3]):
        assert status_of("M&S", e["sku"]) == ("on_ozon", 1)
    for e in (h[0], h[2]):
        assert status_of("H&M", e["article"]) == ("on_ozon", 1)
    assert status_of("M&S", d[2]["sku"])[0] == "gone"
    assert status_of("M&S", d[0]["sku"])[0] not in ("ready", "on_ozon")            # sold out now
    assert status_of("H&M", h[1]["article"])[0] not in ("ready", "on_ozon")        # sold out on the listing
    assert status_of("H&M", h[3]["article"]) == ("ready", 0)                       # no listing data: left alone
    assert status_of("M&S", d[4]["sku"])[1] == 0                                   # a spare that was not uploaded
    assert db["marked_on_ozon"] == 4
    out = text(night)
    assert "Product database not usable" not in out
    assert ("Product database: 12 ready product(s), picked 4, refreshed 4, dropped 4 (gone 1, no listing data 1, "
            "sold out 2), replaced from the reserve 2") in out
    # the texts: Done line in its old shape, Telegram with "created N of T" and the database line
    assert rnp.done_line(rep) == "Done. New products 2026-12-20: completed, created 8 offer(s), not imported 0."
    assert rnp.created_text(rep).startswith("created 8 of 8 offer(s): ")
    assert rnp.db_text(rep) == ("\nfrom the product database: picked 4 product(s), 4 dropped at the price / stock "
                                "check, 2 replaced from the reserve")
    assert rnp.listing_text(rep) == ""


def test_hm_stock_and_price_come_from_the_saved_listing_hit(night, monkeypatch):
    built = []
    real = hm_catalog.build_items
    monkeypatch.setattr(hm_catalog, "build_items", lambda r, det, tr, rate, dims: built.append((r, det)) or
                        real(r, det, tr, rate, dims))
    rnp.run(today="2026-12-20")
    rec, det = next((r, d_) for r, d_ in built if r["article"] == night["h"][0]["article"])
    assert rec["price_try"] == 899 and [(s["name"], s["stock"]) for s in rec["sizes"]] == [("XS", 2), ("S", 1)]
    assert det["variation"]["images"][0]["baseUrl"] == "https://image.hm.com/1.jpg"   # the stored page details
    conn = pdb.open_readonly()
    _row, details = pdb.product_with_details(conn, "H&M", night["h"][0]["article"])
    conn.close()
    assert [s["stock"] for s in json.loads(details["sizes_json"])] == [2, 1] and details["stock_source"] == "listing"
    assert details["sale_price"] == 899                                               # below the stored 999


def test_ms_details_in_the_database_follow_the_refresh(night):
    rnp.run(today="2026-12-20")
    conn = pdb.open_readonly()
    _row, details = pdb.product_with_details(conn, "M&S", night["d"][0]["sku"])
    conn.close()
    assert [s["stock"] for s in json.loads(details["sizes_json"])] == [0, 0]


def test_a_dry_run_writes_nothing_to_the_database_and_uploads_nothing(night):
    rep = rnp.run(dry_run=True, today="2026-12-20")
    assert rep["state"] == "dry_run_ok" and rep["source"] == "product_db" and night["sent"] == []
    assert status_of("M&S", night["d"][2]["sku"]) == ("ready", 0)       # the 404 page: not marked gone
    assert status_of("M&S", night["d"][1]["sku"]) == ("ready", 0)


def test_the_upload_never_goes_above_ozons_quota(night, monkeypatch):
    waits = iter([600, 600, 0])
    monkeypatch.setattr(rnp, "seconds_until_day", lambda day, now=None: next(waits, 0))
    real = rnp.time
    monkeypatch.setattr(rnp, "time", types.SimpleNamespace(time=real.time, monotonic=real.monotonic,
                                                           sleep=lambda s: None))
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: {"daily_create": {"limit": 2000, "usage": 1995}})
    rep = rnp.run(today="2026-12-20")
    assert sum(len(b) for b in night["sent"]) == 4 and rep["plan"]["quota_left_at_upload"] == 5
    assert rep["over_quota"] == {"offers": 4, "products": 2}
    assert rnp.created_text(rep).startswith("created 4 of 5 offer(s)")
    assert rep["db"]["marked_on_ozon"] == 2


def test_a_price_outside_the_rules_is_dropped_and_replaced(night):
    d = night["d"]
    night["rules"] = dict(night["rules"], max_sale_usd=200.0)          # 1299.95 TL is about $108
    night["ms"].pages[d[1]["url"]] = ms_rows(d[1], price="9999.00")    # tonight's price: about $830
    rep = rnp.run(today="2026-12-20")
    assert rep["db"]["dropped_at_refresh"]["price outside the rules"] == 1
    assert d[1]["article"] not in {o.split("-")[1] for b in night["sent"] for o in b}
    # d1 sold out, d3 gone and d2 too dear: only d4 of the 4 reserve-limited products is left, so M&S ran out
    assert rep["created"]["M&S/Dress"] == 2 and "M&S/Dress" in rep["db"]["ran_out"]


def test_a_page_of_another_product_is_never_stored_as_this_one(night):
    d = night["d"]
    night["ms"].pages[d[1]["url"]] = ms_rows(d[1], code="T99999999")
    rep = rnp.run(today="2026-12-20")
    assert rep["db"]["dropped_at_refresh"]["unverifiable"] == 1
    assert d[1]["article"] not in {o.split("-")[1] for b in night["sent"] for o in b}


def test_the_ms_time_mark_cuts_the_refresh_and_is_reported(night):
    started = datetime.now() - timedelta(seconds=rnp.MS_READ_UNTIL_S + 60)
    rep = rnp.run(today="2026-12-20", started=started)
    assert night["ms"].calls == [] and rep["ms_stopped"]["reason"] == "run_time_limit"
    assert rep["ms_stopped"]["categories"] == ["Dress"] and rep["created"] == {"H&M/Dress": 4}
    assert rep["db"]["ran_out"] == []                                   # a time stop is not "ran out"


def test_no_saved_listing_pages_means_the_day_is_planned_from_ms(night):
    night["hits"] = []
    rep = rnp.run(today="2026-12-20")
    assert rep["source"] == "product_db" and rep["plan"]["allocations"] == {"M&S/Dress": 8}
    assert "listing pages" in rep["hm_error"] and set(rep["created"]) == {"M&S/Dress"}


# --- a category runs out ---------------------------------------------------------------------------

def test_a_category_that_runs_out_is_named_in_the_log_telegram_card_and_fill_check(world):
    d = [ms_entry(i) for i in (1, 2)]                 # 4 ready offers
    h = [hm_entry(i) for i in range(1, 9)]            # 16
    make_db(d + h)
    world["rules"] = rules(10)                        # medium / medium: 5 + 5 wanted
    world["ms"] = FakeMS({e["url"]: ms_rows(e) for e in d})
    world["hits"] = [hm_hit(e) for e in h]
    rep = rnp.run(today="2026-12-20")
    db = rep["db"]
    assert db["ran_out"] == ["M&S/Dress"] and db["ran_out_detail"] == {"M&S/Dress": {"wanted": 5, "ready": 4}}
    line = "ran out: M&S/Dress (wanted 5, ready 4)"
    assert line in world["log"] and rnp.ran_out_text(rep) == line
    assert rnp.db_text(rep).endswith("\n" + line)
    # the app's card: created N / the day's number, and the note names the category
    panel = {"next_day": "2026-12-21", "next_plan": {"total": 10}, "reserve": 10, "quota": None, "last": rep}
    metrics, note, level = ui.new_products_metrics(panel)
    assert f"created {sum(rep['created'].values())} / 10" in dict((m[0], m[1]) for m in metrics)["Last run (2026-12-20)"]
    assert note.startswith("2026-12-20: " + line) and level == "warning"
    assert ui.new_products_ran_out_text({}) == "" and ui.new_products_ran_out_text(None) == ""


def test_ran_out_text_never_raises():
    assert rnp.ran_out_text({}) == "" and rnp.ran_out_text({"db": None}) == "" and rnp.ran_out_text(None) == ""
    assert rnp.ran_out_text({"db": {"ran_out": ["M&S/Pajama"], "ran_out_detail": {
        "M&S/Pajama": {"wanted": 120, "ready": 64}}}}) == "ran out: M&S/Pajama (wanted 120, ready 64)"
    assert rnp.day_number({"plan": {"left": 2000, "quota_left_at_upload": 1500}}) == 1500
    assert rnp.day_number({"plan": {"left": 2000, "quota_left_at_upload": None}}) == 2000
    assert rnp.day_number({}) is None and rnp.created_text({"created": {"M&S/Top": 3}}) == \
        "created 3 offer(s): {'M&S/Top': 3}"


def _line(**kw):
    rec = {"date": "2026-12-21", "state": "completed", "source": "product_db",
           "plan": {"total": 2000, "left": 2000, "allocations": {"M&S/Pajama": 1000, "M&S/Top": 1000}},
           "created": {"M&S/Pajama": 400, "M&S/Top": 1000},
           "db": {"ready_before": 900, "picked": 700, "refreshed": 690, "dropped_at_refresh": {"sold out": 10},
                  "replaced_from_reserve": 0, "ran_out": ["M&S/Pajama"],
                  "ran_out_detail": {"M&S/Pajama": {"wanted": 1000, "ready": 400}}}}
    rec.update(kw)
    return rec


def test_fill_check_a_shortfall_explained_by_ran_out_categories_is_a_note():
    lines, problems = fill.check(_line(), "2026-12-21")
    assert problems == []
    assert lines[0].endswith("; from the product database (picked 700, dropped 10 at refresh)")
    assert lines[1] == ("NOTE: created 1,400 of 2,000 - ready products ran out in: M&S/Pajama (wanted 1,000, "
                        "ready 400)")


def test_fill_check_a_shortfall_only_partly_explained_stays_a_problem():
    rec = _line(created={"M&S/Pajama": 400, "M&S/Top": 700})           # 900 short, ran out explains 600
    lines, problems = fill.check(rec, "2026-12-21")
    assert len(lines) == 1 and len(problems) == 1
    assert problems[0].startswith("PROBLEM: the run created 1,100 of the day's 2,000 offers, under 85% (ran out: "
                                  "M&S/Pajama (wanted 1,000, ready 400)")
    # no ran_out at all, and a site-read line with a db key someone left: problems as before
    bare = _line(db=dict(_line()["db"], ran_out=[], ran_out_detail={}))
    assert fill.check(bare, "2026-12-21")[1] == ["PROBLEM: the run created 1,400 of the day's 2,000 offers, under 85%"]
    assert len(fill.check(_line(source="listing"), "2026-12-21")[1]) == 1
    # H&M blocked is a problem whatever ran out
    blocked = _line(hm_blocked="H&M answered 403", hm_slow={"groups": 1, "product_pages": 3})
    assert fill.check(blocked, "2026-12-21")[1] == [
        "PROBLEM: H&M stopped the slow read: H&M answered 403 (3 product page(s) read before)"]
    # a filled database night: OK, no note
    full = _line(created={"M&S/Pajama": 1000, "M&S/Top": 1000}, db=dict(_line()["db"], ran_out=[]))
    assert fill.check(full, "2026-12-21") == ([fill.check(full, "2026-12-21")[0][0]], [])
    assert fill.ran_out(None) == ([], 0) and fill.ran_out({"source": "product_db", "db": {"ran_out": 5}}) == ([], 0)


# --- the fallback: the site read, exactly as before ------------------------------------------------

@pytest.fixture
def old_path(world, monkeypatch):
    """The site read, faked the way tests/test_new_products_slow_run.py does it."""
    order = []
    remaining = {"total": 4, "plan_total": 4, "created_before": 0, "quota_left": 2000, "per_category": {}}
    monkeypatch.setattr(rnp, "scan_listings", lambda *a, **k: order.append("scan") or [])
    monkeypatch.setattr(rnp, "targets_for_today",
                        lambda today, n, o=None, **kw: (remaining, {("M&S", "Dress"): 4}, set()))
    monkeypatch.setattr(rnp, "ms_top_up", lambda *a, **k: order.append("top_up"))

    def ms_cands(labels, want, remaining, report, deadline=None):
        order.append("ms")
        return {"Dress": [{"url": "https://m/T1", "rows": []}]}
    monkeypatch.setattr(rnp, "ms_candidates", ms_cands)

    def pick(ms_found, hm_found, want, open_brands, remaining, dry_run, report):
        report["reserve"] = {"planned": 0, "built": 0, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [("M&S", "Dress", [{"offer_id": f"MS-T1000001-X-{i}", "type_id": DRESS, "price": "1", "name": "x",
                                   "_stock": 2} for i in range(2)], "https://m/T1")], []
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    world["order"] = order
    return world


def _fallback_line(rec):
    lines = [m for m in rec["log"] if m.startswith("Product database not usable")]
    assert len(lines) == 1 and lines[0].endswith(" - using the site read")
    return lines[0]


def test_no_database_means_the_site_read(old_path):
    rep = rnp.run(today="2026-12-20")
    assert _fallback_line(old_path) == "Product database not usable (no product database yet) - using the site read"
    assert rep["source"] == "listing" and rep["db_fallback"] == "no product database yet" and "db" not in rep
    assert old_path["order"] == ["scan", "top_up", "ms"] and rep["created"] == {"M&S/Dress": 2}
    assert rnp.db_text(rep) == "" and rnp.created_text(rep).startswith("created 2 of 4 offer(s)")


def test_a_stale_database_means_the_site_read(old_path):
    make_db([ms_entry(1)], synced=datetime.now() - timedelta(hours=31))
    rep = rnp.run(today="2026-12-20")
    assert "older than 30 h" in _fallback_line(old_path) and rep["source"] == "listing"
    assert old_path["order"] == ["scan", "top_up", "ms"]


def test_a_database_with_nothing_ready_means_the_site_read(old_path):
    make_db([ms_entry(1)], ready=False)
    rep = rnp.run(today="2026-12-20")
    assert "no product is ready" in _fallback_line(old_path) and rep["source"] == "listing"


def test_an_error_before_the_build_means_the_site_read(old_path, monkeypatch):
    make_db([ms_entry(1), ms_entry(2)])

    def boom(report, *a, **k):
        report["db"] = {"picked": 5}
        report["plan"] = {"left": 99}
        report["ms_found"]["Dress"] = {"products": 9, "offers_est": 9}
        raise ValueError("the pick broke")
    monkeypatch.setattr(rnp, "db_prepare", boom)
    rep = rnp.run(today="2026-12-20")
    assert _fallback_line(old_path) == "Product database not usable (ValueError: the pick broke) - using the site read"
    assert rep["source"] == "listing" and "db" not in rep and rep["plan"]["left"] == 4
    assert old_path["order"] == ["scan", "top_up", "ms"] and rep["created"] == {"M&S/Dress": 2}
    assert status_of("M&S", ms_entry(1)["sku"]) == ("ready", 0)         # nothing marked from an old-path run


def test_db_path_state_never_raises(monkeypatch):
    assert rnp.db_path_state() == (False, "no product database yet", [])
    monkeypatch.setattr(pdb, "load_plan", lambda **k: 1 / 0)
    usable, reason, rows = rnp.db_path_state()
    assert usable is False and reason.startswith("ZeroDivisionError") and rows == []


def test_missing_rules_send_the_night_to_the_site_read(old_path, monkeypatch):
    make_db([ms_entry(1)])
    monkeypatch.setattr(pr, "rules_exist", lambda path=pr.RULES_FILE: False)
    rep = rnp.run(today="2026-12-20")
    assert "no saved rules" in _fallback_line(old_path) and rep["source"] == "listing"


# --- marking created products ----------------------------------------------------------------------

def test_mark_on_ozon_only_changes_products_not_on_ozon_yet_and_never_creates_a_database(tmp_path):
    assert pdb.mark_on_ozon([("M&S", "x")]) == (0, "product_db.sqlite missing")
    assert pdb.mark_on_ozon([]) == (0, None)
    make_db([ms_entry(1), ms_entry(2)])
    assert pdb.mark_on_ozon([("M&S", ms_entry(1)["sku"]), ("M&S", "nope")]) == (1, None)
    assert pdb.mark_on_ozon([("M&S", ms_entry(1)["sku"])]) == (0, None)             # a second time: no change
    assert status_of("M&S", ms_entry(1)["sku"]) == ("on_ozon", 1) and status_of("M&S", ms_entry(2)["sku"])[1] == 0


def test_a_failed_database_mark_is_one_warning_and_changes_nothing(world):
    entries = [("M&S", "Dress", [{"offer_id": "MS-A-1"}], "https://m/a")]
    keys = {("M&S", "https://m/a"): "k1"}
    report = {"db": {}}
    assert rnp.db_mark_created(report, entries, {"MS-A-1"}, keys, mark=lambda done: (0, "database is locked")) == 0
    assert world["log"] == ["WARNING: product database not updated: database is locked"]
    assert rnp.db_mark_created(report, entries, {"MS-A-1"}, keys, mark=lambda done: 1 / 0) == 0
    seen = []
    assert rnp.db_mark_created(report, entries, {"MS-OTHER"}, keys, mark=lambda done: seen.append(done)) == 0
    assert seen == []                                                   # no created offer: nothing marked
    assert rnp.db_mark_created(report, entries, {"MS-A-1"}, keys,
                               mark=lambda done: seen.append(done) or (1, None)) == 1
    assert seen == [[("M&S", "k1")]] and report["db"]["marked_on_ozon"] == 1


# --- Russian sizes and the size chart photo: only with the owner's go -------------------------------

def test_the_switch_is_off_in_these_tests():
    """On in the repo since 2026-12-22 (tests/test_ru_size_rules.py); tests/conftest.py runs every test with it off."""
    assert ru_size_rules.NEW_PRODUCTS_LIVE is False


def _item(offer_id="MS-T41000001-NAVY-44", images=2, maker=None):
    attrs = [{"id": om.ATTR_GENDER, "values": [{"dictionary_value_id": om.GENDER_FEMALE_ID}]}]
    if maker:
        attrs.append({"id": 9533, "values": [{"value": maker}]})
    imgs = [f"https://img/{i}.jpg" for i in range(images)]
    return {"offer_id": offer_id, "type_id": DRESS, "images": list(imgs), "primary_image": imgs[0],
            "attributes": attrs}


@pytest.fixture
def chart(monkeypatch, tmp_path):
    import size_guides as sg
    key = sg.chart_key("M&S", "women", "Dress")
    (tmp_path / "ms_women_dress.jpg").write_bytes(b"jpeg")
    charts = {key: {"file": "ms_women_dress.jpg", "gender": "women", "category": "Dress",
                    "ru_rules": ru_size_rules.RULES_DATE}}
    monkeypatch.setattr(sg, "OUT_DIR", tmp_path)
    monkeypatch.setattr(sg, "load_manifest", lambda *a, **k: {"charts": charts})
    monkeypatch.setattr(rnp, "_CHART_CACHE", {})
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    uploads = []
    return {"charts": charts, "key": key, "uploads": uploads,
            "upload": lambda f: uploads.append(f) or "https://bucket/shared/size-charts/abc.jpg"}


def test_no_chart_on_new_items_until_the_owners_go(chart):
    items, stats = [_item()], Counter()
    assert rnp.add_size_chart(items, stats, upload=chart["upload"]) is items
    assert items[0]["images"] == ["https://img/0.jpg", "https://img/1.jpg"]
    assert chart["uploads"] == [] and not stats


def test_with_the_go_the_chart_is_the_last_photo_of_every_offer(chart):
    url = "https://bucket/shared/size-charts/abc.jpg"
    a, b = _item(), _item("MS-T41000001-NAVY-46")
    kid = _item("MS-T41000001-NAVY-1824", maker="18-24 Ay (UK 18-24)")
    full = _item("MS-T41000001-NAVY-48", images=15)
    stats = Counter()
    rnp.add_size_chart([a, b, kid, full], stats, live=True, upload=chart["upload"])
    assert a["images"] == ["https://img/0.jpg", "https://img/1.jpg", url] and b["images"][-1] == url
    assert a["primary_image"] == "https://img/0.jpg"
    assert url not in kid["images"] and len(full["images"]) == 15       # never on a kids' size, never a 16th photo
    assert stats == {"offers": 2, "products": 1}
    rnp.add_size_chart([_item("MS-T41000002-NAVY-44")], stats, live=True, upload=chart["upload"])
    assert len(chart["uploads"]) == 1 and stats["offers"] == 3          # one upload per chart a run
    rnp.add_size_chart([a], stats, live=True, upload=chart["upload"])
    assert a["images"].count(url) == 1                                  # never twice


def test_a_missing_old_or_failing_chart_never_costs_the_product(chart):
    stats = Counter()
    hm = _item("HM-1300001001-S")                                       # no H&M chart in the manifest
    assert rnp.add_size_chart([hm], stats, live=True, upload=chart["upload"]) == [hm] and len(hm["images"]) == 2
    chart["charts"][chart["key"]]["ru_rules"] = "2026-01-01"            # built before today's size rules
    it = _item()
    rnp.add_size_chart([it], stats, live=True, upload=chart["upload"])
    assert len(it["images"]) == 2 and stats["no_chart"] == 2 and chart["uploads"] == []
    chart["charts"][chart["key"]]["ru_rules"] = ru_size_rules.RULES_DATE
    rnp.add_size_chart([it], stats, live=True, upload=lambda f: 1 / 0)
    assert len(it["images"]) == 2 and stats["errors"] == 1
    assert rnp.add_size_chart(None, stats, live=True) is None           # garbage: never raises


def test_the_build_reports_charts_only_with_the_go(night, chart, monkeypatch):
    monkeypatch.setattr(rnp, "log", lambda msg="": night["log"].append(str(msg)))
    rep = rnp.run(dry_run=True, today="2026-12-20")
    assert "charts_added" not in rep and "Size charts:" not in text(night)
    monkeypatch.setattr(ru_size_rules, "NEW_PRODUCTS_LIVE", True)
    monkeypatch.setattr(ru_size_rules, "apply_to_new_items", lambda items, log=None: items)
    import media_storage
    monkeypatch.setattr(media_storage, "upload_shared_photo", lambda f, group: 1 / 0)   # never the real bucket
    rep = rnp.run(dry_run=True, today="2026-12-20")
    assert set(rep["charts_added"]) == {"offers", "products", "no_chart", "errors"}
    assert any(m.startswith("Size charts: added to ") for m in night["log"])


# --- the job's wiring ------------------------------------------------------------------------------

def test_preload_has_the_database_path_modules():
    for name in ("product_db", "product_details_reader", "product_mapping", "crawler", "size_chart_push",
                 "media_storage", "product_rules", "site_products"):
        assert name in rnp.PRELOAD


def test_the_bat_runs_the_same_command_and_explains_the_database_path():
    from pathlib import Path
    bat = (Path(rnp.HERE) / "run_new_products.bat").read_text(encoding="utf-8", errors="replace")
    assert "run_new_products.py --product-list" in bat and "product database" in bat.lower()
