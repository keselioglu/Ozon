"""Offline tests for health_ms_identity_check.py (task #346, health check `ms-identity`). No network, no
writes outside tmp_path. Sample lines are the real 2026-12-01 / 12-04 stock and 12-06 / 12-08 price lines."""
import json
from pathlib import Path

import health_ms_identity_check as hc

ROOT = Path(__file__).resolve().parent.parent

STOCK_1201 = {"date": "2026-12-01", "pages_checked": 2274, "pages_failed": 6, "products_checked": 12505,
              "products_untouched_no_url": 4363, "skipped_not_created": 760, "sizes_gone_set_to_zero": 2056,
              "wrong_url_set_to_zero": 1, "routing_skipped": 0, "push_rows_ok": 25010, "push_rows_failed": 0,
              "products_pushed_ok": 12505, "products_push_failed": 0}
STOCK_1204 = {"date": "2026-12-04", "pages_checked": 2403, "pages_failed": 6, "products_checked": 12920,
              "products_untouched_no_url": 5539, "skipped_not_created": 2, "sizes_gone_set_to_zero": 1922,
              "wrong_url_set_to_zero": 1789, "routing_skipped": 0, "push_rows_ok": 25840, "push_rows_failed": 0,
              "products_pushed_ok": 12920, "products_push_failed": 0}
PRICE_1206 = {"date": "2026-12-06", "finished_at": "2026-12-06T06:28:40", "urls_checked": 2406,
              "urls_failed": 516, "prices_checked": 11040, "prices_changed": 0}
PRICE_1208 = {"date": "2026-12-08", "finished_at": "2026-12-08T06:31:40", "urls_checked": 2408,
              "urls_failed": 8, "prices_checked": 12816, "prices_changed": 29}


def _write(path, lines):
    path.write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines), encoding="utf-8")
    return str(path)


# check_records ------------------------------------------------------------------------------------------

def test_normal_lines_have_no_problems():
    assert hc.MAX_BAD == 50
    assert hc.check_records(STOCK_1201, PRICE_1208) == []


def test_incident_stock_line_is_a_problem():
    problems = hc.check_records(STOCK_1204, PRICE_1208)
    assert problems == ["M&S stock 2026-12-04: 1789 offer(s) set to 0 as wrong URL + 0 left unchanged "
                        "without an article code (max 50)"]


def test_incident_price_line_is_a_problem():
    problems = hc.check_records(STOCK_1201, PRICE_1206)
    assert len(problems) == 1
    assert "M&S prices 2026-12-06" in problems[0] and "516" in problems[0] and "max 50" in problems[0]


def test_unverifiable_stock_counts_with_wrong_url():
    rec = dict(STOCK_1201, wrong_url_set_to_zero=0, unverifiable_left_unchanged=60)
    problems = hc.check_records(rec, PRICE_1208)
    assert problems == ["M&S stock 2026-12-01: 0 offer(s) set to 0 as wrong URL + 60 left unchanged "
                        "without an article code (max 50)"]
    # the two add up
    assert hc.check_records(dict(STOCK_1201, wrong_url_set_to_zero=30, unverifiable_left_unchanged=21),
                            PRICE_1208) != []


def test_unverifiable_prices_count_with_failed_urls():
    problems = hc.check_records(STOCK_1201, dict(PRICE_1208, urls_failed=0, urls_unverifiable=51))
    assert len(problems) == 1 and "51 unverifiable" in problems[0]
    assert hc.check_records(STOCK_1201, dict(PRICE_1208, urls_failed=26, urls_unverifiable=25)) != []


def test_pages_failed_over_the_limit_is_a_problem():
    problems = hc.check_records(dict(STOCK_1201, pages_failed=51), PRICE_1208)
    assert problems == ["M&S stock 2026-12-01: 51 page(s) failed (max 50)"]


def test_exactly_the_limit_passes():
    stock = dict(STOCK_1201, wrong_url_set_to_zero=30, unverifiable_left_unchanged=20, pages_failed=50)
    price = dict(PRICE_1208, urls_failed=25, urls_unverifiable=25)
    assert hc.check_records(stock, price) == []
    assert hc.check_records(dict(STOCK_1201, wrong_url_set_to_zero=50), dict(PRICE_1208, urls_failed=50)) == []


def test_missing_keys_count_zero():
    assert hc.check_records({"date": "2026-12-01"}, {"date": "2026-12-01"}) == []
    assert hc.check_records(dict(STOCK_1201, wrong_url_set_to_zero=None), dict(PRICE_1208, urls_failed="x")) == []


def test_limit_argument():
    assert hc.check_records(STOCK_1201, PRICE_1208, limit=5) != []      # pages_failed 6, urls_failed 8
    assert hc.check_records(STOCK_1204, PRICE_1206, limit=2000) == []


def test_no_record_is_a_problem():
    assert hc.check_records(None, PRICE_1208) == ["no line in stock_update_history.jsonl"]
    assert hc.check_records(STOCK_1201, None) == ["no line in price_refresh_history.jsonl"]
    assert hc.check_records(None, None) == ["no line in stock_update_history.jsonl",
                                            "no line in price_refresh_history.jsonl"]


# last_record --------------------------------------------------------------------------------------------

def test_last_record_missing_or_empty_file(tmp_path):
    assert hc.last_record(str(tmp_path / "nope.jsonl")) is None
    assert hc.last_record(_write(tmp_path / "empty.jsonl", [])) is None


def test_last_record_only_corrupt_lines(tmp_path):
    assert hc.last_record(_write(tmp_path / "bad.jsonl", ["{not json", "[1, 2]", "42", "", '"text"'])) is None


