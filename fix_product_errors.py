"""
Daily check-and-fix for offers Ozon shows as not for sale ("Не продаётся") because of
card errors (owner decision 2026-12-01, Dev Manager #190).

Per error code (only ERROR_LEVEL_ERROR entries count):

  ML_INCORRECT_VOLUME_WEIGHT              re-import with a per-type package: realistic folded-garment
                                          weight (upload_to_ozon.TYPE_DIMS) x 0.7, realistic size.
                                          A type without a rule is reported, never guessed.
  SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT   archive, only when every duplicate Ozon names is in OUR
                                          account and at least one of them is for sale / ready.
  DESCRIPTION_DECLINE                     remove the #hashtags from the description (4191).
  BR_hashtags_symbols_validation          remove the hashtags (23171).
  BR_hashtag_brand                        remove the hashtags (23171).
  error_attribute_values_out_of_range     archive (for now).
  no error, stuck                         (not for sale, no error, created > 7 days ago, status unchanged
                                          > 3 days) re-import with a small description change; still
                                          stuck 3 days later -> archive.

Anything else is listed in the report for the owner. A code fixed twice that comes back is not
fixed a third time (reported as needs_owner). A fixed offer is left alone for 2 days while Ozon
re-moderates. Archive refused because Ozon's warehouse (FBO) still holds units -> the offer goes
to archive_pending.txt (archive_pending.py archives it once sold).

Dry run by default (writes product_errors_report.json, changes nothing on Ozon); --apply pushes.
State: product_error_fixes.json. Log: product_error_fixes_log.jsonl. History line per run:
product_error_fixes_history.jsonl. Restore an archived offer with /v1/product/unarchive.
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from ozon_client import call

ATTR_ANNOTATION = 4191
ATTR_HASHTAGS = 23171
OUR_ACCOUNT = "848091"
WEIGHT_FACTOR = 0.7
FOR_SALE = ("Продаётся", "Продается", "Готов к продаже")

C_WEIGHT = "ML_INCORRECT_VOLUME_WEIGHT"
C_SPU = "SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT"
C_DESC = "DESCRIPTION_DECLINE"
C_TAG_SYMBOLS = "BR_hashtags_symbols_validation"
C_TAG_BRAND = "BR_hashtag_brand"
C_RANGE = "error_attribute_values_out_of_range"
STUCK = "stuck_no_error"
ARCHIVE_CODES = (C_SPU, C_RANGE)
FIX_CODES = (C_WEIGHT, C_DESC, C_TAG_SYMBOLS, C_TAG_BRAND)

MAX_FIX_ATTEMPTS = 2
SETTLE_DAYS = 2           # leave a re-imported offer alone while Ozon re-moderates
STUCK_MIN_AGE_DAYS = 7    # never touch today's new uploads
STUCK_IDLE_DAYS = 3
STUCK_ARCHIVE_AFTER_DAYS = 3

STATE = Path("product_error_fixes.json")
LOG = Path("product_error_fixes_log.jsonl")
HISTORY = Path("product_error_fixes_history.jsonl")
REPORT = Path("product_errors_report.json")
PENDING = Path("archive_pending.txt")
BATCH = 100


# ---------- pure helpers (no API) ----------

def now():
    return datetime.now(timezone.utc)


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def days_since(s, ref=None):
    t = parse_ts(s)
    return None if t is None else ((ref or now()) - t).total_seconds() / 86400


def not_for_sale(info):
    return (info.get("statuses") or {}).get("status_name", "").startswith("Не прода") and not info.get("is_archived")


def error_codes(info):
    return sorted({e.get("code") for e in info.get("errors") or [] if e.get("level") == "ERROR_LEVEL_ERROR"})


def spu_duplicates(info):
    """[(offer_id, account)] Ozon names in the SPU error's Duplicates param."""
    out = []
    for e in info.get("errors") or []:
        if e.get("code") != C_SPU:
            continue
        for p in (e.get("texts") or {}).get("params") or []:
            if p.get("name") == "Duplicates":
                for part in p.get("value", "").split(","):
                    oid, _, acc = part.strip().rpartition(" - ")
                    if oid:
                        out.append((oid.strip(), acc.strip()))
    return out


