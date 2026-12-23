"""Offline tests for health_product_details_check.py (task #438): the reader is alive, H&M is not blocked for
the day, and waiting products get read (M&S within 26 h, H&M within 48 h). Read-only; tmp files only."""
import json
from datetime import datetime
from pathlib import Path

import health_product_details_check as hc
import product_db as pdb
import product_details_reader as pdr

ROOT = Path(__file__).resolve().parent.parent
NOW = "2026-12-21T11:00:00"


def entry(brand, n, **kw):
    if brand == "M&S":
        e = {"brand": "M&S", "url": f"https://www.marksandspencer.com.tr/u-{n}/", "article": f"T4100{n:04d}",
             "sku": f"90000{n:04d}"}
    else:
        e = {"brand": "H&M", "article": f"13{n:05d}001", "sku": None, "url": None}
    e.update(name=f"Elbise {n}", department="Women", category="Dress", label="Dress", supported=True,
             on_ozon=False, price_try=500.0, sizes=3, offers=2, source="x")
    e["key"] = e.get("url") or e["article"]
    e.update(kw)
    return e


def make_db(entries):
    _, err = pdb.sync_from_site_products({"built_at": "2026-12-19T00:30:00", "sources": {}, "products": entries},
                                         now="2026-12-19T00:30:00")
    assert err is None
    return pdb.db_path()


def read(brand, key, at):
    conn = pdb.connect(pdb.db_path())
    row = dict(conn.execute("SELECT * FROM products WHERE brand = ? AND product_key = ?", (brand, key)).fetchone())
    pdr.store_ok(conn, row, {"name": "x"}, datetime.fromisoformat(at))
    conn.close()


def history(*lines):
    with open(pdr.HISTORY_FILE, "w", encoding="utf-8") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")


def run(capsys, now=NOW):
    code = hc.main(["--now", now])
    return code, capsys.readouterr().out.strip().splitlines()


def test_ok_when_running_and_reading(capsys):
    make_db([entry("M&S", 1), entry("M&S", 2), entry("H&M", 1), entry("H&M", 2)])
    read("M&S", "900000001", "2026-12-21T09:20:00")
    read("H&M", "1300001001", "2026-12-19T12:20:00")          # 46.7 h ago: inside H&M's 48 h
    history({"date": "2026-12-21", "at": "2026-12-21T10:20:00", "finished_at": "2026-12-21T10:27:00"})
    code, out = run(capsys)
    assert code == 0 and out[-1] == "Product details OK"
    assert out[0].startswith("runs: last run 2026-12-21T10:27")
    assert any(ln.startswith("M&S: details stored for 1 product(s), last good read 2026-12-21T09:20; waiting 1 "
                             "(1 due now)") for ln in out)


def test_a_skipped_run_counts_as_alive_and_nothing_waiting_passes(capsys):
    make_db([entry("M&S", 1, on_ozon=True), entry("H&M", 1, label="Socks")])
    with open(pdr.RULES_FILE, "w", encoding="utf-8") as f:
        json.dump({"priorities": {"H&M/Socks": "never"}}, f)
    history({"date": "2026-12-21", "at": "2026-12-21T10:50:00", "finished_at": "2026-12-21T10:50:01",
             "skipped": True})
    code, out = run(capsys)
    assert code == 0 and out[-1] == "Product details OK"
    assert any("H&M:" in ln and "1 in categories set to never" in ln for ln in out)


def test_fails_when_the_reader_stopped_and_night_exemption(capsys):
    make_db([entry("M&S", 1, on_ozon=True), entry("H&M", 1, on_ozon=True)])
    history({"date": "2026-12-21", "at": "2026-12-21T07:20:00", "finished_at": "2026-12-21T07:25:00"})
    code, out = run(capsys)                                    # 3 h 35 min ago
    assert code == 1 and out[-1] == "Product details: 1 problem(s)"
    assert any(ln.startswith("PROBLEM: the last run ended 3.6 h ago") for ln in out)
    history({"date": "2026-12-21", "at": "2026-12-21T07:50:00", "finished_at": "2026-12-21T08:00:00"})
    assert run(capsys)[0] == 0                                 # exactly 3 h passes
    history({"date": "2026-12-20", "at": "2026-12-20T20:20:00"})
    code, out = run(capsys, "2026-12-21T07:00:00")            # the night: not checked
    assert code == 0 and "not checked" in out[0]
    code, out = run(capsys, "2026-12-21T07:30:00")
    assert code == 1
    history()
    code, out = run(capsys)
    assert code == 1 and any("no run in product_details_history.jsonl" in ln for ln in out)


