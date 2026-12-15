"""Offline tests for resume_cut_off_jobs.py (task #353, Dev Manager #347). No scheduler call, no real
sleep, no writes outside tmp_path: the scheduler query, the run-now runner and the sleep are fakes.
The log samples are the real 2026-12-09 shapes (the new products job killed by a Windows Update restart
at 03:59: a .bat start line, then Python lines, no "Finished with exit code" line)."""
import json
import re
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

import resume_cut_off_jobs as rc
import task_status

ROOT = Path(__file__).resolve().parent.parent
TODAY = "2026-12-09"
NOW = datetime(2026, 12, 9, 12, 30, tzinfo=timezone(timedelta(hours=3)))

NEW_PRODUCTS_1209 = (
    "[09/12/2026  3:00:04,10] Starting new products run \n"
    "[03:00:22] Ozon: 19085 offer(s) on the account (left out of the plan)\n"
    "[03:00:23] Rules: daily 2000, min sale $15, max cost 8000 TL\n"
    "    page 13: 10 product link(s), 10 new\n"
    "    page 14: 0 product link(s), 0 new\n"
)
FINISHED_0 = (
    "[09/12/2026  2:00:03,79] Starting H&M stock refresh \n"
    "Done. {\"date\": \"2026-12-09\"}\n"
    "[09/12/2026  2:48:10,73] Finished with exit code 0 \n"
)
FINISHED_2 = (
    "[09/12/2026  7:30:02,78] Content development: longer descriptions, max 150 offers \n"
    "STOP: yesterday's batch lowered the rating\n"
    "[09/12/2026  7:30:40,01] Finished with exit code 2 \n"
)
SKIPPED = (
    "[24/11/2026  1:00:03,69] Preflight \n"
    "M&S not reachable\n"
    "[24/11/2026  1:00:09,12] SKIPPED: preflight failed, no stock pushed. \n"
)
# run_price_update.bat loses its first lines to the bare & in "M&S": a price run killed inside
# refresh_prices.py has Python lines only
PRICE_PYTHON_ONLY = (
    "Fetching live MS-* offer_ids from Ozon (for products.csv-derived matching)...\n"
    "Confirming which of those offer_ids are actually live right now...\n"
    "19115 product(s) live on the account in total.\n"
    "  [1200/2408] pages read\n"
)
FIX_FINISHED = (
    "[09/12/2026  6:30:02,44] Checking and fixing offers with Ozon card errors \n"
    "Done. 7 with Ozon errors (239 not for sale): archived 3 (3 older than 3 months), re-imported 4.\n"
    "[09/12/2026  6:30:34,13] Finished with exit code 0 \n"
)


@pytest.fixture(autouse=True)
def _no_real_scheduler_or_sleep(monkeypatch):
    """Nothing here may start a real task or really sleep."""
    def no_run(*a, **k):
        raise AssertionError("subprocess.run called in a test")

    def no_sleep(*a, **k):
        raise AssertionError("time.sleep called in a test")

    monkeypatch.setattr(rc.subprocess, "run", no_run)
    monkeypatch.setattr(rc.time, "sleep", no_sleep)
    monkeypatch.setattr(rc.task_status, "query_scheduled_tasks",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("real query")))


def _row(name, status="Ready", state="Enabled", code=0x40010004):
    return {"name": name, "path": "\\" + name, "status": status, "state": state,
            "last_result_code": code}


def _all_rows(**overrides):
    rows = []
    for task, _ in rc.JOBS:
        kw = overrides.get(task, {})
        rows.append(_row(task, **kw))
    return rows


def _write_logs(tmp_path, logs, date=TODAY):
    for task, pattern in rc.JOBS:
        text = logs.get(task)
        if text is not None:
            (tmp_path / rc.log_name(pattern, date)).write_bytes(text.encode("utf-8"))


def _normal_day_logs():
    """Every job finished except new products (the 2026-12-09 shape)."""
    return {
        "OzonSales_DailyStockUpdate": FINISHED_0,
        "OzonSales_DailyHMStockUpdate": FINISHED_0,
        "OzonSales_DailyNewProducts": NEW_PRODUCTS_1209,
        "OzonSales_DailyPriceUpdate": FINISHED_0,
        "OzonSales_DailyFixProductErrors": FIX_FINISHED,
        "OzonSales_DailyContent": FINISHED_0,
    }


class FakeScheduler:
    """Fake scheduler: query() returns rows; runner() records the run-now call and makes the task show
    Running for `run_polls` queries, then Ready with result 0."""

    def __init__(self, rows, run_polls=2, rc_value=0):
        self.rows = {r["name"]: dict(r) for r in rows}
        self.run_polls = run_polls
        self.rc_value = rc_value
        self.calls = []
        self.queries = 0
        self.left = {}

    def query(self):
        self.queries += 1
        for name in list(self.left):
            if self.left[name] <= 0:
                self.rows[name].update(status="Ready", last_result_code=0)
                del self.left[name]
            else:
                self.left[name] -= 1
        return [dict(r) for r in self.rows.values()], None

    def runner(self, args):
        self.calls.append(list(args))
        if self.rc_value == 0:
            name = args[-1]
            self.rows[name].update(status="Running", last_result_code=0x41301)
            self.left[name] = self.run_polls
        return self.rc_value, "SUCCESS: Attempted to run the scheduled task." if self.rc_value == 0 else "ERROR"


# log_state ------------------------------------------------------------------------------------------------

def test_finished_exit_0_and_2():
    assert rc.log_state(FINISHED_0) == {"state": "finished",
                                        "last_line": "[09/12/2026  2:48:10,73] Finished with exit code 0"}
    assert rc.log_state(FINISHED_2)["state"] == "finished"
    assert rc.log_state("[09/12/2026 14:12:01,55] Finished with exit code -1073741510\n")["state"] == "finished"


def test_skipped_line_is_finished():
    st = rc.log_state(SKIPPED)
    assert st["state"] == "finished" and "SKIPPED: preflight failed" in st["last_line"]


def test_new_products_1209_is_cut_off():
    st = rc.log_state(NEW_PRODUCTS_1209)
    assert st == {"state": "cut_off", "last_line": "page 14: 0 product link(s), 0 new"}


