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
    monkeypatch.setattr(daily_report, "load_hm_costs", lambda path: {})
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
    assert set(data) == {"version", "built_at", "campaigns", "sales", "lowest_margin"}
    assert data["version"] == 1
    assert set(data["campaigns"]) == {"live_skus", "ratio_count", "avg_ratio_pct",
                                      "min_ratio_pct", "max_ratio_pct", "lowest_margin"}
    assert data["campaigns"]["live_skus"] == 0
    assert data["campaigns"]["lowest_margin"] == {"M&S": None, "H&M": None}
    assert data["sales"]["units"] == 1
    assert data["lowest_margin"] is None   # no catalog_live_prices.json in the tmp folder
    assert not (metrics_only / "history.jsonl").exists()


LIVE_PRICES = {"built": "2026-12-02T10:00:00", "count": 5, "prices": {
    "MS-T61008800T-BLACK-38": 40.0,   # 920/40 = 23$ / 40 = 57.5%
    "MS-T61008800T-BLACK-36": 40.0,   # same ratio: tie -> smaller offer_id (-36)
    "MS-T81006840V-PEBBLE-38": 50.0,  # 10$ / 50 = 20%
    "MS-NOPRICE": 0,
    "HM-1368606003-S": 20.0,          # 600/40 = 15$ / 20 = 75%
    "HM-1368606004-M": None,
    "OTHER-1": 1.0}}
MS_COSTS = {"MS-T61008800T-BLACK-36": (920.0, "u"), "MS-T61008800T-BLACK-38": (920.0, "u"),
            "MS-T81006840V-PEBBLE-38": (400.0, "u"), "MS-NOPRICE": (400.0, "u")}
HM_COSTS = {"HM-1368606003-S": (600.0, "u"), "HM-1368606004-M": (600.0, "u")}


def test_metrics_only_writes_lowest_margin_from_local_prices(metrics_only, monkeypatch):
    """call = boom: the lowest margin reads only local files (no new Ozon call)."""
    seen_paths = []

    def fake_hm_costs(path):
        seen_paths.append(path)
        return dict(HM_COSTS)

    monkeypatch.setattr(daily_report, "load_ms_prices", lambda: dict(MS_COSTS))
    monkeypatch.setattr(daily_report, "load_hm_costs", fake_hm_costs)
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", lambda a, b: [])
    (metrics_only / "catalog_live_prices.json").write_text(json.dumps(LIVE_PRICES), encoding="utf-8")
    assert daily_report.cli(["--overview-metrics-only"]) == 0
    # H&M costs come from the file next to HISTORY_FILE, never the real state file.
    assert seen_paths == [str(metrics_only / "hm_price_history.jsonl")]
    data = json.loads((metrics_only / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["lowest_margin"] == {
        "live_prices_built": "2026-12-02T10:00:00",
        "ratio_count": {"M&S": 3, "H&M": 1},
        "brands": {
            "M&S": {"offer_id": "MS-T61008800T-BLACK-36", "ratio_pct": 57.5, "cost_usd": 23.0,
                    "price_usd": 40.0},
            "H&M": {"offer_id": "HM-1368606003-S", "ratio_pct": 75.0, "cost_usd": 15.0,
                    "price_usd": 20.0},
        },
    }
    assert data["campaigns"]["lowest_margin"] == {"M&S": None, "H&M": None}
    assert data["sales"]["units"] == 0


def test_metrics_only_campaign_lowest_margin(metrics_only, monkeypatch):
    """Enrolled offers: campaigns.lowest_margin uses action_price and the H&M
    costs; the only Ozon read is the existing /v3/product/info/list."""
    calls = []

    def info_list_only(path, params):
        calls.append(path)
        assert path == "/v3/product/info/list"
        return {"items": [{"id": 1, "offer_id": "MS-T61008800T-BLACK-36"},
                          {"id": 2, "offer_id": "HM-1368606003-S"}]}

    monkeypatch.setattr(daily_report, "call", info_list_only)
    monkeypatch.setattr(daily_report, "load_ms_prices", lambda: dict(MS_COSTS))
    monkeypatch.setattr(daily_report, "load_hm_costs", lambda path: dict(HM_COSTS))
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", lambda a, b: [])
    monkeypatch.setattr(daily_report, "list_active_campaigns", lambda: [{"id": 7}])
    monkeypatch.setattr(daily_report, "list_enrolled_products",
                        lambda cid: [{"id": 1, "action_price": 50.0},    # 23$ / 50 = 46%
                                     {"id": 2, "action_price": 30.0}])   # 15$ / 30 = 50%
    (metrics_only / "catalog_live_prices.json").write_text(json.dumps(LIVE_PRICES), encoding="utf-8")
    daily_report.refresh_overview_metrics()
    assert calls == ["/v3/product/info/list"]
    data = json.loads((metrics_only / "overview_metrics.json").read_text(encoding="utf-8"))
    c = data["campaigns"]
    assert (c["live_skus"], c["ratio_count"], c["avg_ratio_pct"]) == (2, 1, 46.0)
    assert (c["min_ratio_pct"], c["max_ratio_pct"]) == (46.0, 46.0)
    assert c["lowest_margin"] == {
        "M&S": {"offer_id": "MS-T61008800T-BLACK-36", "ratio_pct": 46.0, "cost_usd": 23.0,
                "price_usd": 50.0},
        "H&M": {"offer_id": "HM-1368606003-S", "ratio_pct": 50.0, "cost_usd": 15.0,
                "price_usd": 30.0},
    }
    assert data["lowest_margin"]["brands"]["H&M"]["ratio_pct"] == 75.0


@pytest.mark.parametrize("content", [b"{not json", b"\xff\xfe garbage", b"[1, 2]",
                                     b'{"prices": "x"}', None])
def test_metrics_only_bad_live_prices_gives_null(metrics_only, monkeypatch, capsys, content):
    posting = {"status": "delivered", "products": [
        {"offer_id": "MS-T61008800T-BLACK-36", "quantity": 2, "price": "20.0",
         "currency_code": "USD"}]}
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", lambda a, b: [posting])
    monkeypatch.setattr(daily_report, "load_ms_prices", lambda: dict(MS_COSTS))
    path = metrics_only / "catalog_live_prices.json"
    if content is not None:
        path.write_bytes(content)
    assert daily_report.cli(["--overview-metrics-only"]) == 0
    data = json.loads((metrics_only / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["lowest_margin"] is None
    assert data["campaigns"]["live_skus"] == 0
    assert data["campaigns"]["lowest_margin"] == {"M&S": None, "H&M": None}
    assert data["sales"]["units"] == 2
    out = capsys.readouterr().out
    assert sum(l.startswith("  lowest margin") for l in out.splitlines()) == 1


def test_metrics_only_lowest_margin_crash_still_writes(metrics_only, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(daily_report, "catalog_lowest_margin", broken)
    monkeypatch.setattr(daily_report, "fetch_fbs_postings", lambda a, b: [])
    (metrics_only / "catalog_live_prices.json").write_text(json.dumps(LIVE_PRICES), encoding="utf-8")
    assert daily_report.cli(["--overview-metrics-only"]) == 0
    data = json.loads((metrics_only / "overview_metrics.json").read_text(encoding="utf-8"))
    assert data["lowest_margin"] is None and data["sales"]["units"] == 0
    assert data["campaigns"]["live_skus"] == 0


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
