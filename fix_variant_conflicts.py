"""
Backfill the variant attributes on existing clashing merge groups (task #224, owner choice B for
task #197) and give back the 8292 value Ozon split off.

Offers with the same "Merge on One PDP" value (8292) share one product page and must differ in at
least one variant (aspect) attribute. When two offers don't, Ozon keeps the later one on a page of
its own and rewrites its 8292 to "<group>_<offer_id>" (warning double_without_merger_offer).

Per merge group (a split offer's "<group>_<offer_id>" counts as <group>):
  * generic merge values (SET1, SET2, ...) and mixed groups are skipped and reported;
  * colour clash (different source colours -> one Ozon colour): 10097 "colour name" on every offer
    of the group, from the source colour text;
  * size clash (e.g. socks: several shoe-size ranges -> RU "universal"): 9533 "maker size" on every
    offer of the group, from the source size label;
  * an existing non-empty 10097 / 9533 is never overwritten (reported when it differs);
  * the variant tuples are then re-checked: an offer whose tuple is still not unique is needs_owner
    (no change, no 8292 restore); a split offer whose tuple is now unique gets 8292 = <group> back.
An attribute is only filled where Ozon marks it as an aspect of that type AND it is free text
(dictionary_id == 0); otherwise it's reported.

Source text, never guessed (missing -> reported):
  H&M  hm_inventory.json candidates by 10-digit article: color_name; the size `name` whose
       alphanumeric form equals the offer_id token (a letter-size token XXS..5XL may be used as is).
  M&S  products.csv rows with upload_to_ozon.build_sku(article, color, EU token) == offer_id:
       color / size_label. If products.csv can't be read (Excel lock) the M&S part stops; H&M runs.
Values go through variant_aspects.colour_name_attribute / maker_size_attribute, the same text the
uploads write.

Dry run by default: reads Ozon (product list/info/attributes, category attributes, prices,
info/limit) and writes variant_fix_report.json + variant_fix_report.txt. --apply re-imports each
changed offer once via /v3/product/import: fix_product_errors.build_item(live record, live price)
plus only the changed attributes (10097 / 9533 / 8292). Batches of 100; a failed batch never
stops the rest; at most 50% of the remaining daily_update quota, re-checked per batch (the rest
waits for the next run). Every submitted change is logged with its before values and the task_id
to variant_fix_log.jsonl (undo = re-import the before values). Idempotent: values are recomputed
from live data each run.

Usage:
  python fix_variant_conflicts.py                                  (full dry run)
  python fix_variant_conflicts.py --only HM-1346497006-L           (one merge group, dry run)
  python fix_variant_conflicts.py --apply --only HM-1346497006-L   (pilot)
  python fix_variant_conflicts.py --apply --limit-groups 20
Not scheduled; no .bat runs it.
"""
import argparse
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import variant_aspects as va
import variant_conflicts_report as vc

TASK = "#224"
ATTR_COLOR_NAME = va.ATTR_COLOR_NAME   # 10097
ATTR_MAKER_SIZE = va.ATTR_MAKER_SIZE   # 9533
MERGE_ATTR_ID = va.MERGE_ATTR_ID       # 8292
FILL_ATTRS = (ATTR_COLOR_NAME, ATTR_MAKER_SIZE)
SOURCE_KEY = {ATTR_COLOR_NAME: "colour", ATTR_MAKER_SIZE: "size"}
ATTR_LABEL = {ATTR_COLOR_NAME: "10097 colour name", ATTR_MAKER_SIZE: "9533 maker size", MERGE_ATTR_ID: "8292 merge"}

BATCH = 100
UPDATE_SHARE = 0.5
DEFAULT_CASE = "HM-1346497006-L"
HM_LETTER_TOKENS = {"XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL", "5XL"}

REPORT_JSON = Path("variant_fix_report.json")
REPORT_TXT = Path("variant_fix_report.txt")
LOG = Path("variant_fix_log.jsonl")
HM_INVENTORY = Path("hm_inventory.json")
PRODUCTS_CSV = Path("products.csv")


