"""Task #350: the new-products job survives a cut-off (2026-12-09 03:59, Windows Update restart).

A stale new_products.lock (dead pid, garbage, written before the last boot, 6 h+ old) is taken over;
a live one still exits 3. A status left "running" by a cut-off run gets ONE "interrupted" history
line before the new run's own line. conftest redirects LOCK/STATUS/HISTORY/DRYRUN to tmp_path.
"""
import json
import os
import time

import pytest

import hm_chrome_lock
import run_new_products as rnp

NOW = time.time()
BOOT = NOW - 3600          # the PC started an hour ago (injected)


@pytest.fixture
def job(monkeypatch):
    calls = []

    def fake_run(dry_run=False, today=None, test_products=None, test_offers=None):
        calls.append(dry_run)
        return {"date": today or "2026-12-09", "dry_run": dry_run, "state": "completed",
                "started_at": "2026-12-09T10:00:00", "created": {}, "failed": {}}

    monkeypatch.setattr(rnp, "preload_modules", lambda names=rnp.PRELOAD: None)
    monkeypatch.setattr(rnp, "run", fake_run)
    monkeypatch.setattr(rnp, "telegram", lambda text: None)
    monkeypatch.setattr(hm_chrome_lock, "last_boot_ts", lambda: BOOT)
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: True)
    return calls


def write_lock(text, mtime=None):
    with open(rnp.LOCK_FILE, "w") as f:
        f.write(text)
    if mtime is not None:
        os.utime(rnp.LOCK_FILE, (mtime, mtime))


def history():
    if not os.path.exists(rnp.HISTORY_FILE):
        return []
    with open(rnp.HISTORY_FILE, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_status(data):
    with open(rnp.STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)


# --- lock_state (pure) ---------------------------------------------------------------------------

def test_missing_lock_is_free():
    assert rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True, boot_ts=BOOT) == (True, "no lock file", None)


def test_live_fresh_lock_after_boot_is_not_stale():
    write_lock("4321", mtime=NOW - 600)
    stale, reason, pid = rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True, boot_ts=BOOT)
    assert (stale, pid) == (False, 4321)


def test_dead_pid_is_stale():
    write_lock("4321", mtime=NOW - 600)
    stale, reason, pid = rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: False, boot_ts=BOOT)
    assert stale and pid == 4321 and "not running" in reason


@pytest.mark.parametrize("text", ["", "garbage", "12ab", "{\"pid\": 5}"])
def test_garbage_is_stale(text):
    write_lock(text, mtime=NOW - 600)
    stale, reason, pid = rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True, boot_ts=BOOT)
    assert stale and pid is None and reason == "no pid in it"


def test_written_before_boot_is_stale_even_with_a_live_pid():
    write_lock("17360", mtime=BOOT - 3540)        # 03:00 run, PC restarted at 03:59
    stale, reason, pid = rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True, boot_ts=BOOT)
    assert (stale, reason, pid) == (True, "PC restarted since", 17360)


def test_six_hours_old_is_stale_even_with_a_live_pid():
    # 9 h since 2026-12-16 (was 6): the job may now run 7h50m (00:10 -> 08:00)
    assert rnp.LOCK_STALE_S == 9 * 3600
    write_lock("4321", mtime=NOW - 9 * 3600)
    stale, reason, _ = rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True, boot_ts=NOW - 20 * 3600)
    assert stale and "h old" in reason
    write_lock("4321", mtime=NOW - 9 * 3600 + 60)
    assert rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True, boot_ts=NOW - 20 * 3600)[0] is False


def test_unknown_boot_time_keeps_the_pid_rule(monkeypatch):
    monkeypatch.setattr(hm_chrome_lock, "last_boot_ts", lambda: None)   # not Windows / read failed
    write_lock("4321", mtime=NOW - 600)
    assert rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: True)[0] is False
    assert rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=lambda p: False)[0] is True


def test_alive_raising_counts_as_not_running():
    write_lock("4321", mtime=NOW - 600)

    def boom(pid):
        raise OSError("x")
    assert rnp.lock_state(rnp.LOCK_FILE, now=NOW, alive=boom, boot_ts=BOOT)[0] is True


# --- main(): take over or exit 3 -----------------------------------------------------------------

def test_dead_pid_lock_is_taken_over(job, monkeypatch, capsys):
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)
    write_lock("17360", mtime=time.time() - 600)
    assert rnp.main([]) == 0
    assert job == [False]
    out = capsys.readouterr().out
    assert "new_products.lock from pid 17360 (since " in out
    assert "is stale (pid 17360 not running) -- taking it over" in out
    assert not os.path.exists(rnp.LOCK_FILE)   # released at the end


def test_garbage_lock_is_taken_over(job, capsys):
    with open(rnp.LOCK_FILE, "wb") as f:
        f.write(b"\x00\xffnot a pid")
    assert rnp.main([]) == 0
    assert job == [False]
    assert "is stale (no pid in it) -- taking it over" in capsys.readouterr().out


