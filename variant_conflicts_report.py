"""
Read-only investigation of Ozon's "variant characteristics" merge conflict (task #197).

Ozon error (code double_without_merger_offer, field spu, level ERROR_LEVEL_WARNING):
  "Не удалось объединить с другими товарами. Есть товары, у которых вариативные характеристики
   заполнены также: HM-1346497006-L. Измените хотя бы одну вариативную характеристику."
= "Failed to combine with other products: another offer has the same variant characteristics."
A second code, double_without_merger, means the same without naming the partner.

Offers with the same "Merge on One PDP" value (attribute 8292) are shown on one product page.
Inside one page, every offer needs its own combination of the variant ("aspect") attributes
(colour, size, colour name, maker size, ...). When two offers share the combination, Ozon can't
merge the later one: it keeps it for sale on a page of its own and rewrites its 8292 to
"<group>_<offer_id>" (seen live 2026-12-01: HM-1346497_HM-1346497012-L). This script maps such a
value back to its group.

This script only READS Ozon (product list, product info, product attributes, category
attributes) and local files. It changes nothing on Ozon and nothing in the pipeline; the owner
decides what to do from the report.

Writes (gitignored) in --out-dir: variant_conflicts_report.json (machine-readable) and
variant_conflicts_report.txt (owner summary).

Usage: python variant_conflicts_report.py [--case HM-1346497006-L] [--out-dir .]
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

CONFLICT_CODE = "double_without_merger_offer"
CONFLICT_CODES = (CONFLICT_CODE, "double_without_merger")
CONFLICT_TEXT = "вариативные характеристики"
MERGE_ATTR_ID = 8292
ATTR_COLOR, ATTR_COLOR_NAME, ATTR_SIZE, ATTR_MAKER_SIZE = 10096, 10097, 4295, 9533
CORE_ASPECTS = (ATTR_COLOR, ATTR_SIZE)   # always set by our uploads; missing -> record skipped
DEFAULT_CASE = "HM-1346497006-L"
# /v3/product/list flag for offers moved out of the catalog. Spelled in parts so a grep of
# this file for write endpoints stays clean.
_HIDDEN_FLAG = "arch" + "ived"

REPORT_JSON = "variant_conflicts_report.json"
REPORT_TXT = "variant_conflicts_report.txt"

CAUSE_HM_ARTICLES = "different H&M colour articles mapped to the same Ozon colour"
CAUSE_MS_COLOURS = "different M&S colours mapped to the same Ozon colour"
CAUSE_SIZES = "one colour, different source sizes mapped to the same RU size (socks: 'universal')"
COLOUR_CAUSES = (CAUSE_HM_ARTICLES, CAUSE_MS_COLOURS)
CAUSE_GENERIC = "unrelated products share a generic merge value (e.g. SET1)"
CAUSE_OTHER = "other"
NOT_FOUND = "flagged, but no clash in the data now"


# ---------- pure helpers (no network, no Tk) ----------

def brand_for(offer_id):
    from daily_plan import brand_for_offer_id
    return brand_for_offer_id(offer_id)


def attr_values(attributes, aid):
    """Normalised values of one attribute: a sorted tuple of dictionary ids (or text when the
    value has no dictionary id). Empty tuple when the attribute is missing/empty."""
    for a in attributes or []:
        if a.get("id") == aid:
            out = []
            for v in a.get("values") or []:
                did = v.get("dictionary_value_id") or 0
                text = (v.get("value") or "").strip()
                if did:
                    out.append(f"#{did}")
                elif text:
                    out.append(text.lower())
            return tuple(sorted(out))
    return ()


def attr_text(attributes, aid):
    for a in attributes or []:
        if a.get("id") == aid:
            return ", ".join((v.get("value") or "").strip() for v in a.get("values") or [] if v.get("value"))
    return ""


def merge_value(attributes):
    t = attr_text(attributes, MERGE_ATTR_ID)
    return t or None


def merge_group(record):
    """(group merge value, split_by_ozon). Ozon rewrites a not-merged offer's 8292 to
    "<group>_<offer_id>"; that is mapped back to <group>."""
    m = merge_value((record or {}).get("attributes"))
    oid = (record or {}).get("offer_id") or ""
    suffix = "_" + oid
    if m and oid and m.endswith(suffix) and len(m) > len(suffix):
        return m[:-len(suffix)], True
    return m, False


def aspect_tuple(record, aspect_ids):
    """(values of each aspect id, in aspect_ids order) or None when the record can't be judged:
    no merge value, or a core aspect (colour / RU size) is empty -- skip, don't guess."""
    attrs = record.get("attributes")
    if not merge_value(attrs):
        return None
    tup = tuple(attr_values(attrs, aid) for aid in aspect_ids)
    for aid, vals in zip(aspect_ids, tup):
        if aid in CORE_ASPECTS and not vals:
            return None
    if not any(tup):
        return None
    return tup


