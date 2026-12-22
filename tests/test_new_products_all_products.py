"""2026-12-14 (owner): the 03:00 new-products job finds its products on the two all-products pages
(M&S https://www.marksandspencer.com.tr/tum-urunler/, H&M women view-all), and the category priority is
only urgent / medium / never: urgent categories first (all their products), medium ones share the rest,
never ones get nothing.

Offline only: synthetic listing pages, fake H&M objects, fake clocks, no network, no Chrome, no sleeps.
"""
import json
import sys
import types

import pytest

import daily_plan
import hm_catalog
import ms_listing as ml
import product_rules as pr
import run_new_products as rnp
from hm_site import HMBlocked
from ozon_mapping import TYPE_ID_DRESS, TYPE_ID_PANTIES


# --- M&S listing page -------------------------------------------------------------------------------

def card(sku, base, url, name, prices=(("", "999.95"),), sizes=(("S (UK S)", True), ("M (UK M)", False)),
         badge=None):
    size_html = "".join(
        f'<div class="{"-selectable " if ok else " "}product-item__quick-list-wrapper-item js-product-quick-list-item" '
        f'data-product="1" appearance="ghost"> <p class="js-product-quick-list-item-enough">{label}</p> </div>'
        for label, ok in sizes)
    price_html = "".join(f'<pz-price class="{cls}"> {p} </pz-price>' for cls, p in prices)
    badge_html = f'<div class="product-item__discount-rate"> {badge} </div>' if badge else ""
    return (f'<div class="js-product-wrapper product-item" data-sku="{sku}" data-pk="1" data-base-code="{base}" '
            f'data-color="BLACK" data-url="{url}" > <div class="product-item__body">{size_html}</div> '
            f'<a class="product-item__name js-product-item-name" href="{url}"> {badge_html} {name} </a> '
            f'<div class="product-item__price"> {price_html} </div> </div>')


def page_html(cards, total=None):
    head = f'<span class="count">{total} ürün</span>' if total is not None else ""
    return f"<html><body>{head}<div class='list'>{''.join(cards)}</div></body></html>"


def test_parse_page_reads_every_card():
    cards, total = ml.parse_page(page_html([
        card("10000000000001", "T38000838", "/kadin-kazak-10000000000001/", "Dik Yaka Kazak"),
        card("10000000000002", "T57000000", "/kadin-pantolon-10000000000002/", "Suni Deri &amp; Pantolon",
             prices=(("-on-sale", "2499.90"), ("-retail", "3699.95"), ("", "2100.00")),
             sizes=(("34 (UK 6REG)", True), ("36 (UK 8REG)", True), ("38 (UK 10)", False)), badge="%32"),
    ], total="9.438"))
    assert total == 9438
    a, b = cards
    assert a == {"url": "https://www.marksandspencer.com.tr/kadin-kazak-10000000000001/", "sku": "10000000000001",
                 "article": "T38000838", "colour": "BLACK", "name": "Dik Yaka Kazak", "price": 999.95,
                 "sizes": [("S (UK S)", True), ("M (UK M)", False)], "offers": 1}
    assert b["name"] == "Suni Deri & Pantolon"           # the "%32" badge inside the link is not the name
    assert b["price"] == 2499.90                          # the sale price, not the retail or basket price
    assert b["offers"] == 2


def test_parse_page_without_cards():
    assert ml.parse_page("<html>no products</html>") == ([], None)
    assert ml.parse_page("") == ([], None)


def fake_site(pages, fail=()):
    """get(url) for a fake listing: pages = {n: html}; fail = {n: times} answers an error first."""
    calls = []
    fails = dict(fail)

    def get(url):
        n = int(url.split("page=")[1]) if "page=" in url else 1
        calls.append(n)
        if fails.get(n):
            fails[n] -= 1
            raise RuntimeError(f"page {n} 503")
        return pages.get(n, page_html([]))
    return get, calls


