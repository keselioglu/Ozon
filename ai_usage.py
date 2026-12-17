"""
Anthropic API spend log (owner 2026-12-16: "add a log of daily/weekly spent in the ozon sales ui").

Every Claude call of the jobs records its real token usage here, right after the call:

    r = client.messages.create(...)
    ai_usage.record(r, "new_products")

-> one line in ai_usage.jsonl (gitignored, *.jsonl): {at (local ISO), date, job, model, in, out, cache_read,
cache_write, cost_usd}. cost_usd from PRICES (USD per million tokens, Anthropic first-party list prices of
2026-11; cache reads 0.1x input, 5 min cache writes 1.25x input); a model not in PRICES -> cost_usd null
(counted in the summary as "unpriced calls"). Jobs: new_products (auto_translate.py, 03:00), content
(content_text.py / content_attributes.py, 07:30), lookalike (lookalike_merge.py, 05:45), hashtags (fix_hashtags.py).

record() never raises (a response without usage, e.g. a test fake, records nothing), so logging can never
stop a job. The app's Daily tasks tab shows the summary (spend_summary()): today, yesterday, last 7 / 30
days, a per-day table of the last 7 days by job and the last 4 weeks (Mon-Sun).

    python ai_usage.py            # print the summary
    python ai_usage.py --check    # the same; exit 1 when the log can't be read or the summary fails
"""
import json
import os
import sys
import threading
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(HERE, "ai_usage.jsonl")

# USD per million tokens: (input, output). Owner 2026-12-16: the jobs run on Claude Haiku 5.5 at effort low.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
}
HAIKU_LONG_PROMPT = (100_000, 0.50, 2.50)   # Haiku 5.5 prompts over 100K tokens are priced higher
JOBS = ("new_products", "content", "lookalike", "hashtags")
JOB_LABELS = {"new_products": "New products", "content": "Content", "lookalike": "Lookalike",
              "hashtags": "Hashtags", "other": "Other"}
_lock = threading.Lock()


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def cost_usd(model, tokens_in, tokens_out, cache_read=0, cache_write=0):
    """USD for one call, or None for a model without a price. Pure."""
    price = PRICES.get(model)
    if price is None:
        return None
    pin, pout = price
    if model == "claude-haiku-5-5" and tokens_in + cache_read + cache_write > HAIKU_LONG_PROMPT[0]:
        pin, pout = HAIKU_LONG_PROMPT[1:]
    return (tokens_in * pin + tokens_out * pout + cache_read * pin * 0.1 + cache_write * pin * 1.25) / 1e6


def usage_line(response, job, now=None):
    """The log line for one response, or None when it carries no usage. Pure, never raises."""
    try:
        u = getattr(response, "usage", None)
        if u is None:
            return None
        tin, tout = _int(getattr(u, "input_tokens", 0)), _int(getattr(u, "output_tokens", 0))
        cr, cw = _int(getattr(u, "cache_read_input_tokens", 0)), _int(getattr(u, "cache_creation_input_tokens", 0))
        if not (tin or tout):
            return None
        model = getattr(response, "model", None)
        model = model if isinstance(model, str) else None
        now = now or datetime.now()
        c = cost_usd(model, tin, tout, cr, cw)
        return {"at": now.isoformat(timespec="seconds"), "date": now.strftime("%Y-%m-%d"),
                "job": job if job in JOBS else "other", "model": model, "in": tin, "out": tout,
                "cache_read": cr, "cache_write": cw, "cost_usd": round(c, 6) if c is not None else None}
    except Exception:
        return None


