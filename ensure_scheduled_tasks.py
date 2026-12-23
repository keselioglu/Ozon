"""
Makes sure the scheduled tasks listed in ENSURE exist (task #438). Run by run_hm_rolling_stock.bat (the H&M
rolling stock job, every 30 min, 24 h, hidden, as the owner) before its own step, so a task a coding agent may
not register from its worktree registers itself in the live folder shortly after the merge. No owner step.

For each (task name, installer) in ENSURE:
  - `schtasks /query /tn <name>` answers 0 -> one quiet line "Scheduled tasks: <name> present";
  - otherwise -> `python <installer> --repo <this folder>` once, and one line
    "Scheduled tasks: <name> was missing - registered by <installer> (<its result line>)" or
    "... - registration failed (exit N: <its result line>)".
A failed registration is tried again at most once every RETRY_HOURS (6 h); the time is kept in the gitignored
ensure_scheduled_tasks_state.json (written atomically; a broken file = no state).

First run (task #450, FIRST_RUN): for a task listed there whose file (e.g. product_weekly_report.json) is missing
in this folder, once the task is present or just registered and the local time is FIRST_RUN_FROM-FIRST_RUN_UNTIL
(08:00-22:00), `schtasks /run /tn <name>` once; `first_run_at` is kept in the state file and no further start is
made within FIRST_RUN_RETRY_HOURS (24 h). Line "Scheduled tasks: <name> first run started (<file> missing)" or
"... first run could not be started (exit N: ...)". Once the file exists nothing happens.

Disabled task (task #468): a present task is also read with `schtasks /query /tn <name> /xml`; when its
<Settings><Enabled> is false, `schtasks /change /tn <name> /enable` once, line "Scheduled tasks: <name> was disabled
- enabled again (...)" (`enabled_at` in the state file), or "... could not enable it (exit N: ...)", tried again at
most once every RETRY_HOURS (`enable_failed_at`). An XML answer that can't be read keeps the plain "present" line
plus one note. (2026-12-22 OzonSales_ProductDetails was found disabled with no record of why, and this script only
checked that it existed, so it stayed off.)
Task #469: when the XML can't be read, the status column of `schtasks /query /tn <name> /fo CSV /nh` decides
("Disabled", Turkish "Devre dışı" = disabled; any other text = enabled; unreadable = the note as above). A task
whose state entry has `keep_disabled` (true or a reason text) in ensure_scheduled_tasks_state.json is left off:
"Scheduled tasks: <name> disabled on purpose (keep_disabled in ensure_scheduled_tasks_state.json) - left off".

Stdlib only. No Ozon, site or network call. Never raises, always exits 0 (the rolling job's exit code comes from
hm_rolling_stock.py). Off Windows, or when schtasks can't be found, it does nothing.

    python ensure_scheduled_tasks.py            # check and register what is missing
    python ensure_scheduled_tasks.py --dry-run  # say what it would do; runs no installer, writes nothing

To delete one of these tasks on purpose, remove its entry from ENSURE first (a deleted task is registered again
within 30 min). To keep one switched off, set "keep_disabled": "<why>" in its entry of
ensure_scheduled_tasks_state.json ({"tasks": {"<name>": {"keep_disabled": ...}}}), or remove it from ENSURE;
otherwise a disabled one is enabled again within 30 min.
"""
import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

ENSURE = [
    ("OzonSales_ProductDetails", "install_product_details_task.py"),
    ("OzonSales_WeeklyProductCheck", "install_product_weekly_task.py"),     # task #450
]
# Task #450: a task whose first scheduled run is days away starts once now while the file its run writes is
# missing (daytime only, at most once every FIRST_RUN_RETRY_HOURS), so its health check doesn't wait for it.
FIRST_RUN = {
    "OzonSales_WeeklyProductCheck": "product_weekly_report.json",
}
FIRST_RUN_FROM = 8          # local hour, inclusive
FIRST_RUN_UNTIL = 22        # local hour, exclusive
FIRST_RUN_RETRY_HOURS = 24
REPO = Path(__file__).resolve().parent
STATE_FILE = REPO / "ensure_scheduled_tasks_state.json"
RETRY_HOURS = 6
QUERY_TIMEOUT = 60
INSTALL_TIMEOUT = 120