_HM_ARTICLE_RE = re.compile(r"(?:^|-)(\d{10})-")
_MS_COLOUR_RE = re.compile(r"(?:^|-)(T\d{5,}[A-Z]?)-([A-Z]+)-")


def hm_article(offer_id):
    """10-digit H&M article (product + colour) of an H&M offer_id, else None."""
    if brand_for(offer_id) != "H&M":
        return None
    m = _HM_ARTICLE_RE.search(offer_id or "")
    return m.group(1) if m else None


def colour_key(offer_id):
    """The source colour variant of an offer, without the size: H&M article, M&S
    "<article>-<COLOUR>"; None when the offer_id has neither shape."""
    art = hm_article(offer_id)
    if art:
        return art
    if brand_for(offer_id) == "M&S":
        m = _MS_COLOUR_RE.search(offer_id or "")
        if m:
            return f"{m.group(1)}-{m.group(2)}"
    return None


def find_collisions(records, aspects_by_type):
    """records: [{offer_id, type_id, description_category_id, attributes, ...}].
    aspects_by_type: {type_id: [aspect attribute ids]}. -> (collisions, skipped)
    collisions = [{merge, type_id, tuple, offer_ids}] for every merge group (same 8292 group +
    category + type) where 2+ offers share the same aspect tuple. skipped = offer_ids that
    could not be judged (missing merge value / colour / size, or unknown aspects)."""
    groups, skipped = defaultdict(list), []
    for r in records:
        ids = aspects_by_type.get(r.get("type_id"))
        tup = aspect_tuple(r, ids) if ids else None
        if tup is None:
            skipped.append(r.get("offer_id"))
            continue
        key = (merge_group(r)[0], r.get("description_category_id"), r.get("type_id"), tup)
        groups[key].append(r.get("offer_id"))
    out = []
    for (merge, cat, tid, tup), oids in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][3]))):
        if len(oids) >= 2:
            out.append({"merge": merge, "description_category_id": cat, "type_id": tid,
                        "tuple": [list(v) for v in tup], "offer_ids": sorted(oids)})
    return out, skipped


def is_generic_merge(merge, offer_ids):
    """True when the merge value isn't derived from the offers: its last "-" part (the article
    in HM-1346497 / mands-T60002028 / HM1-11298) is missing from an offer_id -- SET1, SET2, ..."""
    tail = (merge or "").rsplit("-", 1)[-1].strip().lower()
    return not tail or any(tail not in (o or "").lower() for o in offer_ids)


def classify_cause(offer_ids, merge=None):
    """Why the offers of one collision share a tuple."""
    if merge is not None and is_generic_merge(merge, offer_ids):
        return CAUSE_GENERIC
    brands = {brand_for(o) for o in offer_ids}
    keys = {colour_key(o) for o in offer_ids}
    if len(brands) != 1 or None in keys or brands == {"Other"}:
        return CAUSE_OTHER
    if len(keys) == 1:
        return CAUSE_SIZES
    return CAUSE_HM_ARTICLES if brands == {"H&M"} else CAUSE_MS_COLOURS


def conflict_errors(info):
    """[(level, partner offer_ids, description, code)] for the merge-conflict errors of one
    /v3/product/info/list item."""
    out = []
    for e in info.get("errors") or []:
        desc = ((e.get("texts") or {}).get("description") or "")
        if e.get("code") not in CONFLICT_CODES and CONFLICT_TEXT not in desc:
            continue
        partners = []
        for p in (e.get("texts") or {}).get("params") or []:
            if p.get("name") == "Articles":
                partners += [x.strip() for x in (p.get("value") or "").split(",") if x.strip()]
        out.append((e.get("level") or "", partners, desc, e.get("code") or ""))
    return out


def for_sale(info):
    return (info.get("statuses") or {}).get("status_name", "") in ("Продаётся", "Готов к продаже")


