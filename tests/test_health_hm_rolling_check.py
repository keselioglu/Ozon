"""Offline tests for health_hm_rolling_check.py (task #401, health check `hm-rolling-stock`): the H&M stock
check runs around the clock, every live H&M product has a good check within the cycle + 12 h, and today's
price run pushed H&M with >= 80% fresh costs. No network, no writes outside tmp_path."""
import json
import sys
import types
from datetime import datetime
from pathlib import Path

try:
    import set_margin_floor_prices  # noqa: F401  (untracked helper on the live PC)
except ImportError:
    stub = types.ModuleType("set_margin_floor_prices")
    stub.fetch_all_prices = lambda: []
    sys.modules["set_margin_floor_prices"] = stub

import daily_price_update  # noqa: E402
import health_hm_rolling_check as hc  # noqa: E402
import product_register as pr  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 16, 11, 0)


def _write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return str(path)


def _row(code, last_good, first_seen="2026-12-01T09:00:00"):
    checks = {}
    if last_good:
        checks["stock"] = {"last_at": last_good, "last_good_at": last_good, "result": "in_stock",
                           "job": "hm_rolling", "next_due": None}
    return {"brand": "H&M", "code": code, "group": code[:7], "offers": [f"HM-{code}-S"], "first_seen": first_seen,
            "checks": checks}


def _register(path, rows, ms=True):
    products = {f"H&M:{r['code']}": r for r in rows}
    if ms:
        products["M&S:u"] = {"brand": "M&S", "code": "T1", "group": "T1", "offers": ["MS-T1-S"], "checks": {}}
    path.write_text(json.dumps({"version": 1, "built_at": "2026-12-16T01:40:00", "live_sources": {},
                                "products": products}), encoding="utf-8")
    return str(path)


RUN = {"date": "2026-12-16", "at": "2026-12-16T10:35:04", "finished_at": "2026-12-16T10:41:12", "apply": True,
       "skipped": None}
PRICE = {"date": "2026-12-16", "finished_at": "2026-12-16T05:22:00", "pushed_ok": 9000,
         "by_brand": {"M&S": {"pushed_ok": 2000, "fresh_share": 0.99},
                      "H&M": {"pushed_ok": 7000, "fresh_share": 0.97, "cost_max_age_hours": 84.0}},
         "skipped_brands": {}, "hm_pushed": True}


def _files(tmp_path, runs=(RUN,), rows=None, prices=(PRICE,)):
    rows = rows if rows is not None else [_row("1234567001", "2026-12-15T22:05:00"),
                                          _row("7654321001", "2026-12-13T12:00:00")]   # 71 h ago: fine
    return ["--history", _write_jsonl(tmp_path / "h.jsonl", list(runs)),
            "--register", _register(tmp_path / "product_register.json", rows),
            "--price-history", _write_jsonl(tmp_path / "p.jsonl", list(prices)), "--now", NOW.isoformat()]


def test_all_ok(tmp_path, capsys):
    assert hc.main(_files(tmp_path)) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out == ["H&M rolling runs: newest 2026-12-16T10:41:12 (apply, done)",
                   "H&M products: 2 live, 0 without a good check in the last 84 h",
                   "H&M prices 2026-12-16: pushed 7000, fresh_share 0.97, cost max age 84 h",
                   "H&M Chrome window: no run with window data yet (runs from before task #422) - not checked",
                   "H&M rolling stock OK"]


def test_a_stale_newest_run_fails(tmp_path, capsys):
    old = dict(RUN, finished_at="2026-12-16T08:59:00")
    assert hc.main(_files(tmp_path, runs=[old])) == 1
    out = capsys.readouterr().out
    assert "PROBLEM: the newest H&M rolling run finished 2.0 h ago (more than 2 h)" in out
    assert out.strip().splitlines()[-1] == "H&M rolling stock: 1 problem(s)"
    # exactly 2 h ago passes; a skipped run still counts as a run (the job is alive)
    assert hc.main(_files(tmp_path, runs=[dict(RUN, finished_at="2026-12-16T09:00:00")])) == 0
    assert hc.main(_files(tmp_path, runs=[dict(RUN, skipped="the H&M Chrome is in use by another job")])) == 0
    assert hc.main(_files(tmp_path, runs=[])) == 1
    assert "no run of hm_rolling_stock.py recorded" in capsys.readouterr().out


