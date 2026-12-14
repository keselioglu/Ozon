"""Offline tests for health_stock_levels_check.py (task #394, health check `stock-levels`): the latest M&S and
H&M stock runs pushed only 0, 1 or 2. No network, no writes outside tmp_path. The pre-rule samples are the
shape of the real 2026-12-13 stock / H&M stock history lines (before task #394: no stock_cap)."""
import json
from pathlib import Path

import pytest

import health_stock_levels_check as hc

ROOT = Path(__file__).resolve().parent.parent

MS_PRE = {"date": "2026-12-13", "pages_checked": 2410, "pages_failed": 5, "products_checked": 12950,
          "products_untouched_no_url": 5500, "skipped_not_created": 2, "sizes_gone_set_to_zero": 1900,
          "wrong_url_set_to_zero": 1, "unverifiable_left_unchanged": 0, "routing_skipped": 0,
          "push_rows_ok": 25900, "push_rows_failed": 0, "products_pushed_ok": 12950, "products_push_failed": 0,
          "examples": [{"offer_id": "MS-T61004100-SIYAH-36", "sku": 1, "url": "https://ms/1",
                        "stock_before": 4, "stock_after": 15, "size": "36 (UK 8)"}],
          "comparison": {"increased": 10}, "finished_at": "2026-12-13T01:41:00"}
HM_PRE = {"date": "2026-12-13", "offers_live": 5400, "skipped_not_created": 0, "products_read": 980,
          "products_read_failed": 3, "decisions": {"in_stock": 4000, "few_left": 300, "sold_out": 900},
          "routing_skipped": 0, "push_rows_ok": 10400, "push_rows_failed": 0, "products_push_failed": 0,
          "stock_changed": 120, "examples": [{"offer_id": "HM-1185566013-S", "stock_before": 0, "stock_after": 5}]}
MS_NEW = dict(MS_PRE, date="2026-12-15", stock_cap=2, stock_levels={"0": 2000, "1": 1500, "2": 9450},
              stock_capped=8000, max_stock_pushed=2,
              examples=[{"offer_id": "MS-T61004100-SIYAH-36", "stock_before": 15, "stock_after": 2}])
HM_NEW = dict(HM_PRE, date="2026-12-15", stock_cap=2, stock_levels={"0": 900, "1": 300, "2": 4000},
              max_stock_pushed=2, examples=[{"offer_id": "HM-1185566013-S", "stock_before": 5, "stock_after": 2}])


@pytest.fixture(autouse=True)
def _no_real_rolling_history(monkeypatch, tmp_path):
    """Task #401: main() also reads hm_rolling_stock_history.jsonl next to the script; never the live one."""
    monkeypatch.setattr(hc, "HM_ROLLING_HISTORY", str(tmp_path / "no_rolling_history.jsonl"))


ROLLING = dict(HM_NEW, date="2026-12-15", apply=True, skipped=None, at="2026-12-15T10:05:00",
               finished_at="2026-12-15T10:16:40", stock_levels={"0": 30, "1": 10, "2": 60}, max_stock_pushed=2,
               examples=[{"offer_id": "HM-1185566013-S", "stock_before": 0, "stock_after": 2}])


def _write(path, lines):
    path.write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines), encoding="utf-8")
    return str(path)


# check_record / check_records ---------------------------------------------------------------------------

def test_pre_rule_lines_pass_with_a_note():
    assert hc.is_pre_rule(MS_PRE) and hc.is_pre_rule(HM_PRE)
    problems, notes = hc.check_records(MS_PRE, HM_PRE)
    assert problems == []
    assert notes == ["M&S stock 2026-12-13: run from before the 0/1/2 rule - not checked",
                     "H&M stock 2026-12-13: run from before the 0/1/2 rule - not checked"]


def test_lines_after_the_rule_pass():
    assert hc.check_records(MS_NEW, HM_NEW) == ([], [])
    # one brand from before the rule, the other after it
    problems, notes = hc.check_records(MS_NEW, HM_PRE)
    assert problems == [] and len(notes) == 1 and notes[0].startswith("H&M stock 2026-12-13")


def test_max_stock_pushed_above_two_is_a_problem():
    problems, _ = hc.check_records(dict(MS_NEW, max_stock_pushed=3), HM_NEW)
    assert problems == ["M&S stock 2026-12-15: max_stock_pushed 3 (at most 2)"]
    problems, _ = hc.check_records(MS_NEW, dict(HM_NEW, max_stock_pushed=5))
    assert problems == ["H&M stock 2026-12-15: max_stock_pushed 5 (at most 2)"]
    for ok in (0, 1, 2, None, "x", True):
        assert hc.check_records(dict(MS_NEW, max_stock_pushed=ok), HM_NEW)[0] == [], ok