def test_lock_from_before_the_boot_is_taken_over_even_with_a_live_pid(job, capsys):
    write_lock("17360", mtime=BOOT - 3540)
    assert rnp.main([]) == 0
    assert job == [False]
    assert "is stale (PC restarted since) -- taking it over" in capsys.readouterr().out


def test_six_hour_old_lock_is_taken_over(job, monkeypatch):
    monkeypatch.setattr(hm_chrome_lock, "last_boot_ts", lambda: time.time() - 24 * 3600)
    write_lock("4321", mtime=time.time() - 9 * 3600 - 5)
    assert rnp.main([]) == 0
    assert job == [False]


def test_lock_is_overwritten_with_our_pid(job, monkeypatch):
    monkeypatch.setattr(hm_chrome_lock, "pid_alive", lambda pid: False)
    seen = []
    monkeypatch.setattr(rnp, "run", lambda **kw: seen.append(open(rnp.LOCK_FILE).read()) or
                        {"date": "2026-12-09", "dry_run": False, "state": "completed", "created": {}, "failed": {}})
    write_lock("17360", mtime=time.time() - 600)
    rnp.main([])
    assert seen == [str(os.getpid())]   # plain pid, as before


def test_live_lock_exits_3_without_running(job, capsys):
    write_lock("4321", mtime=time.time() - 600)
    assert rnp.main([]) == 3
    assert job == []
    out = capsys.readouterr().out
    assert "new_products.lock exists -- another run is active (pid 4321, since " in out
    assert "). Exiting." in out
    assert open(rnp.LOCK_FILE).read() == "4321"     # never stolen from a live run
    assert history() == []


def test_live_lock_leaves_a_running_status_alone(job):
    write_lock("4321", mtime=time.time() - 600)
    write_status({"date": "2026-12-09", "started_at": "2026-12-09T03:00:01", "state": "running"})
    assert rnp.main([]) == 3
    assert history() == []


def test_no_lock_runs(job):
    assert rnp.main([]) == 0
    assert job == [False]


# --- the cut-off run's "interrupted" record ------------------------------------------------------

def test_running_status_adds_one_interrupted_line_before_the_new_run(job, capsys):
    write_lock("17360", mtime=BOOT - 3540)
    write_status({"date": "2026-12-09", "dry_run": False, "started_at": "2026-12-09T03:00:01",
                  "state": "running", "ms_found": {}, "created": {}})
    assert rnp.main([]) == 0
    lines = history()
    assert len(lines) == 2
    cut, new = lines
    assert cut["state"] == "interrupted"
    assert cut["date"] == "2026-12-09" and cut["started_at"] == "2026-12-09T03:00:01"
    assert cut["dry_run"] is False and cut["finished_at"] is None
    assert cut["detected_at"] and cut["note"] == rnp.INTERRUPTED_NOTE
    assert new["state"] == "completed"
    assert sum(1 for x in lines if x["state"] == "interrupted") == 1
    assert ("Previous run of 2026-12-09 (started 2026-12-09T03:00:01) was cut off before it finished "
            "-- this run starts over") in capsys.readouterr().out
    # the new run's status replaces the stale "running" one
    assert json.load(open(rnp.STATUS_FILE, encoding="utf-8"))["state"] == "completed"


@pytest.mark.parametrize("state", ["completed", "completed_with_errors", "failed", "nothing_planned"])
def test_finished_status_adds_no_interrupted_line(job, state):
    write_status({"date": "2026-12-08", "started_at": "2026-12-08T03:00:01", "state": state})
    assert rnp.main([]) == 0
    lines = history()
    assert [x["state"] for x in lines] == ["completed"]


@pytest.mark.parametrize("content", [None, "", "{not json", "[1, 2]"])
def test_missing_or_corrupt_status_does_nothing(job, content):
    if content is not None:
        with open(rnp.STATUS_FILE, "w", encoding="utf-8") as f:
            f.write(content)
    assert rnp.main([]) == 0
    assert [x["state"] for x in history()] == ["completed"]


def test_dry_run_writes_no_history_line(job):
    write_status({"date": "2026-12-09", "started_at": "2026-12-09T03:00:01", "state": "running"})
    assert rnp.main(["--dry-run"]) == 0
    assert job == [True]
    assert history() == []
    # the status is left for the next real run to record
    assert json.load(open(rnp.STATUS_FILE, encoding="utf-8"))["state"] == "running"


def test_note_interrupted_run_never_raises_on_a_bad_history_path(monkeypatch, tmp_path):
    write_status({"date": "2026-12-09", "started_at": "2026-12-09T03:00:01", "state": "running"})
    monkeypatch.setattr(rnp, "HISTORY_FILE", str(tmp_path / "no_such_dir" / "h.jsonl"))
    line = rnp.note_interrupted_run()
    assert line["state"] == "interrupted"