def is_stuck(info, ref=None):
    st = info.get("statuses") or {}
    # "Убран из продажи" (status price_sent) = taken off sale on purpose, not an Ozon processing problem
    if st.get("status") == "price_sent" or st.get("status_description") == "Убран из продажи":
        return False
    age, idle = days_since(info.get("created_at"), ref), days_since(st.get("status_updated_at"), ref)
    return (not error_codes(info) and age is not None and age > STUCK_MIN_AGE_DAYS
            and (idle is None or idle > STUCK_IDLE_DAYS))


_HASHTAG_RE = re.compile(r"#[^\s#]+")


def strip_hashtags(text):
    """Description without #hashtag tokens (any characters up to whitespace)."""
    out = _HASHTAG_RE.sub("", text or "")
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" *\n *", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


_PACK_RE = re.compile(r"(?:из|набор|комплект|упаковк[аеи]?)\s*(\d{1,2})\b|\b(\d{1,2})\s*(?:шт|пар[аы]?)\b|^\D*?\b(\d{1,2})\s+\w+",
                      re.IGNORECASE)


def pack_count_ru(name):
    """Items in a multi-pack from the Russian name ("Комплект из 5 трусов", "5 хлопковых трусов в
    упаковке", "2 пары"); 1 when the name gives no count."""
    lower = (name or "").lower()
    if not any(w in lower for w in ("комплект", "набор", "упаковк", " шт", "пар")) and not re.search(r"\bиз \d", lower):
        return 1
    m = _PACK_RE.search(lower)
    if not m:
        return 1
    n = int(next(g for g in m.groups() if g))
    return n if 1 < n <= 20 else 1


def package_for(type_id, name, type_dims):
    """{"weight" g, "depth"/"width"/"height" mm} or None when the type has no rule.
    Realistic folded-garment estimate x WEIGHT_FACTOR (owner rule 2026-12-01)."""
    base = type_dims.get(type_id)
    if not base:
        return None
    n = pack_count_ru(name)
    real_weight = base["weight"] * n
    return {"weight": max(1, round(real_weight * WEIGHT_FACTOR)),
            "depth": (base["depth"] + 2 * (n - 1)) * 10, "width": base["width"] * 10, "height": base["height"] * 10}


def nudge_description(text, brand_name):
    """A small, true change so Ozon re-processes the card: add or drop a closing brand line."""
    line = f"Бренд: {brand_name}."
    text = text or ""
    if text.rstrip().endswith(line):
        return text.rstrip()[: -len(line)].rstrip()
    return (text.rstrip() + "\n\n" + line).strip()


def attr_value(record, aid):
    for a in record.get("attributes", []):
        if a["id"] == aid:
            return " ".join(str(v.get("value", "")) for v in a.get("values", []))
    return None


def build_item(record, price_info, *, package=None, description=None, drop_hashtags=False):
    """/v3/product/import item rebuilt from the live record with only the given changes."""
    attributes = []
    for a in record.get("attributes", []):
        if a["id"] == ATTR_HASHTAGS and drop_hashtags:
            continue
        if a["id"] == ATTR_ANNOTATION and description is not None:
            attributes.append({"id": ATTR_ANNOTATION, "complex_id": 0, "values": [{"value": description}]})
            continue
        attributes.append(a)
    item = {
        "offer_id": record["offer_id"], "name": record["name"],
        "description_category_id": record["description_category_id"], "type_id": record["type_id"],
        "attributes": attributes,
        "price": price_info["price"], "currency_code": price_info["currency_code"], "vat": price_info["vat"],
        "images": record.get("images", []), "primary_image": record.get("primary_image"),
        "weight": record.get("weight"), "weight_unit": record.get("weight_unit"),
        "depth": record.get("depth"), "width": record.get("width"), "height": record.get("height"),
        "dimension_unit": record.get("dimension_unit"),
    }
    for k in ("complex_attributes", "images360", "color_image", "barcode"):
        if record.get(k):
            item[k] = record[k]
    if package:
        item.update(weight=package["weight"], weight_unit="g", depth=package["depth"], width=package["width"],
                    height=package["height"], dimension_unit="mm")
    return item