# ---------- pure helpers ----------

def _value(attr_list):
    """The text of a one-attribute list from variant_aspects, or None."""
    for a in attr_list or []:
        for v in a.get("values") or []:
            if v.get("value"):
                return v["value"]
    return None


def source_value(attr_id, text):
    """Source text as uploads would write it (variant_aspects), or None when nothing safe."""
    if attr_id == ATTR_COLOR_NAME:
        return _value(va.colour_name_attribute(text))
    if attr_id == ATTR_MAKER_SIZE:
        return _value(va.maker_size_attribute(text))
    return None


def _attribute(attr_id, value):
    if attr_id == ATTR_COLOR_NAME:
        return va.colour_name_attribute(value)
    if attr_id == ATTR_MAKER_SIZE:
        return va.maker_size_attribute(value)
    return [{"id": attr_id, "complex_id": 0, "values": [{"value": value}]}]


def apply_attributes(attributes, changes):
    """attributes with each changed id replaced (or added) -- the rest untouched, same order."""
    changes = {int(k): v for k, v in (changes or {}).items()}
    out, done = [], set()
    for a in attributes or []:
        aid = a.get("id")
        if aid in changes:
            if aid not in done:
                out += _attribute(aid, changes[aid])
                done.add(aid)
            continue
        out.append(a)
    for aid, v in changes.items():
        if aid not in done:
            out += _attribute(aid, v)
    return out


def with_changes(record, changes):
    if not changes:
        return record
    return {**record, "attributes": apply_attributes(record.get("attributes"), changes)}


def page_key(record):
    return (vc.merge_group(record)[0], record.get("description_category_id"), record.get("type_id"))


def _unique_check(recs, aspects_by_type, active):
    """-> ({offer_id: tuple}, {offer_id: [other offer_ids with the same tuple]})."""
    tup_of, by_tup = {}, defaultdict(list)
    for r in recs:
        oid = r.get("offer_id")
        ids = aspects_by_type.get(r.get("type_id"))
        t = vc.aspect_tuple(with_changes(r, active.get(oid)), ids) if ids else None
        if t is None:
            continue
        tup_of[oid] = t
        by_tup[t].append(oid)
    dup = {o: sorted(x for x in by_tup[t] if x != o) for o, t in tup_of.items() if len(by_tup[t]) > 1}
    return tup_of, dup


