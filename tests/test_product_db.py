"""Product database (task #436): product_db.py, its hook in site_products.py and the `product-db` health check.
Synthetic lists, a tmp database (conftest points product_db.DB_PATH at tmp_path), no network."""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import health_product_db_check as hc  # noqa: E402
import product_db as pdb  # noqa: E402
import site_products as sp  # noqa: E402

NOW = datetime(2026, 12, 20, 1, 0)
BUILT = "2026-12-20T00:10:00"
HM_SRC = [sp.HM_BASE + p for p in sp.SOURCES_HM]


def ms(sku, article="T41001234", name="Pamuklu T-shirt", supported=True, on_ozon=False, **kw):
    e = {"brand": "M&S", "key": f"https://ms/{sku}/", "article": article, "sku": sku, "url": f"https://ms/{sku}/",
         "name": name, "department": "Women", "category": "T-Shirt", "ozon_type": "T-Shirt",
         "ozon_type_id": 93244, "label": "T-Shirt" if supported else None, "supported": supported, "sizes": 5,
         "offers": 3, "price_try": 499.95, "source": sp.MS_SOURCE, "on_ozon": on_ozon}
    e.update(kw)
    return e


def hm(article, supported=True, on_ozon=False, **kw):
    e = {"brand": "H&M", "key": article, "article": article, "sku": None,
         "url": f"https://www2.hm.com/tr_tr/productpage.{article}.html", "name": "Elbise", "department": "Women",
         "category": "Dress", "ozon_type": "Dress", "ozon_type_id": 93182, "label": "Dress", "supported": supported,
         "sizes": 4, "offers": 2, "price_try": 899.0, "source": HM_SRC[0], "on_ozon": on_ozon}
    e.update(kw)
    return e


def doc(products, built=BUILT, ms_complete=True, hm_complete=True, hm_incomplete_sources=0, stopped=None):
    sources = {sp.MS_SOURCE: {"brand": "M&S", "complete": ms_complete, "stopped": stopped}}
    for i, u in enumerate(HM_SRC):
        sources[u] = {"brand": "H&M", "complete": hm_complete and i >= hm_incomplete_sources, "stopped": None}
    return {"version": 1, "built_at": built, "sources": sources, "products": products}


def base_products():
    return [ms("1001"), ms("1002"), ms("1003", article="T41009999"), ms("1004", article="T41008888"),
            hm("1234567001"), hm("1234567002"), hm("1234568001"), hm("1234569001")]


def sync(d, now=NOW, **kw):
    result, err = pdb.sync_from_site_products(d, now, **kw)
    assert err is None, err
    return result


def row(brand, key):
    got = [r for r in pdb.rows(brand=brand) if r["product_key"] == key]
    return got[0] if got else None


# --- import, keys ---------------------------------------------------------------------------------------

def test_import_one_row_per_list_entry_and_every_status_known():
    r = sync(doc(base_products()))
    assert r["saved"] and r["source_built_at"] == BUILT
    assert (r["brands"]["M&S"]["rows"], r["brands"]["M&S"]["new"]) == (4, 4)
    assert (r["brands"]["H&M"]["rows"], r["brands"]["H&M"]["new"]) == (4, 4)
    assert pdb.counts() == {"M&S": {"needs_details": 4}, "H&M": {"needs_details": 4}}
    same_code = pdb.rows(brand="M&S", code="T41001234")          # two colour pages of one T-code = two rows
    assert sorted(x["product_key"] for x in same_code) == ["1001", "1002"]
    x = row("M&S", "1001")
    assert (x["first_seen"], x["last_seen"], x["gone_at"], x["details_read_at"]) == (BUILT, BUILT, None, None)
    assert (x["price_try"], x["sizes"], x["offers_in_stock"], x["supported"], x["on_ozon"]) == (499.95, 5, 3, 1, 0)
    assert x["ozon_type_id"] == 93244 and x["ozon_category_id"] == 200000933
    # task #439: the category status comes from the name at the sync; sizes wait for the product page
    assert x["category_map_status"] == "ok" and x["size_map_status"] is None and x["colour_map_status"] is None
    assert row("H&M", "1234567001")["code"] == "1234567001"
    assert all(x["status"] in pdb.STATUSES for x in pdb.rows())
    m = pdb.meta()
    assert m["last_sync_at"] == NOW.isoformat() and m["source_built_at"] == BUILT
    assert m["counts"]["M&S"] == {"needs_details": 4}
    assert pdb.summary_line(r) == ("Product database: M&S 4 products (+4 new, -0 gone), H&M 4 products (+4, -0); "
                                   "saved product_db.sqlite")