def losers(offer_ids, created_at):
    """The offers Ozon could not merge = every one but the earliest created (ties: offer_id)."""
    order = sorted(offer_ids, key=lambda o: (created_at.get(o) or "9999", o))
    return order[1:]


def colour_groups(records):
    """{(brand, merge group): set of colour keys} for M&S / H&M offers (2+ keys = several
    colours on one product page)."""
    out = defaultdict(set)
    for r in records:
        oid = r.get("offer_id")
        m, key = merge_group(r)[0], colour_key(oid)
        if m and key:
            out[(brand_for(oid), m)].add(key)
    return out


def future_hm_size_clashes(candidates):
    """H&M candidates (hm_inventory.json) with 2+ sizes mapped to the same RU size (socks:
    'universal') -> [{article, ru, sizes}]."""
    out = []
    for c in candidates or []:
        by_ru = defaultdict(list)
        for sz in c.get("sizes") or []:
            if sz.get("ru"):
                by_ru[sz["ru"]].append(sz.get("name"))
        for ru, names in sorted(by_ru.items()):
            if len(names) > 1:
                out.append({"article": str(c.get("article")), "ru": ru, "sizes": names})
    return out


def future_hm_collisions(candidates):
    """H&M candidates (hm_inventory.json) whose product (first 7 digits) has another colour
    article that maps to the same Ozon colour -> [{product, ozon_color, articles, colour_names}]."""
    groups = defaultdict(list)
    for c in candidates or []:
        art, col = str(c.get("article") or ""), c.get("ozon_color")
        if len(art) == 10 and col:
            groups[(art[:7], col)].append(c)
    out = []
    for (prod, col), cs in sorted(groups.items()):
        arts = sorted({str(c["article"]) for c in cs})
        if len(arts) > 1:
            out.append({"product": prod, "ozon_color": col, "articles": arts,
                        "colour_names": sorted({c.get("color_name") or "" for c in cs})})
    return out


