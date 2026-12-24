"""Local product list (owner 2026-12-15): site_categories, site_products, the 03:00 job's use of the list, the
app's category table rows and the per-row priorities."""
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import product_rules as pr  # noqa: E402
import site_categories as sc  # noqa: E402
import site_products as sp  # noqa: E402


# --- categories ------------------------------------------------------------------------------------------

def test_women_product_of_a_job_category_is_supported_with_the_old_key():
    c = sc.classify("M&S", "Saf Pamuklu Kısa Kollu T-shirt")
    assert c["department"] == sc.WOMEN and c["label"] == "T-Shirt" and c["supported"]
    assert sc.row_key(c["department"], "M&S", c["category"], c["supported"]) == "M&S/T-Shirt"


def test_kids_product_is_never_a_job_candidate():
    c = sc.classify("M&S", "Saf Pamuklu Çocuk T-shirt (2-8 Yaş)")
    assert c["department"] == sc.KIDS and c["category"] == "T-Shirt" and not c["supported"]
    assert sc.job_label("M&S", "Saf Pamuklu Çocuk T-shirt (2-8 Yaş)") is None
    assert sc.row_key(sc.KIDS, "M&S", "T-Shirt") == "Kids/M&S/T-Shirt"


@pytest.mark.parametrize("name, dep, cat", [
    ("Body Lace Balenli Straplez Dantelli Sütyen", sc.WOMEN, "Bra"),
    ("Baggy Barrel Regular Waist Jeans", sc.WOMEN, "Jeans"),
    ("Kalın Çerçeveli Polarize Güneş Gözlüğü", "Accessories", "Sunglasses"),
    ("Çanta Süsü", "Accessories", "Bag charm"),
    ("230 Tel Dokuma Mısır Pamuğu Nevresim Takımı", "Home", "Bedding set"),
    ("Pink Pepper Eau de Toilette 100 ml", "Beauty", "Perfume"),
    ("Deri Çizme", "Shoes", "Boots"),
    ("Saf Pamuklu Yumuşak Dokulu Yastık Kılıfı", "Home", "Pillowcase"),
])
def test_other_kinds_get_a_department_and_category(name, dep, cat):
    c = sc.classify("H&M", name)
    assert (c["department"], c["category"], c["supported"]) == (dep, cat, False)


def test_men_flag_and_unknown_names():
    assert sc.classify("H&M", "Wrinkle-resistant Bermuda Şort Relaxed Fit", men=True)["department"] == sc.MEN
    assert sc.classify("M&S", "Xyzzy")["category"] == sc.OTHER


# --- priorities ------------------------------------------------------------------------------------------

def test_new_rows_default_to_never_and_job_rows_to_medium(tmp_path):
    rules = pr.default_rules()
    assert pr.priority_of_key(rules, "M&S/T-Shirt") == "medium"
    assert pr.priority_of_key(rules, "Shoes/M&S/Boots") == "never"
    rules["priorities"] = {"Shoes/M&S/Boots": "urgent", "Kids/M&S/T-Shirt": "never", "M&S/T-Shirt": "medium",
                           "H&M/Pajama": "never"}
    saved, errs = pr.save_rules(rules, str(tmp_path / "r.json"))
    assert not errs
    assert saved["priorities"] == {"H&M/Pajama": "never", "Shoes/M&S/Boots": "urgent"}
    back = pr.load_rules(str(tmp_path / "r.json"))
    assert pr.priority_of_key(back, "Shoes/M&S/Boots") == "urgent"
    assert pr.priority_of(back, "H&M", "Pajama") == "never"


def test_categories_the_job_learned_start_at_never_and_old_keys_move(tmp_path):
    import json
    rules = pr.default_rules()
    assert pr.priority_of(rules, "M&S", "Shirt") == "never" and pr.priority_of(rules, "H&M", "Men Jeans") == "never"
    path = tmp_path / "r.json"
    path.write_text(json.dumps(dict(rules, priorities={
        "Women/M&S/Shirt": "medium", "Women/H&M/Swimwear & beachwear": "urgent", "Men/H&M/Shorts": "medium",
        "Kids/M&S/Shirt": "urgent"})), encoding="utf-8")
    back = pr.load_rules(str(path))
    assert back["priorities"] == {"M&S/Shirt": "medium", "H&M/Swimwear": "urgent", "H&M/Men Shorts": "medium",
                                  "Kids/M&S/Shirt": "urgent"}
    saved, errs = pr.save_rules(back, str(path))
    assert not errs and saved["priorities"]["M&S/Shirt"] == "medium"   # medium differs from the default never


