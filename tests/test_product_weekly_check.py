"""Weekly product check (task #442, epic #435 phase 7): product_events written by product_db's sync / status
recompute / stored details, the re-read requests the detail reader honours, product_weekly_check.py (report,
history, queueing, Telegram text through a fake sender, the Done line, --check), the Product DB tab's card helper,
the installer's dry run and the health check entry. A tmp database with a fabricated week; no network."""
import ast
import json
import re
import socket
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import install_product_weekly_task as ipw  # noqa: E402
import product_db as pdb  # noqa: E402
import product_details_reader as pdr  # noqa: E402
import product_weekly_check as pwc  # noqa: E402
import site_products as sp  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0)          # Sunday: the week is 2026-12-21 .. 2026-12-27
HM_SRC = [sp.HM_BASE + p for p in sp.SOURCES_HM]
DONE_RE = re.compile(r"^Done\. Weekly product check \d{4}-\d{2}-\d{2}: new \d+, reopened \d+, gone \d+, "
                     r"queued for re-read \d+\.$")


def ms(sku, supported=True, on_ozon=False, category="T-Shirt", **kw):
    e = {"brand": "M&S", "key": f"https://ms/{sku}/", "article": f"T4100{sku}", "sku": sku,
         "url": f"https://ms/{sku}/", "name": f"Pamuklu T-shirt {sku}", "department": "Women", "category": category,
         "ozon_type": "T-Shirt", "ozon_type_id": 93244, "label": "T-Shirt" if supported else None,
         "supported": supported, "sizes": 5, "offers": 3, "price_try": 499.95, "source": sp.MS_SOURCE,
         "on_ozon": on_ozon}
    e.update(kw)
    return e


def hm(article, supported=True, **kw):
    e = {"brand": "H&M", "key": article, "article": article, "sku": None,
         "url": f"https://www2.hm.com/tr_tr/productpage.{article}.html", "name": "Elbise", "department": "Women",
         "category": "Dress", "ozon_type": "Dress", "ozon_type_id": 93182, "label": "Dress" if supported else None,
         "supported": supported, "sizes": 4, "offers": 2, "price_try": 899.0, "source": HM_SRC[0], "on_ozon": False}
    e.update(kw)
    return e


def doc(products, built):
    sources = {sp.MS_SOURCE: {"brand": "M&S", "complete": True, "stopped": None}}
    for u in HM_SRC:
        sources[u] = {"brand": "H&M", "complete": True, "stopped": None}
    return {"version": 1, "built_at": built, "sources": sources, "products": products}


def sync(products, built, now):
    result, err = pdb.sync_from_site_products(doc(products, built), now)
    assert err is None, err
    return result


def sql(query, args=()):
    conn = pdb.connect()
    try:
        conn.execute(query, args)
    finally:
        conn.close()


def row(brand, key):
    got = [r for r in pdb.rows(brand=brand) if r["product_key"] == key]
    return got[0] if got else None