def test_last_record_skips_trailing_corrupt_line(tmp_path):
    path = _write(tmp_path / "s.jsonl", [STOCK_1204, STOCK_1201, '{"date": "2026-12-02", "pages_ch'])
    assert hc.last_record(path) == STOCK_1201
    path = _write(tmp_path / "t.jsonl", [STOCK_1201, STOCK_1204, "", "[]"])
    assert hc.last_record(path) == STOCK_1204


# main ---------------------------------------------------------------------------------------------------

def test_main_ok(tmp_path, capsys):
    stock = _write(tmp_path / "stock_update_history.jsonl", [STOCK_1204, STOCK_1201])
    price = _write(tmp_path / "price_refresh_history.jsonl", [PRICE_1206, PRICE_1208])
    assert hc.main(["--stock-history", stock, "--price-history", price]) == 0
    out = capsys.readouterr().out
    assert "2026-12-01" in out and "wrong_url_set_to_zero 1" in out and "pages_failed 6" in out
    assert "2026-12-08" in out and "urls_failed 8" in out
    assert "PROBLEM" not in out
    assert out.strip().splitlines()[-1] == "M&S identity OK"


def test_main_problem(tmp_path, capsys):
    stock = _write(tmp_path / "stock_update_history.jsonl", [STOCK_1201, STOCK_1204, "{corrupt"])
    price = _write(tmp_path / "price_refresh_history.jsonl", [PRICE_1206])
    assert hc.main(["--stock-history", stock, "--price-history", price]) == 1
    out = capsys.readouterr().out
    assert "PROBLEM: M&S stock 2026-12-04: 1789 offer(s) set to 0 as wrong URL" in out
    assert "PROBLEM: M&S prices 2026-12-06: 516 URL(s) failed" in out
    assert out.strip().splitlines()[-1] == "M&S identity: 2 problem(s)"


def test_main_missing_file(tmp_path, capsys):
    price = _write(tmp_path / "price_refresh_history.jsonl", [PRICE_1208])
    assert hc.main(["--stock-history", str(tmp_path / "stock_update_history.jsonl"),
                    "--price-history", price]) == 1
    out = capsys.readouterr().out
    assert "PROBLEM: no line in stock_update_history.jsonl" in out
    assert out.strip().splitlines()[-1] == "M&S identity: 1 problem(s)"


def test_main_writes_nothing(tmp_path):
    stock = _write(tmp_path / "stock_update_history.jsonl", [STOCK_1201])
    price = _write(tmp_path / "price_refresh_history.jsonl", [PRICE_1208])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    hc.main(["--stock-history", stock, "--price-history", price])
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_default_paths_are_next_to_the_script():
    assert Path(hc.STOCK_HISTORY) == ROOT / "stock_update_history.jsonl"
    assert Path(hc.PRICE_HISTORY) == ROOT / "price_refresh_history.jsonl"


def test_no_network_imports():
    src = (ROOT / "health_ms_identity_check.py").read_text(encoding="utf-8")
    for name in ("requests", "ozon_client", "crawler", "cloudscraper", "urllib", "subprocess"):
        assert f"import {name}" not in src and f"from {name}" not in src, name


# health_checks.json -------------------------------------------------------------------------------------

def _checks():
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    return data.get("checks", data) if isinstance(data, dict) else data


def test_health_check_entry():
    checks = _checks()
    ids = [c["id"] for c in checks]
    assert ids.count("ms-identity") == 1
    assert ids.index("ms-identity") == ids.index("log-price") + 1
    check = checks[ids.index("ms-identity")]
    assert isinstance(check.get("why"), str) and check["why"].strip() and "2026-12-02" in check["why"]
    assert check["run"] == "python health_ms_identity_check.py"
    assert isinstance(check.get("timeout_s"), int) and check["timeout_s"] > 0
    assert check.get("enabled", True) is not False
    assert not check.get("pre_merge")              # it checks live data, not code
    assert check.get("kind", "command") == "command"
    assert (ROOT / "health_ms_identity_check.py").is_file()


def test_other_checks_unchanged():
    by_id = {c["id"]: c for c in _checks()}
    for cid in ("unit-tests", "job-ms-stock", "log-ms-stock", "job-new-products", "log-new-products",
                "job-price", "log-price", "job-fix-errors", "log-fix-errors", "job-content", "log-content",
                "job-hm-rolling", "hm-rolling-stock"):
        assert cid in by_id, cid
        assert by_id[cid].get("enabled", True) is not False, cid
    # task #401: the 02:00 H&M stock burst is retired; its checks are disabled with a reason and replaced by
    # job-hm-rolling / hm-rolling-stock (the every-30-min OzonSales_HMRollingStock)
    for cid in ("job-hm-stock", "log-hm-stock"):
        assert by_id[cid].get("enabled") is False, cid
        assert "OzonSales_HMRollingStock" in by_id[cid]["disabled_reason"], cid
    # overview: disabled by the owner 2026-12-11 (opened a UAT task almost daily); re-enable only if the owner asks
    assert "overview" in by_id
    overview = by_id["overview"]
    assert overview.get("enabled") is False
    reason = overview.get("disabled_reason")
    assert isinstance(reason, str) and reason.strip() and "2026-12-11" in reason
    assert overview["run"] == "python health_overview_check.py"
    assert (ROOT / "health_overview_check.py").is_file()
    assert by_id["log-ms-stock"]["must_match"] == ["^Done\\. \\d+ updated", "Finished with exit code 0\\s*$"]
    assert by_id["log-price"]["must_match"] == ["^Done\\. [\\d,]+ products updated",
                                               "Finished with exit code 0\\s*$"]
    assert by_id["unit-tests"]["pre_merge"] is True
    assert by_id["unit-tests"]["run"] == "python -m pytest -q -p no:cacheprovider tests"