def test_key_and_code_rules():
    assert pdb.product_code(ms("9", article="T51R16544")) == "9"          # not a T-code -> the page SKU
    assert pdb.product_code(ms("9", article="013")) == "9"
    assert pdb.product_code(ms("9", article="T59008765c")) == "9"
    assert pdb.product_code(ms("9", article="T41004007J")) == "T41004007J"
    no_sku = dict(ms("9", article="013"), sku=None)
    assert pdb.product_key(no_sku) == pdb.product_code(no_sku) == "https://ms/9/"
    assert pdb.product_key(hm("1234567001")) == "1234567001"
    assert pdb.entry_record({"brand": "Other", "sku": "1"}) is None
    assert pdb.entry_record({"brand": "M&S"}) is None and pdb.entry_record("junk") is None
    r = sync(doc(base_products() + [{"brand": "Other", "sku": "1"}, {"brand": "M&S"}, ms("1001", name="Again")]))
    assert any("2 list entries skipped" in n for n in r["notes"])
    assert any("already in the list" in n for n in r["notes"])
    assert r["brands"]["M&S"]["rows"] == 4 and row("M&S", "1001")["name"] == "Again"
    assert pdb.ozon_category_id(None) is None and pdb.ozon_category_id(1) is None   # unknown type: never guessed


# --- idempotence, gone, seen again ------------------------------------------------------------------------

def test_second_import_changes_nothing_but_the_sync_time():
    sync(doc(base_products()))
    before = pdb.rows(order="code")
    later = NOW + timedelta(hours=1)
    r = sync(doc(base_products()), now=later)
    for b in pdb.BRANDS:
        assert (r["brands"][b]["rows"], r["brands"][b]["new"], r["brands"][b]["gone"],
                r["brands"][b]["reopened"], r["brands"][b]["changed"]) == (4, 0, 0, 0, 0)
    assert pdb.rows(order="code") == before                     # first_seen, updated_at ... all the same
    assert pdb.meta()["last_sync_at"] == later.isoformat()
    assert pdb.summary_line(r).startswith("Product database: M&S 4 products (+0 new, -0 gone), H&M 4 products (+0, -0)")


def test_missing_from_a_complete_read_is_gone_and_seen_again_reopens():
    sync(doc(base_products()))
    day2 = "2026-12-21T00:10:00"
    r = sync(doc([p for p in base_products() if p.get("sku") != "1004"], built=day2), now=NOW + timedelta(days=1))
    assert r["brands"]["M&S"]["gone"] == 1 and r["brands"]["M&S"]["on_site"] == 3 and r["brands"]["M&S"]["rows"] == 4
    assert r["brands"]["H&M"]["gone"] == 0
    x = row("M&S", "1004")
    assert (x["gone_at"], x["status"], x["last_seen"], x["first_seen"]) == (day2, "gone", BUILT, BUILT)
    assert row("M&S", "1001")["last_seen"] == day2 and row("M&S", "1001")["first_seen"] == BUILT
    assert "M&S 3 products (+0 new, -1 gone)" in pdb.summary_line(r)
    again = sync(doc([p for p in base_products() if p.get("sku") != "1004"], built=day2), now=NOW + timedelta(days=1))
    assert again["brands"]["M&S"]["gone"] == 0 and row("M&S", "1004")["gone_at"] == day2   # not marked twice
    day3 = "2026-12-22T00:10:00"
    r = sync(doc(base_products(), built=day3), now=NOW + timedelta(days=2))
    x = row("M&S", "1004")
    assert r["brands"]["M&S"]["reopened"] == 1 and r["brands"]["M&S"]["new"] == 0
    assert (x["gone_at"], x["status"], x["first_seen"], x["last_seen"]) == (None, "needs_details", BUILT, day3)