def store_sizes(brand, key, stocks, at):
    """A good detail read through the reader's own store_ok (no page read)."""
    conn = pdb.connect()
    try:
        r = dict(conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?", (brand, key)).fetchone())
        sizes = [{"label": s, "stock": n} for s, n in stocks.items()]
        pdr.store_ok(conn, r, {"sizes_json": json.dumps(sizes)}, at)
    finally:
        conn.close()


def fabricated_week():
    """Sync 1 (12-10, the first import), sync 2 (12-15: M&S 1005 gone, M&S 1008 new before the week), stored
    details, then sync 3 inside the week (12-22: new M&S 1006 / 1007 (not supported) and H&M 1234570001; M&S 1005
    back on the site; M&S 1002 (ready) and H&M 1234567002 gone) and an H&M product back in stock (12-23)."""
    ms_base = [ms("1001"), ms("1002"), ms("1003"), ms("1004", on_ozon=True), ms("1005")]
    hm_base = [hm("1234567001"), hm("1234567002"), hm("1234568001")]
    sync(ms_base + hm_base, "2026-12-10T00:10:00", datetime(2026, 12, 10, 1, 0))
    sync([e for e in ms_base if e["sku"] != "1005"] + [ms("1008")] + hm_base, "2026-12-15T00:10:00",
         datetime(2026, 12, 15, 1, 0))
    sql("UPDATE products SET details_read_at = '2026-12-01T10:00:00' WHERE brand = 'M&S' AND product_key = '1003'")
    sql("UPDATE products SET details_read_at = '2026-12-25T10:00:00' WHERE brand = 'M&S' AND product_key = '1001'")
    sql("UPDATE products SET status = 'ready' WHERE brand = 'M&S' AND product_key = '1002'")
    store_sizes("H&M", "1234568001", {"S": 0, "M": 0}, datetime(2026, 12, 20, 10, 0))
    ms_week = [e for e in ms_base if e["sku"] != "1002"] + [ms("1008"), ms("1006"),
                                                           ms("1007", supported=False, category="Shoes",
                                                              department="Shoes")]
    hm_week = [hm("1234567001"), hm("1234568001"), hm("1234570001")]
    sync(ms_week + hm_week, "2026-12-22T00:10:00", datetime(2026, 12, 22, 1, 0))
    store_sizes("H&M", "1234568001", {"S": 1, "M": 0}, datetime(2026, 12, 23, 10, 0))


def run(*args, send=None, now=NOW):
    out = []
    code = pwc.main(list(args), send=send, now=now, out=out.append)
    return code, out


class FakeSend:
    def __init__(self, result=True, error=None):
        self.texts, self.result, self.error = [], result, error

    def __call__(self, text):
        self.texts.append(text)
        if self.error:
            raise self.error
        return self.result


# --- events -------------------------------------------------------------------------------------------------

def test_sync_writes_first_seen_gone_and_reopened_once():
    fabricated_week()
    ev = pdb.events_between(None, "2026-12-01", "2026-12-31")
    by = {}
    for e in ev:
        by.setdefault(e["event"], []).append((e["brand"], e["product_key"]))
    # the first import (12-10) writes no first_seen; 1008 (12-15) and the week's new ones do
    assert sorted(by["first_seen"]) == [("H&M", "1234570001"), ("M&S", "1006"), ("M&S", "1007"), ("M&S", "1008")]
    assert sorted(by["gone"]) == [("H&M", "1234567002"), ("M&S", "1002"), ("M&S", "1005")]
    assert sorted(by["reopened"]) == [("H&M", "1234568001"), ("M&S", "1005")]
    gone_1002 = [e for e in ev if e["event"] == "gone" and e["product_key"] == "1002"][0]
    assert gone_1002["detail"]["was_ready"] is True and gone_1002["date"] == "2026-12-22"
    back = [e for e in ev if e["event"] == "reopened" and e["brand"] == "H&M"][0]
    assert back["detail"] == {"reason": "back_in_stock"} and back["date"] == "2026-12-23"
    conn = pdb.connect()
    assert conn.execute("SELECT COUNT(*) FROM product_events").fetchone()[0] == len(ev)
    conn.close()


def test_resync_without_change_writes_no_event():
    products = [ms("1001"), ms("1002"), hm("1234567001")]
    sync(products, "2026-12-10T00:10:00", datetime(2026, 12, 10, 1, 0))
    sync(products + [ms("1003")], "2026-12-11T00:10:00", datetime(2026, 12, 11, 1, 0))
    first = len(pdb.events_between(None, "2026-12-01", "2026-12-31"))
    sync(products + [ms("1003")], "2026-12-11T00:10:00", datetime(2026, 12, 11, 2, 0))
    sync(products + [ms("1003")], "2026-12-12T00:10:00", datetime(2026, 12, 12, 1, 0))
    assert first == 1 and len(pdb.events_between(None, "2026-12-01", "2026-12-31")) == 1


def test_status_events_became_ready_and_left_ready():
    r = {"brand": "M&S", "product_key": "1", "code": "T1", "status": "needs_mapping"}
    assert pdb.status_event(r, "ready", NOW)["event"] == "became_ready"
    assert pdb.status_event(dict(r, status="ready"), "needs_details", NOW)["event"] == "left_ready"
    assert pdb.status_event(r, "needs_details", NOW) is None
    assert pdb.status_event(None, "ready", NOW) is None


def test_a_failing_event_write_never_fails_the_sync(monkeypatch):
    sync([ms("1001")], "2026-12-10T00:10:00", datetime(2026, 12, 10, 1, 0))
    monkeypatch.setattr(pdb, "EVENTS_TABLE", "no_such_table")
    result = sync([ms("1001"), ms("1002")], "2026-12-11T00:10:00", datetime(2026, 12, 11, 1, 0))
    assert result["brands"]["M&S"]["new"] == 1 and row("M&S", "1002") is not None
    assert any(n.startswith("WARNING: M&S: product events not recorded") for n in result["notes"])


def test_migration_adds_the_events_table_and_keeps_the_rows(tmp_path):
    path = str(tmp_path / "v3.sqlite")
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    for version, statements in pdb.MIGRATIONS[:3]:
        for s in statements:
            conn.execute(s)
    conn.execute("INSERT INTO schema_version (version) VALUES (3)")
    conn.execute("INSERT INTO products (brand, product_key, supported, on_ozon) VALUES ('M&S', 'k', 1, 0)")
    conn.close()
    conn = pdb.connect(path)
    assert pdb.migrate(conn) is None and pdb.schema_version(conn) == pdb.SCHEMA_VERSION == 4
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM product_events").fetchone()[0] == 0     # no back-fill
    assert "reread_requested_at" in {r[1] for r in conn.execute("PRAGMA table_info(products)")}
    conn.close()


def test_sizes_in_stock_and_stock_event():
    assert pdb.sizes_in_stock('[{"label": "S", "stock": 0}]') is False
    assert pdb.sizes_in_stock('[{"label": "S", "stock": 2}]') is True
    assert pdb.sizes_in_stock('[{"label": "S", "stock": null}]') is None
    assert pdb.sizes_in_stock(None) is None and pdb.sizes_in_stock("garbage") is None
    r = {"brand": "H&M", "product_key": "1", "code": "1"}
    assert pdb.stock_event(r, '[{"stock": 0}]', '[{"stock": 1}]', NOW)["event"] == "reopened"
    assert pdb.stock_event(r, None, '[{"stock": 1}]', NOW) is None
    assert pdb.stock_event(r, '[{"stock": 1}]', '[{"stock": 2}]', NOW) is None


# --- the weekly run -------------------------------------------------------------------------------------------

def test_weekly_run_counts_queues_reports_and_sends_once(tmp_path):
    fabricated_week()
    send = FakeSend()
    code, out = run(send=send)
    assert code == 0 and DONE_RE.match(out[-1]), out[-1]
    assert out[-1] == "Done. Weekly product check 2026-12-27: new 3, reopened 2, gone 2, queued for re-read 2."
    doc_ = json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))
    assert (doc_["version"], doc_["week_from"], doc_["week_to"]) == (1, "2026-12-21", "2026-12-27")
    m, h = doc_["brands"]["M&S"], doc_["brands"]["H&M"]
    assert (m["new"], m["new_supported"], m["reopened"], m["gone"], m["gone_ready"], m["details_stale"],
            m["queued_for_reread"]) == (2, 1, 1, 1, 1, 1, 2)
    assert (h["new"], h["new_supported"], h["reopened"], h["gone"], h["gone_ready"], h["details_stale"],
            h["queued_for_reread"]) == (1, 1, 1, 1, 0, 0, 0)
    assert m["ready_change"] is None and "ready" in m and "needs_details" in m
    assert {"brand": "M&S", "category": "T-Shirt", "supported": True, "count": 1} in doc_["top_new_categories"]
    assert {"brand": "M&S", "category": "Shoes", "supported": False, "count": 1} in doc_["top_new_categories"]
    assert [x["code"] for x in doc_["examples"]["M&S"]["gone"]] == ["T41001002"]
    assert doc_["telegram_sent"] is True
    hist = Path(pwc.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert len(hist) == 1 and "examples" not in json.loads(hist[0])
    # the Telegram text: once, per brand numbers and the top categories
    assert len(send.texts) == 1
    text = send.texts[0]
    assert "M&S: new 2 (1 supported) · reopened 1 · gone 1 (1 were ready) · queued for re-read 2" in text
    assert "H&M: new 1 (1 supported) · reopened 1 · gone 1 (0 were ready) · queued for re-read 0" in text
    assert "Top new categories:" in text and "H&M/Dress 1" in text
    # queueing: stale 1003 and reopened 1005 (details never read) are needs_details with the re-read request
    for key in ("1003", "1005"):
        r = row("M&S", key)
        assert r["status"] == "needs_details" and r["status_reason"] == pdb.REREAD_REASON
        assert r["reread_requested_at"] == "2026-12-27T12:00:00"
    assert row("M&S", "1001")["reread_requested_at"] is None          # fresh details
    assert row("M&S", "1004")["reread_requested_at"] is None          # on Ozon
    assert row("M&S", "1002")["reread_requested_at"] is None          # gone
    assert row("H&M", "1234568001")["reread_requested_at"] is None    # read after it came back in stock


def test_second_run_queues_nothing_more_and_compares_with_last_week():
    fabricated_week()
    run(send=FakeSend())
    code, out = run(send=FakeSend())
    assert code == 0 and out[-1].endswith("queued for re-read 0.")
    # a week later: the change against the earlier week
    sql("UPDATE products SET status = 'ready' WHERE brand = 'H&M' AND product_key = '1234567001'")
    code, out = run(send=FakeSend(), now=NOW + timedelta(days=7))
    doc_ = json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))
    assert doc_["previous_week_to"] == "2026-12-27"
    assert doc_["brands"]["H&M"]["ready_change"] == 1 and doc_["brands"]["M&S"]["ready_change"] == 0
    assert (doc_["brands"]["M&S"]["new"], doc_["brands"]["M&S"]["gone"]) == (0, 0)