def test_python_only_log_is_cut_off():
    assert rc.log_state(PRICE_PYTHON_ONLY)["state"] == "cut_off"


def test_python_stamped_finished_line_is_not_an_end_line():
    # Python's own "[03:00:22]" stamp has no centiseconds
    assert rc.log_state("[03:00:22] Finished with exit code 0\n")["state"] == "cut_off"
    # daily_price_update.py prints an unstamped "SKIPPED:" line
    assert rc.log_state("== H&M ==\nSKIPPED: too few costs\n")["state"] == "cut_off"


def test_finished_then_a_new_start_is_cut_off():
    text = FINISHED_0 + "[09/12/2026 10:15:00,01] Starting new products run \n[10:15:20] Ozon: 1 offer(s)\n"
    assert rc.log_state(text)["state"] == "cut_off"
    # a new start line alone (killed before Python wrote anything) is cut off too
    assert rc.log_state(FINISHED_0 + "[09/12/2026 10:15:00,01] Starting new products run \n")["state"] == "cut_off"


def test_missing_empty_blank_are_not_run():
    for text in (None, "", "   \n\n \r\n", b""):
        assert rc.log_state(text) == {"state": "not_run", "last_line": None}


def test_trailing_blank_lines_ignored():
    assert rc.log_state(FINISHED_0 + "\n\n   \r\n")["state"] == "finished"
    assert rc.log_state(FINISHED_0.replace("\n", "\r\n") + "\r\n\r\n")["state"] == "finished"


def test_turkish_and_us_date_stamps():
    assert rc.log_state("x\n[09.12.2026  3:00:04,10] Finished with exit code 0 \n")["state"] == "finished"
    assert rc.log_state("x\n[Wed 12/09/2026  3:00:04.10] Finished with exit code 1 \n")["state"] == "finished"
    assert rc.log_state("x\n[Çar 09.12.2026 13:00:04,10] SKIPPED: x\n")["state"] == "finished"
    assert rc.log_state("x\n[12/09/2026 15:20:11.07] Finished with exit code 0\n")["state"] == "finished"


def test_last_line_truncated_and_never_raises():
    st = rc.log_state("x" * 500 + "\n")
    assert st["state"] == "cut_off" and len(st["last_line"]) == rc.LAST_LINE_MAX == 160
    assert rc.log_state(12345)["state"] == "not_run"


def test_read_log_tail_reads_only_the_tail_and_replaces_bad_bytes(tmp_path):
    p = tmp_path / "x.log"
    p.write_bytes(b"A" * (200 * 1024) + b"\n\xff\xfe bad\n" + FINISHED_0.encode("utf-8"))
    text = rc.read_log_tail(str(p))
    assert len(text.encode("utf-8")) <= rc.LOG_TAIL_BYTES + 16
    assert "�" in text
    assert rc.log_state(text)["state"] == "finished"
    assert rc.read_log_tail(str(tmp_path / "missing.log")) is None


# decide ---------------------------------------------------------------------------------------------------

def _states(**kw):
    out = {task: {"state": "finished", "last_line": "[..] Finished with exit code 0"} for task, _ in rc.JOBS}
    for task, state in kw.items():
        out[task] = {"state": state, "last_line": "x"}
    return out


NP = "OzonSales_DailyNewProducts"


def _decision(jobs, task=NP):
    return next(j for j in jobs if j["task"] == task)


def test_decide_resumes_a_cut_off_job_in_jobs_order():
    jobs = rc.decide(_states(**{NP: "cut_off"}), _all_rows(), [], TODAY)
    assert [j["task"] for j in jobs] == [t for t, _ in rc.JOBS]
    d = _decision(jobs)
    assert d["action"] == "resume" and d["state"] == "cut_off"
    assert d["log"] == "new_products_daily_2026-12-09.log"
    assert d["last_result"] == "0x40010004"
    for j in jobs:
        if j["task"] != NP:
            assert j["action"] == "none" and j["reason"] == "finished"


def test_decide_not_run_is_none():
    jobs = rc.decide({}, _all_rows(), [], TODAY)
    assert all(j["action"] == "none" and j["state"] == "not_run" for j in jobs)


def test_decide_skip_not_in_scheduler():
    rows = [r for r in _all_rows() if r["name"] != NP]
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), rows, [], TODAY))
    assert d["action"] == "skip" and d["reason"] == "not in Task Scheduler"


def test_decide_skip_when_query_failed():
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), None, [], TODAY))
    assert d["action"] == "skip" and "could not be read" in d["reason"]


@pytest.mark.parametrize("kw", [{"state": "Disabled"}, {"state": "Devre dışı"}, {"status": "Disabled"}])
def test_decide_skip_disabled(kw):
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(**{NP: kw}), [], TODAY))
    assert d["action"] == "skip" and d["reason"] == "the task is disabled"


@pytest.mark.parametrize("status", ["Running", "Çalışıyor", "running"])
def test_decide_skip_running(status):
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(**{NP: {"status": status}}), [], TODAY))
    assert d["action"] == "skip" and d["reason"] == "still running"


def test_decide_skip_ended_by_hand_or_time_limit():
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(**{NP: {"code": 0x41306}}), [], TODAY))
    assert d["action"] == "skip" and "ended by hand or by its time limit" in d["reason"]


def test_decide_cap_of_two_resumes_a_day_from_history():
    one = [{"date": TODAY, "resumed": [NP]}, {"date": "2026-12-08", "resumed": [NP, NP]}]
    assert _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(), one, TODAY))["action"] == "resume"
    two = one + [{"date": TODAY, "resumed": ["OzonSales_DailyPriceUpdate", NP]}]
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(), two, TODAY))
    assert rc.MAX_RESUMES_PER_DAY == 2
    assert d["action"] == "skip" and "already resumed 2 time(s) today" in d["reason"]
    # another day's resumes don't count
    assert _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(), two, "2026-12-10"))["action"] == "resume"


# 01:00-21:59 window (task #351) -------------------------------------------------------------------------

def _at(hour, minute=0):
    return datetime(2026, 12, 9, hour, minute, tzinfo=NOW.tzinfo)


@pytest.mark.parametrize("hour,minute", [(1, 0), (4, 5), (12, 30), (21, 59)])
def test_decide_resumes_inside_the_window(hour, minute):
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(), [], TODAY, now=_at(hour, minute)))
    assert d["action"] == "resume"


