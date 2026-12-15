"""
Resume helper (task #353, Dev Manager #347): start a daily OzonSales job again when a restart or a
sign-out cut it off.

2026-12-09: Windows Update restarted the PC at 03:59 (MoUsoCoreWorker, event 1074) while the 03:00
OzonSales_DailyNewProducts job was still in M&S discovery. The job was killed: its log stops at 03:57
with no "Finished with exit code" line, Task Scheduler recorded 0x40010004 (process ended at shutdown)
and nothing was uploaded that day. "Start when available" only covers a MISSED start, so nothing
started the killed job again.

What it does (run_resume_cut_off_jobs.bat, scheduled as OzonSales_ResumeCutOffJobs by
install_resume_task.py: at sign-in and every 30 min 01:15-22:15, task #351 / Dev Manager #348):
  1. Reads today's log (local date, the date the run_*.bat files use) of each daily job in JOBS. Only
     the file's last 64 KB is read. log_state() says
       not_run   no log, or an empty / blank-only log;
       finished  the last non-blank line is the .bat's own end line (END_LINE_RE: "[<date> H:MM:SS,cc]
                 Finished with exit code N" or "[...] SKIPPED: ..."; a .bat writes it last, also after a
                 Python crash, so only a killed run lacks it);
       cut_off   anything else.
  2. Reads Task Scheduler through task_status.query_scheduled_tasks() (read-only) and today's lines of
     resume_cut_off_jobs_history.jsonl, then decide() says per job: resume, skip (with the reason) or
     none. A cut-off job is skipped when its task is not in Task Scheduler, is disabled, is running
     right now, its last result is 0x41306 (ended by hand or by its time limit: on purpose, not a
     restart), it was already resumed MAX_RESUMES_PER_DAY times today, or the local time is outside
     01:00-21:59 (RESUME_FROM_HOUR / RESUME_UNTIL_HOUR, task #351: a later start would run into the
     next day's 01:00-03:00 jobs and hold their locks).
  3. Starts each job to resume, in JOBS (schedule) order, one at a time, with the scheduler's own
     "run now" (RUN_ARGS + task name; the task's Last Run Result then shows the resumed run, which the
     job-* health checks read). Before the next one it waits for the current one (wait_for_finish).
     Right before each later start it looks again (log + scheduler) in case that job changed meanwhile.
  The scheduler run-now call is the only scheduler write here: this module never creates, changes,
  ends or deletes a scheduled task.

A blocked H&M stock run is started again too (task #375). 2026-12-10/11: H&M blocked the 02:00 H&M
stock run after 300-400 of ~980 products; it printed "ABORT: ..." (more than 20% not read), exited 2
and pushed nothing, so the Overview showed H&M stock and price 0, although H&M was readable again
about 40 min later. job_log_state() (read_states() and the look before a later start use it; plain
log_state() and wait_for_finish() are unchanged) gives a job in RETRY_WHEN_BLOCKED
(OzonSales_DailyHMStockUpdate until task #401; empty since then: the 02:00 H&M stock job is retired, H&M
stock is checked every 30 min by OzonSales_HMRollingStock and it is no longer in JOBS) the state
       blocked   the last non-blank line is the .bat's "Finished with exit code 2" and a line starting
                 "ABORT:" comes after the last .bat start line ("[...] Starting ..."); ended_at is the
                 end line's H:MM:SS ("03:28:35"), None when it can't be read.
Exit code 2 without an ABORT line, or any other job, stays 'finished'. A blocked job goes through the
same skips as a cut-off one (not in Task Scheduler, disabled, running, 0x41306, outside 01:00-21:59,
MAX_RESUMES_PER_DAY: cut-off resumes and blocked retries share the cap of 2 a day), plus a gap: it waits
until BLOCKED_RETRY_GAP_MIN (15) min after ended_at ("H&M blocked it at 03:28; trying again from
03:43"; an unknown ended_at has no gap). Then it is started again ("blocked by H&M, last log line ...
-> started again"); refresh_hm_stock.py then reads only the products not read fine earlier today
(hm_stock_reads_today.json). So a block morning gets the 02:00 run plus up to 2 retries (ticks about
03:45 and 05:15) before the 05:00 price job's H&M cost check at about 06:35.

Output: one line per job and a last line "Done. N cut-off job(s) resumed, M skipped (YYYY-MM-DD)."
(dry run: "Done (dry run). N cut-off job(s) would be resumed, M skipped (...)"). When a blocked H&M run
was started again (K > 0, task #375): "Done. N cut-off job(s) resumed, K blocked H&M run(s) started
again, M skipped (...)." (N = cut-off resumes only; dry run: "... would be resumed, K blocked H&M
run(s) would be started again, ..."); both forms match the log-resume-cut-off check's "^Done\\. \\d+
cut-off job". A real run appends one line to resume_cut_off_jobs_history.jsonl: {at, date, resumed,
retried_blocked, jobs: [{task, log, state, action, reason, last_result, run_rc}]}; resumed lists every
task started (blocked retries too, for the cap), retried_blocked (task #375) the blocked ones. Exit 1
if the scheduler query failed or a start failed, else 0.

  python resume_cut_off_jobs.py                       (what run_resume_cut_off_jobs.bat runs)
  python resume_cut_off_jobs.py --dry-run [--date YYYY-MM-DD] [--repo-dir PATH]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

import task_status

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))

# (scheduled task, today's log name) in schedule order; the same task / glob pairs as the `log`
# checks in health_checks.json (a test keeps them in step).
# Task #401: OzonSales_DailyHMStockUpdate (02:00) is retired (disabled at go-live): H&M stock is checked every
# 30 min by OzonSales_HMRollingStock, whose next run simply follows a cut-off one, so it is not resumed here.
JOBS = (
    ("OzonSales_DailyStockUpdate", "refresh_live_stock_daily_{date}.log"),
    ("OzonSales_DailyNewProducts", "new_products_daily_{date}.log"),
    ("OzonSales_DailyPriceUpdate", "price_update_daily_{date}.log"),
    ("OzonSales_DailyLookalikeMerge", "lookalike_merge_{date}.log"),   # task #407, 05:45
    ("OzonSales_DailyFixProductErrors", "fix_product_errors_daily_{date}.log"),
    ("OzonSales_DailyContent", "content_daily_{date}.log"),
)
DISPLAY_NAMES = {
    "OzonSales_DailyStockUpdate": "M&S stock",
    "OzonSales_DailyHMStockUpdate": "H&M stock",
    "OzonSales_DailyNewProducts": "New products",
    "OzonSales_DailyPriceUpdate": "Price update",
    "OzonSales_DailyLookalikeMerge": "Lookalike merge",
    "OzonSales_DailyFixProductErrors": "Fix product errors",
    "OzonSales_DailyContent": "Content",
}

HISTORY_NAME = "resume_cut_off_jobs_history.jsonl"
MAX_RESUMES_PER_DAY = 2
# Resumes only start from 01:00 to 21:59 local time (task #351): a long job started later (new products
# can take hours) would still run when the next day's jobs start and hold their locks.
RESUME_FROM_HOUR = 1
RESUME_UNTIL_HOUR = 22
LOG_TAIL_BYTES = 64 * 1024
LAST_LINE_MAX = 160

POLL_S = 30
START_GRACE_S = 120
WAIT_MAX_S = int(4.5 * 3600)
RUN_TIMEOUT_S = 30
# The scheduler's "run now"; the task name is appended. The only scheduler write in this module.
RUN_ARGS = ("schtasks", "/run", "/tn")

ENDED_ON_PURPOSE_CODE = 0x41306   # ended by hand or by the task's time limit
# A .bat-stamped end line: "[%date% %time%] Finished with exit code N" or "[...] SKIPPED: ...".
# %time% has centiseconds (",cc" here, ".cc" in a US locale), so a Python "[03:00:22]" line never
# matches; the date part can be any locale form ("09/12/2026", "09.12.2026", "Wed 12/09/2026").
END_LINE_RE = re.compile(
    r"^\[[^\]]*?\d{1,2}:\d{2}:\d{2}[,.]\d{2}\s*\]\s*"
    r"(?:Finished with exit code -?\d+\s*$|SKIPPED:)")

# A blocked H&M stock run (task #375): the .bat's end line with its time and exit code, the .bat's own
# start line ("[11/12/2026  2:00:01,96] Starting H&M stock refresh") and the Python ABORT line.
# Task #401: empty since the 02:00 H&M stock job is retired (the logic stays; its tests set the task again).
RETRY_WHEN_BLOCKED = frozenset()
BLOCKED_EXIT_CODE = 2
BLOCKED_RETRY_GAP_MIN = 15     # minutes after the blocked run ended before it is started again
ABORT_PREFIX = "ABORT:"
END_EXIT_RE = re.compile(
    r"^\[[^\]]*?(\d{1,2}):(\d{2}):(\d{2})[,.]\d{2}\s*\]\s*Finished with exit code (-?\d+)\s*$")
START_LINE_RE = re.compile(r"^\[[^\]]*?\d{1,2}:\d{2}:\d{2}[,.]\d{2}\s*\]\s*Starting\b")
BLOCKED_REASON = "H&M blocked the reads (ABORT, exit code 2): reading the rest again"

_TR_FOLD = str.maketrans({"ç": "c", "Ç": "c", "ı": "i", "İ": "i", "ş": "s", "Ş": "s",
                          "ğ": "g", "Ğ": "g", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u"})
RUNNING_STATUSES = {"running", "calisiyor"}
DISABLED_VALUES = {"disabled", "devre disi", "devre disi birakildi"}


# --------------------------------------------------------------------------
# Logs
# --------------------------------------------------------------------------

def log_name(pattern, date):
    return pattern.replace("{date}", date)


def read_log_tail(path, tail_bytes=LOG_TAIL_BYTES):
    """The last `tail_bytes` of a log, decoded as UTF-8 (bad bytes replaced); None when the file is
    missing or unreadable. Never raises."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            data = f.read()
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def log_state(text):
    """Pure, never raises. Log text (None = no file) -> {state, last_line}: 'not_run' (missing, empty
    or blank-only), 'finished' (the last non-blank line is a .bat end line, END_LINE_RE) or 'cut_off'
    (anything else, e.g. a run killed by a restart). last_line is cut to LAST_LINE_MAX characters."""
    try:
        if isinstance(text, bytes):
            text = text.decode("utf-8", errors="replace")
        if not isinstance(text, str):
            return {"state": "not_run", "last_line": None}
        last = None
        for line in reversed(text.splitlines()):
            if line.strip():
                last = line.strip().lstrip("﻿")
                break
        if last is None:
            return {"state": "not_run", "last_line": None}
        state = "finished" if END_LINE_RE.match(last) else "cut_off"
        return {"state": state, "last_line": last[:LAST_LINE_MAX]}
    except Exception:
        return {"state": "cut_off", "last_line": None}