def test_reader_queue_reads_the_requested_products_first():
    fabricated_week()
    run(send=FakeSend())
    conn = pdb.connect()
    try:
        q = pdr.build_queue(conn, NOW, rules={})
    finally:
        conn.close()
    ms_order = [r["product_key"] for r in q["ready"]["M&S"]]
    assert ms_order[:2] == ["1003", "1005"] or set(ms_order[:2]) == {"1003", "1005"}
    assert "1006" in ms_order[2:]
    # a good read clears the request: the product is no longer pending
    store_sizes("M&S", "1003", {"36": 1}, NOW + timedelta(hours=1))
    r = row("M&S", "1003")
    assert not pdb.reread_pending(r) and r["status_reason"] != pdb.REREAD_REASON


def test_days_and_date_shift_the_window():
    fabricated_week()
    code, out = run("--date", "2026-12-20", "--no-telegram")
    doc_ = json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))
    assert (doc_["week_from"], doc_["week_to"]) == ("2026-12-14", "2026-12-20")
    # 12-15: M&S 1008 new and 1005 gone
    assert (doc_["brands"]["M&S"]["new"], doc_["brands"]["M&S"]["gone"]) == (1, 0)   # 1005 is back: not gone now
    code, out = run("--days", "14", "--no-telegram")
    doc_ = json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))
    assert doc_["week_from"] == "2026-12-14" and doc_["brands"]["M&S"]["new"] == 3