def test_kids_are_told_by_the_page_address_too():
    url = "https://www.marksandspencer.com.tr/erkek-cocuk-kirmizi-pamuklu-ekose-desenli-gomlek-10000001971330/"
    c = sc.classify("M&S", "Pamuklu Ekose Desenli Gömlek", url=url)
    assert c["department"] == "Kids" and not c["supported"]
    adult = sc.classify("M&S", "Pamuklu Ekose Desenli Gömlek",
                        url="https://www.marksandspencer.com.tr/erkek-kirmizi-pamuklu-gomlek-1/")
    assert adult["department"] == "Women" and adult["label"] == "Shirt" and adult["supported"]
    assert sc.job_label("M&S", "Pamuklu Gömlek", url=url) is None


# --- table -----------------------------------------------------------------------------------------------

def _p(brand, name, sizes, offers, on_ozon=False, source=sp.MS_SOURCE, **kw):
    c = sc.classify(brand, name, kw.pop("type_id", None), men=kw.pop("men", False))
    return dict({"brand": brand, "name": name, "sizes": sizes, "offers": offers, "on_ozon": on_ozon,
                 "source": source}, **c, **kw)


def test_table_rows_counts_live_numbers_and_order():
    products = [_p("M&S", "Pamuklu T-shirt", 5, 3), _p("M&S", "Desenli T-shirt", 4, 0, on_ozon=True),
                _p("M&S", "Dantelli Sütyen", 6, 6), _p("M&S", "Çocuk T-shirt (2-8 Yaş)", 4, 4),
                _p("M&S", "Deri Çizme", 5, 2)]
    tshirt = sc.LABEL_TYPE["T-Shirt"]
    rows = sp.table_rows(products, {("M&S", tshirt): [100, 40], ("M&S", 93134): [7, 2], ("Other", 1): [3, 1]})
    by = {(r["department"], r["category"], r["brand"]): r for r in rows}
    t = by[("Women", "T-Shirt", "M&S")]
    assert (t["products"], t["offers"], t["offers_in_stock"], t["live"], t["live_in_stock"]) == (2, 9, 3, 100, 40)
    assert t["key"] == "M&S/T-Shirt" and t["supported"] and t["url"] == sp.MS_SOURCE
    assert by[("Kids", "T-Shirt", "M&S")]["live"] == 0            # live numbers only on the Women row
    assert by[("Women", "Bra", "M&S")]["key"] == "M&S/Bra" and by[("Women", "Bra", "M&S")]["supported"]
    assert by[("Shoes", "Boots", "M&S")]["key"] == "Shoes/M&S/Boots"
    assert by[("Women", "Swimwear", "M&S")]["live"] == 7          # on Ozon only (no product on the site)
    assert not any(r["brand"] == "Other" for r in rows)
    deps = [r["department"] for r in rows]
    assert deps.index("Kids") > deps.index("Women") and deps.index("Shoes") > deps.index("Kids")


def test_ms_candidates_leave_out_kids_unsupported_on_ozon_and_sold_out(monkeypatch):
    import ms_listing
    monkeypatch.setattr(ms_listing, "ozon_tokens", lambda ids: {"T1"})
    prods = [dict(_p("M&S", "Pamuklu T-shirt", 5, 3), url="u1", article="T0", sku="1", price_try=500),
             dict(_p("M&S", "Pamuklu T-shirt", 5, 3), url="u2", article="T1", sku="2", price_try=500),
             dict(_p("M&S", "Çocuk T-shirt (2-8 Yaş)", 4, 4), url="u3", article="T3", sku="3", price_try=1),
             dict(_p("M&S", "Deri Çizme", 4, 4), url="u4", article="T4", sku="4", price_try=1),
             dict(_p("M&S", "Pamuklu T-shirt", 5, 0), url="u5", article="T5", sku="5", price_try=1)]
    cands, skips = sp.ms_candidates(prods, ["x"])
    assert [c["url"] for c in cands] == ["u1"] and cands[0]["label"] == "T-Shirt" and cands[0]["offers"] == 3
    assert skips == {"already on Ozon": 1, "Kids product": 1, "not a category the job adds": 1,
                     "no size in stock": 1}
    assert prods[1]["on_ozon"] and not prods[0]["on_ozon"]


# --- freshness and the job -------------------------------------------------------------------------------