def three_pages():
    return {n: page_html([card(f"1{n}{i}", f"T{n}{i:07d}", f"/p-{n}-{i}/", f"Ürün {n} {i}") for i in range(40)]
                         if n < 3 else
                         [card(f"1{n}{i}", f"T{n}{i:07d}", f"/p-{n}-{i}/", f"Ürün {n} {i}") for i in range(20)]
                         + [card("1010", "T10000000", "/p-1-0/", "Ürün 1 0")],     # a repeat: kept once
                         total=100) for n in (1, 2, 3)}


def test_scan_reads_every_page_once_and_stops_after_the_last():
    get, calls = fake_site(three_pages(), fail={2: 1})
    cards, st = ml.scan(get, log=lambda m: None, sleep=lambda s: None, pause=None)
    assert calls == [1, 2, 2, 3]                 # page 2 failed once, tried again; no page 4
    assert len(cards) == 100 and len({c["url"] for c in cards}) == 100
    assert st == {"pages_read": 3, "pages_failed": 0, "products_on_site": 100, "total_pages": 3,
                  "complete": True, "stopped": None}


def test_scan_skips_a_dead_page_and_stops_after_three_in_a_row():
    get, _ = fake_site(three_pages(), fail={2: 2})
    cards, st = ml.scan(get, log=lambda m: None, sleep=lambda s: None, pause=None)
    assert st["pages_failed"] == 1 and st["pages_read"] == 2 and len(cards) == 60
    get, calls = fake_site({}, fail={1: 2, 2: 2, 3: 2})
    cards, st = ml.scan(get, log=lambda m: None, sleep=lambda s: None, pause=None)
    assert cards == [] and st["stopped"] == "3 pages in a row unreadable" and not st["complete"]


def test_scan_time_limit():
    now = [0.0]

    def get(url):
        now[0] += 100
        return three_pages()[int(url.split("page=")[1]) if "page=" in url else 1]
    cards, st = ml.scan(get, log=lambda m: None, sleep=lambda s: None, pause=None, deadline=150,
                        clock=lambda: now[0])
    assert st["pages_read"] == 2 and st["stopped"] == "time limit" and not st["complete"]


def test_candidates_leave_out_ozon_unmapped_and_sold_out():
    cards = [
        {"url": "u1", "sku": "1", "article": "T61004006", "name": "Külot", "price": 500, "offers": 2},   # on Ozon as ...B
        {"url": "u2", "sku": "222", "article": "T2", "name": "Külot", "price": 500, "offers": 2},        # legacy MS-<sku>
        {"url": "u3", "sku": "3", "article": "T3", "name": "Havlu", "price": 500, "offers": 2},          # not listed
        {"url": "u4", "sku": "4", "article": "T4", "name": "Külot", "price": 500, "offers": 0},          # sold out
        {"url": "u5", "sku": "5", "article": "T5", "name": "Külot", "price": 500, "offers": 3},
    ]
    tokens = ml.ozon_tokens(["MS-T61004006B-BLACKMIX-XL", "MS-222-34", "HM-1234567890-S"])
    out, skips = ml.candidates(cards, tokens, lambda n: "Underwear" if n == "Külot" else None)
    assert [c["key"] for c in out] == ["u5"]
    assert out[0] == {"brand": "M&S", "key": "u5", "url": "u5", "article": "T5", "sku": "5", "name": "Külot",
                      "label": "Underwear", "cost_try": 500, "offers": 3}
    assert skips == {"already on Ozon": 2, "category not mapped": 1, "no size in stock": 1}


# --- product_rules: the listing file is the plan's source -------------------------------------------