def test_a_stock_level_other_than_0_1_2_is_a_problem():
    problems, _ = hc.check_records(dict(MS_NEW, stock_levels={"0": 1, "1": 2, "2": 3, "5": 4}), HM_NEW)
    assert problems == ["M&S stock 2026-12-15: stock_levels has levels other than 0/1/2 (5: 4)"]
    # an empty extra level is fine
    assert hc.check_records(dict(MS_NEW, stock_levels={"0": 1, "2": 3, "5": 0}), HM_NEW)[0] == []


def test_an_example_above_two_is_a_problem():
    rec = dict(HM_NEW, examples=[{"offer_id": "HM-1", "stock_after": 2}, {"offer_id": "HM-2", "stock_after": 5},
                                 {"offer_id": "HM-3", "stock_after": None}, "junk"])
    problems, _ = hc.check_records(MS_NEW, rec)
    assert problems == ["H&M stock 2026-12-15: example(s) pushed more than 2: HM-2 5"]


def test_all_three_problems_at_once():
    rec = dict(MS_NEW, max_stock_pushed=15, stock_levels={"15": 3},
               examples=[{"offer_id": "MS-A", "stock_after": 15}])
    problems, _ = hc.check_records(rec, HM_NEW)
    assert len(problems) == 3


def test_no_record_is_a_problem():
    assert hc.check_records(None, HM_NEW) == (["no line in stock_update_history.jsonl"], [])
    assert hc.check_records(MS_NEW, None) == (["no line in hm_stock_update_history.jsonl"], [])
    assert hc.check_records(None, None)[0] == ["no line in stock_update_history.jsonl",
                                               "no line in hm_stock_update_history.jsonl"]


def test_strange_values_never_raise():
    for rec in ({"stock_cap": 2, "stock_levels": "x", "examples": "y"}, {"stock_cap": 2, "stock_levels": None},
                {"stock_cap": None}, {"stock_cap": 2, "examples": [None, 1, {"stock_after": "9"}]}):
        problems, _ = hc.check_record("M&S", rec, "f.jsonl")
        assert problems == []


# main ---------------------------------------------------------------------------------------------------