def _save_list(tmp_path, built, complete=True):
    data = {"built_at": built.isoformat(timespec="seconds"), "products": [], "table": [],
            "sources": {sp.MS_SOURCE: {"complete": complete}, sp.HM_BASE + sp.HM_WOMEN_ALL: {"complete": True}}}
    (tmp_path / sp.LIST_FILE).write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / sp.HM_PAGES_FILE).write_text(json.dumps({"total": 2, "pages": {"1": [{"a": 1}], "2": []}}),
                                             encoding="utf-8")


def test_fresh_list_and_job_pages(tmp_path):
    now = datetime(2026, 12, 16, 3, 0)
    _save_list(tmp_path, now - timedelta(hours=3))
    assert sp.listing_is_fresh(str(tmp_path), now=now)
    pages, built = sp.pages_for_job(str(tmp_path), now=now)
    assert pages == {(sp.HM_WOMEN_ALL, 1): ([{"a": 1}], 2), (sp.HM_WOMEN_ALL, 2): ([], 2)}
    assert not sp.listing_is_fresh(str(tmp_path), now=now + timedelta(hours=30))
    _save_list(tmp_path, now - timedelta(hours=3), complete=False)
    assert not sp.listing_is_fresh(str(tmp_path), now=now)
    assert not sp.listing_is_fresh(str(tmp_path / "missing"), now=now)


def test_job_uses_the_fresh_list_without_reading_the_sites(monkeypatch):
    import run_new_products as rnp
    monkeypatch.setattr(rnp, "day_has_room", lambda *a: True)
    monkeypatch.setattr(sp, "listing_is_fresh", lambda *a, **k: True)
    monkeypatch.setattr(sp, "pages_for_job", lambda *a, **k: ({(sp.HM_WOMEN_ALL, 1): ([], 1)}, "2026-12-16T00:15"))
    monkeypatch.setattr(pr, "load_listing", lambda *a: {"M&S": {"read_at": "x", "candidates": [{}, {}]},
                                                        "H&M": {"read_at": "y", "candidates": [{}]}})

    def boom(*a, **k):
        raise AssertionError("the sites must not be read")
    monkeypatch.setattr(rnp, "ozon_offer_ids_incl_archived", boom)
    report = {}
    brands = rnp._real_scan_listings(report, datetime.now())
    assert brands == ["H&M", "M&S"]
    assert report["listing"]["M&S"]["candidates"] == 2 and report["listing_source"].startswith("product list")
    assert rnp._HM_PAGES == {(sp.HM_WOMEN_ALL, 1): ([], 1)}
    rnp._HM_PAGES.clear()


# --- app rows --------------------------------------------------------------------------------------------

def test_category_table_rows_add_missing_job_rows():
    import importlib.util
    spec = importlib.util.spec_from_file_location("planner_ui_sp", os.path.join(ROOT, "planner_ui.pyw"))
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)
    rows = ui.category_table_rows([{"key": "Women/M&S/Bra", "department": "Women", "category": "Bra",
                                    "brand": "M&S", "offers": 1200, "url": "https://www.marksandspencer.com.tr/x"}])
    keys = [r["key"] for r in rows]
    assert keys[0] == "Women/M&S/Bra" and "M&S/T-Shirt" in keys and "H&M/Pajama" in keys
    assert ui.category_cell_text(rows[0], "offers") == "1,200"
    assert ui.category_cell_text(rows[0], "url") == "marksandspencer.com.tr/x"
    assert ui.category_table_rows(None) and ui.category_table_rows("junk")


def test_filter_and_sort_category_rows():
    import importlib.util
    spec = importlib.util.spec_from_file_location("planner_ui_fs", os.path.join(ROOT, "planner_ui.pyw"))
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)
    rows = {"M&S/T-Shirt": {"department": "Women", "category": "T-Shirt", "brand": "M&S", "supported": True,
                            "offers_in_stock": 50, "examples": ["Pamuklu T-shirt"]},
            "Women/M&S/Bra": {"department": "Women", "category": "Bra", "brand": "M&S", "offers_in_stock": 900,
                              "examples": ["Dantelli Sütyen"]},
            "Kids/M&S/T-Shirt": {"department": "Kids", "category": "T-Shirt", "brand": "M&S", "offers_in_stock": 7},
            "Shoes/H&M/Boots": {"department": "Shoes", "category": "Boots", "brand": "H&M", "offers_in_stock": 300}}
    lv = {"M&S/T-Shirt": "urgent", "Women/M&S/Bra": "never", "Kids/M&S/T-Shirt": "never",
          "Shoes/H&M/Boots": "medium"}
    f = ui.filter_sort_category_rows
    assert f(rows, lv) == list(rows)
    assert f(rows, lv, dep="Kids") == ["Kids/M&S/T-Shirt"]
    assert f(rows, lv, brand="H&M") == ["Shoes/H&M/Boots"]
    assert f(rows, lv, prio="never") == ["Women/M&S/Bra", "Kids/M&S/T-Shirt"]
    assert f(rows, lv, addable=True) == ["M&S/T-Shirt"]
    assert f(rows, lv, text="sütyen") == ["Women/M&S/Bra"]
    assert f(rows, lv, sort_col="offers_in_stock", reverse=True)[0] == "Women/M&S/Bra"
    assert f(rows, lv, sort_col="category") [0] == "Shoes/H&M/Boots"
    assert f(rows, lv, sort_col="priority")[0] == "M&S/T-Shirt"
    assert f(None, {}) == []


