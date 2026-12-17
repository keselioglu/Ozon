"""
Ozon sale status of every live H&M offer, for the Daily tasks tab's H&M stock age (owner 2026-12-16:
"change it to offers, include all that are ready to sale").

Read-only toward Ozon: /v3/product/list (visibility ALL, H&M offer_ids, not archived) and
/v3/product/info/list (statuses.status_name), 1,000 per call (~16 calls for ~7,700 H&M offers).
Writes hm_sale_status.json (gitignored, atomic): {version 1, built_at (local ISO), offers {offer_id:
status_name}}. FOR_SALE = fix_product_errors.FOR_SALE: "Продаётся" (on sale) and "Готов к продаже"
(ready to sell, no stock); "Не продаётся" (card errors, taken off sale) is left out.

The app's Daily tasks worker calls refresh_if_old() before each collect: at most one Ozon read per
MAX_AGE_MINUTES (60); a failed read keeps the old file. task_status.load_task_metrics reads the file.

    python hm_sale_status.py            # read Ozon, write hm_sale_status.json, print the counts
    python hm_sale_status.py --check    # the same, then the stock age the card shows; exit 1 on a problem
"""
import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime

if sys.platform == "win32" and sys.stdout is not None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = "hm_sale_status.json"
MAX_AGE_MINUTES = 60
FOR_SALE = ("Продаётся", "Продается", "Готов к продаже")   # = fix_product_errors.FOR_SALE
HM_RE = re.compile(r"^(?:\d+-)?HM\d*-")                     # = refresh_hm_stock.HM_RE


def is_for_sale(status_name):
    return isinstance(status_name, str) and status_name in FOR_SALE


def for_sale_ids(doc):
    """The offer_ids of a saved document that are on sale or ready to sell; None for no document."""
    if not isinstance(doc, dict) or not isinstance(doc.get("offers"), dict):
        return None
    return {o for o, s in doc["offers"].items() if is_for_sale(s)}


def read_ozon(call=None):
    """{offer_id: status_name} for every live (not archived) H&M offer. Raises on an Ozon error."""
    if call is None:
        from ozon_client import call
    pids, last = [], ""
    while True:
        params = {"filter": {"visibility": "ALL"}, "limit": 1000}
        if last:
            params["last_id"] = last
        res = call("/v3/product/list", params)["result"]
        items = res.get("items") or []
        pids += [i["product_id"] for i in items
                 if not i.get("archived") and HM_RE.match(i.get("offer_id") or "")]
        last = res.get("last_id")
        if not items or not last:
            break
    out = {}
    for i in range(0, len(pids), 1000):
        for it in call("/v3/product/info/list", {"product_id": pids[i:i + 1000]}).get("items", []):
            if it.get("offer_id") and not it.get("is_archived"):
                out[it["offer_id"]] = (it.get("statuses") or {}).get("status_name") or ""
    return out


def path(repo=HERE):
    return os.path.join(repo, STATUS_FILE)


def load(repo=HERE):
    try:
        with open(path(repo), encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) and isinstance(doc.get("offers"), dict) else None
    except Exception:
        return None


def save(offers, repo=HERE, now=None):
    doc = {"version": 1, "built_at": (now or datetime.now()).isoformat(timespec="seconds"), "offers": offers}
    tmp = path(repo) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    os.replace(tmp, path(repo))
    return doc


def age_minutes(doc, now=None):
    try:
        return ((now or datetime.now()) - datetime.fromisoformat(doc["built_at"])).total_seconds() / 60
    except Exception:
        return None


def _refresh_if_old(repo=HERE, max_minutes=MAX_AGE_MINUTES, now=None, call=None):
    """Re-read Ozon when the file is missing, unreadable or older than max_minutes. -> (doc, error):
    a failed read keeps (and returns) the old document with the error text. Never raises.
    (tests/conftest.py stubs the public name refresh_if_old; this module's tests call this one.)"""
    doc = load(repo)
    age = age_minutes(doc, now) if doc else None
    if doc is not None and age is not None and 0 <= age < max_minutes:
        return doc, None
    try:
        return save(read_ozon(call), repo, now), None
    except Exception as e:
        return doc, f"H&M sale status not refreshed from Ozon: {type(e).__name__}: {e}"


refresh_if_old = _refresh_if_old


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--check", action="store_true", help="also print the card's stock age; exit 1 on a problem")
    args = ap.parse_args(argv)
    try:
        doc = save(read_ozon())
    except Exception as e:
        print(f"PROBLEM: H&M sale status not read from Ozon: {type(e).__name__}: {e}")
        return 1
    counts = Counter(doc["offers"].values())
    sale = for_sale_ids(doc)
    print(f"H&M offers live on Ozon: {len(doc['offers']):,} · on sale or ready to sell {len(sale):,} · "
          + ", ".join(f"{k or '?'} {v:,}" for k, v in counts.most_common()))
    if not args.check:
        return 0
    import task_status
    metrics, errors = task_status.load_task_metrics(HERE)
    age = metrics.get("hm_stock_age")
    problems = list(errors)
    if not sale:
        problems.append("no H&M offer on sale or ready to sell")
    if not age:
        problems.append("no H&M stock age (product_register.json missing or without H&M rows)")
    else:
        print("H&M stock age (offers on sale or ready to sell): " + json.dumps(age))
        if age.get("offers") != len(sale):
            problems.append(f"stock age counts {age.get('offers')} offers, Ozon has {len(sale)} on sale/ready")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("H&M stock age OK" if not problems else f"H&M stock age: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