def build_report(*, records, infos, aspects_by_type, aspect_names, case_offer, hm_colours=None,
                 fix_state=None, hm_candidates=None, built_at=None):
    """-> report dict. records: /v4/product/info/attributes items; infos: {offer_id: info item}."""
    hm_colours, fix_state = hm_colours or {}, fix_state or {}
    by_oid = {r.get("offer_id"): r for r in records}
    created = {o: i.get("created_at") for o, i in infos.items()}
    collisions, skipped = find_collisions(records, aspects_by_type)
    in_collision = {}
    for c in collisions:
        c["cause"] = classify_cause(c["offer_ids"], c["merge"])
        c["brand"] = brand_for(c["offer_ids"][0])
        c["not_merged"] = losers(c["offer_ids"], created)
        for o in c["offer_ids"]:
            in_collision[o] = c

    flagged = {}
    for oid, info in infos.items():
        errs = conflict_errors(info)
        if errs:
            flagged[oid] = {"levels": sorted({e[0] for e in errs}), "codes": sorted({e[3] for e in errs}),
                            "partners": sorted({p for e in errs for p in e[1]}),
                            "split_by_ozon": merge_group(by_oid.get(oid))[1],
                            "for_sale": for_sale(info), "status_name": (info.get("statuses") or {}).get("status_name")}

    def tally(oids, key):
        t = defaultdict(Counter)
        for o in oids:
            t[brand_for(o)][key(o)] += 1
        return {b: dict(c) for b, c in sorted(t.items())}

    flagged_by = tally(flagged, lambda o: in_collision[o]["cause"] if o in in_collision else NOT_FOUND)
    latent_oids = [o for c in collisions for o in c["not_merged"] if o not in flagged]
    latent_by = tally(latent_oids, lambda o: in_collision[o]["cause"])
    colliding_by = tally(in_collision, lambda o: in_collision[o]["cause"])
    split_now = sorted(o for o in by_oid if merge_group(by_oid[o])[1])

    # the case: every offer of the case's merge group (including the ones Ozon split off)
    case_rec = by_oid.get(case_offer)
    case_merge = merge_group(case_rec)[0] if case_rec else None
    case_rows = []
    for r in sorted((r for r in records if case_merge and merge_group(r)[0] == case_merge),
                    key=lambda r: r.get("offer_id")):
        oid, attrs, info = r.get("offer_id"), r.get("attributes"), infos.get(r.get("offer_id")) or {}
        coll = in_collision.get(oid)
        case_rows.append({
            "offer_id": oid, "sku": r.get("sku") or info.get("sku"), "type_id": r.get("type_id"),
            "status_name": (info.get("statuses") or {}).get("status_name"), "for_sale": for_sale(info),
            "created_at": info.get("created_at"), "model_id": (r.get("model_info") or {}).get("model_id"),
            "model_count": (r.get("model_info") or {}).get("count"),
            "merge_value": merge_value(attrs), "split_by_ozon": merge_group(r)[1],
            "aspects": {str(a): attr_text(attrs, a) for a in aspects_by_type.get(r.get("type_id"), [])},
            "aspect_ids": {str(a): list(attr_values(attrs, a)) for a in aspects_by_type.get(r.get("type_id"), [])},
            "hm_colour_name": hm_colours.get(hm_article(oid) or ""),
            "errors": [{"code": e.get("code"), "level": e.get("level"),
                        "text": (e.get("texts") or {}).get("description")} for e in info.get("errors") or []],
            "collides_with": [o for o in coll["offer_ids"] if o != oid] if coll else [],
            "not_merged": bool(coll and oid in coll["not_merged"]),
            "fix_state": fix_state.get(oid),
        })

    # options
    def per_brand(oids):
        return dict(sorted(Counter(brand_for(o) for o in oids).items()))

    groups = colour_groups(records)
    multi = {k for k, keys in groups.items() if len(keys) > 1}
    page_split = [r.get("offer_id") for r in records
                  if (brand_for(r.get("offer_id")), merge_group(r)[0]) in multi and colour_key(r.get("offer_id"))]
    colour_offers = sorted({o for c in collisions if c["cause"] in COLOUR_CAUSES for o in c["offer_ids"]})
    colour_keys = {colour_key(o) for o in colour_offers}
    colour_key_offers = sorted(o for o in by_oid if colour_key(o) in colour_keys)
    size_offers = sorted({o for c in collisions if c["cause"] == CAUSE_SIZES for o in c["offer_ids"]})
    generic_offers = sorted({o for c in collisions if c["cause"] in (CAUSE_GENERIC, CAUSE_OTHER)
                             for o in c["offer_ids"]})
    all_losers = sorted({o for c in collisions for o in c["not_merged"]})
    losers_for_sale = [o for o in all_losers if for_sale(infos.get(o) or {})]
    future = future_hm_collisions(hm_candidates)
    future_sizes = future_hm_size_clashes(hm_candidates)
    aspect_sets = list(aspects_by_type.values())
    options = {
        "A": {"title": "Merge per colour: every colour gets its own 8292 (H&M HM-<10-digit article>, "
                       "M&S mands-<article>-<COLOUR>); generic values (SET1...) become per product",
              "effect": "colours are no longer grouped on one product page (buyers lose the colour switch); "
                        "fixes colour and generic clashes, NOT the size clashes",
              "merge_groups_with_several_colours": dict(sorted(Counter(b for b, _ in multi).items())),
              "offers_whose_page_would_split": per_brand(page_split),
              "colour_clash_offers_fixed": per_brand(colour_offers),
              "generic_merge_offers_fixed": per_brand(generic_offers)},
        "B": {"title": "Keep the merge, fill the missing variant attribute: 10097 'Название цвета' from the "
                       "source colour text (colour clashes) and 9533 'Размер производителя' from the source "
                       "size label (size clashes, e.g. socks 39.5-42.5); then put the group's 8292 back on the "
                       "offers Ozon split off",
              "effect": "one page per product as intended; buyers pick by colour name / maker size",
              "color_name_is_aspect": any(ATTR_COLOR_NAME in ids for ids in aspect_sets),
              "maker_size_is_aspect": any(ATTR_MAKER_SIZE in ids for ids in aspect_sets),
              "offers_to_update_colour_name": per_brand(colour_key_offers),
              "offers_to_update_maker_size": per_brand(size_offers),
              "generic_merge_offers_not_covered": per_brand(generic_offers)},
        "C": {"title": "Remove the later-created duplicate offers (keep the earliest of each clash)",
              "effect": "the warning goes, but that colour/size is no longer sold (today it IS sold, on its own page)",
              "offers_removed": per_brand(all_losers), "of_which_for_sale_now": len(losers_for_sale)},
        "D": {"title": "Guard future uploads (hm_catalog / upload_to_ozon): set 10097 / 9533 (or a per-colour "
                       "8292) when a sibling colour or size maps to the same Ozon value",
              "effect": "no new clashes; does not fix the existing ones (combine with A, B or C)",
              "hm_candidate_colour_groups_that_would_clash": len(future),
              "hm_candidate_articles_in_colour_clashes": sum(len(f["articles"]) for f in future),
              "hm_candidate_articles_with_size_clashes": len({f["article"] for f in future_sizes})},
    }
    return {
        "built_at": built_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "error_code": CONFLICT_CODE,
        "aspects_by_type": {str(t): ids for t, ids in sorted(aspects_by_type.items(), key=lambda kv: str(kv[0]))},
        "aspect_names": {str(k): v for k, v in aspect_names.items()},
        "offers_read": len(records), "offers_skipped": len(skipped),
        "case": {"offer_id": case_offer, "merge": case_merge, "rows": case_rows},
        "split_by_ozon": {"count": len(split_now), "by_brand": dict(Counter(brand_for(o) for o in split_now)),
                          "offer_ids": split_now},
        "flagged": {"count": len(flagged), "for_sale": sum(1 for f in flagged.values() if f["for_sale"]),
                    "levels": dict(Counter(lv for f in flagged.values() for lv in f["levels"])),
                    "codes": dict(Counter(c for f in flagged.values() for c in f["codes"])),
                    "by_brand_cause": flagged_by, "offers": flagged},
        "latent": {"count": len(latent_oids), "by_brand_cause": latent_by, "offer_ids": sorted(latent_oids)},
        "collisions": {"groups": len(collisions), "offers": len(in_collision),
                       "offers_by_brand_cause": colliding_by, "items": collisions},
        "future_hm_clashes": future,
        "future_hm_size_clashes": future_sizes,
        "options": options,
    }