def plan(infos, twins, state, type_dims, ref=None):
    """Decide per offer. infos: not-for-sale info records; twins: offer_id -> info for SPU duplicates.
    -> list of {"offer_id", "action": archive|fix|nudge|skip|report, "codes", "reason", ...}."""
    ref = ref or now()
    out = []
    for info in infos:
        oid, codes = info["offer_id"], error_codes(info)
        st = state.get(oid, {})
        d = {"offer_id": oid, "product_id": info["id"], "codes": codes, "name": info.get("name", ""),
             "type_id": info.get("type_id"), "status": (info.get("statuses") or {}).get("status")}
        last = days_since(st.get("last_fix_at"), ref)

        if C_SPU in codes:
            dups = spu_duplicates(info)
            foreign = [o for o, acc in dups if acc != OUR_ACCOUNT]
            live = [o for o, acc in dups if acc == OUR_ACCOUNT and twins.get(o) and not twins[o].get("is_archived")
                    and (twins[o].get("statuses") or {}).get("status_name") in FOR_SALE]
            if not dups or foreign or not live:
                why = ("duplicate in another seller's account: " + ", ".join(foreign)) if foreign else \
                      ("no duplicate of ours is for sale" if dups else "no duplicate named")
                out.append({**d, "action": "report", "reason": f"{C_SPU}: {why} - kept for the owner"})
            else:
                out.append({**d, "action": "archive", "reason": f"{C_SPU}: duplicate of live {', '.join(live)}"})
            continue
        if C_RANGE in codes:
            out.append({**d, "action": "archive", "reason": f"{C_RANGE}: archived for now (owner 2026-12-01)"})
            continue

        fixable = [c for c in codes if c in FIX_CODES]
        other = [c for c in codes if c not in FIX_CODES]
        if fixable:
            if last is not None and last < SETTLE_DAYS:
                out.append({**d, "action": "skip", "reason": f"fixed {last:.1f} days ago, waiting for Ozon"})
                continue
            spent = [c for c in fixable if st.get("attempts", {}).get(c, 0) >= MAX_FIX_ATTEMPTS]
            if spent:
                out.append({**d, "action": "report", "reason": f"needs_owner: {', '.join(spent)} still there after "
                                                              f"{MAX_FIX_ATTEMPTS} fixes"})
                continue
            if C_WEIGHT in fixable:
                pkg = package_for(info.get("type_id"), info.get("name"), type_dims)
                if not pkg:
                    out.append({**d, "action": "report", "reason": f"{C_WEIGHT}: no package rule for type "
                                                                  f"{info.get('type_id')}"})
                    continue
                d["package"] = pkg
            out.append({**d, "action": "fix", "fix_codes": fixable,
                        "reason": "fix " + ", ".join(fixable) + (f" (also: {', '.join(other)})" if other else "")})
            continue
        if codes:
            out.append({**d, "action": "report", "reason": "no automatic fix for " + ", ".join(codes)})
            continue

        if not is_stuck(info, ref):
            continue  # recent upload or status just changed: give Ozon time
        nudged = days_since(st.get("nudged_at"), ref)
        if nudged is None:
            out.append({**d, "action": "nudge", "reason": f"{STUCK}: re-import with a small description change"})
        elif nudged >= STUCK_ARCHIVE_AFTER_DAYS:
            out.append({**d, "action": "archive", "reason": f"{STUCK}: still not for sale {nudged:.0f} days after "
                                                           f"the description change"})
        else:
            out.append({**d, "action": "skip", "reason": f"{STUCK}: changed {nudged:.1f} days ago, waiting"})
    return out


# ---------- Ozon I/O ----------

def all_product_ids():
    ids, last = [], ""
    while True:
        r = call("/v3/product/list", {"filter": {"visibility": "ALL"}, "last_id": last, "limit": 1000})["result"]
        ids += [i["product_id"] for i in r["items"] if not i.get("archived")]
        last = r.get("last_id")
        if not r["items"] or not last:
            return ids


def info_list(key, values):
    out = []
    values = list(values)
    for i in range(0, len(values), 1000):
        out += call("/v3/product/info/list", {key: values[i:i + 1000]}).get("items", [])
    return out


