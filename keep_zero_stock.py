"""Offers the owner keeps on Ozon at stock 0 and never archives (owner 2026-12-17).

Owner: "dearchive m&s and HM ones w 5 rating dont open any stock but merge them any relevant or similar item
with zero sale. So they will have a better potential". Archived M&S / H&M offers with 5-star reviews were
unarchived and put on the page (attribute 8292) of a product that never sold, so that page shows their reviews.
They must stay visible (not archived) and at stock 0: we can't ship them.

The list is `keep_zero_stock.json` (gitignored): {version 1, note, offers: {offer_id: {added, reason, page,
moved_from, reviews}}}. Every job reads it through offer_ids() (never raises; a missing or broken file = no
offer kept, with a warning line for a broken one):
- warehouse_routing.build_routed_stock_updates(): the target warehouse row of a listed offer gets stock 0, so
  no stock job (M&S 01:00, H&M every 30 min, new products, manual pushes) opens stock for it.
- fix_product_errors.plan(): a listed offer is never archived or re-imported ("skip", reason KEEP_REASON).
- hm_rolling_stock.py / refresh_hm_stock.py: a listed offer is not archived as "removed from H&M".

`python keep_zero_stock.py --check` (read-only Ozon: /v3/product/info/list) is the `keep-zero-stock` health
check: a listed offer that is archived again, missing on Ozon, or has stock on an Ozon warehouse is a problem.
Not for sale with an Ozon error is a note (the merge is checked by hand). Ends with `Keep-at-0 offers OK` or
`Keep-at-0 offers: N problem(s)`; exit 1 on a problem.
"""
import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILE = HERE / "keep_zero_stock.json"
KEEP_REASON = "on the owner's keep list (keep_zero_stock.json, 5-star review page, 2026-12-17): never archived"


def load(path=None):
    """The list as a dict {version, note, offers}; {} offers for a missing file. Never raises."""
    p = Path(path or FILE)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "offers": {}}
    except (OSError, ValueError) as e:
        print(f"WARNING: could not read {p.name}: {type(e).__name__}: {e} - no offer kept at stock 0")
        return {"version": 1, "offers": {}}
    if not isinstance(data, dict) or not isinstance(data.get("offers"), dict):
        print(f"WARNING: {p.name} has no 'offers' dict - no offer kept at stock 0")
        return {"version": 1, "offers": {}}
    return data


def offer_ids(path=None):
    """frozenset of the listed offer_ids. Never raises."""
    try:
        return frozenset(str(o) for o in load(path)["offers"])
    except Exception as e:  # noqa: BLE001 - a guard must never break a stock job
        print(f"WARNING: keep_zero_stock.offer_ids failed: {type(e).__name__}: {e}")
        return frozenset()


def add(entries, path=None, today=None):
    """Merge {offer_id: {...}} into the list (atomic write). Returns the number of offers now listed."""
    p = Path(path or FILE)
    data = load(p)
    data.setdefault("version", 1)
    data.setdefault("note", "owner 2026-12-17: 5-star archived offers unarchived at stock 0 and merged onto a "
                            "zero-sale page; keep at stock 0, never archive")
    for oid, e in entries.items():
        data["offers"][str(oid)] = {"added": today or date.today().isoformat(), **(e or {})}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return len(data["offers"])


def zero_stock(offer_id_to_stock, keep=None):
    """{offer_id: stock} with every listed offer at 0, and the sorted offer_ids that were set to 0. Pure."""
    keep = offer_ids() if keep is None else keep
    out = dict(offer_id_to_stock)
    kept = sorted(o for o, v in out.items() if o in keep and v != 0)
    for o in out:
        if o in keep:
            out[o] = 0
    return out, kept


def present_stock(info):
    """Units Ozon shows on its warehouses for one /v3/product/info/list item (present, any source)."""
    total = 0
    for s in ((info or {}).get("stocks") or {}).get("stocks") or []:
        try:
            total += int(s.get("present") or 0)
        except (TypeError, ValueError):
            pass
    return total


def check_items(listed, items):
    """listed: offer_ids; items: /v3/product/info/list items. -> (problems, notes), pure."""
    by = {i.get("offer_id"): i for i in items or []}
    problems, notes = [], []
    missing = sorted(o for o in listed if o not in by)
    archived = sorted(o for o in listed if o in by and by[o].get("is_archived"))
    stocked = sorted(o for o in listed if o in by and present_stock(by[o]) > 0)
    errors = sorted(o for o in listed if o in by and not by[o].get("is_archived")
                    and any(e.get("level") == "ERROR_LEVEL_ERROR" for e in by[o].get("errors") or []))
    if missing:
        problems.append(f"{len(missing)} listed offer(s) not found on Ozon: {', '.join(missing[:5])}")
    if archived:
        problems.append(f"{len(archived)} listed offer(s) archived again (their reviews no longer show): "
                        f"{', '.join(archived[:5])}")
    if stocked:
        problems.append(f"{len(stocked)} listed offer(s) have stock on Ozon (owner: keep at 0): "
                        f"{', '.join(o + ' (' + str(present_stock(by[o])) + ')' for o in stocked[:5])}")
    if errors:
        notes.append(f"{len(errors)} listed offer(s) have an Ozon error: {', '.join(errors[:5])}")
    return problems, notes


def check(path=None, call=None, out=print):
    listed = sorted(offer_ids(path))
    if not listed:
        out("Keep-at-0 offers: none listed - not checked")
        out("Keep-at-0 offers OK")
        return 0
    if call is None:
        from ozon_client import call
    items = []
    for i in range(0, len(listed), 1000):
        items += call("/v3/product/info/list", {"offer_id": listed[i:i + 1000]}).get("items", [])
    problems, notes = check_items(listed, items)
    on_sale = sum(1 for i in items if not i.get("is_archived"))
    out(f"Keep-at-0 offers: {len(listed)} listed, {on_sale} visible (not archived) on Ozon")
    for n in notes:
        out(f"note: {n}")
    for p in problems:
        out(f"PROBLEM: {p}")
    out("Keep-at-0 offers OK" if not problems else f"Keep-at-0 offers: {len(problems)} problem(s)")
    return 1 if problems else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="read the listed offers on Ozon (read-only)")
    ap.add_argument("--file", default=None)
    args = ap.parse_args(argv)
    if args.check:
        return check(args.file)
    ids = sorted(offer_ids(args.file))
    print(f"{len(ids)} offer(s) kept at stock 0: " + ", ".join(ids[:20]) + (" ..." if len(ids) > 20 else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