def job_log_state(task, text):
    """log_state() that knows a blocked H&M run (task #375). Pure, never raises. For a task in
    RETRY_WHEN_BLOCKED whose last non-blank line is the .bat's "Finished with exit code 2" and whose
    tail has a line starting "ABORT:" after the last .bat start line (the whole tail when it has none)
    -> {"state": "blocked", "last_line", "ended_at": "HH:MM:SS" (the end line's time; None if it can't
    be read)}. Any other task, any other exit code, or exit code 2 without an ABORT line -> log_state()'s
    result unchanged."""
    st = log_state(text)
    try:
        folded = {t.casefold() for t in RETRY_WHEN_BLOCKED}
        if not isinstance(task, str) or task.casefold() not in folded or st.get("state") != "finished":
            return st
        if isinstance(text, bytes):
            text = text.decode("utf-8", errors="replace")
        lines = [line.strip().lstrip("﻿") for line in text.splitlines() if line.strip()]
        m = END_EXIT_RE.match(lines[-1])
        if not m or int(m.group(4)) != BLOCKED_EXIT_CODE:
            return st
        start = max((i for i, line in enumerate(lines) if START_LINE_RE.match(line)), default=-1)
        if not any(line.startswith(ABORT_PREFIX) for line in lines[start + 1:-1]):
            return st
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
        ended = f"{h:02d}:{mi:02d}:{s:02d}" if h < 24 and mi < 60 and s < 60 else None
        return dict(st, state="blocked", ended_at=ended)
    except Exception:
        return st


