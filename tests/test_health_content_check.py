"""Offline tests for health_content_check.py (task #396, health check `content-descriptions`). No network, no writes
outside tmp_path. The pre-#396 log is the real 2026-12-14 content_daily log's shape."""
import json
import re
from datetime import date
from pathlib import Path

import pytest

import health_content_check as hc
import improve_content as ic

ROOT = Path(__file__).resolve().parent.parent
DAY = "2026-12-15"

LOG_1214 = """[14/12/2026  7:30:02,28] Content development: longer descriptions, max 150 offers
content_rating_snapshot.json missing or not from today -- running content_rating.py first...
Yesterday's batch: no verified offers to compare.
2562 group(s) rated, 2562 in cooldown, 0 candidate(s)
Only: annotation
Done. 0 groups / 0 offers improved (photos 0, videos 0, rich 0, size-table 0, attrs 0), 0 failed, descriptions 0, avg rating n/a -> n/a (yesterday's batch).
[14/12/2026  7:31:55,43] Finished with exit code 0
"""


def _log(ms, hm=None, extra=""):
    lines = ["[15/12/2026  7:30:02,28] Content development", extra]
    lines.append(ic.format_descriptions_line(dict(ic.new_stats(), desc_candidates=ms[0], annotation=ms[1])))
    if hm is not None:
        lines.append(ic.format_descriptions_line(dict(ic.new_stats(), desc_candidates=hm[0], annotation=hm[1]),
                                                 brand="H&M"))
    lines.append(ic.format_done_line(ic.new_stats()))
    lines.append("[15/12/2026  9:30:00,00] Finished with exit code 0")
    return "\n".join(x for x in lines if x) + "\n"


def _write(tmp_path, log_text=None, entries=None, day=DAY):
    if log_text is not None:
        (tmp_path / hc.LOG_NAME.format(date=day)).write_text(log_text, encoding="utf-8")
    if entries is not None:
        (tmp_path / hc.CONTENT_LOG).write_text(
            "".join((e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)) + "\n" for e in entries),
            encoding="utf-8")


def _offer(oid, chars, day=DAY, **kw):
    e = {"type": "offer", "date": day, "offer_id": oid, "verified": True, "annotation_chars": chars}
    e.update(kw)
    return e


def _run(tmp_path, capsys, *argv):
    rc = hc.main(["--date", DAY, "--log-dir", str(tmp_path), *argv])
    return rc, capsys.readouterr().out.strip().splitlines()


# --- (a) the Descriptions line ------------------------------------------------------------------------------

def test_the_job_line_is_what_the_check_reads():
    line = ic.format_descriptions_line(dict(ic.new_stats(), desc_candidates=12, annotation=11))
    assert hc.DESCRIPTIONS_RE.match(line).groups() == ("M&S", "12", "11")
    dry = ic.format_descriptions_line(dict(ic.new_stats(), desc_candidates=12, annotation=0), dry_run=True)
    assert hc.DESCRIPTIONS_RE.match(dry) is None                 # a dry run's line never counts
    assert hc.descriptions_lines([dry]) == ({}, False)


def test_candidates_rewritten_ok(tmp_path, capsys):
    _write(tmp_path, _log((30, 28), (5, 5)), [])
    rc, out = _run(tmp_path, capsys)
    assert rc == 0
    assert out[0] == f"(a) content_daily_{DAY}.log: M&S candidates 30, rewritten 28; H&M candidates 5, rewritten 5"
    assert out[-1] == "Content descriptions OK"


def test_candidates_but_none_rewritten_is_a_problem(tmp_path, capsys):
    _write(tmp_path, _log((30, 0)), [])
    rc, out = _run(tmp_path, capsys)
    assert rc == 1
    assert any(ln.startswith("PROBLEM: M&S: the content job found 30 short description(s) with page facts but "
                             "rewrote none") for ln in out)
    assert out[-1] == "Content descriptions: 1 problem(s)"
    # no candidates, nothing rewritten: fine
    _write(tmp_path, _log((0, 0)), [])
    assert _run(tmp_path, capsys)[0] == 0


def test_last_line_per_brand_wins(tmp_path, capsys):
    text = _log((30, 0)) + _log((4, 3))          # a second run the same day (e.g. resumed after a restart)
    _write(tmp_path, text, [])
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and "M&S candidates 4, rewritten 3" in out[0]


