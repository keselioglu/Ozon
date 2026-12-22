"""
One-time helper: refresh the REM comment header of run_price_update.bat.

run_price_update.bat lives untracked on the live PC (committing it would make
the merge abort over the untracked copy), so its comments are updated by this
script instead. Only the REM lines are rewritten: every other line (the
commands) must stay byte-for-byte the same, otherwise nothing is written.
Idempotent; it never changes any command.

Usage:  python update_price_bat_comments.py [--bat PATH] [--dry-run]
"""
import argparse
import os
import sys

BAT_FILE = "run_price_update.bat"

HEADER = [
    "REM Daily 05:00 price update (Task Scheduler: OzonSales_DailyPriceUpdate).",
    "REM 1) refresh_prices.py      - re-reads today's M&S prices into price_history.jsonl (pushes nothing)",
    "REM 2) find_missing_costs.py  - searches M&S for live products with no cost",
    "REM 3) daily_price_update.py  - price rule of 2026-12-17 per brand (M&S, H&M, Oysho): new products 4x cost (once);",
    "REM                             without Elastic Boosting unsold in-stock days 7 -> 3x, 5 -> 2.7x, 5 -> 2.5x (stays);",
    "REM                             on Elastic Boosting 2.4x cost, 2.3x after 7 unsold days, 2.2x after 7 more,",
    "REM                             Ozon's 55% price when lower, never under 2.2x, never above the ladder price;",
    "REM                             limit (min price, every campaign) = cost / 0.48; aborts on a suspicious USD/TRY move.",
    "REM                             Entered in the campaign via /v1/actions/products/update when the price is in",
    "REM                             Ozon's range; writes price_plan.json.",
    "REM                             3 min later it re-reads the campaign: a planned product Ozon left out gets",
    "REM                             the rule once more on Ozon's new range (task #414, campaign follow-up).",
    "REM                             Freshness per brand: a brand with < 80% of fresh costs (M&S today, H&M",
    "REM                             at most 84 h old, Oysho today) is skipped (M&S -> exit 3; H&M or Oysho",
    "REM                             only -> exit 0).",
    "REM                             H&M cost comes from hm_price_history.jsonl (the 30 min H&M stock job);",
    "REM                             H&M follows every M&S rule, including the start: on H&M's first ladder",
    "REM                             day offers live 14+ days get the M&S backdated clock, 1-13 days count",
    "REM                             from their upload day, the rest start fresh. H&M prices are pushed",
    "REM                             too (owner approval 2026-12-02, task #234): no flag is needed here;",
    "REM                             add --exclude-hm to daily_price_update.py to stop the H&M push.",
    "REM                             Oysho (task #462): priced exactly like H&M, cost from oysho_price_history.jsonl",
    "REM                             (oysho_daily.py, 00:30), new Oysho offers start a fresh clock at 4x;",
    "REM                             pushed by default, --exclude-oysho stops the Oysho push.",
    "REM 3b) price_verify.py       - read-only: every priced offer on Ozon as sent, in the campaign when planned,",
    "REM                             no forgotten live offer (price_verify_history.jsonl, check price-verify);",
    "REM                             its result never changes the exit code",
    "REM 4) archive_pending.py     - archives offers from archive_pending.txt once Ozon holds 0 units",
    "REM 5) price_management.py    - read-only: the app's Price Management table (price_management.json);",
    "REM                             its result never changes the exit code",
    "REM All write to price_update_daily_YYYY-MM-DD.log (UTF-8).",
]


def rewrite(text):
    """New file text with the leading REM block replaced, or None if the file
    doesn't look like run_price_update.bat. Non-REM lines are kept as they are."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    if not lines or lines[0].strip().lower() != "@echo off":
        return None
    i = 1
    while i < len(lines) and lines[i].lstrip().upper().startswith("REM"):
        i += 1
    rest = lines[i:]
    if not any("daily_price_update.py" in ln for ln in rest):
        return None
    return nl.join([lines[0]] + HEADER + rest)


def commands(text):
    return [ln for ln in text.splitlines() if not ln.lstrip().upper().startswith("REM")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--bat", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), BAT_FILE))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        with open(args.bat, encoding="utf-8", newline="") as f:
            old = f.read()
    except OSError as e:
        print(f"Cannot read {args.bat}: {e}")
        return 1
    new = rewrite(old)
    if new is None or commands(new) != commands(old):
        print(f"{args.bat} doesn't look like the price update launcher; left unchanged.")
        return 1
    if new == old:
        print(f"{args.bat}: comments already up to date.")
        return 0
    if args.dry_run:
        print(new)
        return 0
    tmp = args.bat + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    os.replace(tmp, args.bat)
    print(f"{args.bat}: REM comments updated (commands unchanged).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
