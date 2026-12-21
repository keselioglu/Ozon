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

Stdlib only. No Ozon, site or network call. Never raises, always exits 0 (the rolling job's exit code comes from
hm_rolling_stock.py). Off Windows, or when schtasks can't be found, it does nothing.

    python ensure_scheduled_tasks.py            # check and register what is missing
    python ensure_scheduled_tasks.py --dry-run  # say what it would do; runs no installer, writes nothing

To delete one of these tasks on purpose, remove its entry from ENSURE first, or it comes back within 30 min.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ENSURE = [
    ("OzonSales_ProductDetails", "install_product_details_task.py"),
]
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
                    out(f"Scheduled tasks: {name} present")
                    results.append((name, "present"))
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