# --- task #474: the list always saves what it read --------------------------------------------------------

def _fake_build(monkeypatch, tmp_path, read_hm):
    import ozon_client
    monkeypatch.setattr(ozon_client, "call", lambda *a, **k: {})
    monkeypatch.setattr(sp, "ozon_ids", lambda call, vis: ["MS-T1-BLACK-40"] if vis == "ALL" else [])
    monkeypatch.setattr(sp, "read_ms", lambda log: ([{"url": "u1", "name": "Pijama"}],
                                                     {"pages_read": 1, "total_pages": 1, "complete": True,
                                                      "stopped": None}))
    monkeypatch.setattr(sp, "ms_products", lambda cards: [{"brand": "M&S", "key": "u1", "url": "u1"}])
    monkeypatch.setattr(sp, "ms_candidates", lambda *a, **k: ([{"url": "u1"}], {}))
    monkeypatch.setattr(sp, "read_hm", read_hm)
    monkeypatch.setattr(sp, "hm_products", lambda hits: [{"brand": "H&M", "key": a, "women_all": True}
                                                         for a in hits])
    monkeypatch.setattr(sp, "hm_candidates", lambda hm, ids: ([{"article": p["key"]} for p in hm], {}))
    monkeypatch.setattr(sp, "ozon_live_by_type", lambda *a: {})
    monkeypatch.setattr(sp, "table_rows", lambda products, lbt: [{"n": len(products)}])
    monkeypatch.setattr(sp, "colour_check", lambda products: {})
    monkeypatch.setattr(sp, "_sync_product_db", lambda *a, **k: None)
    old = {"M&S": {"read_at": "2026-12-23T00:10:00", "candidates": []},
           "H&M": {"read_at": "2026-12-23T00:10:00", "complete": True, "candidates": [{"article": "old"}]}}
    with open(tmp_path / pr.LISTING_FILE, "w", encoding="utf-8") as f:
        json.dump(old, f)


def test_a_failing_hm_read_still_saves_a_fresh_ms_entry_and_keeps_the_old_hm_one(monkeypatch, tmp_path):
    seen = {}

    def read_hm(log, **kw):
        seen["ms_saved_before_hm"] = pr.load_listing(str(tmp_path))["M&S"]["read_at"]
        raise RuntimeError("H&M Chrome hung")
    _fake_build(monkeypatch, tmp_path, read_hm)
    started = datetime.now().replace(microsecond=0)
    summary = sp.build(str(tmp_path), log=lambda m="": None)
    listing = pr.load_listing(str(tmp_path))
    assert datetime.fromisoformat(listing["M&S"]["read_at"]) >= started
    assert seen["ms_saved_before_hm"] == listing["M&S"]["read_at"]   # saved as soon as M&S was read
    assert listing["H&M"]["read_at"] == "2026-12-23T00:10:00"
    assert (tmp_path / sp.LIST_FILE).exists()
    assert summary["M&S"] == (1, 1) and summary["H&M"] is None
    assert sp.done_line(summary).startswith("Done. Product list ")