def attributes_by_product(pids):
    out = {}
    pids = list(pids)
    for i in range(0, len(pids), 1000):
        last = ""
        while True:
            r = call("/v4/product/info/attributes",
                     {"filter": {"product_id": pids[i:i + 1000], "visibility": "ALL"}, "limit": 1000, "last_id": last})
            for a in r.get("result", []):
                out[a["id"]] = a
            last = r.get("last_id")
            if not last or not r.get("result"):
                break
    return out


def log(entry):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now().isoformat(timespec="seconds"), **entry}, ensure_ascii=False) + "\n")


def brand_name(oid):
    from catalog_status import brand
    return {"M&S": "Marks & Spencer", "H&M": "H&M"}.get(brand(oid))


def build_items(decisions, records, prices):
    """-> (items to import [(decision, item)], problems [(offer_id, reason)])."""
    items, problems = [], []
    for d in decisions:
        rec, price = records.get(d["product_id"]), prices.get(d["offer_id"])
        if not rec or not price or not price.get("currency_code") or not float(price.get("price") or 0):
            problems.append((d["offer_id"], "live record or price missing"))
            continue
        desc = attr_value(rec, ATTR_ANNOTATION)
        kw = {}
        if d["action"] == "nudge":
            b = brand_name(d["offer_id"])
            if not b or desc is None:
                problems.append((d["offer_id"], "no brand or description to change"))
                continue
            kw["description"] = nudge_description(desc, b)
        else:
            fc = d["fix_codes"]
            if C_WEIGHT in fc:
                kw["package"] = d["package"]
            if C_DESC in fc:
                new = strip_hashtags(desc)
                if not new:
                    problems.append((d["offer_id"], "description is only hashtags"))
                    continue
                kw["description"] = new
            if C_TAG_SYMBOLS in fc or C_TAG_BRAND in fc:
                kw["drop_hashtags"] = True
        d["before"] = {"weight": rec.get("weight"), "size": f"{rec.get('depth')}x{rec.get('width')}x{rec.get('height')} "
                                                             f"{rec.get('dimension_unit')}",
                       "hashtags": attr_value(rec, ATTR_HASHTAGS), "description_tail": (desc or "")[-160:]}
        item = build_item(rec, price, **kw)
        d["after"] = {"weight": item["weight"], "size": f"{item['depth']}x{item['width']}x{item['height']} "
                                                        f"{item['dimension_unit']}",
                      "hashtags": attr_value({"attributes": item["attributes"]}, ATTR_HASHTAGS),
                      "description_tail": (attr_value({"attributes": item["attributes"]}, ATTR_ANNOTATION) or "")[-160:]}
        items.append((d, item))
    return items, problems


def import_items(items):
    ok, failed = [], []
    for i in range(0, len(items), BATCH):
        batch = items[i:i + BATCH]
        oids = [d["offer_id"] for d, _ in batch]
        try:
            task_id = call("/v3/product/import", {"items": [it for _, it in batch]}).get("result", {}).get("task_id")
            log({"action": "import_submitted", "task_id": task_id, "offer_ids": oids})
            ok += [(d, task_id) for d, _ in batch]
        except Exception as e:  # one bad batch must not stop the rest
            log({"action": "import_failed", "error": str(e)[:500], "offer_ids": oids})
            failed += oids
        time.sleep(1)
    return ok, failed


