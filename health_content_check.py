"""
Health check `content-descriptions` (task #396, see health_checks.json and CLAUDE.md "Health checks"): do the
Ozon descriptions the 07:30 content job writes carry real facts from the M&S / H&M page, at a length Ozon
scores fully?

Owner 2026-12-14 (task #395): a description under 300 characters is rewritten (300-480 characters) from the
product page's facts. Ozon scores a description of 100-500 characters 100 and a longer one only 50
(2026-12-02: the job wrote 600-1500 characters and lowered 151 offers' rating).

Read-only: no Ozon, M&S or H&M call, no writes.
  (a) Today's content_daily_<date>.log (run_content.bat, local date): per brand, the LAST line
      "Descriptions (M&S|H&M): candidates N offer(s), rewritten M offer(s), ..." (improve_content.py prints
      it before its Done line). N > 0 and M == 0 -> PROBLEM (short descriptions with page facts found, none
      rewritten: e.g. every text failed its checks). No log -> note (log-content reports a missing run); a
      log without such a line -> note "run from before task #395 - not checked"; a "STOP:" line -> note
      (log-content reports it). A dry run's "Descriptions (M&S, dry run): ..." line doesn't count.
  (b) content_improvement_log.jsonl: verified, non-dry-run offer entries of the last --days (7) days with an
      int annotation_chars: over 500 or under 100 -> PROBLEM (the first 5 offer_ids named). Entries without
      the key (other actions, entries from before task #396) are ignored; a missing file -> note.

Prints one line per part, the notes, one PROBLEM: line per problem, then "Content descriptions OK" or
"Content descriptions: N problem(s)"; exit 1 if there is any problem, 0 otherwise.
  python health_content_check.py
  python health_content_check.py --date 2026-12-15 [--log-dir PATH] [--days 7]
"""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_NAME = "content_daily_{date}.log"              # run_content.bat, local date
CONTENT_LOG = "content_improvement_log.jsonl"      # improve_content.py / improve_content_hm.py
DAYS = 7
OK_MIN, OK_MAX = 100, 500                          # Ozon: 100-500 characters = 100 points, over 500 = 50
MAX_NAMED = 5
BRANDS = ("M&S", "H&M")
DESCRIPTIONS_RE = re.compile(r"^Descriptions \((M&S|H&M)\): candidates (\d+) offer\(s\), rewritten (\d+) offer\(s\)")
STOP_RE = re.compile(r"^STOP: ")

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def descriptions_lines(lines):
    """{brand: (candidates, rewritten)} from the LAST Descriptions line of each brand, and whether a STOP line
    is there. Pure; never raises."""
    found, stopped = {}, False
    for line in lines or []:
        if not isinstance(line, str):
            continue
        line = line.strip("﻿\r\n")
        m = DESCRIPTIONS_RE.match(line)
        if m:
            found[m.group(1)] = (int(m.group(2)), int(m.group(3)))
        elif STOP_RE.match(line):
            stopped = True
    return found, stopped


def check_daily_log(lines, name):
    """(summary line, problems, notes) for part (a); lines None = no log. Pure; never raises."""
    if lines is None:
        return f"(a) {name}: no log", [], [f"no {name} yet (log-content reports a missing run)"]
    found, stopped = descriptions_lines(lines)
    problems, notes, parts = [], [], []
    if stopped:
        notes.append(f"{name}: the content job stopped itself (STOP line: yesterday's batch lowered the rating; "
                     f"log-content reports it)")
    for brand in BRANDS:
        if brand not in found:
            parts.append(f"{brand} no Descriptions line")
            notes.append(f"{brand} descriptions in {name}: run from before task #395 - not checked")
            continue
        n, m = found[brand]
        parts.append(f"{brand} candidates {n}, rewritten {m}")
        if n > 0 and m == 0:
            problems.append(f"{brand}: the content job found {n} short description(s) with page facts but rewrote "
                            f"none ({name}); look at its 'annotation:' / 'text_failed' notes")
    return f"(a) {name}: " + "; ".join(parts), problems, notes