@pytest.mark.parametrize("kw", [{"ms_complete": False}, {"stopped": "page 12 unreadable"}])
def test_incomplete_or_stopped_read_marks_nothing_gone(kw):
    sync(doc(base_products()))
    r = sync(doc([p for p in base_products() if p.get("sku") != "1004"], built="2026-12-21T00:10:00", **kw))
    assert r["brands"]["M&S"]["gone"] == 0 and not r["brands"]["M&S"]["complete"]
    assert row("M&S", "1004")["gone_at"] is None and row("M&S", "1004")["status"] == "needs_details"


def test_hm_needs_all_its_sources_complete():
    sync(doc(base_products()))
    less = [p for p in base_products() if p.get("article") != "1234569001"]
    r = sync(doc(less, built="2026-12-21T00:10:00", hm_incomplete_sources=1))
    assert r["brands"]["H&M"]["gone"] == 0 and row("H&M", "1234569001")["gone_at"] is None
    no_sources = doc(less, built="2026-12-21T00:10:00")
    no_sources["sources"] = {sp.MS_SOURCE: {"brand": "M&S", "complete": True}}
    assert sync(no_sources)["brands"]["H&M"]["gone"] == 0
    r = sync(doc(less, built="2026-12-21T00:10:00"))
    assert r["brands"]["H&M"]["gone"] == 1 and row("H&M", "1234569001")["status"] == "gone"


def test_brands_argument_leaves_the_other_brand_alone():
    sync(doc(base_products()))
    before = pdb.rows(brand="H&M", order="code")
    only_ms = [p for p in base_products() if p["brand"] == "M&S" and p["sku"] != "1004"]
    r = sync(doc(only_ms + [hm("1234567001")], built="2026-12-21T00:10:00"), brands=["M&S"])
    assert list(r["brands"]) == ["M&S"] and r["brands"]["M&S"]["gone"] == 1
    assert pdb.rows(brand="H&M", order="code") == before
    assert "H&M not synced" in pdb.summary_line(r)


def test_a_read_that_would_drop_over_40_percent_marks_nothing_gone():
    sync(doc(base_products()))
    r = sync(doc([p for p in base_products() if p.get("sku") in (None, "1001", "1002")],
                 built="2026-12-21T00:10:00"))
    assert r["brands"]["M&S"]["gone"] == 0
    assert any(n.startswith("M&S: 2 of 4 products missing from the list - not marked gone") for n in r["notes"])
    assert not [x for x in pdb.rows(brand="M&S") if x["gone_at"]]


def test_recount_sync_keeps_last_seen_and_gone_but_follows_on_ozon():
    sync(doc(base_products()))
    products = [p for p in base_products() if p.get("sku") != "1004"]
    products[0] = ms("1001", on_ozon=True)
    products[1] = ms("1002", supported=False)
    r = sync(doc(products, built="2026-12-21T00:10:00"), mark_seen=False)
    assert r["brands"]["M&S"]["gone"] == 0
    assert row("M&S", "1004")["gone_at"] is None and row("M&S", "1003")["last_seen"] == BUILT
    assert (row("M&S", "1001")["status"], row("M&S", "1001")["on_ozon"]) == ("on_ozon", 1)
    assert row("M&S", "1002")["status_reason"] == "not a category the job adds"
    keep = ms("1003", article="T41009999")
    del keep["on_ozon"]                                         # an entry that doesn't say keeps the stored value
    sync(doc([ms("1001", on_ozon=None), keep]), mark_seen=False)
    assert row("M&S", "1001")["on_ozon"] == 1


# --- status ----------------------------------------------------------------------------------------------