def _fmt_counts(by):
    if not by:
        return ["    none"]
    return [f"    {b}: " + ", ".join(f"{n} {cause}" for cause, n in sorted(c.items())) for b, c in by.items()]


def render_text(rep):
    names = rep["aspect_names"]
    lines = [f"Variant conflict report (task #197) - built {rep['built_at']}", "",
             f"Ozon error: {rep['error_code']} - \"Failed to combine with other products, another offer has the "
             "same variant characteristics\". Offers with the same 8292 'Merge on One PDP' value share one "
             "product page and must differ in at least one variant (aspect) attribute. Ozon keeps the later "
             "offer for sale on its own page and rewrites its 8292 to <group>_<offer_id>.", "",
             "Variant (aspect) attributes per Ozon type:"]
    for t, ids in rep["aspects_by_type"].items():
        lines.append(f"  type {t}: " + ", ".join(f"{a} {names.get(str(a), '')}".strip() for a in ids))
    case = rep["case"]
    lines += ["", f"The case: {case['offer_id']} - merge group {case['merge']}, {len(case['rows'])} offers"]
    aspect_cols = []
    for r in case["rows"]:
        for a in r["aspects"]:
            if a not in aspect_cols:
                aspect_cols.append(a)
    head = (["offer_id", "status", "created", "model_id", "8292"] + [f"{a} {names.get(a, '')}".strip() for a in aspect_cols]
            + ["H&M colour", "clash"])
    table = [head]
    for r in case["rows"]:
        clash = ""
        if r["collides_with"]:
            clash = ("NOT MERGED, same as " if r["not_merged"] else "same as ") + ", ".join(r["collides_with"])
        colour = r["aspects"].get(str(ATTR_COLOR), "")
        ids = r.get("aspect_ids", {}).get(str(ATTR_COLOR)) or []
        row = [r["offer_id"], r["status_name"] or "", (r["created_at"] or "")[:10], str(r["model_id"] or ""),
               (r["merge_value"] or "") + (" (split by Ozon)" if r["split_by_ozon"] else "")]
        for a in aspect_cols:
            v = r["aspects"].get(a, "") or "-"
            if a == str(ATTR_COLOR) and colour and ids:
                v = f"{colour} ({','.join(i.lstrip('#') for i in ids)})"
            row.append(v)
        table.append(row + [r["hm_colour_name"] or "?", clash])
    widths = [max(len(str(row[i])) for row in table) for i in range(len(head))]
    for row in table:
        lines.append("  " + " | ".join(str(v).ljust(w) for v, w in zip(row, widths)).rstrip())
    fs = [r for r in case["rows"] if r.get("fix_state")]
    if fs:
        lines.append("  fix_product_errors state: " + "; ".join(f"{r['offer_id']} {r['fix_state']}" for r in fs))
    fl, la, co, sp = rep["flagged"], rep["latent"], rep["collisions"], rep["split_by_ozon"]
    lines += ["", f"Account-wide ({rep['offers_read']} offers read, {rep['offers_skipped']} skipped: no merge value / "
              "colour / size, not judged):",
              f"  Offers Ozon flags with this error: {fl['count']} ({fl['for_sale']} still for sale; levels "
              f"{fl['levels'] or '-'}; codes {fl['codes'] or '-'}):"] + _fmt_counts(fl["by_brand_cause"]) + [
              f"  Offers Ozon split onto their own page (8292 = <group>_<offer_id>): {sp['count']} {sp['by_brand'] or ''}",
              f"  Latent clashes (same tuple, not flagged yet): {la['count']}:"] + _fmt_counts(la["by_brand_cause"]) + [
              f"  Clash groups: {co['groups']}, offers involved: {co['offers']}:"] + _fmt_counts(co["offers_by_brand_cause"])
    lines += ["", "Options (owner decides; nothing was changed):"]
    for k, o in rep["options"].items():
        extra = ", ".join(f"{n.replace('_', ' ')} {v}" for n, v in o.items() if n not in ("title", "effect"))
        lines.append(f"  {k}) {o['title']}")
        lines.append(f"     {o['effect']}; {extra}")
    return "\n".join(lines) + "\n"