def test_an_hm_read_past_its_time_limit_writes_a_partial_hm_entry(monkeypatch, tmp_path):
    def read_hm(log, deadline=None, max_minutes=None, clock=None):
        assert deadline is not None and max_minutes == 70
        src = {"brand": "H&M", "pages_read": 117, "total_pages": 277, "products": 4000, "complete": False,
               "stopped": "time limit (70 min)"}
        return ({"1234567001": ({}, [sp.HM_WOMEN_ALL])}, {sp.HM_WOMEN_ALL: {1: [{}]}}, {sp.HM_WOMEN_ALL: 277},
                {sp.HM_BASE + sp.HM_WOMEN_ALL: src})
    _fake_build(monkeypatch, tmp_path, read_hm)
    summary = sp.build(str(tmp_path), log=lambda m="": None, max_minutes=70)
    hm = pr.load_listing(str(tmp_path))["H&M"]
    assert hm["stopped"].startswith("time limit") and hm["complete"] is False and hm["pages_read"] == 117
    assert hm["read_at"] != "2026-12-23T00:10:00"
    assert summary["H&M"] == (1, 1) and (tmp_path / sp.LIST_FILE).exists()


class _FakeHM:
    def __init__(self, script, clock=None):
        self.script, self.calls, self.fresh, self.clock = script, [], 0, clock

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def listing(self, path, page):
        self.calls.append((path, page))
        if self.clock is not None:
            self.clock[0] += 60
        out = self.script(path, page, len(self.calls))
        if isinstance(out, Exception):
            raise out
        return out

    def fresh_session(self, log=print):
        self.fresh += 1
        return {"status": 200, "title": "", "blocked": False}


def _patch_hm(monkeypatch, fake):
    import hm_site
    monkeypatch.setattr(hm_site, "HMBrowser", lambda **kw: fake)


def test_read_hm_stops_at_the_deadline_and_marks_the_later_sources(monkeypatch):
    clock = [0.0]
    fake = _FakeHM(lambda path, page, n: ([{"articleCode": f"{path}-{page}"}], 10), clock)
    _patch_hm(monkeypatch, fake)
    lines = []
    hits, pages, total, sources = sp.read_hm(lines.append, paths=sp.SOURCES_HM[:3], deadline=300,
                                             max_minutes=5, clock=lambda: clock[0])
    assert len(fake.calls) == 5 and len(hits) == 5
    first = sources[sp.HM_BASE + sp.SOURCES_HM[0]]
    assert first["pages_read"] == 5 and first["complete"] is False and first["stopped"] == "time limit (5 min)"
    for path in sp.SOURCES_HM[1:3]:
        assert sources[sp.HM_BASE + path]["stopped"] == "time limit (5 min)"
    assert any("stopping the listing read" in line for line in lines)
    assert pages[sp.HM_WOMEN_ALL] and total[sp.HM_WOMEN_ALL] == 10


def test_read_hm_retries_a_stuck_page_once_after_a_fresh_session(monkeypatch):
    import hm_site

    def script(path, page, n):
        if page == 2 and n == 2:
            return hm_site.HMError(f"{path}?page=2: {{'status': 0, 'error': 'Error: AbortError'}}")
        return ([{"articleCode": f"a{page}"}], 3)
    fake = _FakeHM(script)
    _patch_hm(monkeypatch, fake)
    hits, _, _, sources = sp.read_hm(lambda m="": None, paths=[sp.HM_WOMEN_ALL])
    assert fake.fresh == 1 and fake.calls == [(sp.HM_WOMEN_ALL, 1), (sp.HM_WOMEN_ALL, 2), (sp.HM_WOMEN_ALL, 2),
                                              (sp.HM_WOMEN_ALL, 3)]
    assert set(hits) == {"a1", "a2", "a3"} and sources[sp.HM_BASE + sp.HM_WOMEN_ALL]["complete"] is True


def test_read_hm_never_retries_a_blocked_page_and_retries_a_stuck_page_only_once(monkeypatch):
    import hm_site

    def script(path, page, n):
        if page == 2:
            return hm_site.HMError(f"{path}?page=2: {{'status': 0, 'error': 'x'}}")
        if page == 3:
            return hm_site.HMBlocked(f"{path}?page=3: {{'status': 403}}", 403)
        return ([{"articleCode": f"a{page}"}], 4)
    fake = _FakeHM(script)
    _patch_hm(monkeypatch, fake)
    sp.read_hm(lambda m="": None, paths=[sp.HM_WOMEN_ALL])
    assert fake.fresh == 1
    assert [c[1] for c in fake.calls] == [1, 2, 2, 3, 4]


def test_main_passes_max_minutes(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(sp, "build", lambda repo, max_minutes=None: seen.setdefault("m", max_minutes) and {
        "M&S": (1, 0), "H&M": (1, 0), "errors": [], "rows": 1})
    monkeypatch.chdir(tmp_path)
    assert sp.main(["--repo", str(tmp_path), "--max-minutes", "42"]) == 0
    assert seen["m"] == 42