def test_compute_status_rules():
    now = datetime(2026, 12, 20, 12, 0)
    base = {"on_ozon": 0, "gone_at": None, "supported": 1, "label": "T-Shirt", "department": "Women",
            "details_read_at": None, "category_map_status": None, "size_map_status": None}
    cs = lambda **kw: pdb.compute_status(dict(base, **kw), now)   # noqa: E731
    assert cs(on_ozon=1, gone_at="2026-12-01T00:00:00", supported=0)[0] == "on_ozon"     # on Ozon wins
    assert cs(gone_at="2026-12-01T00:00:00", supported=0)[0] == "gone"
    assert cs(supported=0, department="Kids") == ("not_supported", "Kids product")
    assert cs(supported=0, label=None) == ("not_supported", "not a category the job adds")
    assert cs() == ("needs_details", "details not read yet")
    assert cs(details_read_at="junk")[0] == "needs_details"
    assert cs(details_read_at="2026-12-05T11:00:00") == ("needs_details", "details older than 14 days")
    fresh = "2026-12-06T12:00:00"                                # exactly 14 days is still fresh
    # task #439: ready needs the category, the colour and a size (ok or partial) mapped
    assert cs(details_read_at=fresh) == ("needs_mapping", "mapping not worked out yet")
    assert cs(details_read_at=fresh, category_map_status="ok")[0] == "needs_mapping"
    assert cs(details_read_at=fresh, category_map_status="ok", size_map_status="ok")[0] == "needs_mapping"
    mapped = dict(details_read_at=fresh, category_map_status="ok", size_map_status="ok", colour_map_status="ok")
    assert cs(**mapped) == ("ready", "")
    assert cs(**dict(mapped, size_map_status="partial")) == ("ready", "")
    for junk in (None, 5, "x", [], {}):
        assert pdb.compute_status(junk, "not a time")[0] in pdb.STATUSES


def test_stored_status_follows_later_columns_and_due_for_details_order():
    products = base_products() + [ms("1005", supported=False), ms("1006", on_ozon=True)]
    sync(doc(products))
    conn = pdb.connect()
    conn.execute("UPDATE products SET details_read_at='2026-12-19T10:00:00', category_map_status='ok', "
                 "size_map_status='ok', colour_map_status='ok' WHERE product_key='1001'")
    conn.execute("UPDATE products SET details_read_at='2026-12-19T10:00:00' WHERE product_key='1002'")
    conn.execute("UPDATE products SET details_read_at='2026-11-01T10:00:00' WHERE product_key='1003'")
    conn.execute("UPDATE products SET first_seen='2026-12-01T00:00:00' WHERE product_key='1234568001'")
    conn.close()
    sync(doc(products))
    assert {k: row("M&S", k)["status"] for k in ("1001", "1002", "1003", "1005", "1006")} == {
        "1001": "ready", "1002": "needs_mapping", "1003": "needs_details", "1005": "not_supported",
        "1006": "on_ozon"}
    due = pdb.due_for_details(now=NOW)
    keys = [x["product_key"] for x in due]
    assert keys[0] == "1234568001" and keys[-1] == "1003"       # never read (oldest first), then the oldest read
    assert set(keys) == {"1003", "1004", "1234567001", "1234567002", "1234568001", "1234569001"}
    assert [x["product_key"] for x in pdb.due_for_details(brand="M&S", now=NOW, limit=1)] == ["1004"]
    assert [x["product_key"] for x in pdb.rows(status="ready")] == ["1001"]
    assert [x["product_key"] for x in pdb.rows(search="1234568")] == ["1234568001"]
    assert len(pdb.rows(brand="H&M", limit=2, offset=1, order="code")) == 2


# --- WAL, schema, robustness ------------------------------------------------------------------------------

def test_reader_works_while_a_write_transaction_is_open():
    sync(doc(base_products()))
    writer = pdb.connect()
    try:
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE products SET status='gone'")
        assert pdb.counts() == {"M&S": {"needs_details": 4}, "H&M": {"needs_details": 4}}   # not blocked
        assert len(pdb.rows()) == 8 and pdb.meta()["source_built_at"] == BUILT
        writer.execute("ROLLBACK")
    finally:
        writer.close()


def test_schema_version_and_newer_database_refused():
    sync(doc(base_products()))
    conn = pdb.connect()
    assert pdb.schema_version(conn) == pdb.SCHEMA_VERSION and pdb.migrate(conn) is None
    conn.execute("UPDATE schema_version SET version = ?", (pdb.SCHEMA_VERSION + 1,))
    conn.close()
    result, err = pdb.sync_from_site_products(doc(base_products() + [ms("1999")]), NOW)
    assert "written by newer code" in err and not result["saved"]
    assert len(pdb.rows(brand="M&S")) == 4