def _run(args, timeout=QUERY_TIMEOUT, cwd=None):
    kwargs = {"capture_output": True, "timeout": timeout}
    if cwd:
        kwargs["cwd"] = str(cwd)
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(args, **kwargs)


def _text(data):
    if isinstance(data, str):
        return data
    data = data or b""
    for enc in ("utf-8", "mbcs", "cp1254"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1", errors="replace")


def result_line(res):
    """The installer's own result line ("Registered ..." / "Could not register ..."), else its last line."""
    try:
        lines = [" ".join(ln.split()) for ln in (_text(res.stdout) + "\n" + _text(res.stderr)).splitlines()]
        lines = [ln for ln in lines if ln]
        for ln in lines:
            if ln.startswith(("Registered ", "Could not register", "Error")) or ln.endswith("(nothing registered)."):
                return ln[:300]
        return lines[-1][:300] if lines else "no output"
    except Exception as e:
        return f"output unreadable ({type(e).__name__})"


def task_enabled(xml_data):
    """`schtasks /query /tn X /xml` output -> True (enabled) / False (disabled) / None (unreadable). Never raises.

    Reads <Task><Settings><Enabled>; no Enabled element = enabled (Task Scheduler's default). Triggers carry their own
    <Enabled>, which is not the task's. The output declares UTF-16 but may come as UTF-16 (BOM) or as plain bytes."""
    try:
        if isinstance(xml_data, (bytes, bytearray)):
            data = bytes(xml_data)
            if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:200]:
                text = data.decode("utf-16")
            else:
                text = _text(data)
        else:
            text = xml_data if isinstance(xml_data, str) else ""
        text = text.lstrip("\ufeff").strip()
        text = re.sub(r"^<\?xml[^>]*\?>", "", text).strip()
        if not text:
            return None
        root = ET.fromstring(text)
        if root.tag.rsplit("}", 1)[-1] != "Task":
            return None
        settings = next((c for c in root if c.tag.rsplit("}", 1)[-1] == "Settings"), None)
        if settings is None:
            return None
        enabled = next((c for c in settings if c.tag.rsplit("}", 1)[-1] == "Enabled"), None)
        if enabled is None:
            return True
        value = (enabled.text or "").strip().lower()
        if value == "false":
            return False
        if value == "true":
            return True
        return None
    except Exception:
        return None


DISABLED_STATUSES = ("disabled", "devre disi")


def _fold(text):
    t = str(text or "").replace("İ", "i").replace("I", "i").replace("ı", "i").lower()
    return " ".join(t.replace("ş", "s").replace("i̇", "i").split())


def task_enabled_csv(data):
    """`schtasks /query /tn X /fo CSV /nh` output -> True / False (status Disabled / Devre dışı) / None (unreadable).
    Never raises. The status is the third column ("<path\\name>","Next run","Status")."""
    try:
        text = _text(data).lstrip("﻿").strip()
        if not text:
            return None
        for row in csv.reader(io.StringIO(text)):
            if len(row) >= 3 and row[0].strip():
                status = _fold(row[2])
                if not status:
                    return None
                return status not in DISABLED_STATUSES
        return None
    except Exception:
        return None


def load_state(path=None):
    path = Path(path or STATE_FILE)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("tasks"), dict):
            return doc
    except Exception:
        pass
    return {"version": 1, "tasks": {}}


def save_state(state, path=None):
    path = Path(path or STATE_FILE)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _parse(ts):
    try:
        return datetime.fromisoformat(str(ts))
    except Exception:
        return None