def test_load_candidates_prefers_the_listing_per_brand(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "LISTING_FILE", "new_products_listing.json")
    (tmp_path / "products.csv").write_text("url,parent_sku,ms_article_code,name,price,stock_count\n"
                                           "old,1,T9,Külot,500,2\n", encoding="utf-8-sig")
    (tmp_path / "hm_inventory.json").write_text(json.dumps({"candidates": [
        {"article": "1111111111", "label": "Dress", "offers": 2, "price_try": 900, "title": "Elbise"}]}),
        encoding="utf-8")
    monkeypatch.setattr(daily_plan, "category_label_for_name", lambda n: "Underwear")
    # nothing read yet: the old cached data
    got = pr.load_candidates(str(tmp_path), str(tmp_path / "products.csv"), live_offer_ids=[])
    assert [c["key"] for c in got] == ["old", "1111111111"]
    # M&S read: its listing; H&M still the old data
    pr.save_listing({"M&S": {"read_at": "2026-12-15T03:12:00", "complete": True, "candidates": [
        {"brand": "M&S", "key": "new1", "url": "new1", "article": "T1", "sku": "1", "label": "Top", "offers": 2,
         "cost_try": 700, "name": "Üst"},
        {"brand": "M&S", "key": "new2", "url": "new2", "article": "T2", "sku": "2", "label": "Top", "offers": 2,
         "cost_try": 700, "name": "Üst"}]}}, repo=str(tmp_path))
    got = pr.load_candidates(str(tmp_path), str(tmp_path / "products.csv"), live_offer_ids=["MS-T2-RED-S"])
    assert [c["key"] for c in got] == ["new1", "1111111111"]          # new2 went on Ozon since the read
    # H&M read too, M&S kept (save merges brands)
    pr.save_listing({"H&M": {"read_at": "2026-12-15T03:20:00", "complete": False, "candidates": [
        {"brand": "H&M", "key": "2222222222", "article": "2222222222", "label": "Dress", "offers": 3,
         "cost_try": 800, "name": "Elbise", "url": "x"}]}}, repo=str(tmp_path))
    got = pr.load_candidates(str(tmp_path), str(tmp_path / "products.csv"), live_offer_ids=[])
    assert [c["key"] for c in got] == ["new1", "new2", "2222222222"]
    assert pr.listing_info(str(tmp_path)) == {
        "M&S": {"read_at": "2026-12-15T03:12:00", "complete": True, "products_on_site": None, "candidates": 2},
        "H&M": {"read_at": "2026-12-15T03:20:00", "complete": False, "products_on_site": None, "candidates": 1}}


def test_broken_listing_file_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "LISTING_FILE", "new_products_listing.json")
    (tmp_path / "new_products_listing.json").write_text("{broken", encoding="utf-8")
    assert pr.load_listing(str(tmp_path)) == {} and pr.listing_info(str(tmp_path)) == {}
    (tmp_path / "new_products_listing.json").write_text(json.dumps({"M&S": {"candidates": "no"}}), encoding="utf-8")
    assert pr.load_listing(str(tmp_path)) == {}


def test_plan_from_listing_urgent_first_never_none():
    cands = ([{"brand": "M&S", "label": "Pajama", "offers": 2, "cost_try": 900, "key": f"p{i}", "name": "x",
               "url": "u"} for i in range(10)]
             + [{"brand": "H&M", "label": "Dress", "offers": 4, "cost_try": 900, "key": f"d{i}", "name": "x",
                 "url": "u"} for i in range(10)]
             + [{"brand": "H&M", "label": "Top", "offers": 4, "cost_try": 900, "key": f"t{i}", "name": "x",
                 "url": "u"} for i in range(10)]
             + [{"brand": "H&M", "label": "Socks", "offers": 1, "cost_try": 900, "key": f"s{i}", "name": "x",
                 "url": "u"} for i in range(10)])
    rules = dict(pr.default_rules(), daily_offers=40, min_sale_usd=0, max_sale_usd=0,
                 priorities={"M&S/Pajama": "urgent", "H&M/Socks": "never"})
    day, plan = pr.plan_day_from_rules(rules, cands)
    # urgent pajama: all 20; dress and top share 20 (10 each -> two whole 4-size products = 8 each); the gap
    # of 4 goes to the next dress (medium, by name); socks never
    assert day["allocations"] == {"M&S": {"Pajama": 20}, "H&M": {"Dress": 12, "Top": 8}}
    assert plan["total"] == 40
    assert plan["products"][0]["key"] == "p0" and plan["categories"][0]["level"] == "urgent"
    assert not any(p["label"] == "Socks" for p in plan["products"])