def test_helpers_never_raise_on_a_missing_or_broken_database(tmp_path):
    assert not os.path.exists(pdb.db_path())
    assert pdb.counts() == {} and pdb.meta() == {} and pdb.rows() == [] and pdb.due_for_details() == []
    assert not os.path.exists(pdb.db_path())                    # a reader never creates the file
    bad = tmp_path / "bad.sqlite"
    bad.write_text("this is not a database, " * 50, encoding="utf-8")
    assert pdb.counts(str(bad)) == {} and pdb.rows(path=str(bad)) == [] and pdb.meta(str(bad)) == {}
    result, err = pdb.sync_from_site_products(doc(base_products()), NOW, path=str(bad))
    assert err and not result["saved"]
    for junk in (None, [], {"products": "x"}, "text"):
        result, err = pdb.sync_from_site_products(junk, NOW)
        assert err and result["brands"] == {}
    assert pdb.summary_line(None).startswith("Product database:")
    assert pdb.rows(limit="x") == []


def test_dry_run_writes_nothing():
    r = sync(doc(base_products()), dry_run=True)
    assert not r["saved"] and r["brands"]["M&S"]["new"] == 4 and not os.path.exists(pdb.db_path())
    assert pdb.summary_line(r).endswith("; dry run, nothing saved")
    sync(doc(base_products()))
    before, meta = pdb.rows(order="code"), pdb.meta()
    r = sync(doc(base_products()[:3] + [ms("1999")], built="2026-12-21T00:10:00"), dry_run=True)
    assert r["brands"]["M&S"]["new"] == 1 and r["brands"]["M&S"]["gone"] == 1
    assert pdb.rows(order="code") == before and pdb.meta() == meta


# --- CLI -------------------------------------------------------------------------------------------------