def _day_of(entry):
    try:
        return date.fromisoformat(str(entry.get("date") or "")[:10])
    except ValueError:
        return None


def check_content_log(entries, today, days=DAYS, name=CONTENT_LOG):
    """(summary line, problems, notes) for part (b); entries None = no file. Pure; never raises."""
    if entries is None:
        return f"(b) {name}: no file", [], [f"no {name} (nothing pushed yet)"]
    since = today - timedelta(days=days)
    sizes, bad = [], []
    for e in entries:
        if not isinstance(e, dict) or e.get("type") != "offer" or not e.get("verified") or e.get("dry_run"):
            continue
        chars = e.get("annotation_chars")
        if not isinstance(chars, int) or isinstance(chars, bool):
            continue
        d = _day_of(e)
        if d is None or not since < d <= today:
            continue
        sizes.append(chars)
        if chars > OK_MAX or chars < OK_MIN:
            bad.append((e.get("offer_id"), chars))
    if sizes:
        line = (f"(b) {name}: {len(sizes)} verified description(s) in the last {days} day(s), "
                f"{min(sizes)}-{max(sizes)} characters")
    else:
        line = f"(b) {name}: no verified description with annotation_chars in the last {days} day(s)"
    problems = []
    if bad:
        named = ", ".join(f"{oid} ({chars})" for oid, chars in bad[:MAX_NAMED])
        more = f" and {len(bad) - MAX_NAMED} more" if len(bad) > MAX_NAMED else ""
        problems.append(f"{len(bad)} description(s) pushed outside {OK_MIN}-{OK_MAX} characters in the last {days} "
                        f"day(s): {named}{more} (over 500 Ozon scores the text 50 instead of 100)")
    return line, problems, []


def read_lines(path):
    """The file's lines, or None when it doesn't exist."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.readlines()
    except FileNotFoundError:
        return None


def read_entries(path):
    """The .jsonl's dict lines (bad lines skipped), or None when it doesn't exist."""
    lines = read_lines(path)
    if lines is None:
        return None
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def check(day, log_dir=HERE, days=DAYS):
    """-> (exit code, printed lines) for the content job of day (YYYY-MM-DD)."""
    lines_out, problems, notes = [], [], []
    name = LOG_NAME.format(date=day)
    try:
        summary, p, n = check_daily_log(read_lines(os.path.join(log_dir, name)), name)
    except OSError as e:
        summary, p, n = f"(a) {name}: unreadable", [f"could not read {name}: {type(e).__name__}: {e}"], []
    lines_out.append(summary)
    problems += p
    notes += n
    try:
        summary, p, n = check_content_log(read_entries(os.path.join(log_dir, CONTENT_LOG)),
                                          date.fromisoformat(day), days)
    except OSError as e:
        summary, p, n = f"(b) {CONTENT_LOG}: unreadable", [f"could not read {CONTENT_LOG}: {type(e).__name__}: {e}"], []
    lines_out.append(summary)
    problems += p
    notes += n
    lines_out += notes
    lines_out += [f"PROBLEM: {p}" for p in problems]
    lines_out.append("Content descriptions OK" if not problems else f"Content descriptions: {len(problems)} problem(s)")
    return (1 if problems else 0), lines_out


def _day(text):
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description="Health check: the 07:30 content job's descriptions carry page facts "
                                             "and stay within 100-500 characters (task #396).")
    ap.add_argument("--date", type=_day, help="log date YYYY-MM-DD (default: today, local)")
    ap.add_argument("--log-dir", default=HERE, metavar="PATH",
                    help=f"folder of content_daily_<date>.log and {CONTENT_LOG} (default: next to this script)")
    ap.add_argument("--days", type=int, default=DAYS, help=f"days of {CONTENT_LOG} to check (default {DAYS})")
    args = ap.parse_args(argv)
    day = args.date or datetime.now().strftime("%Y-%m-%d")
    rc, lines = check(day, args.log_dir, max(1, args.days))
    for line in lines:
        print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
