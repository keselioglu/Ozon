"""
Oysho rules: the priorities and the nightly number of the 00:30 Oysho job (oysho_daily.py), edited in the Ozon Sales
app's New Product Adding tab (task #459, owner 2026-12-22).

File oysho_rules.json (tracked): {"_doc": ..., "daily_offers": 500, "priorities": {"Oysho/<label>": "urgent" |
"medium" | "never"}}. A label not listed takes oysho_catalog.DEFAULT_PRIORITIES, else DEFAULT_LEVEL (medium). The
app saves it through save() (never through product_rules.save_rules, which keeps only M&S / H&M keys).

Pure and Tk-free (stdlib; oysho_catalog, oysho_site, product_rules and ozon_mapping are imported lazily); no shop
or Ozon request: the tab's rows come from the last saved oysho_catalog.json, the Ozon dictionaries only from the
local cache (ozon_dictionaries.json). Public helpers never raise.

    load(path)                      -> {daily_offers, priorities}            (oysho_daily.load_rules)
    save(rules, path)               -> (saved doc, errors)                    atomic, keeps _doc and unknown keys
    colour_records(doc)             -> {article: record}                     (oysho_daily.colour_records)
    candidates(recs, index, rules, price_rules)                              (oysho_daily.candidates)
    category_rows(doc, rules, on_ozon_ids, price_rules)  -> one row per label (+ grey 'not added' rows)
    plan(rows, rules)               -> the offers the next run would build per label (the run's order and cap)

    python oysho_rules.py --check   health check `oysho-rules`
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULES_FILE = HERE / "oysho_rules.json"
CATALOG_FILE = HERE / "oysho_catalog.json"
LIVE_IDS_FILE = HERE / "catalog_live_offer_ids.json"
PRICE_RULES_FILE = HERE / "new_product_rules.json"

BRAND = "Oysho"
KEY_PREFIX = "Oysho/"
DEFAULT_DAILY_OFFERS = 500
MAX_DAILY_OFFERS = 2000
LEVELS = ("urgent", "medium", "never")
DEFAULT_DOC = ("Oysho nightly job (oysho_daily.py). daily_offers = new Oysho offers a night. priorities: "
               "Oysho/<label> -> urgent | medium | never; a label not listed is medium. Owner 2026-12-22: panties, "
               "pajamas, slippers urgent, bras never, others medium. Edited in the app's New Product Adding tab.")
SHOE_LABELS = ("Slippers", "Flip-flops")
NOT_ADDED_PREFIX = "not added"


def _defaults():
    try:
        import oysho_catalog as oc
        return dict(oc.DEFAULT_PRIORITIES), oc.DEFAULT_LEVEL
    except Exception:
        return {}, "medium"


def is_oysho_key(key):
    return str(key or "").startswith(KEY_PREFIX)


def key_of(label):
    return f"{KEY_PREFIX}{label}"


# --- the rules file -------------------------------------------------------------------------------------------

def load(path=RULES_FILE):
    """Saved rules over the defaults (oysho_daily.load_rules' rules, unchanged): daily_offers an int >= 0, each
    priority one of LEVELS; anything else keeps the default. Never raises."""
    prios, _lvl = _defaults()
    out = {"daily_offers": DEFAULT_DAILY_OFFERS, "priorities": prios}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data.get("daily_offers"), int) and data["daily_offers"] >= 0:
            out["daily_offers"] = data["daily_offers"]
        for k, v in (data.get("priorities") or {}).items():
            if v in LEVELS:
                out["priorities"][k] = v
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return out


def level_of(label, rules):
    _p, default = _defaults()
    return (rules.get("priorities") or {}).get(key_of(label), default)


def validate(rules):
    """-> errors (empty = fine). daily_offers a whole number 0-2000; keys 'Oysho/<label>'; levels urgent / medium
    / never."""
    errs = []
    if not isinstance(rules, dict):
        return ["rules are not an object"]
    d = rules.get("daily_offers")
    if isinstance(d, bool) or not isinstance(d, int):
        errs.append("Oysho max per day: not a whole number")
    elif not 0 <= d <= MAX_DAILY_OFFERS:
        errs.append(f"Oysho max per day: must be 0 to {MAX_DAILY_OFFERS:,}")
    prios = rules.get("priorities")
    if prios is not None and not isinstance(prios, dict):
        errs.append("priorities are not an object")
    for k, v in (prios or {}).items() if isinstance(prios, dict) else ():
        if not is_oysho_key(k) or not str(k)[len(KEY_PREFIX):].strip():
            errs.append(f"{k}: not an Oysho key (Oysho/<label>)")
        if v not in LEVELS:
            errs.append(f"{k}: unknown priority {v!r}")
    return errs


def save(rules, path=RULES_FILE):
    """Validated atomic write (.tmp, then os.replace). Keeps the file's `_doc` and any other key it has; writes
    daily_offers and every priority set (defaults included, so the file stays readable). -> (saved doc, errors).
    Never raises (a write failure is an error)."""
    errs = validate(rules)
    if errs:
        return None, errs
    path = Path(path)
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(old, dict):
            old = {}
    except (OSError, ValueError):
        old = {}
    doc = dict(old)
    doc.setdefault("_doc", DEFAULT_DOC)
    doc["daily_offers"] = int(rules["daily_offers"])
    doc["priorities"] = {k: v for k, v in sorted((rules.get("priorities") or {}).items())}
    out = {"_doc": doc.pop("_doc")}
    out.update(doc)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        return None, [f"could not write {path.name}: {e}"]
    return out, []


def raw_problems(path=RULES_FILE):
    """The file as saved: (problems, notes). Missing = a note (the job uses its defaults)."""
    path = Path(path)
    if not path.exists():
        return [], [f"{path.name} missing - the job uses its defaults"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"{path.name} is unreadable ({type(e).__name__}: {e})"], []
    if not isinstance(data, dict):
        return [f"{path.name} is not an object"], []
    probs = [f"{path.name}: {e}" for e in validate({"daily_offers": data.get("daily_offers", DEFAULT_DAILY_OFFERS),
                                                     "priorities": data.get("priorities") or {}})]
    return probs, []


# --- the catalogue -> candidates (the run's own order) --------------------------------------------------------

def colour_records(doc):
    """article -> record (the first one seen; one Oysho colour = one record). Moved from oysho_daily."""
    import oysho_site as oy
    out = {}
    for e in ((doc or {}).get("products") or {}).values():
        for r in oy.colour_records(e):
            if re.fullmatch(r"\d{10}", r.get("article") or ""):
                out.setdefault(r["article"], r)
    return out


def candidates(recs, on_ozon_index, rules, price_rules):
    """-> (ordered list of (level, label, rec, cat, tid, sizes), skip counts, available per level:label). Urgent
    labels take turns first, then medium labels take turns; never is left out. Moved from oysho_daily (the
    nightly run calls this one)."""
    import oysho_catalog as oc
    import product_rules
    by_label, skips = defaultdict(list), Counter()
    for rec in recs.values():
        if oc.is_on_ozon(rec, on_ozon_index):
            skips["on Ozon"] += 1
            continue
        cat, tid, label, reason = oc.classify(rec)
        if reason:
            skips[reason] += 1
            continue
        level = level_of(label, rules)
        if level == "never":
            skips[f"never: {label}"] += 1
            continue
        if not oc.oysho_color(rec.get("colour")):
            skips["colour not mapped"] += 1
            continue
        block = product_rules.price_block(rec.get("price_try"), price_rules)
        if block:
            skips[f"price: {block}"] += 1
            continue
        if not rec.get("photos"):
            skips["no photo"] += 1
            continue
        sizes, _ = oc.sizes_for(rec, tid)
        if not sizes:
            skips["no in-stock size that maps"] += 1
            continue
        by_label[(level, label)].append((level, label, rec, cat, tid, sizes))
    ordered = []
    for level in ("urgent", "medium"):
        queues = [list(v) for (lv, _l), v in sorted(by_label.items(), key=lambda x: x[0][1]) if lv == level]
        while any(queues):
            for q in queues:
                if q:
                    ordered.append(q.pop(0))
    return ordered, skips, {f"{lv}:{lb}": len(v) for (lv, lb), v in by_label.items()}


def cap_order(ordered_offers, cap):
    """The run's cap (oysho_daily.build_new): products in order, each with its offers, until `cap` offers are
    built; a product that would go over is skipped (unless nothing is built yet) and the next one tried.
    ordered_offers = [(label, offers)] -> [(label, offers)] kept."""
    kept, n = [], 0
    for label, offers in ordered_offers:
        if n >= cap:
            break
        if n + offers > cap and n:
            continue
        kept.append((label, offers))
        n += offers
    return kept


def department_of(label, reason=None):
    if reason and str(reason).startswith(NOT_ADDED_PREFIX):
        return "Shoes" if "shoe" in reason or "boots" in reason else "Accessories"
    return "Shoes" if label in SHOE_LABELS else "Women"


def category_rows(catalog_doc, rules, on_ozon_ids=None, price_rules=None, offline=True):
    """One row per Oysho label of the catalogue (plus every label with a set priority, so it can always be
    changed), then one grey 'not added' row per skip reason (bags, hats, ...; their priority can't be edited).
    Row: {key, brand, label, category, department, ozon_type, supported, locked, level, products, offers,
    offers_in_stock, on_ozon, live, candidate_offers [offers of each addable product, the run's order], reason,
    url, examples}. offline (default): no Ozon dictionary is loaded from Ozon (local cache only). Never raises:
    a problem gives the label rows without counts."""
    import contextlib
    try:
        import ozon_mapping as om
        ctx = om.offline_dictionaries() if offline else contextlib.nullcontext()
    except Exception:
        om, ctx = None, contextlib.nullcontext()
    prios, _d = _defaults()
    prios.update((rules or {}).get("priorities") or {})
    rows = {}

    def row(label, reason=None):
        key = key_of(label if not reason else reason)
        if key not in rows:
            rows[key] = {"key": key, "brand": BRAND, "label": label or reason, "category": label or reason,
                         "department": department_of(label, reason), "ozon_type": label or "", "supported": not reason,
                         "locked": bool(reason), "level": "never" if reason else level_of(label, {"priorities": prios}),
                         "products": 0, "offers": 0, "offers_in_stock": 0, "on_ozon": 0, "live": 0,
                         "candidate_offers": [], "reason": reason, "url": "", "examples": []}
        return rows[key]

    for k in prios:
        if is_oysho_key(k):
            row(k[len(KEY_PREFIX):])
    try:
        with ctx:
            import oysho_catalog as oc
            recs = colour_records(catalog_doc)
            index = oc.on_ozon_index(on_ozon_ids or [])
            for rec in recs.values():
                _cat, tid, label, reason = oc.classify(rec)
                r = row(label, reason)
                r["products"] += 1
                if len(r["examples"]) < 3 and rec.get("name") and rec["name"] not in r["examples"]:
                    r["examples"].append(rec["name"])
                if oc.is_on_ozon(rec, index):
                    r["on_ozon"] += 1
                if tid:
                    sizes, _ = oc.sizes_for(rec, tid, in_stock_only=False)
                    r["offers"] += len(sizes)
                    r["offers_in_stock"] += sum(1 for s in sizes if s["in_stock"])
            r_all = {"daily_offers": DEFAULT_DAILY_OFFERS, "priorities": {}}    # every label medium: no level filter
            ordered, _skips, _a = candidates(recs, index, r_all, price_rules or {})
            for _lv, label, _rec, _cat, _tid, sizes in ordered:
                row(label)["candidate_offers"].append(len(sizes))
    except Exception:
        pass
    for r in rows.values():
        r["live"] = r["on_ozon"]
    out = sorted((r for r in rows.values() if not r["locked"]), key=lambda r: r["label"])
    out += sorted((r for r in rows.values() if r["locked"]), key=lambda r: r["label"])
    return out


def plan(rows, rules):
    """The offers the next run would build per row, by these rules: urgent labels take turns, then medium (never
    gets 0), capped at daily_offers exactly as oysho_daily.candidates + build_new do. -> {by_key {key: {offers,
    products}}, total, products, daily_offers}. Never raises."""
    out = {"by_key": {}, "total": 0, "products": 0, "daily_offers": 0}
    try:
        cap = int((rules or {}).get("daily_offers") or 0)
        out["daily_offers"] = cap
        queues = {"urgent": [], "medium": []}
        for r in sorted((r for r in rows or [] if r.get("supported") and not r.get("locked")),
                        key=lambda r: r.get("label") or ""):
            out["by_key"][r["key"]] = {"offers": 0, "products": 0}
            lv = level_of(r["label"], rules)
            if lv in queues and r.get("candidate_offers"):
                queues[lv].append([(r["key"], n) for n in r["candidate_offers"]])
        ordered = []
        for lv in ("urgent", "medium"):
            qs = [list(q) for q in queues[lv]]
            while any(qs):
                for q in qs:
                    if q:
                        ordered.append(q.pop(0))
        for key, n in cap_order(ordered, cap):
            out["by_key"][key]["offers"] += n
            out["by_key"][key]["products"] += 1
            out["total"] += n
            out["products"] += 1
    except Exception:
        pass
    return out


def summary_text(p):
    """'Oysho: planned 480 offers for the 00:30 run (max 500)'. Pure."""
    p = p if isinstance(p, dict) else {}
    return (f"Oysho: planned {int(p.get('total') or 0):,} offers for the 00:30 run "
            f"(max {int(p.get('daily_offers') or 0):,})")


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def live_offer_ids(repo=HERE):
    data = _read_json(Path(repo) / LIVE_IDS_FILE.name)
    ids = data.get("offer_ids") if isinstance(data, dict) else None
    return [str(i) for i in ids] if isinstance(ids, list) else None


def dictionaries_file(repo, om):
    """The saved Ozon dictionaries of `repo`: ozon_mapping.DICT_CACHE_FILE (looked up now) when `repo` is the
    folder that file is in (the code folder), else repo/ozon_dictionaries.json (task #465). Never raises."""
    try:
        cache = Path(om.DICT_CACHE_FILE)
        if Path(repo).resolve() in (HERE, cache.resolve().parent):
            return str(cache)
    except Exception:
        pass
    return str(Path(repo) / "ozon_dictionaries.json")


def tab_data(repo=HERE):
    """What the New Product Adding tab shows (worker thread): {rules, rows, catalog_read_at, catalog, error,
    dictionaries}. Local files only. Never raises."""
    repo = Path(repo)
    out = {"rules": load(repo / RULES_FILE.name), "rows": [], "catalog_read_at": None, "catalog": False,
           "error": None, "dictionaries": False}
    try:
        try:
            import ozon_mapping as om
            out["dictionaries"] = om.use_cached_dictionaries(dictionaries_file(repo, om))
        except Exception:
            pass
        doc = _read_json(repo / CATALOG_FILE.name)
        if isinstance(doc, dict):
            out["catalog"], out["catalog_read_at"] = True, doc.get("read_at")
        try:
            import product_rules
            price_rules = product_rules.load_rules(str(repo / PRICE_RULES_FILE.name))
        except Exception:
            price_rules = {}
        out["rows"] = category_rows(doc if isinstance(doc, dict) else {}, out["rules"], live_offer_ids(repo),
                                    price_rules)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


# --- health check ---------------------------------------------------------------------------------------------

def check(repo=HERE):
    """-> (problems, lines)."""
    repo = Path(repo)
    probs, notes = raw_problems(repo / RULES_FILE.name)
    rules = load(repo / RULES_FILE.name)
    lines = [f"Oysho rules: {rules['daily_offers']:,} new offers a night; "
             + ", ".join(f"{k[len(KEY_PREFIX):]} {v}" for k, v in sorted(rules["priorities"].items()))]
    cat_path = repo / CATALOG_FILE.name
    if not cat_path.exists():
        notes.append(f"{CATALOG_FILE.name} missing (written by the 00:30 Oysho job) - category rows not checked")
    else:
        try:
            data = tab_data(repo)
            rows, p = data["rows"], plan(data["rows"], rules)
            supported = [r for r in rows if r["supported"]]
            n = sum(r["products"] for r in rows)
            if data["error"]:
                probs.append(f"category rows failed: {data['error']}")
            elif not data["catalog"]:
                probs.append(f"{CATALOG_FILE.name} is unreadable")
            elif not n or not supported:
                probs.append(f"category rows: no Oysho product in {CATALOG_FILE.name}")
            else:
                lines.append(f"Catalogue read {data['catalog_read_at']}: {n:,} colour(s) in {len(rows)} row(s) "
                             f"({len(supported)} addable label(s)); {summary_text(p)} from {p['products']:,} "
                             f"product(s)")
                if not data["dictionaries"]:
                    notes.append("Ozon dictionaries not cached (ozon_dictionaries.json): sizes not counted")
                elif not p["total"] and rules["daily_offers"]:
                    notes.append("the plan is empty: nothing addable by these rules")
        except Exception as e:
            probs.append(f"category rows / plan raised {type(e).__name__}: {e}")
    return probs, lines + [f"NOTE: {x}" for x in notes]


def main(argv=None):
    if sys.platform == "win32" and sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Oysho rules (oysho_rules.json) and the New Product Adding rows")
    ap.add_argument("--check", action="store_true", help="health check oysho-rules (read-only)")
    ap.add_argument("--repo", default=str(HERE))
    args = ap.parse_args(argv)
    probs, lines = check(args.repo)
    if not args.check:
        data = tab_data(args.repo)
        p = plan(data["rows"], data["rules"])
        for r in data["rows"]:
            planned = p["by_key"].get(r["key"], {}).get("offers", 0)
            lines.append(f"  {r['label']:<32} {('not added' if r['locked'] else r['level']):<9} products "
                         f"{r['products']:>5}  in stock {r['offers_in_stock']:>5}  on Ozon {r['on_ozon']:>4}  "
                         f"planned {planned:>4}")
    for x in lines:
        print(x)
    for x in probs:
        print(f"PROBLEM: {x}")
    print("Oysho rules OK" if not probs else f"Oysho rules: {len(probs)} problem(s)")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