def _first_run(name, run, out, now, dry_run, state, repo, results):
    """Start the task once when its FIRST_RUN file is missing (daytime, once per 24 h). -> state changed."""
    try:
        fname = FIRST_RUN.get(name)
        if not fname or (Path(repo) / fname).exists():
            return False
        if not (FIRST_RUN_FROM <= now.hour < FIRST_RUN_UNTIL):
            return False
        entry = state["tasks"].setdefault(name, {})
        last = _parse(entry.get("first_run_at"))
        if last and timedelta(0) <= now - last < timedelta(hours=FIRST_RUN_RETRY_HOURS):
            return False
        if dry_run:
            out(f"Scheduled tasks: {name} - would start the first run ({fname} missing)")
            results.append((name, "would_first_run"))
            return False
        try:
            r = run(["schtasks", "/run", "/tn", name], timeout=QUERY_TIMEOUT)
            rc, line = r.returncode, result_line(r)
        except Exception as e:
            rc, line = -1, f"{type(e).__name__}: {e}"
        entry["first_run_at"] = now.isoformat(timespec="seconds")
        if rc == 0:
            out(f"Scheduled tasks: {name} first run started ({fname} missing)")
            entry.pop("first_run_error", None)
            results.append((name, "first_run"))
        else:
            out(f"Scheduled tasks: {name} first run could not be started (exit {rc}: {line})")
            entry["first_run_error"] = f"exit {rc}: {line}"
            results.append((name, "first_run_failed"))
        return True
    except Exception as e:
        try:
            out(f"Scheduled tasks: {name} first run not started ({type(e).__name__}: {e})")
        except Exception:
            pass
        return False


def _ensure_enabled(name, run, out, now, dry_run, state, results):
    """A present task that is disabled is enabled again (task #468). -> state changed. Never raises."""
    try:
        try:
            x = run(["schtasks", "/query", "/tn", name, "/xml"], timeout=QUERY_TIMEOUT)
            enabled = task_enabled(x.stdout) if x.returncode == 0 else None
            why = "unreadable answer" if x.returncode == 0 else f"exit {x.returncode}"
        except Exception as e:
            enabled, why = None, f"{type(e).__name__}: {e}"
        if enabled is None:                                  # task #469: the CSV status column instead
            try:
                c = run(["schtasks", "/query", "/tn", name, "/fo", "CSV", "/nh"], timeout=QUERY_TIMEOUT)
                if c.returncode == 0:
                    enabled = task_enabled_csv(c.stdout)
            except Exception:
                pass
        if enabled is None:
            out(f"Scheduled tasks: {name} present")
            out(f"Scheduled tasks: note: could not tell whether {name} is enabled ({why})")
            results.append((name, "present"))
            return False
        if enabled:
            out(f"Scheduled tasks: {name} present")
            results.append((name, "present"))
            return False
        keep = (state["tasks"].get(name) or {}).get("keep_disabled")
        if keep:
            out(f"Scheduled tasks: {name} disabled on purpose (keep_disabled in ensure_scheduled_tasks_state.json"
                f"{': ' + str(keep)[:120] if isinstance(keep, str) else ''}) - left off")
            results.append((name, "kept_disabled"))
            return False
        if dry_run:
            out(f"Scheduled tasks: {name} disabled - would enable it")
            results.append((name, "would_enable"))
            return False
        entry = state["tasks"].setdefault(name, {})
        last_fail = _parse(entry.get("enable_failed_at"))
        if last_fail and timedelta(0) <= now - last_fail < timedelta(hours=RETRY_HOURS):
            out(f"Scheduled tasks: {name} disabled - last enable failed at {last_fail:%Y-%m-%d %H:%M}, "
                f"next try after {RETRY_HOURS} h")
            results.append((name, "enable_waiting"))
            return False
        try:
            r = run(["schtasks", "/change", "/tn", name, "/enable"], timeout=QUERY_TIMEOUT)
            rc, line = r.returncode, result_line(r)
        except Exception as e:
            rc, line = -1, f"{type(e).__name__}: {e}"
        if rc == 0:
            out(f"Scheduled tasks: {name} was disabled - enabled again "
                f"(it is in ENSURE; to keep it off, set keep_disabled in "
                f"ensure_scheduled_tasks_state.json or remove it from ENSURE)")
            entry["enabled_at"] = now.isoformat(timespec="seconds")
            entry.pop("enable_failed_at", None)
            entry.pop("enable_error", None)
            results.append((name, "enabled"))
        else:
            out(f"Scheduled tasks: {name} was disabled - could not enable it (exit {rc}: {line})")
            entry["enable_failed_at"] = now.isoformat(timespec="seconds")
            entry["enable_error"] = f"exit {rc}: {line}"
            results.append((name, "enable_failed"))
        return True
    except Exception as e:
        try:
            out(f"Scheduled tasks: {name} enabled state not checked ({type(e).__name__}: {e})")
        except Exception:
            pass
        return False