def test_no_log_old_log_and_stop_are_notes(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and f"no content_daily_{DAY}.log yet (log-content reports a missing run)" in out
    assert f"no {hc.CONTENT_LOG} (nothing pushed yet)" in out
    _write(tmp_path, LOG_1214)
    rc, out = _run(tmp_path, capsys)
    assert rc == 0
    assert f"M&S descriptions in content_daily_{DAY}.log: run from before task #395 - not checked" in out
    stop = _log((0, 0), extra="STOP: yesterday's batch got WORSE (70.0 -> 60.0 avg over 3 offer(s)). Nothing ...")
    _write(tmp_path, stop)
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and any("stopped itself (STOP line" in ln for ln in out)


# --- (b) annotation_chars in content_improvement_log.jsonl ----------------------------------------------------

def test_descriptions_outside_100_500_are_problems(tmp_path, capsys):
    entries = [_offer("MS-A-1", 462), _offer("MS-A-2", 501), _offer("MS-A-3", 99), _offer("MS-A-4", 300),
               _offer("MS-A-5", 1200, verified=False),                     # not verified: ignored
               _offer("MS-A-6", 900, dry_run=True),                        # dry run: ignored
               _offer("MS-A-7", 900, day="2026-12-01"),                    # older than 7 days
               {"type": "offer", "date": DAY, "offer_id": "MS-A-8", "verified": True},   # no key: ignored
               _offer("MS-A-9", "700"), _offer("MS-A-10", True),            # not an int: ignored
               {"type": "group", "date": DAY, "annotation_chars": 900},
               "not json", ""]
    _write(tmp_path, _log((4, 4)), entries)
    rc, out = _run(tmp_path, capsys)
    assert rc == 1
    assert out[1] == f"(b) {hc.CONTENT_LOG}: 4 verified description(s) in the last 7 day(s), 99-501 characters"
    problem = next(ln for ln in out if ln.startswith("PROBLEM: 2 description(s)"))
    assert "MS-A-2 (501)" in problem and "MS-A-3 (99)" in problem and "MS-A-5" not in problem


def test_at_most_five_offer_ids_named(tmp_path):
    entries = [_offer(f"MS-B-{i}", 600) for i in range(8)]
    line, problems, notes = hc.check_content_log(entries, date(2026, 12, 15))
    assert len(problems) == 1 and problems[0].count("(600)") == 5 and "and 3 more" in problems[0]
    assert hc.check_content_log(entries, date(2026, 12, 15), days=1)[1]
    assert hc.check_content_log(entries, date(2026, 12, 30))[1] == []          # outside the window


def test_window_edges():
    today = date(2026, 12, 15)
    assert hc.check_content_log([_offer("X", 600, day="2026-12-08")], today, 7)[1] == []    # 7 days ago: out
    assert hc.check_content_log([_offer("X", 600, day="2026-12-09")], today, 7)[1]
    assert hc.check_content_log([_offer("X", 600, day="2026-12-16")], today, 7)[1] == []    # future: out


def test_real_job_entries_pass(tmp_path, monkeypatch):
    """The offer entries improve_content writes (annotation_chars) are what part (b) reads."""
    entries = [{"type": "offer", "date": DAY, "group": "T1_BLACK", "offer_id": "MS-T1-BLACK-40",
                "before_rating": 50, "actions": ["annotation"], "verified": True, "errors": None,
                "annotation_chars": 462, "composition_changed": True, "care_changed": False,
                "before": {"4191": "x"}, "after": {"4191": "y"}}]
    assert hc.check_content_log(entries, date(2026, 12, 15))[1] == []


# --- (c) new_descriptions in new_products_history.jsonl (task #398) -------------------------------------------

def _np(day, nd=None, **kw):
    e = {"date": day, "dry_run": False, "state": "completed", "created": {"M&S/Sweater": 4}}
    if nd is not None:
        e["new_descriptions"] = nd
    e.update(kw)
    return e


def _write_history(tmp_path, entries):
    (tmp_path / hc.NEW_PRODUCTS_HISTORY).write_text(
        "".join((e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)) + "\n" for e in entries),
        encoding="utf-8")


def test_new_descriptions_in_range_pass(tmp_path, capsys):
    _write(tmp_path, _log((4, 4)), [])
    _write_history(tmp_path, [_np(DAY, {"generated": 12, "min_chars": 302, "max_chars": 480})])
    rc, out = _run(tmp_path, capsys)
    assert rc == 0
    assert out[2] == f"(c) {hc.NEW_PRODUCTS_HISTORY}: the {DAY} run generated 12 description(s), 302-480 characters"
    assert out[-1] == "Content descriptions OK"


@pytest.mark.parametrize("nd", [{"generated": 3, "min_chars": 320, "max_chars": 501},
                                {"generated": 3, "min_chars": 299, "max_chars": 450},
                                {"generated": 1, "min_chars": 150, "max_chars": 150}])