def plan_fixes(records, aspects_by_type, sources, free_text_by_type=None):
    """records: /v4/product/info/attributes items; aspects_by_type: {type_id: [aspect ids]};
    sources: {offer_id: {"colour": text|None, "size": text|None, "why": reason}};
    free_text_by_type: {type_id: {attr ids that are free text aspects}} (None = all aspects ok).
    -> plan dict (pure, no network)."""
    by_oid = {r.get("offer_id"): r for r in records}
    pages = defaultdict(list)
    for r in records:
        k = page_key(r)
        if k[0]:
            pages[k].append(r)
    collisions, _ = vc.find_collisions(records, aspects_by_type)

    generic, not_covered, skipped_pages = [], [], set()
    for k, recs in pages.items():
        oids = sorted(r.get("offer_id") for r in recs)
        clash = sorted({o for c in collisions if (c["merge"], c["description_category_id"], c["type_id"]) == k
                        for o in c["offer_ids"]})
        if clash and vc.is_generic_merge(k[0], oids):
            # offer_ids = the clashing offers (counted); page_offers = everything on that page
            generic.append({"group": k[0], "type_id": k[2], "cause": vc.CAUSE_GENERIC, "offer_ids": clash,
                            "page_offers": len(oids)})
            skipped_pages.add(k)

    needs, other_pages = defaultdict(set), set()
    for c in collisions:
        k = (c["merge"], c["description_category_id"], c["type_id"])
        if k in skipped_pages:
            continue
        cause = vc.classify_cause(c["offer_ids"], c["merge"])
        if cause in vc.COLOUR_CAUSES:
            needs[k].add(ATTR_COLOR_NAME)
        elif cause == vc.CAUSE_SIZES:
            needs[k].add(ATTR_MAKER_SIZE)
        else:
            not_covered.append({"group": k[0], "type_id": k[2], "cause": cause, "offer_ids": c["offer_ids"]})
            other_pages.add(k)
    skipped_pages |= other_pages - set(needs)

    planned, missing, differs, not_fillable = defaultdict(dict), [], [], []
    for k in sorted(needs, key=str):
        for r in sorted(pages[k], key=lambda r: r.get("offer_id")):
            oid, tid = r.get("offer_id"), r.get("type_id")
            src = sources.get(oid) or {}
            for aid in sorted(needs[k]):
                if aid not in (aspects_by_type.get(tid) or []):
                    not_fillable.append({"offer_id": oid, "type_id": tid, "attr": aid,
                                         "reason": "not a variant attribute for this type"})
                    continue
                if free_text_by_type is not None and aid not in (free_text_by_type.get(tid) or set()):
                    not_fillable.append({"offer_id": oid, "type_id": tid, "attr": aid,
                                         "reason": "dictionary attribute for this type, not free text"})
                    continue
                live = vc.attr_text(r.get("attributes"), aid).strip()
                value = source_value(aid, src.get(SOURCE_KEY[aid]))
                if live:
                    if value and live.lower() != value.lower():
                        differs.append({"offer_id": oid, "attr": aid, "live": live, "source": value})
                    continue
                if value is None:
                    missing.append({"offer_id": oid, "attr": aid,
                                    "reason": src.get("why") or f"no source {SOURCE_KEY[aid]} text"})
                    continue
                planned[oid][aid] = value

    # re-check the tuples with the new values; drop the fills of offers still not unique (fixpoint)
    check_pages = {k for k in needs} | {page_key(r) for r in records
                                        if vc.merge_group(r)[1] and page_key(r) not in skipped_pages}
    active = {o: dict(c) for o, c in planned.items()}
    while True:
        dup_all = {}
        for k in check_pages:
            dup_all.update(_unique_check(pages.get(k, []), aspects_by_type, active)[1])
        drop = [o for o in dup_all if active.get(o)]
        if not drop:
            break
        for o in drop:
            active.pop(o, None)

    needs_owner, tuples = [], {}
    for k in sorted(check_pages, key=str):
        tup_of, dup = _unique_check(pages.get(k, []), aspects_by_type, active)
        tuples.update(tup_of)
        for oid in sorted(dup):
            needs_owner.append({"offer_id": oid, "group": k[0], "same_as": dup[oid],
                                "reason": "variant values still the same as another offer of the group "
                                          "(e.g. identical colour text, or source text missing)"})
    owner_set = {n["offer_id"] for n in needs_owner}
    for r in records:
        oid = r.get("offer_id")
        g, split = vc.merge_group(r)
        if split and page_key(r) in check_pages and oid in tuples and oid not in owner_set:
            active.setdefault(oid, {})[MERGE_ATTR_ID] = g

    offers = {}
    for oid, ch in sorted(active.items()):
        if not ch:
            continue
        r = by_oid[oid]
        offers[oid] = {
            "product_id": r.get("id"), "brand": vc.brand_for(oid), "group": page_key(r)[0], "type_id": r.get("type_id"),
            "split_by_ozon": vc.merge_group(r)[1],
            "set": {str(a): v for a, v in sorted(ch.items())},
            "before": {str(a): vc.attr_text(r.get("attributes"), a) for a in (ATTR_COLOR_NAME, ATTR_MAKER_SIZE, MERGE_ATTR_ID)},
        }
    return {
        "offers": offers, "needs_owner": needs_owner, "missing_source": missing, "existing_differs": differs,
        "not_fillable": not_fillable, "generic": generic, "not_covered": not_covered,
        "groups": [{"group": k[0], "type_id": k[2], "fill": sorted(needs[k]),
                    "offer_ids": sorted(r.get("offer_id") for r in pages[k])} for k in sorted(needs, key=str)],
    }