def test_main_ok_with_pre_rule_lines(tmp_path, capsys):
    ms = _write(tmp_path / "stock_update_history.jsonl", [MS_PRE])
    hm = _write(tmp_path / "hm_stock_update_history.jsonl", [HM_PRE])
    assert hc.main(["--ms-history", ms, "--hm-history", hm]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[0] == "M&S stock 2026-12-13 (finished 2026-12-13T01:41:00): stock_levels n/a, max_stock_pushed n/a"
    assert out[1] == "H&M stock 2026-12-13: stock_levels n/a, max_stock_pushed n/a"
    assert "M&S stock 2026-12-13: run from before the 0/1/2 rule - not checked" in out
    assert "PROBLEM" not in "\n".join(out)
    assert out[-1] == "Stock levels OK"


def test_main_ok_after_the_rule(tmp_path, capsys):
    ms = _write(tmp_path / "s.jsonl", [MS_PRE, MS_NEW])
    hm = _write(tmp_path / "h.jsonl", [HM_PRE, HM_NEW, "{corrupt"])
    rolling = _write(tmp_path / "r.jsonl", [ROLLING])
    assert hc.main(["--ms-history", ms, "--hm-history", hm, "--hm-rolling-history", rolling]) == 0
    out = capsys.readouterr().out
    assert 'stock_levels {"0": 2000, "1": 1500, "2": 9450}, max_stock_pushed 2' in out
    assert "not checked" not in out
    assert out.strip().splitlines()[-1] == "Stock levels OK"


def test_main_fails_when_a_run_pushed_3(tmp_path, capsys):
    ms = _write(tmp_path / "stock_update_history.jsonl", [MS_NEW, dict(MS_NEW, max_stock_pushed=3)])
    hm = _write(tmp_path / "hm_stock_update_history.jsonl", [HM_NEW])
    assert hc.main(["--ms-history", ms, "--hm-history", hm]) == 1
    out = capsys.readouterr().out
    assert "PROBLEM: M&S stock 2026-12-15: max_stock_pushed 3 (at most 2)" in out
    assert out.strip().splitlines()[-1] == "Stock levels: 1 problem(s)"


def test_main_missing_file(tmp_path, capsys):
    hm = _write(tmp_path / "hm_stock_update_history.jsonl", [HM_NEW])
    assert hc.main(["--ms-history", str(tmp_path / "stock_update_history.jsonl"), "--hm-history", hm]) == 1
    out = capsys.readouterr().out
    assert "M&S stock: no record" in out
    assert "PROBLEM: no line in stock_update_history.jsonl" in out
    assert out.strip().splitlines()[-1] == "Stock levels: 1 problem(s)"


def test_main_writes_nothing(tmp_path):
    ms = _write(tmp_path / "stock_update_history.jsonl", [MS_NEW])
    hm = _write(tmp_path / "hm_stock_update_history.jsonl", [dict(HM_NEW, max_stock_pushed=9)])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert hc.main(["--ms-history", ms, "--hm-history", hm]) == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_last_record_skips_corrupt_lines(tmp_path):
    assert hc.last_record(str(tmp_path / "nope.jsonl")) is None
    assert hc.last_record(_write(tmp_path / "bad.jsonl", ["{not json", "[1]", ""])) is None
    assert hc.last_record(_write(tmp_path / "ok.jsonl", [MS_PRE, MS_NEW, '{"date": "2026-12-16", "x'])) == MS_NEW


def test_default_paths_are_next_to_the_script():
    assert Path(hc.MS_HISTORY) == ROOT / "stock_update_history.jsonl"
    assert Path(hc.HM_HISTORY) == ROOT / "hm_stock_update_history.jsonl"


def test_reads_the_files_the_jobs_write():
    import refresh_hm_stock
    import refresh_live_stock
    assert Path(hc.MS_HISTORY).name == refresh_live_stock.STOCK_SUMMARY_HISTORY
    assert Path(hc.HM_HISTORY).name == refresh_hm_stock.HISTORY_FILE


def test_no_network_imports():
    src = (ROOT / "health_stock_levels_check.py").read_text(encoding="utf-8")
    for name in ("requests", "ozon_client", "crawler", "cloudscraper", "urllib", "subprocess", "playwright",
                 "refresh_live_stock", "refresh_hm_stock", "warehouse_routing"):
        assert f"import {name}" not in src and f"from {name}" not in src, name


# health_checks.json -------------------------------------------------------------------------------------

def _checks():
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    return data.get("checks", data) if isinstance(data, dict) else data


def test_health_check_entry():
    checks = _checks()
    ids = [c["id"] for c in checks]
    assert ids.count("stock-levels") == 1
    assert ids[-1] == "stock-levels"                     # appended last
    check = checks[-1]
    assert isinstance(check.get("why"), str) and check["why"].strip() and "2026-12-14" in check["why"]
    assert check["run"] == "python health_stock_levels_check.py"
    assert isinstance(check.get("timeout_s"), int) and check["timeout_s"] > 0
    assert check.get("enabled", True) is not False
    assert not check.get("pre_merge")                    # it checks live data, not code
    assert check.get("kind", "command") == "command"
    assert (ROOT / "health_stock_levels_check.py").is_file()
    # the positional rule of the ms-identity test still holds
    assert ids.index("ms-identity") == ids.index("log-price") + 1


# task #401: the H&M rolling job's history is a third source ---------------------------------------------

def test_rolling_history_missing_is_a_note_not_a_failure(tmp_path, capsys):
    ms = _write(tmp_path / "s.jsonl", [MS_NEW])
    hm = _write(tmp_path / "h.jsonl", [HM_NEW])
    assert hc.main(["--ms-history", ms, "--hm-history", hm,
                    "--hm-rolling-history", str(tmp_path / "missing.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "H&M rolling stock: no run recorded in missing.jsonl - not checked" in out
    assert out.strip().splitlines()[-1] == "Stock levels OK"
    # the default path (autouse: a missing tmp file) is a note too
    assert hc.main(["--ms-history", ms, "--hm-history", hm]) == 0


def test_rolling_history_uses_the_last_pushing_run(tmp_path, capsys):
    dry = dict(ROLLING, apply=False, max_stock_pushed=9)          # a dry run pushes nothing: not checked
    skipped = dict(ROLLING, skipped="the H&M Chrome is in use by another job", max_stock_pushed=None)
    path = tmp_path / "hm_rolling_stock_history.jsonl"
    _write(path, [ROLLING, dry, skipped, "{corrupt"])
    assert hc.last_pushed_record(str(path)) == ROLLING
    assert hc.last_pushed_record(str(tmp_path / "nope.jsonl")) is None
    assert hc.last_pushed_record(_write(tmp_path / "only_dry.jsonl", [dry])) is None
    ms = _write(tmp_path / "s.jsonl", [MS_NEW])
    hm = _write(tmp_path / "h.jsonl", [HM_NEW])
    assert hc.main(["--ms-history", ms, "--hm-history", hm, "--hm-rolling-history", str(path)]) == 0
    out = capsys.readouterr().out
    assert 'H&M rolling stock 2026-12-15 (finished 2026-12-15T10:16:40): stock_levels {"0": 30, "1": 10, "2": 60}' in out


def test_rolling_run_that_pushed_3_fails(tmp_path, capsys):
    bad = dict(ROLLING, max_stock_pushed=3)
    ms = _write(tmp_path / "s.jsonl", [MS_NEW])
    hm = _write(tmp_path / "h.jsonl", [HM_NEW])
    rolling = _write(tmp_path / "r.jsonl", [bad])
    assert hc.main(["--ms-history", ms, "--hm-history", hm, "--hm-rolling-history", rolling]) == 1
    out = capsys.readouterr().out
    assert "PROBLEM: H&M rolling stock 2026-12-15: max_stock_pushed 3 (at most 2)" in out


def test_rolling_default_path_is_the_jobs_history():
    import hm_rolling_stock
    assert hc.HM_ROLLING_HISTORY_NAME == hm_rolling_stock.HISTORY_FILE
    assert Path(hc.HERE) == ROOT