def test_new_descriptions_outside_300_500_are_a_problem(tmp_path, capsys, nd):
    _write(tmp_path, _log((4, 4)), [])
    _write_history(tmp_path, [_np("2026-12-14", nd)])               # yesterday counts too
    rc, out = _run(tmp_path, capsys)
    assert rc == 1
    problem = next(ln for ln in out if ln.startswith("PROBLEM: new products 2026-12-14"))
    assert f"{nd['min_chars']}-{nd['max_chars']} characters, outside 300-500" in problem
    assert out[-1] == "Content descriptions: 1 problem(s)"


def test_the_last_line_with_the_key_of_today_or_yesterday_counts():
    today = date(2026, 12, 15)
    bad = {"generated": 1, "min_chars": 120, "max_chars": 120}
    good = {"generated": 2, "min_chars": 350, "max_chars": 470}
    # a later good run (e.g. a --test-offers run) wins over an earlier bad one
    assert hc.check_new_products([_np("2026-12-14", bad), _np(DAY, good)], today)[1] == []
    assert hc.check_new_products([_np("2026-12-14", good), _np(DAY, bad)], today)[1]
    # a later line without the key (interrupted, nothing created) doesn't hide the one before
    lines = [_np(DAY, bad), {"date": DAY, "state": "interrupted"}, _np(DAY, state="nothing_planned")]
    assert hc.check_new_products(lines, today)[1]
    # a bad run older than yesterday is not checked
    line, problems, notes = hc.check_new_products([_np("2026-12-13", bad)], today)
    assert problems == [] and "no run with new_descriptions today or yesterday" in line
    assert "not checked" in notes[0]


def test_no_history_or_no_key_is_a_note(tmp_path, capsys):
    _write(tmp_path, _log((4, 4)), [])
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and f"no {hc.NEW_PRODUCTS_HISTORY} (log-new-products reports a missing run)" in out
    _write_history(tmp_path, [_np(DAY), "not json", "", _np(DAY, "corrupt"), [1, 2]])
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and any("(or it ran before task #398) - not checked" in ln for ln in out)
    _write_history(tmp_path, [_np(DAY, {"generated": 2})])
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and any("has no min_chars / max_chars - not checked" in ln for ln in out)


def test_the_history_name_matches_the_job():
    import os

    import run_new_products as rnp
    assert hc.NEW_PRODUCTS_HISTORY == os.path.basename(rnp.HISTORY_FILE)   # conftest points it at tmp_path


# --- the module and its health_checks.json entry --------------------------------------------------------------

def test_no_network_imports():
    src = (ROOT / "health_content_check.py").read_text(encoding="utf-8")
    for name in ("requests", "ozon_client", "crawler", "cloudscraper", "urllib", "subprocess", "playwright",
                 "improve_content", "content_text", "anthropic", "hm_site"):
        assert f"import {name}" not in src and f"from {name}" not in src, name


def test_names_match_the_job():
    bat = (ROOT / "run_content.bat").read_text(encoding="utf-8", errors="replace")
    assert "set LOG=content_daily_%D%.log" in bat
    assert hc.LOG_NAME == "content_daily_{date}.log" and hc.CONTENT_LOG == ic.LOG_FILE
    checks = {c["id"]: c for c in json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]}
    assert checks["log-content"]["glob"] == hc.LOG_NAME


def test_health_check_entry():
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    ids = [c["id"] for c in checks]
    assert ids.count("content-descriptions") == 1
    assert ids.index("content-descriptions") == ids.index("log-content") + 1
    check = checks[ids.index("content-descriptions")]
    assert check["run"] == "python health_content_check.py" and check["timeout_s"] == 60
    assert not check.get("pre_merge") and check.get("enabled", True) is not False
    assert check.get("kind", "command") == "command"
    assert "2026-12-14" in check["why"] and "500" in check["why"]
    assert "new products" in check["why"] and "new_descriptions" in check["why"]       # task #398
    assert ids[-1] == "stock-levels"


@pytest.mark.parametrize("bad", ["2026-13-01", "today", ""])
def test_bad_date_is_an_argparse_error(bad):
    with pytest.raises(SystemExit):
        hc.main(["--date", bad])


def test_descriptions_re_matches_the_documented_wording():
    assert re.match(hc.DESCRIPTIONS_RE, "Descriptions (H&M): candidates 0 offer(s), rewritten 0 offer(s), "
                                        "composition corrected 0, care corrected 0, groups without page facts 0.")