def limit_groups(plan, n):
    """Keep only the changes of the first n merge groups (sorted) that have changes."""
    if not n:
        return plan
    keep = sorted({o["group"] for o in plan["offers"].values()})[:n]
    plan = dict(plan)
    plan["offers"] = {oid: o for oid, o in plan["offers"].items() if o["group"] in keep}
    plan["limited_to_groups"] = keep
    return plan


def expand_only(records, only):
    """--only offer_ids -> the records of their merge groups (split offers included)."""
    want = {vc.merge_group(r)[0] for r in records if r.get("offer_id") in set(only)} - {None}
    return [r for r in records if vc.merge_group(r)[0] in want]


def make_item(record, price, changes, build_item):
    """build_item(live record, live price) with only the changed attributes replaced."""
    item = build_item(record, price)
    item["attributes"] = apply_attributes(item.get("attributes"), {int(k): v for k, v in changes.items()})
    return item


def item_problem(record, price):
    if not record:
        return "live record missing"
    if not price or not price.get("currency_code") or not float(price.get("price") or 0):
        return "live price missing"
    if not record.get("name") or not (record.get("images") or record.get("primary_image")):
        return "live record incomplete (name / images)"
    return None


def allowed_updates(limit_response, share=UPDATE_SHARE):
    """floor(share x remaining daily_update); 0 when unreadable or exhausted."""
    du = (limit_response or {}).get("daily_update") or {}
    limit, usage = du.get("limit"), du.get("usage")
    if not isinstance(limit, (int, float)) or not isinstance(usage, (int, float)):
        return 0
    return max(0, int(math.floor(max(0, int(limit) - int(usage)) * float(share))))


def submit(call, items, *, batch=BATCH, share=UPDATE_SHARE, log=None, pause=1.0):
    """items: [(offer entry, item)]. -> {"submitted": [(oid, task_id)], "failed": [oid], "waiting": [oid]}.
    Re-checks the daily_update share before every batch; one failed batch never stops the rest."""
    log = log or (lambda e: None)
    out = {"submitted": [], "failed": [], "waiting": []}

    def budget():
        try:
            return allowed_updates(call("/v4/product/info/limit", {}), share)
        except Exception as e:
            print(f"  ! could not read /v4/product/info/limit: {e} -- no more pushes", flush=True)
            return 0

    start, used, i = budget(), 0, 0
    while i < len(items):
        n = min(batch, len(items) - i, max(0, min(start - used, budget())))
        if n <= 0:
            out["waiting"] += [e["offer_id"] for e, _ in items[i:]]
            break
        chunk = items[i:i + n]
        i += n
        try:
            res = call("/v3/product/import", {"items": [it for _, it in chunk]})
            task_id = (res.get("result") or {}).get("task_id")
            used += n
            for e, _ in chunk:
                out["submitted"].append((e["offer_id"], task_id))
                log({"action": "import_submitted", "task": TASK, "task_id": task_id, "offer_id": e["offer_id"],
                     "product_id": e.get("product_id"), "before": e["before"], "set": e["set"]})
        except Exception as ex:
            out["failed"] += [e["offer_id"] for e, _ in chunk]
            log({"action": "import_failed", "task": TASK, "error": str(ex)[:500],
                 "offer_ids": [e["offer_id"] for e, _ in chunk]})
        if pause:
            time.sleep(pause)
    return out


# ---------- source text ----------

def _alnum(text):
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


_HM_OID_RE = re.compile(r"^HM-(\d{10})-(.+)$")


def hm_sources(inventory, offer_ids):
    """{offer_id: {"colour", "size", "why"}} for H&M offer_ids from hm_inventory.json candidates."""
    cands = {str(c.get("article")): c for c in (inventory or {}).get("candidates") or [] if c.get("article")}
    out = {}
    for oid in offer_ids:
        m = _HM_OID_RE.match(oid or "")
        if not m:
            continue
        art, token = m.group(1), m.group(2).upper()
        c = cands.get(art)
        size = None
        if c:
            names = [s.get("name") for s in c.get("sizes") or [] if _alnum(s.get("name")) == _alnum(token)]
            size = names[0] if len(set(names)) == 1 else None
        if size is None and token in HM_LETTER_TOKENS:
            size = token
        out[oid] = {"colour": (c or {}).get("color_name"), "size": size,
                    "why": None if c else "article not in hm_inventory.json"}
    return out


