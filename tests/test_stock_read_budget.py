"""Task #472 (health check log-ms-stock 2026-12-24), on top of task #471's read budget: the extra history keys,
`pages_not_read` / `offers_not_read` in ms_stock_last_run.json, and the coverage check's run rules (no run since
yesterday, two stopped runs in a row)."""
import json
import re
from datetime import date

import health_ms_stock_coverage_check as cov
from test_ms_stock_time_limit import OFFERS, PAGES, _run  # noqa: I001

DONE_RE = re.compile(r"^Done\. \d+ updated")


def _last_run(tmp_path):
    return json.loads((tmp_path / "ms_stock_last_run.json").read_text(encoding="utf-8"))


def test_stopped_run_writes_the_task_472_keys(tmp_path, monkeypatch, capsys):
    read, pushed, hist = _run(monkeypatch, tmp_path, minutes_per_page=100)
    assert read == PAGES[:3]
    assert {u["offer_id"] for u in pushed} == {o for u in PAGES[:3] for o in OFFERS[u]}
    assert hist["read_stopped"] is True and hist["pages_not_read"] == 2
    assert hist["pages_planned"] == 5 and hist["read_budget_s"] == 255 * 60
    last = _last_run(tmp_path)
    assert last["pages_not_read"] == PAGES[3:]
    assert last["offers_not_read"] == {u: OFFERS[u] for u in PAGES[3:]}
    assert not {o for u in PAGES[3:] for o in OFFERS[u]} & set(last["stock"])
    done = [x for x in capsys.readouterr().out.splitlines() if x.startswith("Done.")]
    assert len(done) == 1 and DONE_RE.match(done[0])


def test_full_run_has_no_pages_not_read(tmp_path, monkeypatch):
    read, pushed, hist = _run(monkeypatch, tmp_path, minutes_per_page=1)
    assert read == PAGES and len(pushed) == 5
    assert hist["read_stopped"] is False and hist["pages_not_read"] == 0 and hist["pages_planned"] == 5
    last = _last_run(tmp_path)
    assert last["pages_not_read"] == [] and last["offers_not_read"] == {}


def test_next_run_reads_the_unread_pages_first(tmp_path, monkeypatch):
    _run(monkeypatch, tmp_path, minutes_per_page=100)
    read, _p, hist = _run(monkeypatch, tmp_path, minutes_per_page=1, history="hist2.jsonl")
    assert read[:2] == PAGES[3:] and sorted(read) == sorted(PAGES)
    assert hist["read_stopped"] is False


def _hist(tmp_path, *lines):
    p = tmp_path / "h.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    return str(p)


FULL = {"date": "2026-12-24", "pages_checked": 5000, "pages_not_read_time_limit": 0, "read_stopped": False,
        "pages_not_read": 0, "pages_planned": 5000}
SHORT = {"date": "2026-12-24", "pages_checked": 4800, "pages_not_read_time_limit": 200, "read_stopped": True,
         "pages_not_read": 200, "pages_planned": 5000, "read_limit_minutes": 255}


def test_coverage_ok_today_and_yesterday(tmp_path):
    assert cov.main(["--history", _hist(tmp_path, FULL), "--date", "2026-12-24"]) == 0
    assert cov.main(["--history", _hist(tmp_path, FULL), "--date", "2026-12-25"]) == 0


def test_coverage_old_run_is_a_problem(tmp_path, capsys):
    assert cov.main(["--history", _hist(tmp_path, FULL), "--date", "2026-12-26"]) == 1
    assert "no M&S stock run since 2026-12-24" in capsys.readouterr().out


def test_one_short_run_under_the_share_is_a_note(tmp_path, capsys):
    assert cov.main(["--history", _hist(tmp_path, FULL, SHORT), "--date", "2026-12-24"]) == 0
    assert "NOTE:" in capsys.readouterr().out


def test_two_stopped_runs_in_a_row_are_a_problem(tmp_path, capsys):
    prev = dict(SHORT, date="2026-12-23")
    assert cov.main(["--history", _hist(tmp_path, prev, SHORT), "--date", "2026-12-24"]) == 1
    assert "last two runs" in capsys.readouterr().out


def test_large_share_not_read_is_a_problem(tmp_path):
    big = dict(SHORT, pages_checked=3000, pages_not_read_time_limit=2000, pages_not_read=2000)
    assert cov.main(["--history", _hist(tmp_path, FULL, big), "--date", "2026-12-24"]) == 1


def test_line_without_the_keys_is_a_note():
    problems, notes = cov.check_runs([{"date": "2026-12-24", "pages_checked": 10}], date(2026, 12, 24))
    assert problems == [] and any("before the read limit" in n for n in notes)
    assert cov.check_runs([], date(2026, 12, 24)) == ([], [])
    assert cov.check_runs("garbage") == ([], [])