@pytest.mark.parametrize("hour,minute", [(22, 0), (22, 15), (23, 30), (0, 0), (0, 59)])
def test_decide_skips_outside_the_window(hour, minute):
    assert (rc.RESUME_FROM_HOUR, rc.RESUME_UNTIL_HOUR) == (1, 22)
    d = _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(), [], TODAY, now=_at(hour, minute)))
    assert d["action"] == "skip"
    assert d["reason"].startswith(f"outside 01:00-21:59 ({hour:02d}:{minute:02d})")


def test_decide_without_a_time_has_no_window():
    assert rc.in_resume_window(None) is True
    assert _decision(rc.decide(_states(**{NP: "cut_off"}), _all_rows(), [], TODAY))["action"] == "resume"


def test_load_history_skips_bad_lines(tmp_path):
    p = tmp_path / rc.HISTORY_NAME
    p.write_text('{"date": "2026-12-09", "resumed": ["X"]}\nnot json\n\n[1, 2]\n', encoding="utf-8")
    assert rc.load_history(str(p)) == [{"date": "2026-12-09", "resumed": ["X"]}]
    assert rc.load_history(str(tmp_path / "missing.jsonl")) == []


# JOBS = the log checks --------------------------------------------------------------------------------------

def test_jobs_match_the_log_health_checks():
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    # the resume helper's own log check (task #351) is not a daily job; a disabled check (task #401: the
    # retired 02:00 H&M stock job's log-hm-stock) belongs to no job the helper resumes
    pairs = [(c["task"], c["glob"]) for c in checks
             if c.get("kind") == "log" and c.get("task") != "OzonSales_ResumeCutOffJobs"
             and c.get("enabled", True) is not False]
    assert pairs == list(rc.JOBS)


def test_the_retired_02_00_h_and_m_job_is_not_resumed():
    """Task #401: H&M stock is checked every 30 min by OzonSales_HMRollingStock (its next run follows a
    cut-off one); the 02:00 OzonSales_DailyHMStockUpdate is disabled at go-live and left JOBS."""
    assert "OzonSales_DailyHMStockUpdate" not in {t for t, _ in rc.JOBS}
    assert "OzonSales_HMRollingStock" not in {t for t, _ in rc.JOBS}
    assert rc.RETRY_WHEN_BLOCKED == frozenset()
    assert [t for t, _ in rc.JOBS] == ["OzonSales_DailyStockUpdate", "OzonSales_DailyNewProducts",
                                       "OzonSales_DailyPriceUpdate", "OzonSales_DailyLookalikeMerge",
                                       "OzonSales_DailyFixProductErrors", "OzonSales_DailyContent"]
    # a blocked 02:00 log (a manual run) is just a finished run now
    st = rc.job_log_state("OzonSales_DailyHMStockUpdate",
                          "[11/12/2026  2:00:01,96] Starting H&M stock refresh \nABORT: x\n"
                          "[11/12/2026  3:28:35,58] Finished with exit code 2 \n")
    assert st["state"] == "finished"


# main -------------------------------------------------------------------------------------------------------

def _main(tmp_path, sched, argv=(), sleeps=None):
    lines = []
    sleeps = [] if sleeps is None else sleeps
    code = rc.main(list(argv) + ["--repo-dir", str(tmp_path)], runner=sched.runner, query=sched.query,
                   sleep=sleeps.append, now=NOW, out=lines.append)
    return code, lines


def test_dry_run_starts_nothing_and_writes_no_history(tmp_path):
    _write_logs(tmp_path, _normal_day_logs())
    sched = FakeScheduler(_all_rows())
    code, lines = _main(tmp_path, sched, ["--dry-run", "--date", TODAY])
    assert code == 0
    assert sched.calls == []
    assert not (tmp_path / rc.HISTORY_NAME).exists()
    np_line = next(x for x in lines if "(OzonSales_DailyNewProducts)" in x)
    assert np_line == ('New products (OzonSales_DailyNewProducts): cut off, last log line '
                       '"page 14: 0 product link(s), 0 new" (last result 0x40010004) -> would resume')
    assert sum(1 for x in lines if ": finished, last log line" in x) == 4    # 5 jobs since task #401
    assert lines[-1] == "Done (dry run). 1 cut-off job(s) would be resumed, 0 skipped (2026-12-09)."


