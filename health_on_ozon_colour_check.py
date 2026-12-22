"""
Health check `on-ozon-colour` (owner 2026-12-22, see health_checks.json and CLAUDE.md "On Ozon per colour"): is
"on Ozon" still decided per colour, for every brand?

Until 2026-12-22 an M&S colour page counted as on Ozon as soon as any offer of its T-code was there, so 532+
colour pages that were never listed were never offered for adding, and nothing showed it. The rule now lives in
colour_on_ozon.py (RULE_TEXT) and the product list saves its answers (site_products.json: each M&S product's
`colour`, `on_ozon`, `ozon_colour`, and ozon.colour_check).

Read-only: the saved product list and the product database only; no site or Ozon call.
Fails when:
  - a brand of the product database has no colour rule in colour_on_ozon.BRAND_RULES (a new brand was added
    without deciding what its "on Ozon" key is);
  - site_products.json is missing / unreadable, or was built without the rule (no ozon.colour_check of the
    rule's date): the list fell back to the T-code-level answer;
  - more than MAX_NO_COLOUR_SHARE (10%) of the M&S products on the list carry no colour: the M&S listing page
    stopped giving it, so new colours can no longer be told from listed ones;
  - an M&S product is on Ozon by its T-code alone ("colour not checked"): the rule was not applied to it;
  - an H&M product is on Ozon by a key that is not its 10-digit article (the article is one colour);
  - the product database disagrees with the list after its last sync: a new colour is still on_ozon there.
Notes, not failures: how many new colours count as not on Ozon, and how many pages stay on Ozon although their
colour was not found there (a legacy Turkish colour token that could be the same colour, an older offer
family): the owner's duplicate rule of 2026-09-03 keeps those.

Prints the counts, one PROBLEM: line per problem, then "On Ozon per colour OK" or "On Ozon per colour: N
problem(s)"; exit 1 on a problem, 0 otherwise.
  python health_on_ozon_colour_check.py
  python health_on_ozon_colour_check.py --repo PATH --db PATH
"""
import argparse
import json
import os
import re
import sys

import colour_on_ozon as co
import product_db as pdb

MAX_NO_COLOUR_SHARE = 0.10
LIST_FILE = "site_products.json"
HM_ARTICLE = re.compile(r"^\d{10}$")


def check(repo=None, db=None):
    """(lines, problems, notes). Never raises."""
    lines, problems, notes = [], [], []
    try:
        for brand in pdb.BRANDS:
            if brand not in co.BRAND_RULES:
                problems.append(f"{brand} has no colour rule in colour_on_ozon.BRAND_RULES: decide what its "
                                f"'on Ozon' key is (it must be one colour)")
        path = os.path.join(repo or co.HERE, LIST_FILE)
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
            products = [p for p in doc.get("products") or [] if isinstance(p, dict)]
        except Exception as e:
            return lines, problems + [f"{LIST_FILE} missing or unreadable ({type(e).__name__}): the product "
                                      f"list was never built"], notes
        saved = (doc.get("ozon") or {}).get("colour_check") or {}
        if saved.get("rule") != co.RULE_DATE:
            problems.append(f"{LIST_FILE} (built {doc.get('built_at')}) was made without the per-colour rule of "
                            f"{co.RULE_DATE}: 'on Ozon' is back at the T-code level, new colours are not offered")
        ms = [p for p in products if p.get("brand") == "M&S"]
        hm = [p for p in products if p.get("brand") == "H&M"]
        s = co.summary(ms)
        lines.append(f"M&S: {s['products']:,} products on the list, {s['on_ozon']:,} on Ozon; "
                     f"{s['new_colour']:,} new colour(s) of listed products count as not on Ozon")
        if ms and s["no_colour"] > MAX_NO_COLOUR_SHARE * len(ms):
            problems.append(f"{s['no_colour']:,} of {len(ms):,} M&S products on the list have no colour (over "
                            f"{MAX_NO_COLOUR_SHARE:.0%}): the M&S listing no longer gives it, new colours can't "
                            f"be told from listed ones")
        code_only = s["by_reason"].get(co.CODE_ONLY, 0)
        if code_only:
            problems.append(f"{code_only:,} M&S product(s) are on Ozon by their T-code alone (colour not checked): "
                            f"the per-colour rule was not applied")
        if s["kept"]:
            kept = ", ".join(f"{r} {n:,}" for r, n in sorted(s["by_reason"].items()) if r in co.KEPT_REASONS and n)
            notes.append(f"NOTE: {s['kept']:,} M&S page(s) stay on Ozon although their colour was not found "
                         f"there ({kept}): kept by the duplicate rule")
        bad_hm = [p for p in hm if p.get("on_ozon") and not HM_ARTICLE.match(str(p.get("article") or ""))]
        lines.append(f"H&M: {len(hm):,} products on the list, {sum(1 for p in hm if p.get('on_ozon')):,} on Ozon "
                     f"(by the 10-digit article = one colour)")
        if bad_hm:
            problems.append(f"{len(bad_hm):,} H&M product(s) are on Ozon by a key that is not a 10-digit "
                            f"article, e.g. {bad_hm[0].get('key')}")
        problems += db_problems(ms, doc, db or pdb.db_path(repo))
    except Exception as e:
        problems.append(f"could not check 'on Ozon per colour' ({type(e).__name__}: {e})")
    return lines, problems, notes


def db_problems(ms, doc, db):
    """The database must follow the list: after a sync of this list, a new colour is not on_ozon there (unless
    the new products job created it since: its row then changed after the sync). [] without a database."""
    try:
        if not os.path.isfile(db):
            return []
        meta = pdb.meta(db)
        if (meta.get("source_built_at") or "") < (doc.get("built_at") or ""):
            return []          # the database has not seen this list yet
        synced = meta.get("last_sync_at") or ""
        new = {str(p.get("sku") or p.get("url")) for p in ms if p.get("ozon_colour") == co.NEW_COLOUR}
        if not new:
            return []
        rows = pdb.rows(brand="M&S", path=db)
        wrong = [r["product_key"] for r in rows if r["product_key"] in new and r["on_ozon"]
                 and (r["updated_at"] or "") <= synced]
        if wrong:
            return [f"{len(wrong):,} new colour(s) are still 'on Ozon' in the product database after its sync "
                    f"of {synced}, e.g. {', '.join(wrong[:3])}"]
    except Exception as e:
        return [f"the product database could not be compared with the list ({type(e).__name__}: {e})"]
    return []


def main(argv=None):
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Health check: is 'on Ozon' decided per colour for every brand?")
    ap.add_argument("--repo", default=None, metavar="PATH", help="the folder with site_products.json")
    ap.add_argument("--db", default=None, metavar="PATH", help="the product database file")
    args = ap.parse_args(argv)
    lines, problems, notes = check(args.repo, args.db)
    for line in lines + notes:
        print(line)
    for p in problems:
        print(f"PROBLEM: {p}")
    print("On Ozon per colour OK" if not problems else f"On Ozon per colour: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
