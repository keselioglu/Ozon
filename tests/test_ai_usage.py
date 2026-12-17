"""AI spend log (ai_usage.py) and the Daily tasks spend card; the jobs on Claude Haiku 5.5 at effort low
(owner 2026-12-16). Offline: fake responses, no Anthropic call."""
import importlib.machinery
import importlib.util
import json
import os
from datetime import date, datetime
from types import SimpleNamespace

import ai_usage
import auto_translate
import content_text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = date(2026, 12, 16)   # a Wednesday


def _app():
    loader = importlib.machinery.SourceFileLoader("planner_ui", os.path.join(ROOT, "planner_ui.pyw"))
    spec = importlib.util.spec_from_loader("planner_ui", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


app = _app()


def _resp(model="claude-haiku-5-5", tin=3700, tout=900, cr=0, cw=0):
    return SimpleNamespace(model=model, usage=SimpleNamespace(input_tokens=tin, output_tokens=tout,
                                                              cache_read_input_tokens=cr,
                                                              cache_creation_input_tokens=cw))


def test_jobs_run_on_haiku_at_low_effort():
    assert auto_translate.MODEL == "claude-haiku-5-5" and auto_translate.EFFORT == "low"
    assert content_text.MODEL == auto_translate.MODEL and content_text.EFFORT == "low"


def test_cost():
    assert round(ai_usage.cost_usd("claude-haiku-5-5", 50_000, 100_000), 6) == 0.055
    assert ai_usage.cost_usd("claude-opus-5", 1_000_000, 0) == 5.0
    assert round(ai_usage.cost_usd("claude-haiku-5-5", 0, 0, cache_read=50_000, cache_write=40_000), 6) == 0.0055
    assert ai_usage.cost_usd("claude-haiku-5-5", 200_000, 0) == 0.10   # long prompt: $0.50 / M
    assert ai_usage.cost_usd("some-other-model", 10, 10) is None


def test_record_writes_one_line_and_never_raises(tmp_path):
    path = str(tmp_path / "u.jsonl")
    now = datetime(2026, 12, 16, 3, 10)
    assert ai_usage.record(_resp(), "new_products", path=path, now=now) is True
    line = json.loads(open(path, encoding="utf-8").read())
    assert line == {"at": "2026-12-16T03:10:00", "date": "2026-12-16", "job": "new_products",
                    "model": "claude-haiku-5-5", "in": 3700, "out": 900, "cache_read": 0, "cache_write": 0,
                    "cost_usd": 0.00082}
    assert ai_usage.record(SimpleNamespace(content=[]), "content", path=path) is False   # a fake without usage
    assert ai_usage.record(_resp(), "content", path=str(tmp_path / "no" / "dir.jsonl")) is False
    assert ai_usage.usage_line(_resp(), "weird", now)["job"] == "other"


def test_record_goes_to_the_patched_log_in_tests():
    assert ai_usage.LOG_FILE != os.path.join(ROOT, "ai_usage.jsonl")   # conftest


def _line(d, job, usd):
    return {"date": d, "job": job, "cost_usd": usd}


def test_summary_days_weeks_and_windows():
    lines = [_line("2026-12-16", "new_products", 0.5), _line("2026-12-16", "content", 0.1),
             _line("2026-12-15", "new_products", 0.4), _line("2026-12-14", "lookalike", 0.2),
             _line("2026-12-08", "new_products", 1.0), _line("2026-11-01", "new_products", 9.0),
             {"date": "2026-12-16", "job": "content", "cost_usd": None}]
    s = ai_usage.spend_summary(lines, TODAY)
    assert s["today"] == {"usd": 0.6, "calls": 3} and s["yesterday"] == {"usd": 0.4, "calls": 1}
    assert s["last_7"]["usd"] == 1.2 and s["last_30"]["usd"] == 2.2 and s["unpriced"] == 1
    assert s["days"][0] == {"date": "2026-12-16", "total": 0.6, "calls": 3,
                            "by_job": {"new_products": 0.5, "content": 0.1}}
    assert [w["start"] for w in s["weeks"]] == ["2026-12-14", "2026-12-07", "2026-11-30", "2026-11-23"]
    assert s["weeks"][0]["usd"] == 1.2 and s["weeks"][1]["usd"] == 1.0
    assert s["first_date"] == "2026-11-01"
    assert ai_usage.spend_summary(None, TODAY)["today"] == {"usd": 0, "calls": 0}


def test_load_skips_bad_lines(tmp_path):
    p = tmp_path / "u.jsonl"
    p.write_text('{"date": "2026-12-16", "cost_usd": 1}\nnot json\n{"date": "2026-11-01"}\n', encoding="utf-8")
    assert len(ai_usage.load(str(p))) == 2 and len(ai_usage.load(str(p), since="2026-12-01")) == 1
    assert ai_usage.load(str(tmp_path / "missing.jsonl")) == []


def test_spend_card_is_the_first_card():
    s = ai_usage.spend_summary([_line("2026-12-16", "new_products", 0.44), _line("2026-12-16", "hashtags", 0.01)],
                               TODAY)
    sec = app.build_task_sections({"today": "2026-12-16", "tasks": [], "task_metrics": {}, "ai_spend": s})[0]
    assert sec["title"] == "AI spend (Anthropic API)"
    assert [m[0] for m in sec["metrics"]] == ["Today", "Yesterday", "Last 7 days", "Last 30 days",
                                              "This week (Mon-Sun)", "Last week"]
    assert sec["metrics"][0][1] == "$0.45 · 2 calls"
    assert sec["table"]["headers"] == ["Day", "New products", "Content", "Lookalike", "Other", "Total"]
    assert sec["table"]["rows"][0] == ["12-16", "$0.44", "$0.00", "$0.00", "$0.01", "$0.45"]
    assert len(sec["table"]["rows"]) == 7 and sec["note"] == "spend logged since 2026-12-16"


def test_no_spend_card_without_data_key():
    assert app.build_task_sections({"today": "2026-12-16", "tasks": [], "task_metrics": {}}) == []
    assert app.ai_spend_section(None) is None


def test_collect_reads_the_log(tmp_path):
    ai_usage.record(_resp(), "content")   # the conftest tmp log
    summary, err = app.collect_ai_spend()
    assert err is None and summary["today"]["calls"] == 1