# --- H&M: the all-products read and the product reads -------------------------------------------------

class FakeHM:
    """`pages` listing pages of hits; hit i on page p -> article f"{p:03d}{i:07d}", type from types(p, i)."""

    def __init__(self, pages=3, hits=4, kind=lambda p, i: TYPE_ID_PANTIES, answer=lambda what: None):
        self.pages, self.hits, self.kind, self.answer = pages, hits, kind, answer
        self.reads = []
        self.home_state = {"status": 200, "title": "H&M", "blocked": False}
        self.renewals = 0

    def listing(self, path, page):
        self.reads.append(("listing", path, page))
        if self.answer(("listing", page)) == "403":
            raise HMBlocked(f"{path}: {{'status': 403}}", 403)
        return [{"article": f"{page:03d}{i:07d}", "type_id": self.kind(page, i)} for i in range(self.hits)], self.pages

    def product(self, article):
        self.reads.append(("product", article))
        return {"sizes": 1}

    def fresh_session(self, log=print):
        return {"status": 200, "title": "H&M", "blocked": False}


@pytest.fixture
def hm_env(monkeypatch):
    monkeypatch.setitem(sys.modules, "hm_inventory",
                        types.SimpleNamespace(live_hm_articles=lambda: {"0010000000"}))
    monkeypatch.setattr(hm_catalog, "summarize_hit", lambda h: {"article": h["article"], "type_id": h["type_id"],
                                                                 "price_try": 500, "title": "t"})
    monkeypatch.setattr(hm_catalog, "skip_reason",
                        lambda rec, live: "already on Ozon" if rec["article"] in live else
                        ("category not mapped" if rec["type_id"] is None else None))
    monkeypatch.setattr(hm_catalog, "sellable_sizes", lambda rec: [1, 2])
    monkeypatch.setattr(rnp, "price_ok", lambda *a: True)
    logs = []
    monkeypatch.setattr(rnp, "log", lambda msg="": logs.append(msg))
    return logs


def test_hm_scan_reads_every_page_and_keeps_them(hm_env):
    hm = FakeHM(pages=3, hits=4, kind=lambda p, i: None if i == 3 else TYPE_ID_PANTIES)
    pages, cands, st = rnp.hm_scan(hm)
    assert [r for r in hm.reads if r[0] == "product"] == []                 # listing pages only
    assert sorted(pages) == [(rnp.HM_ALL_PRODUCTS_PATH, p) for p in (1, 2, 3)]
    assert rnp.HM_ALL_PRODUCTS_PATH == "/tr_tr/kadin/urune-gore-satin-al/view-all.html"
    assert len(cands) == 8 and cands[0] == {"brand": "H&M", "key": "0010000001", "article": "0010000001",
                                            "url": "https://www2.hm.com/tr_tr/productpage.0010000001.html",
                                            "name": "t", "label": "Underwear", "cost_try": 500, "offers": 2}
    assert st["skips"] == {"already on Ozon": 1, "category not mapped": 3}
    assert st["complete"] and st["pages_read"] == 3 and st["total_pages"] == 3 and st["products_read"] == 12


def test_hm_scan_stops_on_a_block(hm_env):
    hm = FakeHM(pages=50, answer=lambda what: "403" if what[0] == "listing" and what[1] > 2 else None)
    pages, cands, st = rnp.hm_scan(hm)
    assert len(pages) == 2 and st["stopped"] == "blocked" and not st["complete"]
    assert len(hm.reads) == 2 + 2 * rnp.HM_BLOCK_STREAK


