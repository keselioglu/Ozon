"""health_ms_colour_check.py (owner 2026-12-22): the 01:00 M&S run applied the colour check."""
import json

import health_ms_colour_check as h


def test_ok_line():
    line, notes, problems = h.check({"date": "2026-12-23", "colour_check": {"on": True, "zeroed": 515, "moved": 400,
                                                                            "not_pushed": 3}})
    assert problems == [] and "515 at 0" in line


def test_switch_off_fails():
    _, _, problems = h.check({"date": "2026-12-23", "colour_check": {"on": False, "zeroed": 0, "moved": 0,
                                                                     "not_pushed": 0}})
    assert problems and "off" in problems[0]


def test_many_not_pushed_fails():
    _, _, problems = h.check({"date": "2026-12-23", "colour_check": {"on": True, "not_pushed": 301}})
    assert problems and "301" in problems[0]


def test_old_line_is_a_note_new_line_without_counts_fails():
    _, notes, problems = h.check({"date": "2026-12-22"})
    assert notes and not problems
    _, _, problems = h.check({"date": "2026-12-23"}, switch_on=True)
    assert problems


def test_no_line_fails(tmp_path):
    p = tmp_path / "h.jsonl"
    assert h.main(["--history", str(p)]) == 1
    p.write_text(json.dumps({"date": "2026-12-23", "colour_check": {"on": True, "not_pushed": 0}}) + "\n",
                 encoding="utf-8")
    assert h.main(["--history", str(p)]) == 0
