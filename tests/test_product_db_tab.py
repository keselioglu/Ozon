"""Offline tests for the app's Product DB tab (task #437, epic #435 phase 2): product_db's pure tab helpers
(read-only open, load_view, progress_summary, db_rows, filter_options, progress_text, db_asof) over tmp
databases incl. 22,000 synthetic rows with a timing bound, the tab's registration and source guards, and the
tab-helpers part of the product-db health check. No Tk window, no network; conftest points product_db.DB_PATH
at a tmp file."""
import ast
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import time
from datetime import datetime

import pytest

import health_product_db_check as hc
import product_db as pdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PATH = os.path.join(ROOT, "planner_ui.pyw")
NOW = datetime(2026, 12, 20, 11, 0, 0)
SYNCED = "2026-12-20T00:41:00"


def _load_app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", APP_PATH)
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ui = _load_app()
with open(APP_PATH, encoding="utf-8") as _f:
    SOURCE = _f.read()
with open(os.path.join(ROOT, "product_db.py"), encoding="utf-8") as _f:
    DB_SOURCE = _f.read()


def prod(brand, key, status, code=None, name="Pamuklu Elbise", category="Dress", price=1299.95, details=None,
         cat_map=None, size_map=None, url=None, gone_at=None, colour_map=None):
    row = dict.fromkeys(pdb.ALL_COLS)
    row.update(brand=brand, product_key=key, code=code or key, name=name, category=category, price_try=price,
               department="Women", status=status, details_read_at=details, category_map_status=cat_map,
               size_map_status=size_map, colour_map_status=colour_map or (cat_map and "ok"), url=url or f"https://shop.example/p/{key}",
               gone_at=gone_at or ("2026-12-19T00:30:00" if status == "gone" else None),
               supported=0 if status == "not_supported" else 1, on_ozon=1 if status == "on_ozon" else 0)
    return row


def make_db(rows, path=None, synced=SYNCED):
    path = path or pdb.db_path()
    conn = pdb.connect(path)
    assert pdb.migrate(conn) is None
    conn.execute("BEGIN")
    conn.executemany(f"INSERT INTO products ({', '.join(pdb.ALL_COLS)}) VALUES ({', '.join('?' * len(pdb.ALL_COLS))})",
                     [tuple(r[c] for c in pdb.ALL_COLS) for r in rows])
    if synced:
        conn.execute("INSERT INTO meta (key, value) VALUES ('last_sync_at', ?)", (synced,))
    conn.execute("COMMIT")
    conn.close()
    return path


READ = "2026-12-19T10:00:00"


def small_rows():
    return [
        prod("M&S", "1001", "on_ozon", code="T41001001", name="Çiçekli Elbise"),
        prod("M&S", "1002", "on_ozon", code="T41001001"),                       # second colour page, same T-code
        prod("M&S", "1003", "ready", code="T41001003", details=READ, cat_map="ok", size_map="ok", price=499.5),
        prod("M&S", "1004", "needs_mapping", code="T41001004", details=READ, cat_map="ok", size_map="check",
             category="Skirt"),
        prod("M&S", "1005", "needs_details", code="T41001005", price=None, name="İpek Bluz", category="Blouse"),
        prod("M&S", "1006", "needs_details", code="T41001006", details="2026-11-01T10:00:00", category="Blouse"),
        prod("M&S", "1007", "not_supported", code="T41001007", category="Shoes"),
        prod("M&S", "1008", "gone", code="T41001008"),
        prod("H&M", "1300000001", "on_ozon", name="Triko Kazak", category="Sweater"),
        prod("H&M", "1300000002", "needs_details", name="Triko Hırka", category="Cardigan"),
    ]


def bars(entry):
    return {k: (entry[k]["n"], entry[k]["of"]) for k, _t in pdb.PROGRESS_BARS}


def by_key(rows):
    return {r["key"]: r for r in rows}


# --- progress card ------------------------------------------------------------------------------------------