def read_states(repo_dir, date):
    """{task: job_log_state(...)} for every job in JOBS, from today's logs in repo_dir."""
    return {task: job_log_state(task, read_log_tail(os.path.join(repo_dir, log_name(pattern, date))))
            for task, pattern in JOBS}


# --------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------

def load_history(path):
    """Every line of the history file that parses to a dict; [] for a missing/unreadable file."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return []
    return out


def resumes_today(history, task, today):
    """How many times `task` was resumed on `today`, per the history lines."""
    n = 0
    for rec in history or ():
        if not isinstance(rec, dict) or rec.get("date") != today:
            continue
        resumed = rec.get("resumed")
        if isinstance(resumed, list):
            n += sum(1 for t in resumed if isinstance(t, str) and t.casefold() == task.casefold())
    return n


def append_history(path, record):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------
# Decision
# --------------------------------------------------------------------------

def _fold(value):
    return str(value or "").translate(_TR_FOLD).casefold().strip()


def is_running(row):
    return isinstance(row, dict) and _fold(row.get("status")) in RUNNING_STATUSES


def is_disabled(row):
    if not isinstance(row, dict):
        return False
    return _fold(row.get("state")) in DISABLED_VALUES or _fold(row.get("status")) in DISABLED_VALUES


def result_hex(row):
    code = row.get("last_result_code") if isinstance(row, dict) else None
    if isinstance(code, int) and not isinstance(code, bool):
        return f"0x{code & 0xFFFFFFFF:X}" if code else "0"
    return None


def _task_rows(tasks):
    """tasks (list of task_status rows, or None when the query failed) -> {casefolded name: row}."""
    out = {}
    for row in tasks or ():
        if isinstance(row, dict) and row.get("name"):
            out.setdefault(str(row["name"]).casefold(), row)
    return out


def in_resume_window(now):
    """True when `now` (a datetime; None = no time given) is inside 01:00-21:59. Never raises."""
    if now is None:
        return True
    try:
        return RESUME_FROM_HOUR <= now.hour < RESUME_UNTIL_HOUR
    except Exception:
        return True


def window_text():
    return f"{RESUME_FROM_HOUR:02d}:00-{RESUME_UNTIL_HOUR - 1:02d}:59"


def blocked_ended(ended_at, today, now):
    """The time a blocked run ended (its "HH:MM:SS" on the log's date `today`, in now's time zone) as a
    datetime, or None when unknown or no `now` was given (then there is no gap check). Never raises."""
    try:
        if now is None or not ended_at:
            return None
        h, m, s = (int(x) for x in str(ended_at).split(":"))
        day = datetime.strptime(str(today), "%Y-%m-%d")
        return day.replace(hour=h, minute=m, second=s, tzinfo=now.tzinfo)
    except Exception:
        return None


def decide_job(task, pattern, state, rows, history, today, tasks_known=True, now=None):
    """One JOBS entry -> {task, log, state, action, reason}; see decide()."""
    st = state if isinstance(state, dict) else {"state": state}
    s = st.get("state") or "not_run"
    out = {"task": task, "log": log_name(pattern, today), "state": s,
           "last_line": st.get("last_line"), "action": "none", "reason": ""}
    row = rows.get(task.casefold())
    out["last_result"] = result_hex(row)
    if s == "not_run":
        out["reason"] = "no log today"
        return out
    if s == "finished":
        out["reason"] = "finished"
        return out
    blocked = s == "blocked"           # task #375: H&M blocked the run (ABORT, exit code 2)
    ended = blocked_ended(st.get("ended_at"), today, now) if blocked else None
    retry_from = ended + timedelta(minutes=BLOCKED_RETRY_GAP_MIN) if ended is not None else None
    out["action"] = "skip"
    if not tasks_known:
        out["reason"] = "Task Scheduler could not be read"
    elif row is None:
        out["reason"] = "not in Task Scheduler"
    elif is_disabled(row):
        out["reason"] = "the task is disabled"
    elif is_running(row):
        out["reason"] = "still running"
    elif row.get("last_result_code") == ENDED_ON_PURPOSE_CODE:
        out["reason"] = "ended by hand or by its time limit (0x41306)"
    elif not in_resume_window(now):
        out["reason"] = (f"outside {window_text()} ({now:%H:%M}): a late start would run into "
                         "tomorrow's jobs")
    else:
        done = resumes_today(history, task, today)
        if done >= MAX_RESUMES_PER_DAY:
            out["reason"] = f"already resumed {done} time(s) today (max {MAX_RESUMES_PER_DAY})"
        elif retry_from is not None and now < retry_from:
            out["reason"] = f"H&M blocked it at {ended:%H:%M}; trying again from {retry_from:%H:%M}"
        else:
            out["action"] = "resume"
            out["reason"] = BLOCKED_REASON if blocked else "cut off (no end line in today's log)"
    return out


def decide(states, tasks, history, today, now=None):
    """Pure. Per job in JOBS order -> {task, log, state, action: resume|skip|none, reason, last_line,
    last_result}. states: {task: job_log_state() / log_state() dict or state text}; tasks: task_status
    rows (None = the scheduler query failed); history: parsed history lines; today: 'YYYY-MM-DD'; now:
    the local time (None = no window or gap check; outside 01:00-21:59 a cut-off or blocked job is
    skipped). A 'blocked' job (task #375) is also skipped until BLOCKED_RETRY_GAP_MIN after its
    ended_at, then resumed with BLOCKED_REASON."""
    rows = _task_rows(tasks)
    states = states if isinstance(states, dict) else {}
    return [decide_job(task, pattern, states.get(task), rows, history, today,
                       tasks_known=tasks is not None, now=now)
            for task, pattern in JOBS]


# --------------------------------------------------------------------------
# Scheduler
# --------------------------------------------------------------------------

def default_runner(args):
    """Runs the scheduler's run-now command. -> (rc, output text); never raises (rc None = could not
    run it)."""
    kwargs = {"capture_output": True, "timeout": RUN_TIMEOUT_S}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(list(args), **kwargs)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {RUN_TIMEOUT_S}s"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    text = (task_status._decode(res.stdout).strip() + " " + task_status._decode(res.stderr).strip())
    return res.returncode, " ".join(text.split())[:300]


def start_task(task, runner=None):
    """Starts a JOBS task now. -> (rc, message)."""
    if task not in {t for t, _ in JOBS}:
        return None, f"{task} is not a daily job"
    runner = runner or default_runner
    try:
        res = runner(list(RUN_ARGS) + [task])
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    if isinstance(res, tuple):
        rc = res[0]
        msg = res[1] if len(res) > 1 else ""
    else:
        rc, msg = res, ""
    return rc, msg or ""


def _safe_query(query):
    """query() -> (rows, error_or_None); never raises."""
    try:
        rows, err = query()
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"
    return (rows or []), err


def _find_row(rows, task):
    for row in rows or ():
        if isinstance(row, dict) and str(row.get("name") or "").casefold() == task.casefold():
            return row
    return None


def wait_for_finish(task, log_path, query=None, sleep=None, poll_s=POLL_S,
                    grace_s=START_GRACE_S, max_s=WAIT_MAX_S, out=print):
    """Waits for a started task: polls every poll_s until it has been seen Running and then not
    Running ('finished'). Not seen Running within grace_s but its log is finished -> 'finished' (a
    short run between two polls). After max_s -> 'gave_up'. -> (outcome, seconds waited)."""
    query = query or task_status.query_scheduled_tasks
    sleep = sleep or time.sleep
    waited = 0
    seen_running = False
    while waited < max_s:
        sleep(poll_s)
        waited += poll_s
        rows, _err = _safe_query(query)
        if is_running(_find_row(rows, task)):
            seen_running = True
            continue
        if seen_running:
            return "finished", waited
        if waited >= grace_s and log_state(read_log_tail(log_path))["state"] == "finished":
            return "finished", waited
    out(f"  gave up waiting for {task} after {max_s / 3600:g} h; going on")
    return "gave_up", waited


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _quote(text):
    return '"' + str(text).replace('"', "'") + '"'


def _outcome_text(job):
    return "nothing to do" if job["action"] == "none" else f"skipped: {job['reason']}"


def describe_job(job, outcome):
    """One output line for a job: '<name> (<task>): <state>, ... -> <outcome>'."""
    task = job["task"]
    head = f"{DISPLAY_NAMES.get(task, task)} ({task}): "
    if job["state"] == "not_run":
        body = "no log today"
    elif job["state"] == "finished":
        body = f"finished, last log line {_quote(job.get('last_line') or '')}"
    elif job["state"] == "blocked":    # task #375
        body = f"blocked by H&M, last log line {_quote(job.get('last_line') or '')}"
    else:
        body = f"cut off, last log line {_quote(job.get('last_line') or '')}"
        if job.get("last_result"):
            body += f" (last result {job['last_result']})"
    return f"{head}{body} -> {outcome}"


def build_parser():
    p = argparse.ArgumentParser(
        description="Start a daily OzonSales job again when a restart or sign-out cut it off.")
    p.add_argument("--dry-run", action="store_true",
                   help="read and print only: start nothing, write no history line")
    p.add_argument("--date", help="YYYY-MM-DD (only with --dry-run; default: today, local date)")
    p.add_argument("--repo-dir", default=HERE, help="folder with the logs (default: this script's)")
    return p


def parse_args(argv=None):
    p = build_parser()
    args = p.parse_args(argv)
    if args.date is not None:
        if not args.dry_run:
            p.error("--date is only allowed with --dry-run")
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            p.error(f"--date must be YYYY-MM-DD, not {args.date!r}")
    return args


def main(argv=None, *, runner=None, query=None, sleep=None, now=None, out=print):
    args = parse_args(argv)
    now = now or datetime.now().astimezone()
    today = args.date or now.strftime("%Y-%m-%d")
    repo_dir = os.path.abspath(args.repo_dir)
    query = query or task_status.query_scheduled_tasks
    history_path = os.path.join(repo_dir, HISTORY_NAME)
    log_paths = {task: os.path.join(repo_dir, log_name(pattern, today)) for task, pattern in JOBS}

    rows, err = _safe_query(query)
    query_failed = bool(err)
    if query_failed:
        out(f"Task Scheduler could not be read: {err}")
    history = load_history(history_path)
    jobs = decide(read_states(repo_dir, today), None if query_failed else rows, history, today, now=now)
    for job in jobs:
        job["run_rc"] = None

    resumed, retried_blocked, run_failed = [], [], 0
    to_resume = [j for j in jobs if j["action"] == "resume"]
    started_any = False
    waited_total = 0   # seconds spent waiting for started jobs: the time a later start is checked at
    for job in jobs:
        if job["action"] != "resume":
            out(describe_job(job, _outcome_text(job)))
            continue
        if args.dry_run:
            out(describe_job(job, "would start again" if job["state"] == "blocked" else "would resume"))
            continue
        if started_any:
            # look again right before a later start: the log or the task may have changed meanwhile
            rows2, err2 = _safe_query(query)
            if err2:
                query_failed = True
                out(f"Task Scheduler could not be read: {err2}")
            task = job["task"]
            again = decide({task: job_log_state(task, read_log_tail(log_paths[task]))},
                           None if err2 else rows2, history, today,
                           now=now + timedelta(seconds=waited_total))
            fresh = next(j for j in again if j["task"] == job["task"])
            if fresh["action"] != "resume" or fresh["state"] != job["state"]:
                job.update({k: fresh[k] for k in ("state", "last_line", "action", "reason",
                                                  "last_result")})
            if fresh["action"] != "resume":
                out(describe_job(job, _outcome_text(job)))
                continue
        blocked = job["state"] == "blocked"
        rc, msg = start_task(job["task"], runner=runner)
        job["run_rc"] = rc
        if rc != 0:
            # stays action 'resume' with run_rc != 0 in the history; not counted as resumed
            run_failed += 1
            job["reason"] = f"start failed (schtasks exit {rc}){': ' + msg if msg else ''}"
            out(describe_job(job, f"resume FAILED (schtasks exit {rc}{': ' + msg if msg else ''})"))
            continue
        started_any = True
        resumed.append(job["task"])        # blocked retries too: they share MAX_RESUMES_PER_DAY
        if blocked:
            retried_blocked.append(job["task"])
        out(describe_job(job, "started again" if blocked else "resumed"))
        if to_resume.index(job) < len(to_resume) - 1:
            outcome, waited = wait_for_finish(job["task"], log_paths[job["task"]],
                                              query=query, sleep=sleep, out=out)
            waited_total += waited
            if outcome == "finished":
                out(f"  {job['task']} finished after about {max(1, round(waited / 60))} min")

    skipped = sum(1 for j in jobs if j["action"] == "skip")
    if args.dry_run:
        n_blocked = sum(1 for j in jobs if j["action"] == "resume" and j["state"] == "blocked")
        n = sum(1 for j in jobs if j["action"] == "resume") - n_blocked
        blocked_txt = f", {n_blocked} blocked H&M run(s) would be started again" if n_blocked else ""
        out(f"Done (dry run). {n} cut-off job(s) would be resumed{blocked_txt}, {skipped} skipped ({today}).")
    else:
        fail_txt = f", {run_failed} failed to start" if run_failed else ""
        blocked_txt = f", {len(retried_blocked)} blocked H&M run(s) started again" if retried_blocked else ""
        out(f"Done. {len(resumed) - len(retried_blocked)} cut-off job(s) resumed{blocked_txt}, "
            f"{skipped} skipped{fail_txt} ({today}).")
        record = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "date": today,
            "resumed": resumed,
            "retried_blocked": retried_blocked,   # task #375, additive
            "jobs": [{k: j.get(k) for k in ("task", "log", "state", "action", "reason",
                                             "last_result", "run_rc")} for j in jobs],
        }
        try:
            append_history(history_path, record)
        except OSError as e:
            out(f"could not write {HISTORY_NAME}: {e}")
    return 1 if (query_failed or run_failed) else 0


if __name__ == "__main__":
    sys.exit(main())