def ensure(*, run=_run, out=print, now=None, dry_run=False, state_path=None, repo=None,
           platform=None, executable=None, entries=None):
    """Check / register every ENSURE task. -> list of (name, outcome). Never raises."""
    results = []
    try:
        if (platform or sys.platform) != "win32":
            return results
        now = now or datetime.now()
        repo = Path(repo or REPO)
        state = load_state(state_path)
        changed = False
        for name, installer in (entries if entries is not None else ENSURE):
            try:
                try:
                    q = run(["schtasks", "/query", "/tn", name], timeout=QUERY_TIMEOUT)
                except FileNotFoundError:
                    return results                      # no schtasks: nothing to do
                except Exception as e:
                    out(f"Scheduled tasks: could not check {name} ({type(e).__name__}: {e})")
                    results.append((name, "query_error"))
                    continue
                if q.returncode == 0:
                    changed = _ensure_enabled(name, run, out, now, dry_run, state, results) or changed
                    changed = _first_run(name, run, out, now, dry_run, state, repo, results) or changed
                    continue
                entry = state["tasks"].get(name) or {}
                last_fail = _parse(entry.get("last_failed_at"))
                if last_fail and now - last_fail < timedelta(hours=RETRY_HOURS):
                    out(f"Scheduled tasks: {name} missing - last registration failed at "
                        f"{last_fail:%Y-%m-%d %H:%M}, next try after {RETRY_HOURS} h")
                    results.append((name, "waiting"))
                    continue
                if dry_run:
                    out(f"Scheduled tasks: {name} missing - would register {name} by {installer}")
                    results.append((name, "would_register"))
                    _first_run(name, run, out, now, dry_run, state, repo, results)
                    continue
                cmd = [executable or sys.executable, str(repo / installer), "--repo", str(repo)]
                try:
                    r = run(cmd, timeout=INSTALL_TIMEOUT, cwd=repo)
                    rc, line = r.returncode, result_line(r)
                except Exception as e:
                    rc, line = -1, f"{type(e).__name__}: {e}"
                if rc == 0:
                    out(f"Scheduled tasks: {name} was missing - registered by {installer} ({line})")
                    state["tasks"][name] = {"registered_at": now.isoformat(timespec="seconds")}
                    results.append((name, "registered"))
                    _first_run(name, run, out, now, dry_run, state, repo, results)
                else:
                    out(f"Scheduled tasks: {name} was missing - registration failed (exit {rc}: {line})")
                    state["tasks"][name] = {"last_failed_at": now.isoformat(timespec="seconds"),
                                            "exit": rc, "detail": line}
                    results.append((name, "failed"))
                changed = True
            except Exception as e:
                out(f"Scheduled tasks: {name} not checked ({type(e).__name__}: {e})")
                results.append((name, "error"))
        if changed and not dry_run:
            save_state(state, state_path)
    except Exception as e:
        try:
            out(f"Scheduled tasks: check failed ({type(e).__name__}: {e})")
        except Exception:
            pass
    return results


def main(argv=None, **kw):
    try:
        ap = argparse.ArgumentParser(description="Register the scheduled tasks in ENSURE when they are missing.")
        ap.add_argument("--dry-run", action="store_true", help="say what it would do; run no installer, write nothing")
        args = ap.parse_args(argv)
        ensure(dry_run=args.dry_run, **kw)
    except BaseException as e:       # never break the launcher, argparse's SystemExit included
        try:
            print(f"Scheduled tasks: check failed ({type(e).__name__})")
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