def test_cli_import_summary_and_dry_run(tmp_path, capsys):
    assert pdb.main(["--repo", str(tmp_path)]) == 1
    assert capsys.readouterr().out.strip() == "Product database not updated: site_products.json missing or unreadable"
    assert pdb.main(["--summary"]) == 1 and "missing" in capsys.readouterr().out
    (tmp_path / "site_products.json").write_text(json.dumps(doc(base_products())), encoding="utf-8")
    assert pdb.main(["--repo", str(tmp_path), "--dry-run"]) == 0
    assert capsys.readouterr().out.strip().endswith("dry run, nothing saved") and not os.path.exists(pdb.db_path())
    assert pdb.main(["--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1] == ("Product database: M&S 4 products (+4 new, -0 gone), H&M 4 products (+4, -0); "
                       "saved product_db.sqlite")
    assert out[1].startswith("M&S: 4 rows, 4 new, 0 gone, 0 seen again, source read complete: yes")
    other = tmp_path / "other.sqlite"
    assert pdb.main(["--repo", str(tmp_path), "--db", str(other)]) == 0 and other.is_file()
    capsys.readouterr()
    assert pdb.main(["--summary"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[0].startswith("Last sync ") and out[0].endswith(f"(list built {BUILT})")
    assert out[1] == ("M&S: 4 products - on_ozon 0, ready 0, needs_details 4, needs_mapping 0, not_supported 0, "
                      "gone 0")
    assert out[2].startswith("H&M: 4 products - ")


def test_module_imports_only_the_stdlib():
    import subprocess
    code = ("import sys; import product_db; "
            "bad = [m for m in ('ozon_mapping', 'ozon_client', 'pandas', 'playwright', 'tkinter', 'site_products', "
            "'requests') if m in sys.modules]; print(bad)")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr


# --- the site_products hook -------------------------------------------------------------------------------

def _fake_sites(monkeypatch, hm_fails=False):
    import ozon_client
    import product_rules as pr
    monkeypatch.setattr(ozon_client, "call", lambda path, payload=None, **k: {"result": {"items": [], "last_id": ""}})
    cards = [{"url": f"https://www.marksandspencer.com.tr/kadin-tshirt-{i}/", "article": f"T4100{i}", "sku": str(i),
              "name": "Saf Pamuklu Kısa Kollu T-shirt", "sizes": ["S", "M"], "offers": 2, "price": 500.0}
             for i in (1001, 1002, 1003)]
    monkeypatch.setattr(sp, "read_ms", lambda log=None: (cards, {"pages_read": 1, "total_pages": 1,
                                                                   "complete": True, "stopped": None}))

    def read_hm(log=None, paths=None, **kw):
        if hm_fails:
            raise RuntimeError("H&M Chrome did not start")
        return ({"1234567001": 1}, {}, {},
                {u: {"brand": "H&M", "pages_read": 1, "total_pages": 1, "products": 1, "complete": True,
                     "stopped": None} for u in HM_SRC})
    monkeypatch.setattr(sp, "read_hm", read_hm)
    monkeypatch.setattr(sp, "hm_products", lambda hits: [dict(hm(a), women_all=True, men_all=False) for a in hits])
    monkeypatch.setattr(sp, "hm_candidates", lambda products, ids: ([], {}))
    monkeypatch.setattr(sp, "ozon_live_by_type", lambda call, ids: {})
    monkeypatch.setattr(pr, "save_listing", lambda *a, **k: None)


def test_build_syncs_the_database_and_logs_the_line(monkeypatch, tmp_path):
    _fake_sites(monkeypatch)
    lines = []
    summary = sp.build(str(tmp_path), log=lines.append)
    assert summary["M&S"] == (3, 3) and summary["H&M"] == (1, 0) and summary["errors"] == []
    assert lines[-1] == ("Product database: M&S 3 products (+3 new, -0 gone), H&M 1 products (+1, -0); "
                         "saved product_db.sqlite")
    assert pdb.counts() == {"M&S": {"needs_details": 3}, "H&M": {"needs_details": 1}}
    assert os.path.isfile(pdb.DB_PATH) and Path(pdb.db_path(str(ROOT))).parent != ROOT   # never the live file
    x = row("M&S", "1001")
    assert x["code"] == "T41001001" and x["label"] == "T-Shirt" and x["supported"] == 1


def test_build_syncs_only_the_brands_it_read(monkeypatch, tmp_path):
    _fake_sites(monkeypatch)
    sp.build(str(tmp_path), log=lambda m: None)
    before = pdb.rows(brand="H&M")
    _fake_sites(monkeypatch, hm_fails=True)
    lines = []
    summary = sp.build(str(tmp_path), log=lines.append)
    assert summary["H&M"] is None
    assert lines[-1].startswith("Product database: M&S 3 products (+0 new, -0 gone), H&M not synced")
    assert pdb.rows(brand="H&M") == before


def test_database_failure_never_changes_the_job(monkeypatch, tmp_path, capsys):
    _fake_sites(monkeypatch)
    good_lines = []
    good = sp.build(str(tmp_path), log=good_lines.append)

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(pdb, "sync_from_site_products", boom)
    lines = []
    summary = sp.build(str(tmp_path), log=lines.append)
    assert summary == good and sp.done_line(summary) == sp.done_line(good)
    warnings = [x for x in lines if "product database" in x.lower()]
    assert warnings == ["WARNING: product database not updated: OperationalError: database is locked"]
    assert lines[:-1] == good_lines[:-1]

    monkeypatch.setattr(pdb, "sync_from_site_products", lambda *a, **k: ({}, "schema not updated"))
    lines = []
    assert sp.build(str(tmp_path), log=lines.append) == good
    assert lines[-1] == "WARNING: product database not updated: RuntimeError: schema not updated"

    monkeypatch.setattr(pdb, "sync_from_site_products", boom)
    monkeypatch.chdir(tmp_path)
    assert sp.main(["--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1].startswith("Done. Product list ") and "M&S 3 products (3 candidates), H&M 1 products" in out[-1]
    assert sum("WARNING: product database not updated" in x for x in out) == 1


def test_recount_refreshes_on_ozon_without_touching_last_seen(monkeypatch, tmp_path):
    import ms_listing
    import product_rules as pr
    _fake_sites(monkeypatch)
    sp.build(str(tmp_path), log=lambda m: None)
    seen = row("M&S", "1001")["last_seen"]
    monkeypatch.setattr(pr, "load_listing", lambda *a: {"M&S": {"candidates": []}})
    monkeypatch.setattr(ms_listing, "ozon_tokens", lambda ids: {"T41001001"})
    lines = []
    out = sp.recount(str(tmp_path), log=lines.append)
    assert out == {"M&S": 2} and lines[-2] == "Recount: candidates {'M&S': 2}"
    assert lines[-1].startswith("Product database: M&S 3 products (+0 new, -0 gone), H&M 1 products (+0, -0)")
    x = row("M&S", "1001")
    assert (x["status"], x["last_seen"], x["gone_at"]) == ("on_ozon", seen, None)
    assert row("M&S", "1002")["status"] == "needs_details"


# --- health check ----------------------------------------------------------------------------------------

def _check(capsys, *args):
    rc = hc.main(list(args))
    return rc, capsys.readouterr().out.strip().splitlines()


def test_health_check_ok_on_a_fresh_database(capsys):
    sync(doc(base_products()))
    rc, out = _check(capsys, "--now", (NOW + timedelta(hours=26)).isoformat())      # exactly 26 h passes
    assert rc == 0 and out[-1] == "Product database OK"
    assert out[0] == ("M&S: 4 products - on_ozon 0, ready 0, needs_details 4, needs_mapping 0, not_supported 0, "
                      "gone 0")
    assert out[1].startswith("H&M: 4 products - ") and out[2] == f"last sync {NOW.isoformat()} (list built {BUILT})"
    assert not any(x.startswith("PROBLEM") for x in out)


def test_health_check_fails_on_a_missing_or_broken_database(tmp_path, capsys):
    rc, out = _check(capsys)
    assert rc == 1 and out[0].startswith("PROBLEM: product_db.sqlite missing") and out[-1] == "Product database: 1 problem(s)"
    assert not os.path.exists(pdb.db_path())
    bad = tmp_path / "bad.sqlite"
    bad.write_text("not a database " * 100, encoding="utf-8")
    rc, out = _check(capsys, "--db", str(bad))
    assert rc == 1 and out[0].startswith("PROBLEM: bad.sqlite") and out[-1] == "Product database: 1 problem(s)"
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(str(empty)).close()
    rc, out = _check(capsys, "--db", str(empty))
    assert rc == 1 and "not a readable product database" in out[0]


def test_health_check_fails_on_an_old_sync_a_brand_without_rows_and_a_bad_status(tmp_path, capsys):
    sync(doc(base_products()))
    rc, out = _check(capsys, "--now", (NOW + timedelta(hours=27)).isoformat())
    assert rc == 1 and out[-1] == "Product database: 1 problem(s)"
    assert any(x.startswith("PROBLEM: product_db.sqlite was last synced 27 h ago") for x in out)

    other = str(tmp_path / "ms_only.sqlite")
    sync(doc([p for p in base_products() if p["brand"] == "M&S"]), path=other)
    rc, out = _check(capsys, "--db", other, "--now", NOW.isoformat())
    assert rc == 1 and "PROBLEM: H&M: no rows in ms_only.sqlite (the job has nothing to pick from)" in out
    assert out[-1] == "Product database: 1 problem(s)"

    conn = pdb.connect()
    conn.execute("UPDATE products SET status='half_ready' WHERE product_key='1001'")
    conn.execute("UPDATE products SET status=NULL WHERE product_key='1002'")
    conn.execute("DELETE FROM meta WHERE key='last_sync_at'")
    conn.close()
    rc, out = _check(capsys, "--now", NOW.isoformat())
    assert rc == 1 and out[-1] == "Product database: 2 problem(s)"
    assert any(x.startswith("PROBLEM: 2 row(s) with a status outside on_ozon, ready") and "M&S 1001 (half_ready)" in x
               for x in out)
    assert "PROBLEM: product_db.sqlite has no readable last sync time" in out


def test_health_check_prints_the_last_syncs_notes(capsys):
    sync(doc(base_products()))
    sync(doc([p for p in base_products() if p.get("sku") in (None, "1001")], built="2026-12-21T00:10:00"))
    rc, out = _check(capsys, "--now", NOW.isoformat())
    assert rc == 0 and any(x.startswith("M&S: 3 of 4 products missing from the list - not marked gone") for x in out)


def test_health_checks_json_has_the_check():
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    checks = data.get("checks", data) if isinstance(data, dict) else data
    ids = [c["id"] for c in checks]
    assert ids.count("product-db") == 1 and ids[-1] == "stock-levels"
    check = checks[ids.index("product-db")]
    assert check["run"] == "python health_product_db_check.py" and len(check["why"]) > 100
    assert not check.get("pre_merge") and check.get("enabled", True) is not False
    assert isinstance(check.get("timeout_s"), int) and (ROOT / "health_product_db_check.py").is_file()


def test_gitignore_lists_the_database_files():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"product_db.sqlite", "product_db.sqlite-wal", "product_db.sqlite-shm"} <= set(lines)