def test_first_import_in_the_week_is_not_new():
    sync([ms("1001"), ms("1002"), hm("1234567001")], "2026-12-22T00:10:00", datetime(2026, 12, 22, 1, 0))
    code, out = run(send=FakeSend())
    doc_ = json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))
    assert doc_["brands"]["M&S"]["new"] == 0 and doc_["brands"]["H&M"]["new"] == 0
    assert any("first import" in n for n in doc_["notes"])


def test_empty_database_gives_both_brands_with_zeros():
    sync([], "2026-12-22T00:10:00", datetime(2026, 12, 22, 1, 0))
    code, out = run(send=FakeSend())
    doc_ = json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))
    assert code == 0 and set(doc_["brands"]) == {"M&S", "H&M"}
    assert all(v == 0 for b in doc_["brands"].values() for k, v in b.items() if not k.endswith("_change"))


def test_missing_database_is_one_line_and_exit_1():
    code, out = run(send=FakeSend())
    assert code == 1 and out == ["Weekly product check not run: product_db.sqlite missing"]


def test_dry_run_writes_nothing_and_sends_nothing():
    fabricated_week()
    send = FakeSend()
    code, out = run("--dry-run", send=send)
    assert code == 0 and out[-1].startswith("Done (dry run). Weekly product check 2026-12-27:")
    assert "would queue for re-read 2" in out[-1]
    assert not send.texts and not Path(pwc.REPORT_FILE).exists() and not Path(pwc.HISTORY_FILE).exists()
    assert row("M&S", "1003")["reread_requested_at"] is None