def test_real_run_calls_run_now_once_and_appends_one_history_line(tmp_path):
    _write_logs(tmp_path, _normal_day_logs())
    sched = FakeScheduler(_all_rows())
    sleeps = []
    code, lines = _main(tmp_path, sched, sleeps=sleeps)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", "OzonSales_DailyNewProducts"]]
    assert sleeps == []          # one job: nothing to wait for before a next start
    assert any(x.endswith("-> resumed") and "(OzonSales_DailyNewProducts)" in x for x in lines)
    assert lines[-1] == "Done. 1 cut-off job(s) resumed, 0 skipped (2026-12-09)."
    hist = (tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8").splitlines()
    assert len(hist) == 1
    rec = json.loads(hist[0])
    assert rec["date"] == TODAY and rec["resumed"] == [NP]
    assert datetime.fromisoformat(rec["at"]).tzinfo is not None
    assert [j["task"] for j in rec["jobs"]] == [t for t, _ in rc.JOBS]
    for j in rec["jobs"]:
        assert set(j) == {"task", "log", "state", "action", "reason", "last_result", "run_rc"}
    np_job = _decision(rec["jobs"])
    assert np_job["state"] == "cut_off" and np_job["action"] == "resume" and np_job["run_rc"] == 0
    assert np_job["last_result"] == "0x40010004"
    # the next sign-in the same day: the history counts 1, a second resume is still allowed, a third not
    code, _ = _main(tmp_path, FakeScheduler(_all_rows()))
    sched3 = FakeScheduler(_all_rows())
    code3, lines3 = _main(tmp_path, sched3)
    assert sched3.calls == [] and code3 == 0
    assert lines3[-1] == "Done. 0 cut-off job(s) resumed, 1 skipped (2026-12-09)."


def test_nothing_is_resumed_at_22(tmp_path):
    _write_logs(tmp_path, _normal_day_logs())
    sched = FakeScheduler(_all_rows())
    lines = []
    code = rc.main(["--repo-dir", str(tmp_path)], runner=sched.runner, query=sched.query,
                   sleep=lambda s: None, now=_at(22, 15), out=lines.append)
    assert code == 0 and sched.calls == []
    np_line = next(x for x in lines if "(OzonSales_DailyNewProducts)" in x)
    assert "skipped: outside 01:00-21:59 (22:15)" in np_line
    assert lines[-1] == "Done. 0 cut-off job(s) resumed, 1 skipped (2026-12-09)."
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == [] and _decision(rec["jobs"])["action"] == "skip"


def test_later_start_after_a_long_wait_respects_the_window(tmp_path):
    # new products resumed at 21:00 and ran past 22:00: the price job is not started any more
    logs = _normal_day_logs()
    logs["OzonSales_DailyPriceUpdate"] = PRICE_PYTHON_ONLY
    _write_logs(tmp_path, logs)
    sched = FakeScheduler(_all_rows(), run_polls=2 * 60 * 60 // rc.POLL_S)   # Running for ~2 h
    lines = []
    code = rc.main(["--repo-dir", str(tmp_path)], runner=sched.runner, query=sched.query,
                   sleep=lambda s: None, now=_at(21, 0), out=lines.append)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", NP]]
    price_line = next(x for x in lines if "(OzonSales_DailyPriceUpdate)" in x)
    assert "skipped: outside 01:00-21:59 (23:0" in price_line
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == [NP]


def test_nothing_to_do_exits_0_and_still_writes_history(tmp_path):
    sched = FakeScheduler(_all_rows())
    code, lines = _main(tmp_path, sched)
    assert code == 0 and sched.calls == []
    assert lines[-1] == "Done. 0 cut-off job(s) resumed, 0 skipped (2026-12-09)."
    assert all("no log today -> nothing to do" in x for x in lines[:-1])
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == [] and len(rec["jobs"]) == len(rc.JOBS) == 6


def test_failed_start_exits_1(tmp_path):
    _write_logs(tmp_path, _normal_day_logs())
    sched = FakeScheduler(_all_rows(), rc_value=1)
    code, lines = _main(tmp_path, sched)
    assert code == 1
    assert sched.calls == [["schtasks", "/run", "/tn", NP]]
    assert any("resume FAILED (schtasks exit 1" in x for x in lines)
    assert lines[-1] == "Done. 0 cut-off job(s) resumed, 0 skipped, 1 failed to start (2026-12-09)."
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == [] and _decision(rec["jobs"])["run_rc"] == 1


def test_query_failure_exits_1_and_starts_nothing(tmp_path):
    _write_logs(tmp_path, _normal_day_logs())
    calls = []
    lines = []
    code = rc.main(["--repo-dir", str(tmp_path)], runner=lambda a: calls.append(a) or (0, ""),
                   query=lambda: ([], "schtasks timed out after 30s"), sleep=lambda s: None,
                   now=NOW, out=lines.append)
    assert code == 1 and calls == []
    assert lines[0].startswith("Task Scheduler could not be read")
    assert "skipped: Task Scheduler could not be read" in next(x for x in lines if NP in x)


def test_raising_query_exits_1_without_a_crash(tmp_path):
    _write_logs(tmp_path, _normal_day_logs())
    lines = []

    def query():
        raise OSError("no scheduler")

    code = rc.main(["--repo-dir", str(tmp_path)], runner=lambda a: (0, ""), query=query,
                   sleep=lambda s: None, now=NOW, out=lines.append)
    assert code == 1 and "no scheduler" in lines[0]


def test_failed_recheck_query_skips_the_later_job_and_exits_1(tmp_path):
    logs = _normal_day_logs()
    logs["OzonSales_DailyPriceUpdate"] = PRICE_PYTHON_ONLY
    _write_logs(tmp_path, logs)
    sched = FakeScheduler(_all_rows(), run_polls=1)   # query 2 sees Running, query 3+ fail
    real_query = sched.query
    n = {"q": 0}

    def query():
        n["q"] += 1
        return real_query() if n["q"] <= 2 else ([], "schtasks timed out after 30s")

    lines = []
    code = rc.main(["--repo-dir", str(tmp_path)], runner=sched.runner, query=query, sleep=lambda s: None,
                   now=NOW, out=lines.append)
    assert code == 1
    assert sched.calls == [["schtasks", "/run", "/tn", NP]]
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    price = _decision(rec["jobs"], "OzonSales_DailyPriceUpdate")
    assert price["action"] == "skip" and "could not be read" in price["reason"]


def test_two_cut_off_jobs_resume_in_order_one_at_a_time(tmp_path):
    logs = _normal_day_logs()
    logs["OzonSales_DailyPriceUpdate"] = PRICE_PYTHON_ONLY
    _write_logs(tmp_path, logs)
    sched = FakeScheduler(_all_rows(), run_polls=3)
    order = []
    real_runner = sched.runner

    def runner(args):
        # the price job only starts once new products no longer shows Running
        order.append((args[-1], sched.rows[NP]["status"]))
        return real_runner(args)

    sched.runner = runner
    sleeps = []
    code, lines = _main(tmp_path, sched, sleeps=sleeps)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", NP],
                           ["schtasks", "/run", "/tn", "OzonSales_DailyPriceUpdate"]]
    assert order[0][0] == NP and order[1] == ("OzonSales_DailyPriceUpdate", "Ready")
    assert sleeps and set(sleeps) == {rc.POLL_S}
    assert lines[-1] == "Done. 2 cut-off job(s) resumed, 0 skipped (2026-12-09)."
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == [NP, "OzonSales_DailyPriceUpdate"]


def test_later_job_is_looked_at_again_before_its_start(tmp_path):
    logs = _normal_day_logs()
    logs["OzonSales_DailyPriceUpdate"] = PRICE_PYTHON_ONLY
    _write_logs(tmp_path, logs)
    sched = FakeScheduler(_all_rows(), run_polls=1)
    price_log = tmp_path / rc.log_name("price_update_daily_{date}.log", TODAY)

    def sleep(s):
        # while we wait for new products, the price job finished on its own
        price_log.write_text(PRICE_PYTHON_ONLY + FINISHED_0, encoding="utf-8")

    lines = []
    code = rc.main(["--repo-dir", str(tmp_path)], runner=sched.runner, query=sched.query, sleep=sleep,
                   now=NOW, out=lines.append)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", NP]]
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    price = _decision(rec["jobs"], "OzonSales_DailyPriceUpdate")
    assert price["state"] == "finished" and price["action"] == "none" and price["run_rc"] is None
    assert rec["resumed"] == [NP]


# wait_for_finish --------------------------------------------------------------------------------------------

def _query_seq(*statuses):
    seq = list(statuses)

    def query():
        status = seq.pop(0) if len(seq) > 1 else seq[0]
        return [_row(NP, status=status)], None
    return query


def test_wait_seen_running_then_not_running(tmp_path):
    sleeps = []
    outcome, waited = rc.wait_for_finish(NP, str(tmp_path / "none.log"),
                                         query=_query_seq("Running", "Çalışıyor", "Running", "Ready"),
                                         sleep=sleeps.append, out=lambda s: None)
    assert outcome == "finished" and waited == 4 * rc.POLL_S and sleeps == [30, 30, 30, 30]


def test_wait_not_seen_running_but_log_finished_moves_on_after_grace(tmp_path):
    log = tmp_path / "x.log"
    log.write_text(FINISHED_0, encoding="utf-8")
    sleeps = []
    outcome, waited = rc.wait_for_finish(NP, str(log), query=_query_seq("Ready"), sleep=sleeps.append,
                                         out=lambda s: None)
    assert rc.START_GRACE_S == 120
    assert outcome == "finished" and waited == rc.START_GRACE_S and len(sleeps) == 4


def test_wait_not_seen_running_log_not_finished_keeps_waiting_then_sees_it(tmp_path):
    log = tmp_path / "x.log"
    log.write_text(NEW_PRODUCTS_1209, encoding="utf-8")
    statuses = ["Ready"] * 6 + ["Running", "Ready"]
    sleeps = []
    outcome, waited = rc.wait_for_finish(NP, str(log), query=_query_seq(*statuses), sleep=sleeps.append,
                                         out=lambda s: None)
    assert outcome == "finished" and len(sleeps) == 8


def test_wait_gives_up_after_max(tmp_path):
    log = tmp_path / "x.log"
    log.write_text(NEW_PRODUCTS_1209, encoding="utf-8")
    sleeps, lines = [], []
    outcome, waited = rc.wait_for_finish(NP, str(log), query=_query_seq("Running"), sleep=sleeps.append,
                                         out=lines.append)
    assert rc.WAIT_MAX_S == 4.5 * 3600 and rc.POLL_S == 30
    assert outcome == "gave_up" and waited == rc.WAIT_MAX_S and len(sleeps) == rc.WAIT_MAX_S // rc.POLL_S
    assert lines and "gave up waiting" in lines[0]


def test_wait_survives_a_failing_query(tmp_path):
    calls = {"n": 0}

    def query():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        if calls["n"] == 2:
            return [], "schtasks timed out"
        return [_row(NP, status="Running" if calls["n"] == 3 else "Ready")], None

    outcome, _ = rc.wait_for_finish(NP, str(tmp_path / "x.log"), query=query, sleep=lambda s: None,
                                    out=lambda s: None)
    assert outcome == "finished" and calls["n"] == 4


# scheduler write ----------------------------------------------------------------------------------------------

def test_default_runner_runs_exactly_the_run_now_command(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return subprocess.CompletedProcess(args, 0, b"SUCCESS: ok\r\n", b"")

    monkeypatch.setattr(rc.subprocess, "run", fake_run)
    assert rc.start_task(NP) == (0, "SUCCESS: ok")
    assert seen["args"] == ["schtasks", "/run", "/tn", NP]
    assert seen["kwargs"]["timeout"] == 30
    if rc.sys.platform == "win32":
        assert seen["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_start_task_refuses_a_task_outside_jobs():
    calls = []
    rc_, msg = rc.start_task("SomeOtherTask", runner=lambda a: calls.append(a) or (0, ""))
    assert rc_ is None and calls == []


def test_source_has_no_other_scheduler_write():
    src = (ROOT / "resume_cut_off_jobs.py").read_text(encoding="utf-8").lower()
    for word in ("/create", "/change", "/end", "/delete"):
        assert word not in src, word


# CLI / bat / task_status ----------------------------------------------------------------------------------------

def test_date_without_dry_run_is_an_argparse_error():
    with pytest.raises(SystemExit) as e:
        rc.parse_args(["--date", TODAY])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        rc.parse_args(["--dry-run", "--date", "09/12/2026"])
    args = rc.parse_args(["--dry-run", "--date", TODAY])
    assert args.dry_run and args.date == TODAY
    assert Path(rc.parse_args([]).repo_dir) == ROOT


def test_describe_result_restart_code():
    assert task_status.describe_result(1073807364)[1:] == ("Stopped by a restart or sign-out", False)
    assert task_status.describe_result("0x40010004") == (0x40010004, "Stopped by a restart or sign-out", False)


def test_bat_file_shape():
    bat = (ROOT / "run_resume_cut_off_jobs.bat").read_text(encoding="utf-8")
    assert 'cd /d "%~dp0"' in bat and "set PYTHONUTF8=1" in bat
    assert "set LOG=resume_cut_off_jobs_%D%.log" in bat
    assert "Get-Date -Format yyyy-MM-dd" in bat
    assert "%PY% -u resume_cut_off_jobs.py >> %LOG% 2>&1" in bat
    assert "echo [%date% %time%] Checking for daily jobs cut off by a restart or sign-out >> %LOG%" in bat
    assert "echo [%date% %time%] Finished with exit code %RC% >> %LOG%" in bat
    assert "exit /b %RC%" in bat and "#347" in bat
    # no bare & in an echo line (it would split the command)
    for line in bat.splitlines():
        if line.lower().startswith("echo"):
            assert not re.search(r"(?<!\^)&", line), line
    # same interpreter as the other daily jobs
    other = (ROOT / "run_fix_product_errors.bat").read_text(encoding="utf-8")
    py = re.search(r"^set PY=.*$", other, re.M).group(0)
    assert py in bat


def test_gitignore_covers_log_and_history():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "resume_cut_off_jobs_*.log" in gi and "*.jsonl" in gi


# task #375: a blocked H&M stock run is started again ---------------------------------------------------------

HM = "OzonSales_DailyHMStockUpdate"
DAY_1211 = "2026-12-11"


@pytest.fixture
def _hm_job_restored(monkeypatch):
    """Task #401 retired the 02:00 H&M stock job (not in JOBS, RETRY_WHEN_BLOCKED empty); the task #375
    blocked-run logic is kept, so the tests below put that job back the way it was."""
    jobs = list(rc.JOBS)
    jobs.insert(1, (HM, "hm_stock_daily_{date}.log"))
    monkeypatch.setattr(rc, "JOBS", tuple(jobs))
    monkeypatch.setattr(rc, "RETRY_WHEN_BLOCKED", frozenset({HM}))
TZ = NOW.tzinfo
# the real tail of hm_stock_daily_2026-12-11.log: H&M blocked the 02:00 run, ABORT, exit code 2
HM_BLOCKED_1211 = (
    "[11/12/2026  2:00:01,96] Starting H&M stock refresh \n"
    "4 live H&M offer(s) were never created on Ozon (sku 0) — skipped.\n"
    "6,306 live H&M offer_id(s), 984 H&M product(s) to read; 0 without a 10-digit article (untouched).\n"
    "H&M home page: HTTP 200\n"
    "  [442/984] 1347431: page 403\n"
    "  H&M: still blocked - the 10 product(s) after the hard block all failed; stopping, 542 product(s) "
    "not read\n"
    "retry pass skipped: H&M is blocking us (home page 403, title: Access Denied)\n"
    "Read 392 of 984 H&M product(s); 592 failed.\n"
    "H&M sessions: H&M answered 403 after 20 product(s) in one session; 21 new session(s), one every 14 "
    "product(s).\n"
    "H&M cost captured for 2,913 of 6,306 live H&M offer(s) (46.2%) -> hm_price_history.jsonl\n"
    "Decision per offer: {'sold_out': 959, 'read_failed': 3385, 'in_stock': 1480, 'size_not_matched': 3, "
    "'few_left': 471, 'colour_gone': 8}\n"
    "H&M blocked us: home page 403 (title: Access Denied); 18 fresh session(s), waited 60 min; 542 product(s) "
    "not read.\n"
    "ABORT: 592/984 products could not be read (> 20%) — H&M may be blocking us. Nothing pushed.\n"
    "H&M block: HTTP 403 on every read (home page 403); 2 session reset(s), 0 cool-down(s) of 15 min, "
    "0 product(s) not read.\n"
    "[11/12/2026  3:28:35,58] Finished with exit code 2 \n"
)
HM_END_1211 = "[11/12/2026  3:28:35,58] Finished with exit code 2"
HM_DONE_1211 = (
    "[11/12/2026  3:45:02,11] Starting H&M stock refresh \n"
    "392 H&M product(s) already read earlier today (hm_stock_reads_today.json) - reading the other 592.\n"
    "Done. {\"date\": \"2026-12-11\"}\n"
    "[11/12/2026  4:30:10,02] Finished with exit code 0 \n"
)


def _at_1211(hour, minute=0, second=0):
    return datetime(2026, 12, 11, hour, minute, second, tzinfo=TZ)


def _done_pattern():
    checks = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))["checks"]
    return {c["id"]: c for c in checks}["log-resume-cut-off"]["must_match"][0]


@pytest.mark.usefixtures("_hm_job_restored")
def test_job_log_state_real_1211_h_and_m_log_is_blocked():
    st = rc.job_log_state(HM, HM_BLOCKED_1211)
    assert st == {"state": "blocked", "last_line": HM_END_1211, "ended_at": "03:28:35"}
    assert rc.job_log_state(HM, HM_BLOCKED_1211.encode("utf-8"))["state"] == "blocked"
    assert rc.job_log_state(HM, HM_BLOCKED_1211.replace("\n", "\r\n") + "\r\n\r\n")["state"] == "blocked"
    # plain log_state() is unchanged: exit code 2 is a finished run
    assert rc.log_state(HM_BLOCKED_1211) == {"state": "finished", "last_line": HM_END_1211}
    assert rc.RETRY_WHEN_BLOCKED == {HM} and rc.BLOCKED_RETRY_GAP_MIN == 15


@pytest.mark.usefixtures("_hm_job_restored")
def test_job_log_state_h_and_m_exit_2_without_abort_is_finished():
    text = "[11/12/2026  2:00:01,96] Starting H&M stock refresh \nTraceback ...\n" + HM_END_1211 + "\n"
    assert rc.job_log_state(HM, text) == {"state": "finished", "last_line": HM_END_1211}
    # an ABORT from an earlier run, before the last start line, doesn't count
    again = (HM_BLOCKED_1211 + "[11/12/2026  3:45:02,11] Starting H&M stock refresh \nboom\n"
             "[11/12/2026  3:46:00,00] Finished with exit code 2 \n")
    assert rc.job_log_state(HM, again)["state"] == "finished"


@pytest.mark.usefixtures("_hm_job_restored")
def test_job_log_state_other_jobs_keep_log_state():
    ms = HM_BLOCKED_1211.replace("H&M stock refresh", "M&S stock refresh")
    assert rc.job_log_state("OzonSales_DailyStockUpdate", ms)["state"] == "finished"
    assert rc.job_log_state("OzonSales_DailyContent", HM_BLOCKED_1211)["state"] == "finished"
    assert rc.job_log_state(NP, NEW_PRODUCTS_1209) == rc.log_state(NEW_PRODUCTS_1209)
    for text in (None, "", FINISHED_0, SKIPPED, NEW_PRODUCTS_1209):
        assert rc.job_log_state(HM, text) == rc.log_state(text)


@pytest.mark.usefixtures("_hm_job_restored")
def test_job_log_state_a_later_good_run_or_a_cut_off_retry():
    assert rc.job_log_state(HM, HM_BLOCKED_1211 + HM_DONE_1211)["state"] == "finished"
    # the retry is still running (or was cut off): cut off, not blocked
    running = HM_BLOCKED_1211 + "[11/12/2026  3:45:02,11] Starting H&M stock refresh \n  [25/592] x: ok\n"
    assert rc.job_log_state(HM, running)["state"] == "cut_off"
    # the retry was blocked too: blocked again, with its own end time
    second = HM_BLOCKED_1211.replace(" 2:00:01,96", " 3:45:02,11").replace(" 3:28:35,58", " 5:01:09,40")
    st = rc.job_log_state(HM, HM_BLOCKED_1211 + second)
    assert st["state"] == "blocked" and st["ended_at"] == "05:01:09"


@pytest.mark.usefixtures("_hm_job_restored")
def test_job_log_state_without_a_start_line_in_the_tail_and_odd_times():
    tail = HM_BLOCKED_1211.split("\n", 1)[1]              # the 64 KB tail lost the start line
    assert rc.job_log_state(HM, tail)["state"] == "blocked"
    odd = HM_BLOCKED_1211.replace(" 3:28:35,58]", " 29:61:35,58]")
    st = rc.job_log_state(HM, odd)
    assert st["state"] == "blocked" and st["ended_at"] is None
    assert rc.job_log_state(HM, 12345)["state"] == "not_run"


def _blocked_states(ended_at="03:28:35"):
    states = _states()
    states[HM] = {"state": "blocked", "last_line": HM_END_1211, "ended_at": ended_at}
    return states


def _hm_rows(**kw):
    return _all_rows(**{HM: dict({"code": 0}, **kw)})


@pytest.mark.usefixtures("_hm_job_restored")
def test_decide_blocked_starts_again_after_the_gap():
    d = _decision(rc.decide(_blocked_states(), _hm_rows(), [], DAY_1211, now=_at_1211(3, 45)), HM)
    assert d["action"] == "resume" and d["state"] == "blocked"
    assert d["reason"] == "H&M blocked the reads (ABORT, exit code 2): reading the rest again"
    d = _decision(rc.decide(_blocked_states(), _hm_rows(), [], DAY_1211, now=_at_1211(3, 40)), HM)
    assert d["action"] == "skip" and d["reason"] == "H&M blocked it at 03:28; trying again from 03:43"
    # exactly 15 min after the end line: started
    at = _at_1211(3, 43, 35)
    assert _decision(rc.decide(_blocked_states(), _hm_rows(), [], DAY_1211, now=at), HM)["action"] == "resume"
    # unknown end time or no time given: no gap
    assert _decision(rc.decide(_blocked_states(None), _hm_rows(), [], DAY_1211, now=_at_1211(3, 29)),
                     HM)["action"] == "resume"
    assert _decision(rc.decide(_blocked_states(), _hm_rows(), [], DAY_1211), HM)["action"] == "resume"


@pytest.mark.usefixtures("_hm_job_restored")
@pytest.mark.parametrize("kw,reason", [
    ({"status": "Running"}, "still running"),
    ({"state": "Disabled"}, "the task is disabled"),
    ({"code": 0x41306}, "ended by hand or by its time limit"),
])
def test_decide_blocked_skips_like_a_cut_off_job(kw, reason):
    d = _decision(rc.decide(_blocked_states(), _hm_rows(**kw), [], DAY_1211, now=_at_1211(3, 45)), HM)
    assert d["action"] == "skip" and reason in d["reason"]


@pytest.mark.usefixtures("_hm_job_restored")
def test_decide_blocked_skips_not_in_scheduler_outside_the_window_and_after_the_cap():
    rows = [r for r in _hm_rows() if r["name"] != HM]
    d = _decision(rc.decide(_blocked_states(), rows, [], DAY_1211, now=_at_1211(3, 45)), HM)
    assert d["action"] == "skip" and d["reason"] == "not in Task Scheduler"
    d = _decision(rc.decide(_blocked_states(), _hm_rows(), [], DAY_1211, now=_at_1211(22, 0)), HM)
    assert d["action"] == "skip" and d["reason"].startswith("outside 01:00-21:59 (22:00)")
    # the cap of 2 a day is shared with cut-off resumes
    two = [{"date": DAY_1211, "resumed": [HM]}, {"date": DAY_1211, "resumed": [HM], "retried_blocked": [HM]}]
    d = _decision(rc.decide(_blocked_states(), _hm_rows(), two, DAY_1211, now=_at_1211(5, 15)), HM)
    assert d["action"] == "skip" and "already resumed 2 time(s) today (max 2)" in d["reason"]
    assert _decision(rc.decide(_blocked_states(), _hm_rows(), two[:1], DAY_1211, now=_at_1211(5, 15)),
                     HM)["action"] == "resume"


def _day_1211_logs(**over):
    logs = {task: FINISHED_0 for task, _ in rc.JOBS}
    logs["OzonSales_DailyFixProductErrors"] = FIX_FINISHED
    logs[HM] = HM_BLOCKED_1211
    logs.update(over)
    return logs


def _main_1211(tmp_path, sched, argv=(), now=None, sleep=None):
    lines = []
    code = rc.main(list(argv) + ["--repo-dir", str(tmp_path)], runner=sched.runner, query=sched.query,
                   sleep=sleep or (lambda s: None), now=now or _at_1211(12, 30), out=lines.append)
    return code, lines


@pytest.mark.usefixtures("_hm_job_restored")
def test_real_run_starts_the_blocked_h_and_m_run_once(tmp_path):
    _write_logs(tmp_path, _day_1211_logs(), date=DAY_1211)
    sched = FakeScheduler(_hm_rows())
    code, lines = _main_1211(tmp_path, sched)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", HM]]
    assert f'H&M stock ({HM}): blocked by H&M, last log line "{HM_END_1211}" -> started again' in lines
    assert sum(1 for x in lines if ": finished, last log line" in x and x.endswith("-> nothing to do")) == 6
    done = "Done. 0 cut-off job(s) resumed, 1 blocked H&M run(s) started again, 0 skipped (2026-12-11)."
    assert lines[-1] == done
    assert re.search(_done_pattern(), done, re.M)
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["date"] == DAY_1211 and rec["resumed"] == [HM] and rec["retried_blocked"] == [HM]
    for j in rec["jobs"]:
        assert set(j) == {"task", "log", "state", "action", "reason", "last_result", "run_rc"}
    hm = _decision(rec["jobs"], HM)
    assert (hm["state"], hm["action"], hm["run_rc"], hm["log"]) == ("blocked", "resume", 0,
                                                                     "hm_stock_daily_2026-12-11.log")
    # blocked again later the same day: one more start, then the shared cap of 2
    code, lines = _main_1211(tmp_path, FakeScheduler(_hm_rows()))
    assert lines[-1] == done
    sched3 = FakeScheduler(_hm_rows())
    code3, lines3 = _main_1211(tmp_path, sched3)
    assert code3 == 0 and sched3.calls == []
    assert lines3[-1] == "Done. 0 cut-off job(s) resumed, 1 skipped (2026-12-11)."
    assert "skipped: already resumed 2 time(s) today (max 2)" in next(x for x in lines3 if f"({HM})" in x)


@pytest.mark.usefixtures("_hm_job_restored")
def test_dry_run_shows_would_start_again_and_starts_nothing(tmp_path):
    _write_logs(tmp_path, _day_1211_logs(), date=DAY_1211)
    sched = FakeScheduler(_hm_rows())
    code, lines = _main_1211(tmp_path, sched, ["--dry-run", "--date", DAY_1211])
    assert code == 0 and sched.calls == []
    assert not (tmp_path / rc.HISTORY_NAME).exists()
    assert f'H&M stock ({HM}): blocked by H&M, last log line "{HM_END_1211}" -> would start again' in lines
    assert sum(1 for x in lines if x.endswith("-> nothing to do") and ": finished, last log line" in x) == 6
    assert lines[-1] == ("Done (dry run). 0 cut-off job(s) would be resumed, 1 blocked H&M run(s) would be "
                         "started again, 0 skipped (2026-12-11).")


@pytest.mark.usefixtures("_hm_job_restored")
def test_inside_the_gap_the_blocked_run_is_skipped(tmp_path):
    _write_logs(tmp_path, _day_1211_logs(), date=DAY_1211)
    sched = FakeScheduler(_hm_rows())
    code, lines = _main_1211(tmp_path, sched, now=_at_1211(3, 30))
    assert code == 0 and sched.calls == []
    assert (f'H&M stock ({HM}): blocked by H&M, last log line "{HM_END_1211}" -> skipped: H&M blocked it at '
            "03:28; trying again from 03:43") in lines
    assert lines[-1] == "Done. 0 cut-off job(s) resumed, 1 skipped (2026-12-11)."
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == [] and rec["retried_blocked"] == []


@pytest.mark.usefixtures("_hm_job_restored")
def test_a_retry_that_finished_is_left_alone(tmp_path):
    _write_logs(tmp_path, _day_1211_logs(**{HM: HM_BLOCKED_1211 + HM_DONE_1211}), date=DAY_1211)
    sched = FakeScheduler(_hm_rows())
    code, lines = _main_1211(tmp_path, sched)
    assert code == 0 and sched.calls == []
    assert lines[-1] == "Done. 0 cut-off job(s) resumed, 0 skipped (2026-12-11)."


@pytest.mark.usefixtures("_hm_job_restored")
def test_cut_off_and_blocked_in_one_tick_one_at_a_time(tmp_path):
    # M&S stock cut off by a restart, H&M blocked: M&S first, then H&M looked at again and started
    _write_logs(tmp_path, _day_1211_logs(**{"OzonSales_DailyStockUpdate": PRICE_PYTHON_ONLY}), date=DAY_1211)
    sched = FakeScheduler(_hm_rows(), run_polls=2)
    sleeps = []
    code, lines = _main_1211(tmp_path, sched, sleep=sleeps.append)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", "OzonSales_DailyStockUpdate"],
                           ["schtasks", "/run", "/tn", HM]]
    assert sleeps and set(sleeps) == {rc.POLL_S}
    done = "Done. 1 cut-off job(s) resumed, 1 blocked H&M run(s) started again, 0 skipped (2026-12-11)."
    assert lines[-1] == done and re.search(_done_pattern(), done, re.M)
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert rec["resumed"] == ["OzonSales_DailyStockUpdate", HM] and rec["retried_blocked"] == [HM]