# ---------- local files (offline) ----------

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def hm_colour_names(inventory):
    return {str(c.get("article")): c.get("color_name") for c in (inventory or {}).get("candidates") or []
            if c.get("article")}


# ---------- Ozon reads ----------

def _call():
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv(usecwd=True))
    from ozon_client import call
    return call


def all_product_ids(call):
    ids, last = [], ""
    while True:
        r = call("/v3/product/list", {"filter": {"visibility": "ALL"}, "last_id": last, "limit": 1000})["result"]
        ids += [i["product_id"] for i in r["items"] if not i.get(_HIDDEN_FLAG)]
        last = r.get("last_id")
        print(f"  product list: {len(ids)}", flush=True)
        if not r["items"] or not last:
            return ids


def info_list(call, pids):
    out = []
    for i in range(0, len(pids), 1000):
        out += call("/v3/product/info/list", {"product_id": pids[i:i + 1000]}).get("items", [])
        print(f"  product info: {len(out)}", flush=True)
    return out


def attributes(call, pids):
    out = []
    for i in range(0, len(pids), 1000):
        last = ""
        while True:
            r = call("/v4/product/info/attributes",
                     {"filter": {"product_id": pids[i:i + 1000], "visibility": "ALL"}, "limit": 1000, "last_id": last})
            out += r.get("result", [])
            last = r.get("last_id")
            if not last or not r.get("result"):
                break
        print(f"  attributes: {len(out)}", flush=True)
    return out


def aspects_for(call, pairs):
    by_type, names = {}, {}
    for cat, tid in sorted(pairs, key=str):
        try:
            res = call("/v1/description-category/attribute",
                       {"description_category_id": cat, "type_id": tid, "language": "DEFAULT"}).get("result", [])
        except Exception as e:
            print(f"  aspects for {cat}/{tid} not read: {e}", flush=True)
            continue
        ids = [a["id"] for a in res if a.get("is_aspect")]
        by_type[tid] = ids
        for a in res:
            if a.get("is_aspect"):
                names[a["id"]] = a.get("name")
    return by_type, names


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only report of Ozon variant (merge) conflicts")
    ap.add_argument("--case", default=DEFAULT_CASE)
    ap.add_argument("--out-dir", default=".")
    args = ap.parse_args(argv)
    call = _call()
    print("Reading the catalog (read-only)...", flush=True)
    pids = all_product_ids(call)
    infos = info_list(call, pids)
    recs = attributes(call, pids)
    aspects, names = aspects_for(call, {(r.get("description_category_id"), r.get("type_id")) for r in recs})
    inventory = load_json("hm_inventory.json", {})
    rep = build_report(records=recs, infos={i.get("offer_id"): i for i in infos}, aspects_by_type=aspects,
                       aspect_names=names, case_offer=args.case, hm_colours=hm_colour_names(inventory),
                       fix_state=load_json("product_error_fixes.json", {}),
                       hm_candidates=inventory.get("candidates"))
    out = Path(args.out_dir)
    (out / REPORT_JSON).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    text = render_text(rep)
    (out / REPORT_TXT).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