def test_fails_when_hm_is_stopped_for_the_day(capsys):
    make_db([entry("M&S", 1, on_ozon=True), entry("H&M", 1, on_ozon=True)])
    line = {"date": "2026-12-21", "at": "2026-12-21T10:20:00", "finished_at": "2026-12-21T10:21:00"}
    history(line)
    with open(pdr.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "hm": {"day": "2026-12-21", "stopped_today": True, "blocked_groups_today": 3}}, f)
    code, out = run(capsys)
    assert code == 1 and any(ln.startswith("PROBLEM: H&M answered 403 in 3 groups in a row today") for ln in out)
    assert "H&M blocks today: 3 blocked group(s), stopped for the day: yes" in out
    with open(pdr.STATE_FILE, "w", encoding="utf-8") as f:     # yesterday's stop is over
        json.dump({"version": 1, "hm": {"day": "2026-12-20", "stopped_today": True}}, f)
    assert run(capsys)[0] == 0
    history(dict(line, hm={"stopped_today": True}))            # the history says so too
    assert run(capsys)[0] == 1


def test_fails_when_waiting_products_are_not_read(capsys):
    make_db([entry("M&S", 1), entry("M&S", 2), entry("H&M", 1), entry("H&M", 2)])
    history({"date": "2026-12-21", "at": "2026-12-21T10:20:00", "finished_at": "2026-12-21T10:21:00"})
    code, out = run(capsys)                                    # nothing ever read
    assert code == 1 and out[-1] == "Product details: 2 problem(s)"
    assert any(ln.startswith("PROBLEM: M&S: 2 product(s) wait for their details and none was read in the last "
                             "26 h (last good read never)") for ln in out)
    read("M&S", "900000001", "2026-12-20T08:59:00")           # 26 h 1 min ago
    read("H&M", "1300001001", "2026-12-19T10:59:00")          # 48 h 1 min ago
    code, out = run(capsys)
    assert code == 1 and out[-1] == "Product details: 2 problem(s)"
    read("M&S", "900000002", "2026-12-20T09:00:00")           # exactly 26 h, and nothing waits any more
    read("H&M", "1300002001", "2026-12-19T11:00:00")
    code, out = run(capsys)
    assert code == 0 and out[-1] == "Product details OK"


def test_missing_database_is_a_problem(capsys):
    history({"date": "2026-12-21", "at": "2026-12-21T10:20:00"})
    code, out = run(capsys)
    assert code == 1 and any("product_db.sqlite missing" in ln for ln in out)


def test_health_checks_json_has_both_checks_with_a_why():
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    by_id = {c["id"]: c for c in checks}
    job, details = by_id["job-product-details"], by_id["product-details"]
    assert job["kind"] == "scheduled_task" and job["task"] == "OzonSales_ProductDetails" and len(job["why"]) > 50
    assert details["run"] == "python health_product_details_check.py" and len(details["why"]) > 50
    assert not job.get("pre_merge") and not details.get("pre_merge")
    assert [c["id"] for c in checks][-1] == "stock-levels"


def test_stopped_reader_names_a_disabled_task():
    """Task #469: the 'stopped running' problem says when Task Scheduler shows the task disabled (read-only)."""
    make_db([entry("M&S", 1, on_ozon=True), entry("H&M", 1, on_ozon=True)])
    history({"date": "2026-12-22", "at": "2026-12-22T16:00:00", "finished_at": "2026-12-22T16:06:00"})
    calls = []

    def fake(status):
        def run(args, timeout=None, cwd=None):
            calls.append(list(args))
            assert args[:2] == ["schtasks", "/query"]                # read-only
            if "/xml" in args:
                class R: returncode, stdout = 1, b""
                return R()
            class C: returncode, stdout = 0, f'"\\{hc.TASK_NAME}","N/A","{status}"'.encode()
            return C()
        return run
    _, problems = hc.check(now="2026-12-23T11:00:00", task_run=fake("Disabled"))
    assert len(problems) == 1 and problems[0].startswith("the last run ended 18.9 h ago")
    assert problems[0].endswith(hc.DISABLED_HINT) and "is disabled" in problems[0]
    _, problems = hc.check(now="2026-12-23T11:00:00", task_run=fake("Ready"))
    assert len(problems) == 1 and "is disabled" not in problems[0]
    assert all(c[:2] == ["schtasks", "/query"] for c in calls)
    assert hc.task_disabled(lambda *a, **k: (_ for _ in ()).throw(OSError("x"))) is False


def test_disabled_hint_only_when_too_old():
    make_db([entry("M&S", 1, on_ozon=True), entry("H&M", 1, on_ozon=True)])
    history({"date": "2026-12-23", "at": "2026-12-23T10:20:00", "finished_at": "2026-12-23T10:30:00"})

    def boom(*a, **k):
        raise AssertionError("no schtasks query while the reader is alive")
    _, problems = hc.check(now="2026-12-23T11:00:00", task_run=boom)
    assert problems == []