def ms_eu_token(name, size_label):
    from ozon_mapping import is_socks, map_size_to_eu, map_sock_size_to_offer_id_token
    if is_socks(name):
        return map_sock_size_to_offer_id_token(size_label)[0]
    return map_size_to_eu(size_label)[0]


def ms_sources(rows, offer_ids):
    """{offer_id: {"colour", "size", "why"}} for M&S offer_ids from products.csv rows (dicts),
    matched by upload_to_ozon.build_sku(ms_article_code, color, EU token) == offer_id.
    Rows that disagree on the text make it ambiguous -> None (reported)."""
    from upload_to_ozon import build_sku
    wanted = {o for o in offer_ids if (o or "").startswith("MS-")}
    articles = {o.split("-")[1] for o in wanted if o.count("-") >= 3}
    seen = defaultdict(lambda: {"colour": set(), "size": set()})
    for row in rows:
        art = row.get("ms_article_code")
        if not isinstance(art, str) or art not in articles:
            continue
        try:
            token = ms_eu_token(row.get("name"), row.get("size_label"))
        except Exception:
            token = None
        if not token:
            continue
        sku = build_sku(art, row.get("color") if isinstance(row.get("color"), str) else "", token)
        if sku in wanted:
            for key, col in (("colour", "color"), ("size", "size_label")):
                v = va.clean_text(row.get(col))
                if v:
                    seen[sku][key].add(v)
    out = {}
    for oid in wanted:
        if oid not in seen:
            out[oid] = {"colour": None, "size": None, "why": "no products.csv row for this offer_id"}
            continue
        s = seen[oid]
        out[oid] = {"colour": next(iter(s["colour"])) if len(s["colour"]) == 1 else None,
                    "size": next(iter(s["size"])) if len(s["size"]) == 1 else None,
                    "why": "products.csv rows disagree or are empty" if len(s["colour"]) != 1 or len(s["size"]) != 1
                    else None}
    return out


def read_products_csv(path=PRODUCTS_CSV):
    """-> (rows, error message or None)."""
    try:
        import pandas as pd
        df = pd.read_csv(path, usecols=["ms_article_code", "name", "color", "size_label"], dtype=str,
                         keep_default_na=False)
        return df.to_dict("records"), None
    except Exception as e:
        return [], (f"products.csv could not be read ({type(e).__name__}: {e}); is it open in Excel? "
                    "The M&S part is stopped for this run; H&M still runs.")


# ---------- report ----------

def summarise(plan, records):
    brands = sorted({vc.brand_for(r.get("offer_id")) for r in records} | {"H&M", "M&S"})
    c = {b: Counter() for b in brands}
    for oid, o in plan["offers"].items():
        b = o["brand"]
        c[b]["colour_name_fills"] += str(ATTR_COLOR_NAME) in o["set"]
        c[b]["maker_size_fills"] += str(ATTR_MAKER_SIZE) in o["set"]
        c[b]["merge_restores"] += str(MERGE_ATTR_ID) in o["set"]
    for n in plan["needs_owner"]:
        c[vc.brand_for(n["offer_id"])]["needs_owner"] += 1
    for oid in {m["offer_id"] for m in plan["missing_source"]}:
        c[vc.brand_for(oid)]["missing_source"] += 1
    for oid in {o for g in plan["generic"] + plan["not_covered"] for o in g["offer_ids"]}:
        c[vc.brand_for(oid)]["generic_not_covered"] += 1
    for oid in {d["offer_id"] for d in plan["existing_differs"]}:
        c[vc.brand_for(oid)]["existing_differs"] += 1
    for oid in {d["offer_id"] for d in plan["not_fillable"]}:
        c[vc.brand_for(oid)]["not_fillable"] += 1
    for oid in plan.get("problems") or {}:
        c[vc.brand_for(oid)]["no_live_price_or_record"] += 1
    keys = ("colour_name_fills", "maker_size_fills", "merge_restores", "needs_owner", "missing_source",
            "generic_not_covered", "existing_differs", "not_fillable", "no_live_price_or_record")
    return {b: {k: c[b][k] for k in keys} for b in brands if any(c[b].values()) or b in ("H&M", "M&S")}


