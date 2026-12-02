"""Offline tests for overview_refresh.py and daily_report --overview-metrics-only (task #231)."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import daily_plan
import daily_report
import overview_refresh

ROOT = Path(__file__).resolve().parent.parent


class FakeRunner:
    def __init__(self, rcs=None, raise_for=None):
        self.rcs = rcs or {}
        self.raise_for = raise_for or {}
        self.calls = []

    def __call__(self, cmd, **kw):
        assert cmd[0] == sys.executable
        assert kw["cwd"] == overview_refresh.BASE_DIR
        assert kw["timeout"] > 0
        script = cmd[1]
        self.calls.append((script, cmd[2:], kw["timeout"]))
        if script in self.raise_for:
            raise self.raise_for[script]
        rc = self.rcs.get(script, 0)
        return subprocess.CompletedProcess(cmd, rc, stdout="out\n",
                                           stderr="" if rc == 0 else "Traceback\nRuntimeError: boom\n")


def _history(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_steps_run_in_order_with_timeouts(tmp_path, capsys):
    runner = FakeRunner()
    rc = overview_refresh.main(["--history", str(tmp_path / "h.jsonl")], runner=runner)
    assert rc == 0
    assert runner.calls == [
        ("catalog_status.py", [], 900),
        ("daily_report.py", ["--overview-metrics-only"], 900),
        ("account_snapshot.py", [], 300),
    ]
    out = capsys.readouterr().out.splitlines()
    assert [l.split(":")[0] for l in out] == ["catalog_status", "overview_metrics", "account_snapshot"]
    assert all("exit 0" in l for l in out)


def test_failing_catalog_status_still_runs_the_rest(tmp_path, capsys):
    runner = FakeRunner(rcs={"catalog_status.py": 1})
    rc = overview_refresh.main(["--history", str(tmp_path / "h.jsonl")], runner=runner)
    assert [c[0] for c in runner.calls] == ["catalog_status.py", "daily_report.py",
                                           "account_snapshot.py"]
    assert rc == 0  # snapshot succeeded -> 0
    out = capsys.readouterr().out
    assert "catalog_status: exit 1" in out and "RuntimeError: boom" in out


def test_timeout_and_start_failure_do_not_stop_the_chain(tmp_path):
    runner = FakeRunner(raise_for={
        "catalog_status.py": subprocess.TimeoutExpired("x", 900),
        "daily_report.py": OSError("cannot start")})
    hist = tmp_path / "h.jsonl"
    assert overview_refresh.main(["--history", str(hist)], runner=runner) == 0
    steps = _history(hist)[0]["steps"]
    assert steps["catalog_status"]["rc"] is None
    assert steps["overview_metrics"]["rc"] is None
    assert steps["account_snapshot"]["rc"] == 0


@pytest.mark.parametrize("rcs,expected", [
    ({}, 0),
    ({"catalog_status.py": 2, "daily_report.py": 1}, 0),
    ({"account_snapshot.py": 1}, 1),
])
def test_exit_code_follows_snapshot(tmp_path, rcs, expected):
    rc = overview_refresh.main(["--history", str(tmp_path / "h.jsonl")], runner=FakeRunner(rcs=rcs))
    assert rc == expected


def test_snapshot_timeout_is_failure(tmp_path):
    runner = FakeRunner(raise_for={"account_snapshot.py": subprocess.TimeoutExpired("x", 300)})
    assert overview_refresh.main(["--history", str(tmp_path / "h.jsonl")], runner=runner) == 1


def test_history_line_shape(tmp_path):
    hist = tmp_path / "h.jsonl"
    overview_refresh.main(["--history", str(hist)], runner=FakeRunner(rcs={"daily_report.py": 3}))
    overview_refresh.main(["--history", str(hist)], runner=FakeRunner())
    lines = _history(hist)
    assert len(lines) == 2
    rec = lines[0]
    assert set(rec) == {"started_at", "finished_at", "steps"}
    assert rec["started_at"] <= rec["finished_at"]
    assert list(rec["steps"]) == ["catalog_status", "overview_metrics", "account_snapshot"]
    for step in rec["steps"].values():
        assert set(step) == {"rc", "seconds"}
        assert isinstance(step["seconds"], (int, float))
    assert rec["steps"]["overview_metrics"]["rc"] == 3


def test_history_file_is_gitignored():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "overview_refresh_history.jsonl" in [l.strip() for l in lines]


def test_script_uses_no_write_endpoints_or_reporting():
    src = (ROOT / "overview_refresh.py").read_text(encoding="utf-8").lower()
    for word in ("/v3/product/import", "/v1/actions/products/activate",
                 "/v1/actions/products/deactivate", "/v2/products/stocks",
                 "/v1/product/import/prices", "telegram", "github", "post_github_report",
                 "ozon_client", "requests"):
        assert word not in src, word
    assert not re.search(r"\bgh\b", src)
    assert "--apply" not in src
    assert set(re.findall(r"\"([a-z_]+\.py)\"", src)) == {
        "catalog_status.py", "daily_report.py", "account_snapshot.py"}


# --- daily_report --overview-metrics-only ---------------------------------

@pytest.fixture
def metrics_only(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise AssertionError("not allowed in the metrics-only path")
    monkeypatch.setattr(daily_report, "call", boom)
    monkeypatch.setattr(daily_report, "post_github_report", boom)
    monkeypatch.setattr(daily_report.telegram_notify, "send_telegram", boom)
    monkeypatch.setattr(daily_report, "save_snapshot", boom)
    monkeypatch.setattr(daily_report, "check_quota", boom)
    monkeypatch.setattr(daily_report, "get_stock_freshness", boom)
    monkeypatch.setattr(daily_report, "get_sales_window", boom)
    monkeypatch.setattr(daily_report, "fetch_usd_try_rate", lambda: 40.0)
    monkeypatch.setattr(daily_report, "load_ms_prices", lambda: {})
    monkeypatch.setattr(daily_report, "list_active_campaigns", lambda: [])
    monkeypatch.setattr(daily_report, "list_enrolled_products", lambda cid: [])
    monkeypatch.setattr(daily_report, "fetch_fbo_postings", lambda a, b: [])
    monkeypatch.setattr(daily_report, "load_warehouse_assignments", lambda: {})
    monkeypatch.setattr(daily_plan, "_article_labels", lambda path: {})
    monkeypatch.setattr(daily_report, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    return tmp_path


def test_metrics_only_writes_file_and_nothing_else(metrics_only, monkeypatch):
    posting = {"status": "delivered", "products": [
        {"offer_id": "MS-T61008800T-BLACK-36", "quantity": 1, "price": "20.0",
         "currency_code": "USD"}]}
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", lambda a, b: [posting])
    assert daily_report.cli(["--overview-metrics-only"]) == 0
    data = json.loads((metrics_only / "overview_metrics.json").read_text(encoding="utf-8"))
    assert set(data) == {"version", "built_at", "campaigns", "sales"}
    assert data["version"] == 1
    assert data["campaigns"]["live_skus"] == 0
    assert data["sales"]["units"] == 1
    assert not (metrics_only / "history.jsonl").exists()


def test_metrics_only_sales_failure_writes_campaigns(metrics_only, monkeypatch):
    def fbs_fails(a, b):
        raise RuntimeError("posting list down")
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", fbs_fails)
    daily_report.refresh_overview_metrics()
    data = json.loads((metrics_only / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["sales"] is None
    assert data["campaigns"]["live_skus"] == 0


def test_metrics_only_campaign_failure_raises_and_keeps_old_file(metrics_only, monkeypatch):
    path = metrics_only / "overview_metrics.json"
    path.write_text('{"version": 1, "old": true}', encoding="utf-8")

    def campaigns_fail():
        raise RuntimeError("actions down")
    monkeypatch.setattr(daily_report, "list_active_campaigns", campaigns_fail)
    with pytest.raises(RuntimeError):
        daily_report.cli(["--overview-metrics-only"])
    assert json.loads(path.read_text(encoding="utf-8"))["old"] is True