def record(response, job, path=None, now=None):
    """Append one usage line (thread-safe). Never raises; True when a line was written."""
    line = usage_line(response, job, now)
    if line is None:
        return False
    try:
        with _lock, open(path or LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


def load(path=None, since=None):
    """The log's lines (dicts) dated `since` (YYYY-MM-DD) or later; a missing file -> []. Raises only on an
    unreadable file; bad lines are skipped."""
    out = []
    try:
        f = open(path or LOG_FILE, encoding="utf-8")
    except FileNotFoundError:
        return out
    with f:
        for raw in f:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if isinstance(d, dict) and isinstance(d.get("date"), str) and (since is None or d["date"] >= since):
                out.append(d)
    return out


def _total(lines):
    return round(sum(d["cost_usd"] for d in lines if isinstance(d.get("cost_usd"), (int, float))), 4)


def spend_summary(lines, today=None):
    """{"today", "yesterday", "last_7", "last_30": {"usd", "calls"}, "unpriced", "days": [{date, total,
    by_job {job: usd}}] (last 7 days, newest first), "weeks": [{start, end, usd}] (last 4 Mon-Sun weeks,
    the current one first), "first_date"}. Pure, never raises."""
    try:
        today = today or date.today()
        if isinstance(today, datetime):
            today = today.date()
        lines = [d for d in lines or [] if isinstance(d, dict) and isinstance(d.get("date"), str)]

        def window(days):
            start = (today - timedelta(days=days - 1)).isoformat()
            sel = [d for d in lines if start <= d["date"] <= today.isoformat()]
            return {"usd": _total(sel), "calls": len(sel)}
        y = (today - timedelta(days=1)).isoformat()
        ysel = [d for d in lines if d["date"] == y]
        days = []
        for i in range(7):
            day = (today - timedelta(days=i)).isoformat()
            sel = [d for d in lines if d["date"] == day]
            by_job = {}
            for d in sel:
                j = d.get("job") if d.get("job") in JOBS else "other"
                by_job[j] = round(by_job.get(j, 0) + (d.get("cost_usd") or 0), 4)
            days.append({"date": day, "total": _total(sel), "calls": len(sel), "by_job": by_job})
        weeks = []
        monday = today - timedelta(days=today.weekday())
        for i in range(4):
            start = monday - timedelta(weeks=i)
            end = start + timedelta(days=6)
            sel = [d for d in lines if start.isoformat() <= d["date"] <= end.isoformat()]
            weeks.append({"start": start.isoformat(), "end": end.isoformat(), "usd": _total(sel), "calls": len(sel)})
        return {"today": window(1), "yesterday": {"usd": _total(ysel), "calls": len(ysel)},
                "last_7": window(7), "last_30": window(30),
                "unpriced": sum(1 for d in lines if d.get("cost_usd") is None),
                "days": days, "weeks": weeks,
                "first_date": min((d["date"] for d in lines), default=None)}
    except Exception:
        return None


def summary_text(s):
    if not s:
        return "no AI spend summary"
    rows = [f"today ${s['today']['usd']:.2f} ({s['today']['calls']} calls) · yesterday ${s['yesterday']['usd']:.2f}"
            f" · last 7 days ${s['last_7']['usd']:.2f} · last 30 days ${s['last_30']['usd']:.2f}"]
    for d in s["days"]:
        jobs = ", ".join(f"{JOB_LABELS.get(j, j)} ${v:.2f}" for j, v in sorted(d["by_job"].items()))
        rows.append(f"  {d['date']}: ${d['total']:.2f}" + (f" ({jobs})" if jobs else ""))
    for w in s["weeks"]:
        rows.append(f"  week {w['start']}..{w['end']}: ${w['usd']:.2f}")
    if s["unpriced"]:
        rows.append(f"  {s['unpriced']} call(s) of a model without a price (not in the totals)")
    return "\n".join(rows)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        lines = load(since=(date.today() - timedelta(days=40)).isoformat())
    except Exception as e:
        print(f"PROBLEM: {os.path.basename(LOG_FILE)} not readable: {type(e).__name__}: {e}")
        return 1
    s = spend_summary(lines)
    if s is None:
        print("PROBLEM: the spend summary failed")
        return 1
    print(summary_text(s))
    if "--check" in argv:
        print("AI spend log OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