def case_rows(plan, records, case_offer):
    rec = next((r for r in records if r.get("offer_id") == case_offer), None)
    if not rec:
        return None, []
    g = vc.merge_group(rec)[0]
    rows = []
    for r in sorted((r for r in records if vc.merge_group(r)[0] == g), key=lambda r: r.get("offer_id")):
        oid, o = r.get("offer_id"), plan["offers"].get(r.get("offer_id"))
        row = {"offer_id": oid}
        for a in (MERGE_ATTR_ID, ATTR_COLOR_NAME, ATTR_MAKER_SIZE):
            before = vc.attr_text(r.get("attributes"), a)
            after = (o or {}).get("set", {}).get(str(a), before)
            row[str(a)] = {"before": before, "after": after}
        row["needs_owner"] = any(n["offer_id"] == oid for n in plan["needs_owner"])
        rows.append(row)
    return g, rows


def render_text(rep):
    lines = [f"Variant clash backfill (task {TASK}) - {rep['mode']} - built {rep['built_at']}",
             f"Offers read: {rep['offers_read']}" + (f", --only {', '.join(rep['only'])}" if rep.get("only") else "")
             + (f", limited to {len(rep['limited_to_groups'])} groups" if rep.get("limited_to_groups") else ""), ""]
    if rep.get("ms_error"):
        lines += [f"M&S NOT RUN: {rep['ms_error']}", ""]
    lines.append("Per brand (offers):")
    for b, c in rep["counts"].items():
        lines.append(f"  {b}: 10097 fills {c['colour_name_fills']}, 9533 fills {c['maker_size_fills']}, "
                     f"8292 restores {c['merge_restores']}, needs_owner {c['needs_owner']}, "
                     f"missing source {c['missing_source']}, generic/other not covered {c['generic_not_covered']}, "
                     f"existing value differs {c['existing_differs']}, not fillable {c['not_fillable']}, "
                     f"no live price/record {c['no_live_price_or_record']}")
    if rep.get("not_fillable_types"):
        lines.append("  Not fillable (not an aspect / dictionary attribute): " + "; ".join(rep["not_fillable_types"]))
    case = rep.get("case") or {}
    if case.get("rows"):
        lines += ["", f"Group {case['group']} ({len(case['rows'])} offers), before -> after:"]
        table = [["offer_id", "8292", "10097 colour name", "9533 maker size", ""]]
        for r in case["rows"]:
            cells = [r["offer_id"]]
            for a in (str(MERGE_ATTR_ID), str(ATTR_COLOR_NAME), str(ATTR_MAKER_SIZE)):
                b, a2 = r[a]["before"] or "-", r[a]["after"] or "-"
                cells.append(b if b == a2 else f"{b} -> {a2}")
            cells.append("needs_owner" if r["needs_owner"] else "")
            table.append(cells)
        widths = [max(len(row[i]) for row in table) for i in range(5)]
        for row in table:
            lines.append("  " + " | ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip())
    elif case.get("offer_id"):
        lines += ["", f"Case {case['offer_id']}: not found in the live catalog."]
    if rep.get("apply"):
        a = rep["apply"]
        lines += ["", f"Applied: {len(a['submitted'])} submitted, {len(a['failed'])} failed, "
                      f"{len(a['waiting'])} waiting for quota (next run)."]
    lines += ["", "Details (needs_owner, missing source, generic groups, per-offer changes): variant_fix_report.json"]
    return "\n".join(lines) + "\n"


# ---------- Ozon reads (read-only) ----------

class CachingCall:
    """Wraps ozon call so the category-attribute responses can be read twice without re-asking Ozon."""

    def __init__(self, call):
        self.call, self.responses = call, {}

    def __call__(self, path, payload=None):
        res = self.call(path, payload)
        if path == "/v1/description-category/attribute":
            self.responses[(payload or {}).get("type_id")] = res
        return res


def aspect_meta(call, pairs):
    """-> (aspects_by_type, names, free_text_by_type) via variant_conflicts_report.aspects_for."""
    cached = CachingCall(call)
    by_type, names = vc.aspects_for(cached, pairs)
    free = {}
    for tid, res in cached.responses.items():
        free[tid] = {a["id"] for a in (res or {}).get("result", [])
                     if a.get("is_aspect") and not a.get("dictionary_id") and a["id"] in FILL_ATTRS}
    return by_type, names, free


def _log(entry):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry},
                           ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backfill 10097/9533 on clashing merge groups, restore 8292 (task #224)")
    ap.add_argument("--apply", action="store_true", help="re-import the changed offers (default: dry run)")
    ap.add_argument("--only", action="append", default=[], metavar="OFFER_ID",
                    help="limit to the merge group of this offer_id (repeatable)")
    ap.add_argument("--limit-groups", type=int, default=0, metavar="N", help="only the first N groups with changes")
    ap.add_argument("--case", default=None, help=f"group shown before/after in the report (default {DEFAULT_CASE})")
    ap.add_argument("--out-dir", default=".", help="where the report files go (default: here)")
    args = ap.parse_args(argv)

    import fix_product_errors as fpe
    from content_media import fetch_prices
    call = fpe.call

    print("Reading the catalog (read-only)...", flush=True)
    records = list(fpe.attributes_by_product(fpe.all_product_ids()).values())
    print(f"  {len(records)} offers", flush=True)
    offers_read = len(records)
    if args.only:
        records = expand_only(records, args.only)
        print(f"  --only: {len(records)} offers in the merge group(s)", flush=True)

    ms_error = None
    ms_needed = any(vc.brand_for(r.get("offer_id")) == "M&S" for r in records)
    sources = hm_sources(vc.load_json(HM_INVENTORY, {}), [r.get("offer_id") for r in records])
    if ms_needed:
        rows, ms_error = read_products_csv()
        if ms_error:
            print(f"  ! {ms_error}", flush=True)
            records = [r for r in records if vc.brand_for(r.get("offer_id")) != "M&S"]
        else:
            sources.update(ms_sources(rows, [r.get("offer_id") for r in records]))

    aspects, _names, free = aspect_meta(call, {(r.get("description_category_id"), r.get("type_id")) for r in records})
    plan = limit_groups(plan_fixes(records, aspects, sources, free), args.limit_groups)

    oids = list(plan["offers"])
    prices = fetch_prices(oids, api_call=call) if oids else {}
    by_oid = {r.get("offer_id"): r for r in records}
    plan["problems"] = {}
    items = []
    for oid, o in plan["offers"].items():
        rec, price = by_oid.get(oid), prices.get(oid)
        why = item_problem(rec, price)
        if why:
            plan["problems"][oid] = why
            continue
        items.append(({"offer_id": oid, **o}, make_item(rec, price, o["set"], fpe.build_item)))

    case = args.case or (args.only[0] if args.only else DEFAULT_CASE)
    group, rows = case_rows(plan, records, case)
    rep = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "task": TASK,
        "mode": "APPLY" if args.apply else "dry run", "offers_read": offers_read, "only": args.only,
        "limited_to_groups": plan.get("limited_to_groups"), "ms_error": ms_error,
        "counts": summarise(plan, records),
        "not_fillable_types": sorted({f"type {d['type_id']}: {ATTR_LABEL[d['attr']]} ({d['reason']})"
                                      for d in plan["not_fillable"]}),
        "case": {"offer_id": case, "group": group, "rows": rows}, "plan": plan,
    }
    if args.apply and items:
        res = submit(call, items, log=_log)
        rep["apply"] = {"submitted": res["submitted"], "failed": res["failed"], "waiting": res["waiting"]}
    out = Path(args.out_dir)
    (out / REPORT_JSON).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    text = render_text(rep)
    (out / REPORT_TXT).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