def test_a_product_without_a_good_check_in_84_h_fails_and_is_named(tmp_path, capsys):
    rows = [_row(f"10000{i:02d}001", "2026-12-12T22:59:00") for i in range(7)]      # 84 h 1 min ago
    rows += [_row("2000000001", None, first_seen="2026-12-16T09:00:00"),            # new: not yet due
             _row("3000000001", None, first_seen="2026-12-12T10:00:00"),            # never checked, too old
             _row("4000000001", "2026-12-12T23:00:00")]                             # exactly 84 h: fine
    assert hc.main(_files(tmp_path, rows=rows)) == 1
    out = capsys.readouterr().out
    assert ("PROBLEM: 8 live H&M product(s) without a good stock check in 84 h (e.g. 3000000001, 1000000001, "
            "1000001001, 1000002001, 1000003001)") in out
    assert "H&M products: 10 live, 8 without a good check in the last 84 h" in out


def test_the_cycle_follows_the_settings(tmp_path, capsys):
    args = _files(tmp_path, rows=[_row("1234567001", "2026-12-15T12:00:00")])           # 23 h ago
    (tmp_path / pr.SETTINGS_FILE).write_text(json.dumps({"H&M": {"stock": {"cycle_hours": 10}}}), encoding="utf-8")
    assert hc.main(args) == 1
    assert "without a good stock check in 22 h" in capsys.readouterr().out


def test_missing_list_or_no_h_and_m_rows_fail(tmp_path, capsys):
    args = _files(tmp_path)
    args[args.index("--register") + 1] = str(tmp_path / "missing.json")
    assert hc.main(args) == 1
    assert "PROBLEM: product_register.json missing or corrupt" in capsys.readouterr().out
    assert hc.main(_files(tmp_path, rows=[])) == 1
    assert "PROBLEM: no live H&M row in the products list" in capsys.readouterr().out


def test_price_run_without_h_and_m_or_below_80_percent_fails(tmp_path, capsys):
    skipped = dict(PRICE, by_brand={"M&S": PRICE["by_brand"]["M&S"]}, hm_pushed=False,
                   skipped_brands={"H&M": "only 41% of H&M costs no older than 84 h (need >= 80%)"})
    assert hc.main(_files(tmp_path, prices=[PRICE, skipped])) == 1        # the newest line of today counts
    out = capsys.readouterr().out
    assert "PROBLEM: today's price run did not push H&M (only 41% of H&M costs no older than 84 h" in out
    low = dict(PRICE, by_brand=dict(PRICE["by_brand"], **{"H&M": dict(PRICE["by_brand"]["H&M"], fresh_share=0.79)}))
    assert hc.main(_files(tmp_path, prices=[low])) == 1
    assert "PROBLEM: today's H&M fresh_share 0.79 is below 0.80" in capsys.readouterr().out
    edge = dict(PRICE, by_brand=dict(PRICE["by_brand"], **{"H&M": dict(PRICE["by_brand"]["H&M"], fresh_share=0.8)}))
    assert hc.main(_files(tmp_path, prices=[edge])) == 0
    assert hc.main(_files(tmp_path, prices=[dict(PRICE, date="2026-12-15")])) == 1
    assert "PROBLEM: no price run recorded for 2026-12-16" in capsys.readouterr().out