@pytest.mark.parametrize("send", [FakeSend(result=False), FakeSend(error=RuntimeError("boom"))])
def test_telegram_not_sent_is_a_line_never_a_failure(send):
    fabricated_week()
    code, out = run(send=send)
    assert code == 0 and DONE_RE.match(out[-1]) and len(send.texts) == 1
    assert any("Telegram" in line and "not sent" in line for line in out)
    assert json.loads(Path(pwc.REPORT_FILE).read_text(encoding="utf-8"))["telegram_sent"] is False


def test_no_telegram_flag_sends_nothing():
    fabricated_week()
    send = FakeSend()
    code, out = run("--no-telegram", send=send)
    assert code == 0 and not send.texts


def test_no_network_during_the_run(monkeypatch):
    fabricated_week()

    def blocked(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    code, out = run(send=FakeSend())
    assert code == 0 and DONE_RE.match(out[-1])


def test_module_imports_no_site_or_ozon_code():
    tree = ast.parse(Path(pwc.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    for banned in ("requests", "cloudscraper", "playwright", "ozon_client", "hm_site", "crawler", "urllib"):
        assert banned not in names, banned
    assert names <= {"argparse", "json", "os", "sys", "datetime", "product_db", "telegram_notify"}


# --- the card and the check -----------------------------------------------------------------------------------

def _report(built=NOW, **brand):
    b = {"new": 120, "new_supported": 80, "reopened": 5, "gone": 30, "gone_ready": 4, "details_stale": 7,
         "queued_for_reread": 12, "ready": 312, "ready_change": 56}
    b.update(brand)
    return {"version": 1, "week_from": "2026-12-21", "week_to": "2026-12-27", "built_at": built.isoformat(),
            "brands": {"M&S": dict(b), "H&M": dict(b, new=9, ready_change=None)},
            "top_new_categories": [{"brand": "M&S", "category": "T-Shirt", "supported": True, "count": 40}]}


@pytest.mark.parametrize("bad", [None, {}, [], "garbage", 7, {"brands": {}}, {"brands": "x"},
                                 {"brands": {"Other": {}}}])
def test_card_without_a_report(bad):
    card = pwc.weekly_report_card(bad)
    assert card["empty"] and card["text"] == "no weekly check yet" and card["rows"] == []


def test_card_from_a_report():
    card = pwc.weekly_report_card(_report(), NOW + timedelta(days=1))
    assert not card["empty"] and card["level"] == "ok" and card["note"] == ""
    assert card["week_text"].startswith("Week 2026-12-21 – 2026-12-27")
    assert card["rows"][0]["cells"] == ["M&S", "120", "5", "30", "12", "312 (+56)"]
    assert card["rows"][1]["cells"] == ["H&M", "9", "5", "30", "12", "312 (no earlier week)"]
    assert "T-Shirt 40" in card["top_text"]


def test_card_warns_past_8_days_only():
    assert pwc.weekly_report_card(_report(), NOW + timedelta(days=8))["level"] == "ok"
    card = pwc.weekly_report_card(_report(), NOW + timedelta(days=9))
    assert card["level"] == "warning" and "older than 8 days" in card["note"]
    assert pwc.weekly_report_card(dict(_report(), built_at="x"))["level"] == "warning"


def _write(path, doc_):
    Path(path).write_text(json.dumps(doc_), encoding="utf-8")


def test_check_passes_on_a_fresh_report_and_fails_otherwise(tmp_path):
    report = tmp_path / "r.json"
    code, out = run("--check", "--report", str(report))
    assert code == 1 and out[-1] == "Weekly product check: 1 problem(s)" and "missing" in out[-2]
    _write(report, _report())
    code, out = run("--check", "--report", str(report), now=NOW + timedelta(days=8))
    assert code == 0 and out[-1] == "Weekly product check OK"
    code, out = run("--check", "--report", str(report), now=NOW + timedelta(days=9))
    assert code == 1 and any("days old" in line for line in out)
    broken = _report()
    del broken["brands"]["H&M"]
    _write(report, broken)
    code, out = run("--check", "--report", str(report), now=NOW)
    assert code == 1 and "PROBLEM: brand H&M missing from the report" in out
    _write(report, _report(new="x"))
    code, out = run("--check", "--report", str(report), now=NOW)
    assert code == 1 and any("no number for new" in line for line in out)


def test_check_passes_on_a_report_the_run_wrote():
    fabricated_week()
    run(send=FakeSend())
    code, out = run("--check", now=NOW + timedelta(hours=1))
    assert code == 0 and out[-1] == "Weekly product check OK"


def test_planner_ui_exposes_the_card_and_the_tab_draws_it():
    src = (ROOT / "planner_ui.pyw").read_text(encoding="utf-8")
    assert "weekly_report_card = product_weekly_check.weekly_report_card" in src
    assert '"OzonSales_WeeklyProductCheck": "Weekly product check"' in src
    tab = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name == "ProductDBTab")
    tab_src = ast.get_source_segment(src, tab)
    assert "load_weekly_report(" in tab_src and "weekly_report_card(" in tab_src


# --- installer, health check, ignore list ---------------------------------------------------------------------

def test_installer_dry_run_prints_a_weekly_hidden_task():
    calls, out = [], []
    code = ipw.main(["--dry-run"], run=lambda args: calls.append(args), out=out.append,
                    executable=r"C:\Py\python.exe")
    text = "\n".join(out)
    assert code == 0 and not calls
    assert "<ScheduleByWeek>" in text and "<Sunday />" in text and "T12:00:00" in text
    assert "<WeeksInterval>1</WeeksInterval>" in text and "<StartWhenAvailable>true</StartWhenAvailable>" in text
    assert r"C:\Py\pythonw.exe" in text and "hidden_launch.pyw" in text and "run_product_weekly.bat" in text
    assert "<TaskName>" not in text and "OzonSales_WeeklyProductCheck" in text
    assert "Nothing registered (--dry-run)." in text


def test_installer_registers_only_with_schtasks_create(tmp_path):
    for name in (ipw.BAT_NAME, ipw.LAUNCHER_NAME):
        (tmp_path / name).write_text("x", encoding="utf-8")
    exe = tmp_path / "py" / "python.exe"
    exe.parent.mkdir()
    exe.write_text("x", encoding="utf-8")
    (exe.parent / "pythonw.exe").write_text("x", encoding="utf-8")
    calls = []

    class Res:
        returncode, stdout, stderr = 0, b"SUCCESS", b""

    def fake(args):
        calls.append(list(args))
        return Res()
    code = ipw.main(["--repo", str(tmp_path)], run=fake, out=lambda *_: None, executable=str(exe))
    assert code == 0
    writes = [c for c in calls if c[1] != "/query"]
    assert writes and all(c[:4] == ["schtasks", "/create", "/tn", "OzonSales_WeeklyProductCheck"] for c in writes)


def test_bat_runs_the_check_and_logs():
    bat = (ROOT / "run_product_weekly.bat").read_text(encoding="utf-8")
    assert "product_weekly_check.py" in bat and "product_weekly_%D%.log" in bat
    assert "Finished with exit code %RC%" in bat and "exit /b %RC%" in bat


def test_health_checks_json_has_the_weekly_check():
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    checks = data["checks"] if isinstance(data, dict) else data
    c = [c for c in checks if c["id"] == "product-weekly-check"]
    assert c and c[0]["run"] == "python product_weekly_check.py --check" and len(c[0]["why"]) > 50
    assert not c[0].get("pre_merge")
    assert checks[-1]["id"] == "stock-levels"


def test_gitignore_lists_the_weekly_files():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for name in ("product_weekly_report.json", "product_weekly_history.jsonl", "product_weekly_*.log"):
        assert name in ignore