def test_cached_listing_reads_no_page_twice(hm_env):
    hm = FakeHM(pages=3, hits=4)
    pages, _c, _st = rnp.hm_scan(hm)
    hm.reads.clear()
    cached = rnp.CachedListing(hm, pages)
    assert cached.listing(rnp.HM_ALL_PRODUCTS_PATH, 2) == pages[(rnp.HM_ALL_PRODUCTS_PATH, 2)]
    assert cached.home_state is hm.home_state and cached.renewals == 0
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Underwear"], {("H&M", "Underwear"): 6}, {"total": 6}, report, cached)
    assert not any(r[0] == "listing" for r in hm.reads)                    # pages from step 0
    # goal 6 x HM_OVERSHOOT 1.15 = 6.9 offers, 2 a product -> 4 products (owner 2026-12-16: H&M pages are
    # read slowly, so no reserve and only 15% over the share)
    assert len(out["Underwear"]) == 4 and report["hm_reads"]["product_reads"] == 4


def test_hm_candidates_reads_urgent_categories_first(hm_env):
    # the listing has dresses first, underwear after; underwear is urgent, dress medium
    hm = FakeHM(pages=2, hits=6, kind=lambda p, i: TYPE_ID_DRESS if p == 1 else TYPE_ID_PANTIES)
    rules = dict(pr.default_rules(), priorities={"H&M/Underwear": "urgent"})
    remaining = {"total": 4, "rules": rules}
    report = {"hm_found": {}}
    out = rnp.hm_candidates(["Dress", "Underwear"], {("H&M", "Dress"): 2, ("H&M", "Underwear"): 2},
                            remaining, report, hm)
    products = [r[1] for r in hm.reads if r[0] == "product"]
    assert products[:2] == [f"002{i:07d}" for i in range(2)]                # underwear (page 2) before any dress
    assert all(a.startswith("001") for a in products[2:])
    assert len(out["Underwear"]) == 2 and len(out["Dress"]) == 2      # goal 2 x 1.15, 2 offers a product
    assert [r[2] for r in hm.reads if r[0] == "listing"] == [1, 2, 1]       # pass 1: pages 1-2, pass 2: page 1
    assert report["hm_skips"] == {"already on Ozon": 1}                     # seen in both passes, counted once


# --- M&S product reads ---------------------------------------------------------------------------------

def test_ms_candidates_reads_the_listing_products_urgent_first_and_stops_at_the_mark(monkeypatch):
    import category_priority as cp
    import crawler
    reads = []
    now = [0.0]

    def extract(url):
        reads.append(url)
        now[0] += 10
        return [{"ms_article_code": "T" + url, "parent_sku": "1" + url, "stock_count": 3, "price": 900,
                 "name": url} for _size in range(3)]
    monkeypatch.setattr(crawler, "extract_product", extract)
    monkeypatch.setattr(cp, "fetch_live_ms_identifiers", lambda: {"MS-Tdress2-RED-S"})
    monkeypatch.setattr(cp, "iter_new_products_in_category",
                        lambda *a: pytest.fail("the section walk is not used any more"))
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    # these fake rows carry no size / colour: count every in-stock size (task #424's mappable count has its own tests)
    import upload_to_ozon as up
    monkeypatch.setattr(up, "mappable_offer_count", lambda rows: sum(1 for r in rows if r["stock_count"] > 0))
    cached = {("M&S", "Dress"): [{"url": f"dress{i}", "name": "d"} for i in range(5)],
              ("M&S", "Pajama"): [{"url": f"paj{i}", "name": "p"} for i in range(5)]}
    rules = dict(pr.default_rules(), min_sale_usd=0, max_sale_usd=0, priorities={"M&S/Pajama": "urgent"})
    remaining = {"total": 4, "rules": rules, "cached": cached}
    report = {"ms_found": {}}
    want = {("M&S", "Dress"): 2, ("M&S", "Pajama"): 2}
    # goal (2 + reserve 2, 100% since 2026-12-18) x 1.5 = 6 offers, 3 a product -> 2 products; each read takes 10 s
    out = rnp.ms_candidates(["Dress", "Pajama"], want, remaining, report, 25, lambda: now[0])
    assert reads == ["paj0", "paj1", "dress0"]                 # urgent first; at 30 s the 25 s mark stops dress
    assert [p["url"] for p in out["Pajama"]] == ["paj0", "paj1"]
    assert [p["url"] for p in out["Dress"]] == ["dress0"]
    assert report["ms_stopped"]["reason"] == "run_time_limit" and report["ms_stopped"]["categories"] == ["Dress"]
    # no deadline: everything needed is read; a product already live is left out
    reads.clear()
    report = {"ms_found": {}}
    out = rnp.ms_candidates(["Dress"], {("M&S", "Dress"): 4}, remaining, report)   # goal (4 + 4) x 1.5 = 12 -> 4 products
    assert reads == ["dress0", "dress1", "dress2", "dress3", "dress4"] and "ms_stopped" not in report
    assert [p["url"] for p in out["Dress"]] == ["dress0", "dress1", "dress3", "dress4"]   # dress2 is live on Ozon