def test_writes_nothing_and_reads_the_jobs_files(tmp_path):
    args = _files(tmp_path, runs=[dict(RUN, finished_at="2026-12-15T01:00:00")])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert hc.main(args) == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    import hm_rolling_stock
    assert Path(hc.HISTORY) == ROOT / hm_rolling_stock.HISTORY_FILE
    assert Path(hc.REGISTER) == ROOT / pr.REGISTER_FILE
    assert Path(hc.PRICE_HISTORY) == ROOT / daily_price_update.HISTORY_FILE
    assert hc.MIN_FRESH_SHARE == daily_price_update.MIN_FRESH_SHARE
    assert hc.EXTRA_HOURS == daily_price_update.HM_COST_EXTRA_HOURS == 12
    src = (ROOT / "health_hm_rolling_check.py").read_text(encoding="utf-8")
    for bad in ("requests", "urllib", "ozon_client", "playwright", "subprocess", "hm_site", "refresh_hm_stock"):
        assert f"import {bad}" not in src and f"from {bad}" not in src, bad


def test_health_check_entries():
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    by = {c["id"]: c for c in checks}
    job = by["job-hm-rolling"]
    assert job["kind"] == "scheduled_task" and job["task"] == "OzonSales_HMRollingStock" and job["why"].strip()
    chk = by["hm-rolling-stock"]
    assert chk["run"] == "python health_hm_rolling_check.py" and chk["why"].strip() and "task #401" in chk["why"]
    assert chk.get("kind", "command") == "command" and isinstance(chk["timeout_s"], int)
    for c in (job, chk):
        assert not c.get("pre_merge") and c.get("enabled", True) is not False
    for cid in ("job-hm-stock", "log-hm-stock"):
        assert by[cid]["enabled"] is False
        assert by[cid]["disabled_reason"] == ("task #399: retired, H&M stock is checked every 30 min by "
                                              "OzonSales_HMRollingStock (checks job-hm-rolling, hm-rolling-stock)")
    assert [c["id"] for c in checks][-1] == "stock-levels"


# --- part d (task #422): the hidden H&M Chrome never shows a window or takes the focus ----------------------

WIN = {"mode": "hidden", "watched": True, "scans": 30, "windows_hidden": 1, "visible_seen": 1,
       "visible_at_close": 0, "foreground_taken": False}


def test_window_ok_line(tmp_path, capsys):
    assert hc.main(_files(tmp_path, runs=[dict(RUN, chrome_window=WIN)])) == 0
    out = capsys.readouterr().out.splitlines()
    assert ("H&M Chrome window: hidden in the 2026-12-16T10:35:04 run (1 window(s) hidden, foreground taken: no, "
            "visible at close: 0)") in out and out[-1] == "H&M rolling stock OK"


def test_window_took_the_focus_or_stayed_visible_fails(tmp_path, capsys):
    runs = [dict(RUN, chrome_window=dict(WIN, foreground_taken=True, visible_at_close=2))]
    assert hc.main(_files(tmp_path, runs=runs)) == 1
    out = capsys.readouterr().out.splitlines()
    assert "PROBLEM: H&M Chrome window took the focus in the 2026-12-16T10:35:04 run (foreground_taken)" in out
    assert ("PROBLEM: H&M Chrome window showed on screen in the 2026-12-16T10:35:04 run (2 still visible at "
            "close)") in out
    assert out[-1] == "H&M rolling stock: 2 problem(s)"


def test_window_uses_the_newest_done_run_with_data_and_notes_missing_data():
    bad = dict(RUN, chrome_window=dict(WIN, foreground_taken=True))
    skipped = dict(RUN, skipped="quiet hours", chrome_window=None)
    failed = dict(RUN, error="boom", chrome_window=dict(WIN, visible_at_close=1))
    good = dict(RUN, at="2026-12-16T11:05:00", chrome_window=WIN)
    assert hc.check_window([bad, good, skipped, failed])[0] == []
    assert len(hc.check_window([good, bad, skipped])[0]) == 1
    problems, line = hc.check_window([RUN, skipped, dict(RUN, chrome_window="x")])
    assert problems == [] and "not checked" in line
    problems, line = hc.check_window([dict(RUN, chrome_window=dict(WIN, watched=False, windows_hidden=0))])
    assert problems == [] and line.endswith("- not watched (no Win32)")


def test_window_part_is_in_the_why():
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    why = next(c for c in checks if c["id"] == "hm-rolling-stock")["why"]
    assert "Task #422" in why and "foreground_taken" in why
