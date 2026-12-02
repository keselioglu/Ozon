"""
Read-only Overview refresh (task #231): rebuilds every input of the Ozon
Sales app's Overview tab, then the snapshot itself.

Steps, one after another, each in its own subprocess with this same Python
(cwd = this folder), so a crash in one step never stops the next:
  1. catalog_status      catalog_status.py (read-only Ozon reads: live ids,
                         stock -> for_sale, live prices; writes
                         catalog_status.json, catalog_live_offer_ids.json,
                         catalog_live_prices.json)             timeout 15 min
  2. overview_metrics    daily_report.py --overview-metrics-only (campaigns +
                         34h sales -> overview_metrics.json; no report is
                         posted or sent)                       timeout 15 min
  3. account_snapshot    account_snapshot.py (offline -> account_snapshot.json)
                                                               timeout  5 min

One line per step (name, exit code, seconds; on failure the last error
line). Exit 0 when account_snapshot.py succeeded, even if an earlier step
failed (the snapshot then flags the old source), else 1. Each run appends
one line to gitignored overview_refresh_history.jsonl:
  {"started_at", "finished_at", "steps": {name: {"rc", "seconds"}}}
rc is null when the step timed out or could not start.

This script uses no Ozon write endpoint; it only runs the existing
read-only scripts above.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(BASE_DIR, "overview_refresh_history.jsonl")

# (name, script + args, timeout seconds)
STEPS = (
    ("catalog_status", ["catalog_status.py"], 15 * 60),
    ("overview_metrics", ["daily_report.py", "--overview-metrics-only"], 15 * 60),
    ("account_snapshot", ["account_snapshot.py"], 5 * 60),
)
SNAPSHOT_STEP = "account_snapshot"


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _last_line(text):
    for line in reversed((text or "").splitlines()):
        if line.strip():
            return line.strip()
    return ""


def run_step(name, args, timeout, runner=subprocess.run):
    """Runs one step; returns {"rc", "seconds", "error"}. Never raises."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    start = time.monotonic()
    rc, error = None, ""
    try:
        proc = runner([sys.executable] + list(args), cwd=BASE_DIR, env=env,
                      capture_output=True, text=True, encoding="utf-8",
                      errors="replace", timeout=timeout)
        rc = proc.returncode
        if rc != 0:
            error = _last_line(proc.stderr) or _last_line(proc.stdout)
    except subprocess.TimeoutExpired:
        error = f"timed out after {timeout}s"
    except Exception as e:  # could not start at all
        error = f"{type(e).__name__}: {e}"
    return {"rc": rc, "seconds": round(time.monotonic() - start, 1), "error": error}


def append_history(path, record):
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"history not written: {e}")


def main(argv=None, runner=subprocess.run):
    ap = argparse.ArgumentParser(
        description="Read-only Overview refresh: catalog_status.py, then "
                    "daily_report.py --overview-metrics-only, then account_snapshot.py.")
    ap.add_argument("--history", default=HISTORY_FILE,
                    help="run history file (default: overview_refresh_history.jsonl)")
    args = ap.parse_args(argv)

    started_at = _now_iso()
    steps = {}
    for name, step_args, timeout in STEPS:
        res = run_step(name, step_args, timeout, runner=runner)
        steps[name] = {"rc": res["rc"], "seconds": res["seconds"]}
        rc_text = "timeout/not started" if res["rc"] is None else str(res["rc"])
        line = f"{name}: exit {rc_text}, {res['seconds']}s"
        if res["rc"] != 0 and res["error"]:
            line += f" | {res['error']}"
        print(line, flush=True)

    append_history(args.history, {"started_at": started_at, "finished_at": _now_iso(),
                                  "steps": steps})
    return 0 if steps[SNAPSHOT_STEP]["rc"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