# --- step 0 as a whole -----------------------------------------------------------------------------------

class FakeBrowser:
    def __init__(self, hm):
        self.hm = hm

    def __enter__(self):
        return self.hm

    def __exit__(self, *a):
        return False


@pytest.fixture
def scan_env(monkeypatch, tmp_path, hm_env):
    import crawler
    import hm_site
    monkeypatch.setattr(pr, "LISTING_FILE", str(tmp_path / "listing.json"))
    monkeypatch.setattr(rnp, "day_has_room", lambda today=None, test=False: True)
    monkeypatch.setattr(rnp, "ozon_offer_ids_incl_archived", lambda: ["MS-T10000000-BLACK-S"])
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: True)
    hm = FakeHM(pages=2, hits=3)
    monkeypatch.setattr(hm_site, "HMBrowser", lambda **kw: FakeBrowser(hm))
    pages = three_pages()
    monkeypatch.setattr(crawler, "scraper", types.SimpleNamespace(
        get=lambda url, timeout=30: types.SimpleNamespace(
            text=pages[int(url.split("page=")[1]) if "page=" in url else 1], raise_for_status=lambda: None)))
    real_scan = ml.scan
    monkeypatch.setattr(ml, "scan", lambda get, log=print, deadline=None, **k: real_scan(
        get, log=log, deadline=deadline, pause=None, sleep=lambda s: None))
    monkeypatch.setattr(daily_plan, "category_label_for_name", lambda n: "Top")
    monkeypatch.setattr(rnp, "_HM_PAGES", {})      # module state: never left for another test
    return hm


def test_scan_listings_saves_both_brands(scan_env, tmp_path):
    from datetime import datetime
    report = {}
    got = rnp._real_scan_listings(report, datetime.now())
    assert got == ["H&M", "M&S"]
    saved = json.loads((tmp_path / "listing.json").read_text(encoding="utf-8"))
    assert len(saved["M&S"]["candidates"]) == 99                 # 100 products, T10000000 on Ozon in this colour (BLACK)
    assert saved["M&S"]["source"] == "https://www.marksandspencer.com.tr/tum-urunler/" and saved["M&S"]["complete"]
    assert len(saved["H&M"]["candidates"]) == 5                  # 6 products, 0010000000 on Ozon
    assert report["listing"]["M&S"]["candidates"] == 99 and report["listing"]["H&M"]["candidates"] == 5
    assert sorted(rnp._HM_PAGES) == [(rnp.HM_ALL_PRODUCTS_PATH, 1), (rnp.HM_ALL_PRODUCTS_PATH, 2)]
    assert "all products read: H&M 5 new product(s) of 6, M&S 99 new product(s) of 100" in rnp.listing_text(report)