def archive(decisions):
    """-> (archived, fbo_pending, failed) offer_id lists."""
    from archive_helpers import archive_offer_ids_individually
    reasons = {d["offer_id"]: d["reason"] for d in decisions}
    ok, fbo, other = archive_offer_ids_individually(list(reasons), str(LOG))
    if fbo:
        have = PENDING.read_text(encoding="utf-8").splitlines() if PENDING.exists() else []
        known = {l.split("\t", 1)[0] for l in have}
        with PENDING.open("a", encoding="utf-8") as f:
            for oid in fbo:
                if oid not in known:
                    f.write(f"{oid}\t{reasons[oid]}; units in Ozon warehouse (FBO) - archive once sold "
                            f"({now().date()})\n")
    log({"action": "archive_done", "archived": ok, "fbo_pending": fbo, "failed": [o for o, _ in other]})
    return ok, fbo, [o for o, _ in other]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="push fixes and archive on Ozon (default: dry run)")
    ap.add_argument("--only", action="append", default=[], metavar="OFFER_ID",
                    help="limit to these offer_ids (repeatable), e.g. for a pilot")
    ap.add_argument("--codes", default="", help="comma list of actions/codes to act on (default: all), e.g. "
                                                 f"{C_WEIGHT},{STUCK}")
    args = ap.parse_args(argv)

    from upload_to_ozon import TYPE_DIMS
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    print("Reading every live product from Ozon...")
    pids = all_product_ids()
    infos = [i for i in info_list("product_id", pids) if not_for_sale(i)]
    if args.only:
        infos = [i for i in infos if i["offer_id"] in set(args.only)]
    twin_ids = {o for i in infos for o, acc in spu_duplicates(i) if acc == OUR_ACCOUNT}
    twins = {t["offer_id"]: t for t in info_list("offer_id", twin_ids)} if twin_ids else {}
    decisions = plan(infos, twins, state, TYPE_DIMS)
    if args.codes:
        want = set(args.codes.split(","))
        decisions = [d for d in decisions if want & (set(d["codes"]) | ({STUCK} if not d["codes"] else set()))]

    to_archive = [d for d in decisions if d["action"] == "archive"]
    to_import = [d for d in decisions if d["action"] in ("fix", "nudge")]
    records = attributes_by_product(d["product_id"] for d in to_import) if to_import else {}
    from content_media import fetch_prices
    prices = fetch_prices(d["offer_id"] for d in to_import) if to_import else {}
    items, problems = build_items(to_import, records, prices)
    # A stuck offer Ozon never priced can't be re-imported: nothing will change, so archive it now.
    unpriced = {oid for oid, why in problems if why == "live record or price missing"}
    for d in to_import:
        if d["action"] == "nudge" and d["offer_id"] in unpriced:
            d.update(action="archive", reason=f"{STUCK}: no price on Ozon, can't be re-imported")
            to_archive.append(d)
    problems = [(o, w) for o, w in problems if o not in {d["offer_id"] for d in to_archive}]

    counts = {}
    for d in decisions:
        key = f"{d['action']}:" + (",".join(d["codes"]) or STUCK)
        counts[key] = counts.get(key, 0) + 1
    print(f"\n{len(infos)} offer(s) not for sale. Plan:")
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {v:5}  {k}")
    for oid, why in problems:
        print(f"  ! {oid}: {why}")
    REPORT.write_text(json.dumps({"at": now().isoformat(timespec="seconds"), "apply": args.apply, "counts": counts,
                                  "decisions": decisions, "problems": problems}, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    print(f"Report: {REPORT}")

    result = {"at": now().isoformat(timespec="seconds"), "apply": args.apply, "not_for_sale": len(infos),
              "counts": counts, "build_problems": len(problems)}
    if args.apply:
        archived, fbo, arch_failed = archive(to_archive) if to_archive else ([], [], [])
        imported, imp_failed = import_items(items) if items else ([], [])
        stamp = now().isoformat(timespec="seconds")
        for d, task_id in imported:
            st = state.setdefault(d["offer_id"], {})
            if d["action"] == "nudge":
                st["nudged_at"] = stamp
            else:
                st["last_fix_at"] = stamp
                for c in d["fix_codes"]:
                    st.setdefault("attempts", {})[c] = st.get("attempts", {}).get(c, 0) + 1
            st["last_task_id"] = task_id
        for oid in archived:
            state.pop(oid, None)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(STATE)
        result.update(archived=len(archived), archive_fbo_pending=len(fbo), archive_failed=len(arch_failed),
                      imported=len(imported), import_failed=len(imp_failed))
        print(f"\nArchived {len(archived)}, waiting for FBO units {len(fbo)}, archive failed {len(arch_failed)}; "
              f"re-imported {len(imported)}, import failed {len(imp_failed)}.")
    with HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 1 if args.apply and (result.get("archive_failed") or result.get("import_failed")) else 0


if __name__ == "__main__":
    sys.exit(main())