def test_progress_summary_numbers_and_denominators():
    s = pdb.progress_summary(pdb.load_view(make_db(small_rows())))
    assert [k for k, _t in pdb.PROGRESS_BARS] == ["codes_found", "details_read", "category_mapped",
                                                  "sizes_mapped", "ready_to_push", "on_ozon"]
    # M&S: site 7 (gone left out), supported 6 (not_supported left out), to add 4; category mapped is of the
    # whole site (owner 2026-12-21: a not-supported category is not mapped)
    assert bars(s["brands"]["M&S"]) == {"codes_found": (7, 7), "details_read": (4, 6), "category_mapped": (4, 7),
                                       "sizes_mapped": (3, 6), "ready_to_push": (1, 4), "on_ozon": (2, 7)}
    assert s["brands"]["M&S"]["gone"] == 1 and s["brands"]["M&S"]["codes"] == 6   # 7 pages, 6 T-codes
    assert bars(s["brands"]["H&M"]) == {"codes_found": (2, 2), "details_read": (1, 2), "category_mapped": (1, 2),
                                       "sizes_mapped": (1, 2), "ready_to_push": (0, 1), "on_ozon": (1, 2)}
    assert bars(s["total"]) == {"codes_found": (9, 9), "details_read": (5, 8), "category_mapped": (5, 9),
                                "sizes_mapped": (4, 8), "ready_to_push": (1, 5), "on_ozon": (3, 9)}
    assert s["gone"] == {"M&S": 1, "H&M": 0}
    assert s["brands"]["M&S"]["details_read"]["pct"] == pytest.approx(66.666, abs=0.01)
    assert s["brands"]["M&S"]["codes_found"]["pct"] == 100.0
    for entry in list(s["brands"].values()) + [s["total"]]:
        assert all(0 <= entry[k]["pct"] <= 100 for k, _t in pdb.PROGRESS_BARS)


def test_a_finished_database_reads_100_percent_and_nothing_to_count_is_a_dash():
    rows = [prod("M&S", "1", "on_ozon"), prod("M&S", "2", "ready", details=READ, cat_map="ok", size_map="ok"),
            prod("M&S", "3", "not_supported"), prod("M&S", "4", "gone"),
            prod("H&M", "1300000001", "on_ozon")]
    s = pdb.progress_summary(pdb.load_view(make_db(rows)))
    ms = s["brands"]["M&S"]
    for key in ("codes_found", "details_read", "sizes_mapped", "ready_to_push"):
        assert ms[key]["pct"] == 100.0, key
    # category mapped stays below 100% while a not-supported product is on the site (owner 2026-12-21)
    assert (ms["category_mapped"]["n"], ms["category_mapped"]["of"]) == (2, 3)
    assert pdb.progress_text(ms["details_read"]) == "2 · 100%"
    assert pdb.progress_text(ms["on_ozon"]) == "1 of 3 · 33%"
    hm = s["brands"]["H&M"]                       # everything on Ozon: nothing left to push
    assert hm["ready_to_push"] == {"n": 0, "of": 0, "pct": None}
    assert pdb.progress_text(hm["ready_to_push"]) == "—"
    assert pdb.progress_text(hm["on_ozon"]) == "1 · 100%"


def test_progress_text():
    assert pdb.progress_text({"n": 7399, "of": 7399, "pct": 100.0}) == "7,399 · 100%"
    assert pdb.progress_text({"n": 1204, "of": 5100, "pct": 23.6}) == "1,204 of 5,100 · 23%"
    assert pdb.progress_text({"n": 1, "of": 5000, "pct": 0.02}) == "1 of 5,000 · <1%"
    assert pdb.progress_text({"n": 4999, "of": 5000, "pct": 99.98}) == "4,999 of 5,000 · 99%"   # never rounds up
    assert pdb.progress_text({"n": 0, "of": 50, "pct": 0.0}) == "0 of 50 · 0%"
    for bad in (None, {}, "x", {"n": 1}, {"n": 0, "of": 0, "pct": None}, 5):
        assert pdb.progress_text(bad) == "—"


# --- the table ----------------------------------------------------------------------------------------------