def test_scan_listings_one_brand_down_keeps_the_other(scan_env, tmp_path, monkeypatch):
    from datetime import datetime
    import crawler
    monkeypatch.setattr(crawler, "scraper", types.SimpleNamespace(
        get=lambda url, timeout=30: (_ for _ in ()).throw(RuntimeError("M&S 503"))))
    report = {}
    assert rnp._real_scan_listings(report, datetime.now()) == ["H&M"]     # M&S: 3 dead pages, nothing read
    assert report["listing"]["H&M"]["candidates"] == 5
    assert report["ms_listing_error"] == "RuntimeError: no page read (3 pages in a row unreadable)"
    assert "M&S" not in pr.load_listing()        # an empty read never replaces the last good one
    # no Ozon list: M&S can't tell new products from listed ones -> not read; H&M uses its own list
    monkeypatch.setattr(rnp, "ozon_offer_ids_incl_archived", lambda: (_ for _ in ()).throw(RuntimeError("Ozon 500")))
    report = {}
    assert rnp._real_scan_listings(report, datetime.now()) == ["H&M"]
    assert report["ms_listing_error"] == "RuntimeError: no Ozon offer list to tell new products from listed ones"
    assert "M&S all-products page not read: RuntimeError: no Ozon offer list" in rnp.listing_text(report)


def test_scan_listings_leaves_out_archived_hm_articles(scan_env, monkeypatch):
    from datetime import datetime
    # 0020000001 is archived on Ozon: not in hm_inventory.live_hm_articles(), only in the ARCHIVED list
    monkeypatch.setattr(rnp, "ozon_offer_ids_incl_archived", lambda: ["MS-T10000000-BLACK-S", "HM-0020000001-M"])
    report = {}
    rnp._real_scan_listings(report, datetime.now())
    assert report["listing"]["H&M"]["candidates"] == 4 and report["listing"]["H&M"]["skips"]["already on Ozon"] == 2


def test_ozon_offer_ids_read_both_lists(monkeypatch):
    import ozon_client
    calls = []

    def call(path, params):
        calls.append(params["filter"]["visibility"])
        vis = params["filter"]["visibility"]
        if params.get("last_id"):
            return {"result": {"items": [], "last_id": ""}}
        return {"result": {"items": [{"offer_id": f"{vis}-1"}], "last_id": "x"}}
    monkeypatch.setattr(ozon_client, "call", call)
    assert rnp.ozon_offer_ids_incl_archived() == ["ALL-1", "ARCHIVED-1"]
    assert calls == ["ALL", "ALL", "ARCHIVED", "ARCHIVED"]