@pytest.mark.usefixtures("_hm_job_restored")
def test_inside_the_gap_only_the_cut_off_job_starts(tmp_path):
    # 03:30: M&S stock (cut off) is resumed; H&M (blocked at 03:28) is still inside its 15 min gap
    _write_logs(tmp_path, _day_1211_logs(**{"OzonSales_DailyStockUpdate": PRICE_PYTHON_ONLY}), date=DAY_1211)
    sched = FakeScheduler(_hm_rows(), run_polls=2)
    code, lines = _main_1211(tmp_path, sched, now=_at_1211(3, 30))
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", "OzonSales_DailyStockUpdate"]]
    assert lines[-1] == "Done. 1 cut-off job(s) resumed, 1 skipped (2026-12-11)."


@pytest.mark.usefixtures("_hm_job_restored")
def test_look_again_sees_a_run_that_h_and_m_blocked_meanwhile(tmp_path):
    # first look: the H&M log has no end line (cut off); while M&S stock is resumed and waited for, the
    # H&M log gets its ABORT and exit code 2: the look again (job_log_state) sees it blocked
    _write_logs(tmp_path, _day_1211_logs(**{"OzonSales_DailyStockUpdate": PRICE_PYTHON_ONLY}), date=DAY_1211)
    hm_log = tmp_path / rc.log_name("hm_stock_daily_{date}.log", DAY_1211)
    hm_log.write_text(HM_BLOCKED_1211.rsplit("[11/12/2026  3:28", 1)[0], encoding="utf-8")
    sched = FakeScheduler(_hm_rows(), run_polls=1)

    def sleep(_s):
        hm_log.write_text(HM_BLOCKED_1211, encoding="utf-8")

    code, lines = _main_1211(tmp_path, sched, sleep=sleep)
    assert code == 0
    assert sched.calls == [["schtasks", "/run", "/tn", "OzonSales_DailyStockUpdate"],
                           ["schtasks", "/run", "/tn", HM]]
    rec = json.loads((tmp_path / rc.HISTORY_NAME).read_text(encoding="utf-8"))
    assert _decision(rec["jobs"], HM)["state"] == "blocked" and rec["retried_blocked"] == [HM]
    assert lines[-1] == ("Done. 1 cut-off job(s) resumed, 1 blocked H&M run(s) started again, "
                         "0 skipped (2026-12-11).")