def test_rows_texts_and_dashes_for_empty_fields():
    snap = pdb.load_view(make_db(small_rows()))
    assert snap["status"] == "ok" and snap["synced_at"] == SYNCED and len(snap["rows"]) == 10
    by = by_key(pdb.db_rows(snap))
    r = by["M&S:1005"]                       # nothing read or mapped yet, no price
    assert (r["brand"], r["code"], r["name"], r["category"], r["status"]) == (
        "M&S", "T41001005", "İpek Bluz", "Blouse", "Needs details")
    assert (r["category_map"], r["size_map"], r["price"], r["details_read"]) == ("—", "—", "—", "—")
    assert r["url"] == "https://shop.example/p/1005" and r["link"] == "1005"
    r = by["M&S:1004"]
    assert (r["status"], r["category_map"], r["size_map"], r["price"], r["details_read"]) == (
        "Needs mapping", "ok", "check", "₺1,299.95", "2026-12-19 10:00")
    assert by["M&S:1008"]["status"] == "Gone"                # gone products stay in the table
    r = by["M&S:1001"]                       # on Ozon, never mapped here: "on Ozon", not a dash (owner 2026-12-21)
    assert (r["category_map"], r["size_map"], r["colour_map"]) == (pdb.ON_OZON_MAP,) * 3
    assert r["category_map_key"] is None                     # the filters still see it as not mapped here
    assert {r["status"] for r in by.values()} <= set(pdb.STATUS_LABELS.values())
    assert set(pdb.STATUS_LABELS) == set(pdb.STATUSES)
    cols = [c[0] for c in ui.PRODUCT_DB_TABLE_COLUMNS]
    assert all(isinstance(r[c], str) and r[c] for r in by.values() for c in cols)


def test_filters_search_and_count_narrow_the_rows():
    snap = pdb.load_view(make_db(small_rows()))

    def keys(*a, **k):
        return [r["key"].split(":")[1] for r in pdb.db_rows(snap, *a, **k)]
    assert len(keys()) == 10 and len(keys({"brand": "All", "status": "All", "category": None})) == 10
    assert keys({"brand": "H&M"}) == ["1300000001", "1300000002"]
    assert keys({"status": "Needs details"}) == ["1300000002", "1005", "1006"]
    assert keys({"status": "needs_details", "brand": "M&S"}) == ["1005", "1006"]
    assert keys({"status": "Gone"}) == ["1008"]
    assert keys({"category": "Blouse"}) == ["1005", "1006"]
    assert keys({"map_status": "ok"}) == ["1003", "1004"]
    assert keys({"map_status": "check"}) == ["1004"]
    assert len(keys({"map_status": "empty"})) == 8 and "1003" not in keys({"map_status": "empty"})
    assert keys(None, "t41001001") == ["1001", "1002"]            # code, case-insensitive
    assert keys(None, "TRIKO kazak") == ["1300000001"]            # every word, in the name
    assert keys(None, "ipek") == ["1005"] and keys(None, "İPEK") == ["1005"]      # Turkish dotted I
    assert keys(None, "hirka") == ["1300000002"]                  # dotless ı
    assert keys({"brand": "H&M"}, "elbise") == []
    assert pdb.count_text(2, 21975) == "2 of 21,975 products" and pdb.count_text("x", None) == ""
    assert ui.product_db_count_text is pdb.count_text


def test_sorts():
    snap = pdb.load_view(make_db(small_rows()))

    def keys(sort):
        return [r["key"].split(":")[1] for r in pdb.db_rows(snap, {"brand": "M&S"}, "", sort)]
    assert keys("code") == ["1001", "1002", "1003", "1004", "1005", "1006", "1007", "1008"]
    assert keys("Code") == keys("code") == keys("nonsense")
    assert keys("price")[0] == "1003" and keys("Price")[-1] == "1005"        # lowest first, no price last
    assert keys("Last details read")[:3] == ["1003", "1004", "1006"]         # newest first, never read last
    assert keys("status")[:3] == ["1001", "1002", "1003"] and keys("Status")[-1] == "1008"
    assert keys("name")[0] == "1001"                                         # 'Çiçekli Elbise'
    assert [label for label, _k in ui.PRODUCT_DB_SORTS] == ["Code", "Name", "Status", "Price", "Last details read"]