def test_scan_listings_not_when_nothing_can_be_created(scan_env, tmp_path, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(rnp, "day_has_room", lambda today=None, test=False: False)
    report = {}
    assert rnp._real_scan_listings(report, datetime.now()) == []
    assert not (tmp_path / "listing.json").exists() and scan_env.reads == []


def test_day_has_room(monkeypatch):
    import upload_to_ozon
    monkeypatch.setattr(pr, "rules_exist", lambda path=None: True)
    monkeypatch.setattr(pr, "load_rules", lambda path=None: dict(pr.default_rules(), daily_offers=100))
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: {"daily_create": {"limit": 2000, "usage": 0}})
    monkeypatch.setattr(daily_plan, "created_today", lambda today=None: (50, {}))
    assert rnp.day_has_room("2026-12-15")
    monkeypatch.setattr(daily_plan, "created_today", lambda today=None: (100, {}))
    assert not rnp.day_has_room("2026-12-15") and rnp.day_has_room("2026-12-15", test=True)
    monkeypatch.setattr(daily_plan, "created_today", lambda today=None: (0, {}))
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: {"daily_create": {"limit": 2000, "usage": 2000}})
    assert not rnp.day_has_room("2026-12-15")
    monkeypatch.setattr(upload_to_ozon, "check_quota", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert rnp.day_has_room("2026-12-15")                       # an error never stops the read


def test_listing_text_warns_about_an_incomplete_read():
    rep = {"listing": {"M&S": {"candidates": 10, "products_read": 100, "complete": False, "pages_read": 120,
                               "total_pages": 236, "stopped": "time limit"}},
           "ms_stopped": {"categories": ["Dress", "Top"]}}
    text = rnp.listing_text(rep)
    assert "M&S all-products page read only 120/236 pages (time limit)" in text
    assert "M&S product reads stopped at the 5h00m mark, short: Dress, Top" in text
    assert rnp.listing_text({}) == "" and rnp.listing_text({"listing": "bad"}) == ""


# --- run(): step 0 decides the H&M part ---------------------------------------------------------------------

def _run_env(monkeypatch, scan):
    import hm_site
    remaining = {"total": 10, "plan_total": 10, "created_before": 0, "quota_left": 100, "per_category": {}}
    want = {("M&S", "Top"): 5, ("H&M", "Underwear"): 5}
    monkeypatch.setattr(rnp, "scan_listings", scan)
    monkeypatch.setattr(rnp, "targets_for_today", lambda t, n, o=None: (remaining, want, set()))
    monkeypatch.setattr(rnp, "ms_candidates", lambda *a: {"Top": []})
    monkeypatch.setattr(rnp, "wait_for_hm_port", lambda max_wait_s=1800: True)
    seen = {}
    hm = FakeHM(pages=2, hits=3)
    monkeypatch.setattr(hm_site, "HMBrowser", lambda **_kw: FakeBrowser(hm))
    monkeypatch.setattr(rnp, "hm_candidates", lambda labels, want, remaining, report, h, **kw:
                        seen.setdefault("hm", h) and {"Underwear": []})

    def pick(ms_found, hm_found, want, open_brands, remaining, dry_run, report):
        report["reserve"] = {"planned": 0, "built": 0, "used_for_shortfall": 0, "used_for_failed_imports": 0}
        return [], []
    monkeypatch.setattr(rnp, "pick_and_build", pick)
    monkeypatch.setattr(rnp, "log", lambda msg="": None)
    return hm, seen


def test_run_skips_the_hm_part_when_the_listing_read_was_blocked(monkeypatch):
    def scan(report, started, today=None, test=False):
        report["hm_stopped"] = {"reason": "blocked", "blocked_reads": 20, "sections_not_read": 1, "at": "03:20:00"}
        return ["M&S"]
    _hm, seen = _run_env(monkeypatch, scan)
    rep = rnp.run(dry_run=True, today="2026-12-15")
    assert rep["state"] == "dry_run_ok" and "hm" not in seen         # no H&M product read at all
    assert "H&M stopped early (blocked: H&M answered 403)" in rnp.done_line(rep, True)


def test_run_gives_hm_candidates_the_pages_read_in_step_0(monkeypatch):
    def scan(report, started, today=None, test=False):
        rnp._HM_PAGES[(rnp.HM_ALL_PRODUCTS_PATH, 1)] = ([{"article": "x"}], 1)
        return ["H&M", "M&S"]
    monkeypatch.setattr(rnp, "_HM_PAGES", {})
    hm, seen = _run_env(monkeypatch, scan)
    rnp.run(dry_run=True, today="2026-12-15")
    assert isinstance(seen["hm"], rnp.SlowHM)          # owner 2026-12-16: the slow read answers from step 0's pages
    assert seen["hm"].listing(rnp.HM_ALL_PRODUCTS_PATH, 1) == ([{"article": "x"}], 1) and hm.reads == []


def test_scan_listings_blocked_hm_read_stops_the_hm_part(scan_env, monkeypatch):
    from datetime import datetime
    scan_env.answer = lambda what: "403" if what[0] == "listing" and what[1] >= 2 else None
    scan_env.pages = 50
    report = {}
    rnp._real_scan_listings(report, datetime.now())
    assert report["hm_stopped"]["reason"] == "blocked" and report["hm_stopped"]["blocked_reads"] == 20
    assert report["listing"]["H&M"]["complete"] is False and report["listing"]["H&M"]["pages_read"] == 1