def test_filter_options():
    o = pdb.filter_options(pdb.load_view(make_db(small_rows())))
    assert o["brand"] == ["All", "M&S", "H&M"]
    assert o["status"] == ["All", "On Ozon", "Ready", "Needs details", "Needs mapping", "Not supported", "Gone"]
    assert o["category"] == ["All", "Blouse", "Cardigan", "Dress", "Shoes", "Skirt", "Sweater"]
    assert o["map_status"] == ["All", "empty", "check", "ok"]
    assert pdb.filter_options(None)["category"] == ["All"]
    assert pdb.filter_options(None)["map_status"] == ["All", "empty"]


# --- header text, missing / broken database -----------------------------------------------------------------

def test_db_asof_fresh_stale_missing_and_unreadable(tmp_path):
    snap = pdb.load_view(make_db(small_rows()))
    assert pdb.db_asof(snap, NOW) == ("database as of 2026-12-20 00:41", False)
    assert pdb.db_asof(snap, datetime(2026, 12, 21, 2, 41)) == ("database as of 2026-12-20 00:41", False)  # 26 h
    assert pdb.db_asof(snap, datetime(2026, 12, 21, 2, 42)) == (
        "database as of 2026-12-20 00:41 (older than 26h)", True)
    no_stamp = pdb.load_view(make_db(small_rows(), str(tmp_path / "nostamp.sqlite"), synced=None))
    assert no_stamp["status"] == "ok" and pdb.db_asof(no_stamp, NOW)[1] is True

    missing = str(tmp_path / "none.sqlite")
    snap = pdb.load_view(missing)
    assert snap["status"] == "missing" and snap["rows"] == []
    assert pdb.db_asof(snap, NOW) == ("No product database yet", True) == (ui.PRODUCT_DB_NO_DB_TEXT, True)
    assert pdb.db_rows(snap) == []
    assert pdb.progress_summary(snap)["total"]["codes_found"] == {"n": 0, "of": 0, "pct": None}
    assert pdb.open_readonly(missing) is None
    assert not os.path.exists(missing)                    # reading never creates the file

    bad = tmp_path / "bad.sqlite"
    bad.write_text("not a database " * 100, encoding="utf-8")
    snap = pdb.load_view(str(bad))
    assert snap["status"] == "unreadable" and snap["error"] and snap["rows"] == []
    assert pdb.db_asof(snap, NOW) == ("product_db.sqlite is unreadable", True)
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(str(empty)).close()
    assert pdb.load_view(str(empty))["status"] == "unreadable"


@pytest.mark.parametrize("junk", [None, {}, [], "x", 5, {"status": "ok"}, {"status": "ok", "rows": "x"},
                                  {"status": "ok", "rows": [None, 3, {}]}, {"status": "missing", "rows": [{}]}])
def test_helpers_never_raise_on_garbage(junk):
    s = pdb.progress_summary(junk)
    assert set(s["brands"]) == {"M&S", "H&M"} and set(s) == {"brands", "total", "gone"}
    for entry in list(s["brands"].values()) + [s["total"]]:
        for key, _t in pdb.PROGRESS_BARS:
            assert entry[key]["pct"] is None or 0 <= entry[key]["pct"] <= 100
            assert isinstance(pdb.progress_text(entry[key]), str)
    assert pdb.db_rows(junk, {"brand": "M&S"}, "x", "price") == []
    assert pdb.db_rows(junk, "nonsense", 5, None) == []
    assert isinstance(pdb.db_asof(junk, "not a time")[0], str)
    assert pdb.filter_options(junk)["status"][0] == "All"
    assert ui.product_db_gone_text(junk) == ""


def test_gone_text():
    s = pdb.progress_summary(pdb.load_view(make_db(small_rows())))
    assert ui.product_db_gone_text(s) == "No longer on the site (left out of the bars): M&S 1."
    assert ui.product_db_gone_text({"gone": {"M&S": 0, "H&M": 0}}) == ""


# --- read-only -----------------------------------------------------------------------------------------------

def test_open_readonly_cannot_write_and_reads_while_a_job_writes():
    path = make_db(small_rows())
    conn = pdb.open_readonly(path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO meta (key, value) VALUES ('x', 'y')")
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE extra (a)")
    conn.close()

    writer = pdb.connect(path)                    # a job in the middle of a write transaction (WAL)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO meta (key, value) VALUES ('in_flight', '1')")
    writer.execute("INSERT INTO products (brand, product_key, status) VALUES ('M&S', '2001', 'ready')")
    t = time.perf_counter()
    snap = pdb.load_view(path)
    assert time.perf_counter() - t < 2.0          # the reader did not wait for the writer
    assert snap["status"] == "ok" and len(snap["rows"]) == 10        # the committed state
    writer.execute("COMMIT")
    writer.close()
    assert len(pdb.load_view(path)["rows"]) == 11                    # and never a stale copy


def _function_source(name):
    fn = next(n for n in ast.parse(DB_SOURCE).body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(DB_SOURCE, fn)


def test_tab_helpers_use_a_mode_ro_uri_and_never_immutable():
    body = "".join(_function_source("open_readonly").split('"""')[::2])     # the code without its docstring
    assert "?mode=ro" in body and "uri=True" in body and "immutable" not in body
    assert "open_readonly(" in _function_source("load_view")


# --- 22,000 rows ---------------------------------------------------------------------------------------------

def big_rows(n=22000):
    rows = []
    for i in range(n):
        status = pdb.STATUSES[i % 6]
        rows.append(prod("M&S" if (i // 6) % 2 else "H&M", f"k{i:06d}", status, code=f"T{i // 2:07d}",
                         name=f"Ürün İsim {i}", category=f"Category {i % 25}",
                         price=None if i % 11 == 0 else 100 + i % 900,
                         details=READ if status in ("ready", "needs_mapping") else None,
                         cat_map="ok" if status in ("ready", "needs_mapping") else None,
                         size_map="ok" if status == "ready" else None))
    return rows


def _best_of(fn, tries=3):
    """(result, the fastest of `tries` runs in seconds): one slow run on a busy PC (a GC pause in the middle of
    the whole test suite) is not what the bound is about."""
    best, out = None, None
    for _ in range(tries):
        t = time.perf_counter()
        out = fn()
        took = time.perf_counter() - t
        best = took if best is None else min(best, took)
    return out, best


def test_22000_rows_load_and_filter_stay_fast():
    path = make_db(big_rows())

    def load_and_filter_once():
        view = pdb.load_view(path)
        return view, pdb.db_rows(view, {"brand": "M&S", "status": "Needs details"}, "", "code")
    (snap, rows), load_and_filter = _best_of(load_and_filter_once)
    assert snap["status"] == "ok" and len(snap["rows"]) == 22000
    assert rows and all(r["brand"] == "M&S" and r["status"] == "Needs details" for r in rows)
    assert load_and_filter < 2.0, f"load + filter took {load_and_filter:.2f} s"

    calls = [({}, "", "code"), ({"brand": "H&M"}, "", "name"), ({"status": "Ready"}, "", "price"),
             ({"category": "Category 7"}, "", "status"), ({"map_status": "empty"}, "", "details"),
             ({}, "isim 12", "code"), ({"map_status": "ok"}, "t0001", "Last details read")]
    for filters, search, sort in calls:
        out, took = _best_of(lambda: pdb.db_rows(snap, filters, search, sort))
        assert took < 1.0, f"{filters} {search!r} {sort}: {took:.2f} s"
        assert out, (filters, search, sort)
    assert len(pdb.db_rows(snap)) == 22000

    (s, _options), took = _best_of(lambda: (pdb.progress_summary(snap), pdb.filter_options(snap)))
    assert took < 1.0, f"progress card + filter choices took {took:.2f} s"
    total = s["total"]
    n = {k: sum(1 for i in range(22000) if i % 6 == k) for k in range(6)}     # rows per status
    assert sum(s["gone"].values()) == n[5] and total["codes_found"] == {"n": 22000 - n[5], "of": 22000 - n[5],
                                                                        "pct": 100.0}
    supported = n[0] + n[1] + n[2] + n[3]
    assert (total["on_ozon"]["n"], total["on_ozon"]["of"]) == (n[0], 22000 - n[5])
    assert (total["ready_to_push"]["n"], total["ready_to_push"]["of"]) == (n[1], n[1] + n[2] + n[3])
    assert (total["details_read"]["n"], total["details_read"]["of"]) == (n[0] + n[1] + n[3], supported)
    assert (total["category_mapped"]["n"], total["sizes_mapped"]["n"]) == (n[0] + n[1] + n[3], n[0] + n[1])


# --- the tab in planner_ui ------------------------------------------------------------------------------------

def test_tab_is_registered_right_after_products():
    assert ui.TAB_PRODUCT_DB == "Product DB"
    assert ui.TAB_NAMES == ("Overview", "Daily tasks", "New Product Adding", "Products", "Product DB",
                           "Price Management", "Size Charts")
    assert list(ui.TAB_BUILDERS) == list(ui.TAB_NAMES)
    assert ui.TAB_BUILDERS["Product DB"] is ui.ProductDBTab
    assert ui.DEFAULT_TAB == "New Product Adding"
    assert [c[1] for c in ui.PRODUCT_DB_TABLE_COLUMNS] == [
        "Brand", "Code", "Name", "Category", "Status", "Category map", "Size map", "Colour map", "Price (TRY)",
        "Last details read", "Link"]
    assert [c[1] for c in ui.PRODUCT_DB_WORKLIST_COLUMNS] == ["Brand", "Kind", "Group", "Products", "Labels",
                                                              "Examples"]
    assert ui.PRODUCT_DB_VIEWS == ("Product table", "Mapping worklist")
    assert [t for _k, t in ui.PRODUCT_DB_BARS] == ["Unique products", "Details read", "Category mapped",
                                                   "Sizes mapped", "Ready to push", "On Ozon"]
    assert ui.PRODUCT_DB_FOOTNOTE == ("View only. The nightly product list and the detail reader fill this "
                                      "database; the app never calls Ozon or the sites for it.")
    assert ui.PRODUCT_DB_AUTO_EVERY_MS == 15 * 60_000


def test_planner_ui_exposes_the_helpers_under_the_same_names():
    assert ui.progress_summary is pdb.progress_summary
    assert ui.db_rows is pdb.db_rows
    assert ui.progress_text is pdb.progress_text
    assert ui.db_asof is pdb.db_asof


def _tab_class():
    return next(n for n in ast.parse(SOURCE).body if isinstance(n, ast.ClassDef) and n.name == "ProductDBTab")


def test_tab_source_one_treeview_one_button_view_only():
    src = ast.get_source_segment(SOURCE, _tab_class())
    assert src.count("ttk.Treeview(") == 2     # the product table + the Mapping worklist (task #439); never a widget per cell
    assert "mapping_worklist(path)" in src and "PRODUCT_DB_WORKLIST_COLUMNS" in src
    assert src.count("self.button(") == 1 and "tk.Button(" not in src         # Refresh only
    assert '"Product DB progress"' in src and "self.tab_title(head, TAB_PRODUCT_DB)" in src
    assert "self.card_title(" in src
    for banned in ("requests", "ozon_client", "subprocess", "urllib", "schtasks", "run_command(",
                   "sync_from_site_products", "product_db.connect(", ".execute("):
        assert banned not in src, banned
    assert "product_db.load_view(" in src and "threading.Thread(" in src and "self.app.post(" in src
    assert "PRODUCT_DB_INSERT_CHUNK" in src and "_fill_gen" in src           # chunked fill, cancellable
    assert "webbrowser.open(url)" in src and '"<Double-1>"' in src
    # widgets are made in __init__ only: nothing in the load / render / fill path creates one per row
    for fn in _tab_class().body:
        if isinstance(fn, ast.FunctionDef) and fn.name != "__init__":
            body = ast.get_source_segment(SOURCE, fn)
            for widget in ("tk.Label(", "self.label(", "tk.Frame(", "tk.Canvas(", "tk.Entry(", "ttk.Combobox("):
                assert widget not in body, (fn.name, widget)


def test_product_db_module_stays_tk_free():
    for banned in ("tkinter", "requests", "ozon_client", "playwright", "pandas"):
        assert f"import {banned}" not in DB_SOURCE


# --- health check: the tab-helpers part ----------------------------------------------------------------------

def _check(capsys, *args):
    rc = hc.main(list(args))
    return rc, capsys.readouterr().out.strip().splitlines()


def test_health_check_prints_the_tab_part_and_passes(capsys):
    make_db(small_rows())
    rc, out = _check(capsys, "--now", NOW.isoformat())
    assert rc == 0 and out[-1] == "Product database OK"
    assert ("Product DB tab M&S: unique products 7 · 100%, details read 4 of 6 · 66%, category mapped 4 of 7 · 57%, "
            "sizes mapped 3 of 6 · 50%, ready to push 1 of 4 · 25%, on ozon 2 of 7 · 28%") in out
    assert any(x.startswith("Product DB tab H&M: ") for x in out)
    assert any(x.startswith("Product DB tab Total: ") for x in out)
    assert "Product DB tab: database as of 2026-12-20 00:41, 10 of 10 products" in out


@pytest.mark.parametrize("helper", ["load_view", "progress_summary", "db_rows", "progress_text", "db_asof",
                                    "filter_options"])
def test_health_check_fails_when_a_tab_helper_raises(helper, capsys, monkeypatch):
    make_db(small_rows())

    def boom(*a, **k):
        raise RuntimeError("broken helper")
    monkeypatch.setattr(pdb, helper, boom)
    rc, out = _check(capsys, "--now", NOW.isoformat())
    assert rc == 1 and out[-1] == "Product database: 1 problem(s)"
    assert "PROBLEM: Product DB tab: a helper failed (RuntimeError: broken helper)" in out


def test_health_check_fails_on_wrong_helper_results(capsys, monkeypatch):
    make_db(small_rows())
    good = pdb.progress_summary

    def wrong(db):
        s = good(db)
        s["brands"]["H&M"].pop("sizes_mapped")
        s["total"]["on_ozon"]["pct"] = 140.0
        s["brands"].pop("M&S")
        return s
    monkeypatch.setattr(pdb, "progress_summary", wrong)
    monkeypatch.setattr(pdb, "db_rows", lambda db, filters=None, search="", sort="code": [])
    rc, out = _check(capsys, "--now", NOW.isoformat())
    assert rc == 1 and out[-1] == "Product database: 5 problem(s)"
    assert "PROBLEM: Product DB tab: no progress entry for M&S" in out
    assert "PROBLEM: Product DB tab: H&M has no 'Sizes mapped' bar" in out
    assert "PROBLEM: Product DB tab: Total 'On Ozon' is 140.0%, outside 0-100" in out
    assert "PROBLEM: Product DB tab: the table shows 0 of 8 M&S products" in out
    assert "PROBLEM: Product DB tab: the table shows 0 of 2 H&M products" in out


def test_health_check_tab_part_is_skipped_for_a_missing_database(capsys):
    rc, out = _check(capsys)
    assert rc == 1 and out[-1] == "Product database: 1 problem(s)"
    assert not any("Product DB tab" in x for x in out)


def test_health_checks_json_entry_names_the_tab():
    with open(os.path.join(ROOT, "health_checks.json"), encoding="utf-8") as f:
        checks = {c["id"]: c for c in json.load(f)["checks"]}
    c = checks["product-db"]
    assert c["run"] == "python health_product_db_check.py" and c.get("enabled", True) is not False
    assert "Product DB tab" in c["why"] and "task #436" in c["why"] and not c.get("pre_merge")


# --- task #439: map statuses in the table, partial sizes in the bars, the Mapping worklist view ---------------

def test_colour_map_column_and_partial_sizes_count_as_mapped():
    rows = small_rows() + [
        prod("M&S", "1010", "ready", code="T41001010", details=READ, cat_map="ok", size_map="partial"),
        prod("M&S", "1011", "needs_mapping", code="T41001011", details=READ, cat_map="ok", size_map="ok",
             colour_map="check")]
    make_db(rows)
    db = pdb.load_view()
    shown = by_key(db["rows"])
    assert shown["M&S:1010"]["size_map"] == "partial" and shown["M&S:1010"]["colour_map"] == "ok"
    assert shown["M&S:1011"]["colour_map"] == "check" and shown["M&S:1005"]["colour_map"] == pdb.DASH
    ms = pdb.progress_summary(db)["brands"]["M&S"]
    # sizes mapped: 2 on Ozon + 1003 (ok) + 1010 (partial) + 1011 (ok); 1004 (check) is not
    assert (ms["sizes_mapped"]["n"], ms["sizes_mapped"]["of"]) == (5, 8)
    assert ms["ready_to_push"]["n"] == 2
    assert [r["key"] for r in pdb.db_rows(db, {"map_status": "partial"})] == ["M&S:1010"]
    assert "M&S:1011" in [r["key"] for r in pdb.db_rows(db, {"map_status": "check"})]   # by its colour map
    assert pdb.filter_options(db)["map_status"] == ["All", "empty", "check", "ok", "partial"]


def test_load_view_reads_a_database_from_before_the_colour_column(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.sqlite")
    conn = sqlite3.connect(path)
    cols = [c for c in pdb.ALL_COLS if c not in ("colour_map_status", "category_map_detail", "size_map_detail",
                                                 "colour_map_detail", "price_block", "mapped_at")]
    conn.execute(f"CREATE TABLE products ({', '.join(cols)})")
    conn.execute("INSERT INTO products (brand, product_key, code, status) VALUES ('M&S', '1', 'T41001001', 'ready')")
    conn.commit()
    conn.close()
    db = pdb.load_view(path)
    assert db["status"] == "ok" and db["rows"][0]["colour_map"] == pdb.DASH


def _worklist_db():
    rows = small_rows()
    rows[3]["size_map_detail"] = json.dumps({"mapped": [], "unmapped": ["30 (UK 3029)", "32 (UK 3231)"],
                                             "in_stock": 2, "stock_known": True})
    extra = prod("H&M", "1300000003", "needs_mapping", details=READ, cat_map="ok", size_map="ok",
                 colour_map="check", name="Triko Yelek")
    extra["colour_map_detail"] = "Greige"
    make_db(rows + [extra])
    return pdb.db_path()


def test_worklist_rows_for_the_view_match_the_cli_groups():
    import product_mapping
    path = _worklist_db()
    assert ui.mapping_worklist is product_mapping.mapping_worklist
    assert ui.worklist_cells is product_mapping.worklist_cells
    assert ui.mapping_progress is product_mapping.mapping_progress
    groups = ui.mapping_worklist(path)
    rows = ui.product_db_worklist_rows(groups)
    assert [cells for cells, _u in rows] == [product_mapping.worklist_cells(g) for g in groups]
    assert all(len(cells) == len(ui.PRODUCT_DB_WORKLIST_COLUMNS) for cells, _u in rows)
    sizes = [(cells, url) for cells, url in rows if cells[1] == "size"]
    assert len(sizes) == 1
    cells, url = sizes[0]
    assert cells[0] == "M&S" and cells[3] == "1" and "30 (UK 3029)" in cells[4] and "T41001004" in cells[5]
    assert "waist" in cells[2] and "approved by the owner 2026-12-20" in cells[2]
    assert url == "https://shop.example/p/1004"
    hm = ui.product_db_worklist_rows(groups, "H&M")
    assert hm and all(cells[0] == "H&M" for cells, _u in hm)
    assert any(cells[1] == "colour" and "Greige" in cells[4] for cells, _u in hm)
    assert ui.product_db_worklist_rows(groups, "All") == rows
    assert ui.product_db_worklist_count(hm).startswith(f"{len(hm)} group")
    assert ui.product_db_worklist_rows(None) == [] and ui.product_db_worklist_rows([{"bad": 1}]) != None  # noqa: E711
    assert ui.product_db_worklist_count("x") == ""


def test_mapping_progress_counts_partial_like_the_bars():
    make_db(small_rows() + [prod("M&S", "1010", "ready", code="T41001010", details=READ, cat_map="ok",
                                 size_map="partial")])
    got = ui.mapping_progress(pdb.db_path())["M&S"]
    ms = pdb.progress_summary(pdb.load_view())["brands"]["M&S"]
    on_ozon = ms["on_ozon"]["n"]
    assert got["size_ok"] == ms["sizes_mapped"]["n"] - on_ozon == 2
    assert got["category_ok"] == ms["category_mapped"]["n"] - on_ozon == 3
    assert got["ready"] == ms["ready_to_push"]["n"] == 2
