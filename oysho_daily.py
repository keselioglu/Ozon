"""
Oysho nightly job (owner 2026-12-22: "Create tasks to start Oysho as our new brand. daily product add, stock update,
price management, campaigns all same ... make the system start loading new products tonight. Panties, pajamas,
slippers are urgent categories others are medium bras are never").

One run (task OzonSales_Oysho, 00:30, hidden; `run_oysho.bat`):
  1. Catalogue: every product of Oysho Turkey through the shop's own JSON API (oysho_site, headless Chrome, one
     request every 2-3.5 s, ~140 requests, ~8 min; a 403/429 stops the read) -> oysho_catalog.json.
  2. Stock: every created OYSH-<10-digit article>-<size> offer gets 2 when Oysho shows the size, else 0; an article
     no longer in the shop gets 0 only after a complete catalogue read, and no zeroing at all when it would zero more
     than STOCK_ZERO_MAX_SHARE of the live offers. Pushed with update_stocks.push_stock_updates_for (0/1/2 cap,
     $60 warehouse routing). A cost row per offer goes to oysho_price_history.jsonl (the price job's future input).
  3. New products: colours not on Ozon (oysho_catalog.is_on_ozon: live + archived, the old hand-added offers too),
     in a category the build maps, priority not "never", inside the price limits of new_product_rules.json.
     Priorities and the daily number in oysho_rules.json ({"daily_offers": 500, "priorities": {"Oysho/<label>":
     "urgent"|"medium"|"never"}}; defaults oysho_catalog.DEFAULT_PRIORITIES, other labels medium). Urgent categories
     first (taking turns), then medium ones taking turns, until the daily number of offers is built. Russian texts
     by Haiku (auto_translate, the brand words swapped, cached in oysho_translations.json), photos copied to our
     media host (Ozon's downloader is refused by static.oysho.net), then: wait for the Ozon day (03:05 local), read
     the daily_create quota, upload, wait for the import and the prices, push stock 2, and 15 min later push again
     what Ozon still refused ("not moderated").
History: oysho_history.jsonl (one line a run). Last line `Done. Oysho <date>: ...`.

    python oysho_daily.py                    dry run: reads Oysho, builds nothing on Ozon, prints the plan
    python oysho_daily.py --apply            the nightly run
    python oysho_daily.py --catalog FILE     use a saved catalogue instead of reading the shop
"""
import argparse
import json
import re
import sys
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
CATALOG_FILE = HERE / "oysho_catalog.json"
RULES_FILE = HERE / "oysho_rules.json"
TRANSLATIONS_FILE = HERE / "oysho_translations.json"
HISTORY_FILE = HERE / "oysho_history.jsonl"
PRICE_HISTORY_FILE = HERE / "oysho_price_history.jsonl"
SUBMITTED_FILE = HERE / "oysho_submitted.json"
PHOTO_DIR = HERE / "oysho_photos"
LOCK_FILE = HERE / "oysho.lock"

DEFAULT_DAILY_OFFERS = 500
STOCK_ZERO_MAX_SHARE = 0.30
MAX_PHOTOS = 8
TRANSLATE_WORKERS = 4
PHOTO_WORKERS = 4
REPUSH_AFTER_S = 15 * 60
BUILD_UNTIL_LOCAL = "06:00"     # nothing new is built after this (the 06:30 main upload keeps its time)
LEVELS = ("urgent", "medium", "never")

_t0 = time.monotonic()


def log(msg=""):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# --- rules ----------------------------------------------------------------------------------------------------

def load_rules(path=RULES_FILE):
    import oysho_catalog as oc
    out = {"daily_offers": DEFAULT_DAILY_OFFERS, "priorities": dict(oc.DEFAULT_PRIORITIES)}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data.get("daily_offers"), int) and data["daily_offers"] >= 0:
            out["daily_offers"] = data["daily_offers"]
        for k, v in (data.get("priorities") or {}).items():
            if v in LEVELS:
                out["priorities"][k] = v
    except (OSError, ValueError, AttributeError):
        pass
    return out


def level_of(label, rules):
    import oysho_catalog as oc
    return rules["priorities"].get(f"Oysho/{label}", oc.DEFAULT_LEVEL)


# --- 1. catalogue ---------------------------------------------------------------------------------------------

def wanted_categories(tree):
    """(category id, name) to read: every 'view all' node under "shop by product" (its sections when there is
    none) and the loungewear activity."""
    wanted = []
    for top in tree:
        key = top.get("key") or ""
        if key.startswith("VER_POR_PRODUCTO"):
            for c in top.get("subcategories") or []:
                subs = c.get("subcategories") or []
                va = [s for s in subs if any(k in (s.get("key") or "") for k in ("VERTODO", "VER_TODO", "VIEW_ALL"))]
                if va:
                    wanted.append((va[0]["id"], c.get("name")))
                else:
                    wanted.append((c["id"], c.get("name")))
                    wanted += [(s["id"], f"{c.get('name')}/{s.get('name')}") for s in subs
                               if "HIDDEN" not in (s.get("key") or "")]
        if key.startswith("VER_POR_ACTIVIDAD"):
            wanted += [(c["id"], "activity " + str(c.get("name"))) for c in top.get("subcategories") or []
                       if "LOUNGE" in (c.get("key") or "")]
    return wanted


def read_catalogue():
    """-> catalogue doc {read_at, complete, error, requests, categories, products}. Never raises."""
    import oysho_site as oy
    doc = {"read_at": datetime.now().isoformat(timespec="seconds"), "complete": False, "error": None,
           "requests": 0, "categories": {}, "products": {}}
    try:
        with oy.OyshoBrowser(log=log) as b:
            try:
                wanted = wanted_categories(b.category_tree())
                if not wanted:
                    raise oy.OyshoError("no category found in the shop's category tree")
                seen, failed = OrderedDict(), 0
                for cid, name in wanted:
                    try:
                        ids = b.category_product_ids(cid)
                    except oy.OyshoBlocked:
                        raise
                    except oy.OyshoError as e:
                        failed += 1
                        doc["categories"][str(cid)] = {"name": name, "error": str(e)[:200]}
                        continue
                    doc["categories"][str(cid)] = {"name": name, "ids": ids}
                    for i in ids:
                        seen.setdefault(i, cid)
                by_cat = defaultdict(list)
                for i, cid in seen.items():
                    by_cat[cid].append(i)
                for cid, ids in by_cat.items():
                    for e in b.products(cid, ids):
                        doc["products"][str(e.get("id"))] = e
                doc["complete"] = failed == 0 and len(doc["products"]) >= 0.9 * len(seen) and len(seen) > 500
                if failed:
                    doc["error"] = f"{failed} categor(ies) not read"
            finally:
                doc["requests"] = b.requests
    except Exception as e:
        doc["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    return doc


def save_catalogue(doc):
    tmp = CATALOG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CATALOG_FILE)


def colour_records(doc):
    """article -> record (the first one seen; one Oysho colour = one record)."""
    import oysho_site as oy
    out = {}
    for e in (doc.get("products") or {}).values():
        for r in oy.colour_records(e):
            if re.fullmatch(r"\d{10}", r.get("article") or ""):
                out.setdefault(r["article"], r)
    return out


# --- Ozon reads -----------------------------------------------------------------------------------------------

def ozon_info(offer_ids):
    """offer_id -> {sku, archived, stock, price} for offers Ozon knows (read-only)."""
    from ozon_client import call
    out = {}
    for i in range(0, len(offer_ids), 1000):
        for it in call("/v3/product/info/list", {"offer_id": offer_ids[i:i + 1000]}).get("items", []):
            sku = next((s.get("sku") for s in it.get("sources") or [] if s.get("sku")), None) or it.get("sku")
            out[it["offer_id"]] = {
                "sku": sku, "archived": bool(it.get("is_archived") or it.get("is_autoarchived")),
                "stock": sum(s.get("present", 0) for s in (it.get("stocks") or {}).get("stocks", [])),
                "price": it.get("price")}
    return out


def quota_left():
    from ozon_client import call
    try:
        dc = call("/v4/product/info/limit", {}).get("daily_create") or {}
        return max(0, int(dc.get("limit", 0)) - int(dc.get("usage", 0)))
    except Exception as e:
        log(f"WARNING: could not read Ozon's daily_create quota ({e})")
        return None


# --- 2. stock -------------------------------------------------------------------------------------------------

def stock_decisions(live, recs, complete):
    """live = {offer_id: info} of created, not archived OYSH offers -> (decisions {offer_id: (stock, why, cost)},
    counts). Pure."""
    import oysho_catalog as oc
    dec, counts = {}, Counter()
    for oid in live:
        art = oc.article_of_offer(oid)
        token = oid.split("-", 2)[2] if art else None
        rec = recs.get(art)
        if rec is None:
            if complete:
                dec[oid] = (0, "not in the shop", None)
                counts["gone"] += 1
            else:
                counts["unknown"] += 1
            continue
        _cat, tid, _label, _reason = oc.classify(rec)
        sizes, _ = oc.sizes_for(rec, tid, in_stock_only=False) if tid else ([], [])
        hit = next((s for s in sizes if s["token"] == token), None)
        if hit is None:
            dec[oid] = (0, "size not shown", rec.get("price_try"))
            counts["size_gone"] += 1
        else:
            dec[oid] = (oc.STOCK_IN if hit["in_stock"] else 0, "in stock" if hit["in_stock"] else "sold out",
                        rec.get("price_try"))
            counts["in" if hit["in_stock"] else "sold_out"] += 1
    return dec, counts


def run_stock(recs, doc, all_ids, apply):
    import oysho_catalog as oc
    ids = sorted({o for o in all_ids if oc.article_of_offer(o)})
    info = ozon_info(ids) if ids else {}
    live = {o: i for o, i in info.items() if i["sku"] and not i["archived"]}
    dec, counts = stock_decisions(live, recs, doc.get("complete"))
    zeros = [o for o, d in dec.items() if d[0] == 0 and d[1] == "not in the shop"]
    note = None
    if live and len(zeros) > STOCK_ZERO_MAX_SHARE * len(live):
        note = f"{len(zeros)} of {len(live)} offers missing from the shop: not zeroed (over {STOCK_ZERO_MAX_SHARE:.0%})"
        for o in zeros:
            dec.pop(o, None)
    rows = [{"offer_id": o, "stock": d[0]} for o, d in dec.items()]
    changed = sum(1 for o, d in dec.items() if live[o]["stock"] != d[0])
    log(f"Stock: {len(live)} live Oysho offer(s): in stock {counts['in']}, sold out {counts['sold_out']}, size not "
        f"shown {counts['size_gone']}, not in the shop {counts['gone']}, unknown {counts['unknown']}; "
        f"{changed} change(s)" + (f"; {note}" if note else ""))
    pushed = False
    if apply and rows:
        import update_stocks as us
        us.push_stock_updates_for(rows)
        pushed = True
    today, at = datetime.now().strftime("%Y-%m-%d"), datetime.now().isoformat(timespec="seconds")
    if apply:
        with open(PRICE_HISTORY_FILE, "a", encoding="utf-8") as f:
            for o, d in dec.items():
                if d[2]:
                    f.write(json.dumps({"date": today, "at": at, "offer_id": o, "cost_try": d[2],
                                        "brand": "Oysho"}) + "\n")
    return {"live": len(live), "decided": len(dec), "changed": changed, "pushed": pushed, "note": note,
            **{k: counts[k] for k in ("in", "sold_out", "size_gone", "gone", "unknown")}}


# --- 3. new products ------------------------------------------------------------------------------------------

def candidates(recs, on_ozon_index, rules, price_rules):
    """-> (ordered list of (level, label, rec, cat, tid, sizes), skip counts). Urgent labels take turns first,
    then medium labels take turns; never is left out."""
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


def system_prompt():
    import new_brand_examples as nbe
    return nbe.system_prompt("Oysho", False)


_tr_lock = threading.Lock()


def translations_cache():
    try:
        return json.loads(TRANSLATIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def type_hint(cat, tid):
    import oysho_catalog as oc
    if tid == oc.TYPE_ID_SLIPPERS:
        return "house slippers (shoes)"
    if tid == oc.TYPE_ID_FLIPFLOPS:
        return "flip-flops / beach sandals (shoes)"
    return None


def install_translation_hooks(types_by_name):
    """auto_translate decides the category from the Turkish name; Oysho's family decides it here, so the lookup
    and the kind line of the prompt are replaced for this process (one brand per run, women)."""
    import auto_translate as at
    orig_resolve, orig_kind = at.resolve_category_and_type, at._extra_kind
    at.system_prompt_for = lambda _brand, _men=False: system_prompt()

    def resolve(name, is_set=False):
        hit = types_by_name.get(name)
        return hit if hit else orig_resolve(name, is_set)

    def kind(type_id):
        import oysho_catalog as oc
        return type_hint(None, type_id) or orig_kind(type_id)
    at.resolve_category_and_type, at._extra_kind = resolve, kind


def specs_json(rec):
    return json.dumps({"Açıklama": rec.get("description"), "Materyal": rec.get("composition"),
                       "Bakım": "; ".join(rec.get("care") or []), "Renk": rec.get("colour"),
                       "Özellikler": rec.get("attributes") or {}, "Marka": "Oysho"}, ensure_ascii=False)


def translate(rec, client):
    """-> (entry, error); cached per article."""
    import auto_translate as at
    key = rec["article"]
    with _tr_lock:
        cache = translations_cache()
        if key in cache:
            return cache[key], None
    entry, err = at.generate_translation(key, rec["name"], specs_json(rec), client=client, brand="Oysho")
    if entry:
        with _tr_lock:
            cache = translations_cache()
            cache[key] = entry
            tmp = TRANSLATIONS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(TRANSLATIONS_FILE)
    return entry, err


def rehost_photos(rec, dry_run):
    """-> list of public photo URLs on our media host (dry run: the shop URLs)."""
    import io
    import requests
    from PIL import Image
    import media_storage
    import new_brand_examples as nbe
    urls = rec.get("photos")[:MAX_PHOTOS]
    if dry_run:
        return urls
    out = []
    folder = PHOTO_DIR / rec["article"]
    for i, u in enumerate(urls, 1):
        try:
            r = requests.get(u, headers=nbe.UA, timeout=40)
            if r.status_code != 200:
                continue
            im = Image.open(io.BytesIO(r.content)).convert("RGB")
            folder.mkdir(parents=True, exist_ok=True)
            p = folder / f"{i:02d}.jpg"
            im.save(p, "JPEG", quality=90)
            out.append(media_storage.upload_shared_photo(p, f"oysho-{rec['article']}"))
        except Exception as e:
            log(f"  photo {i} of {rec['article']} left out ({type(e).__name__}: {str(e)[:120]})")
    return out


def build_items(entry, tr, photos):
    """-> Ozon import items (with _stock) for one candidate."""
    import oysho_catalog as oc
    import upload_to_ozon as u
    from ozon_mapping import (ATTR_BRAND, ATTR_COLOR, ATTR_GENDER, ATTR_TYPE, CATEGORY_ID_CLOTHING,
                              GENDER_FEMALE_ID, TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS,
                              _load_color_dict, hashtag_attribute)
    from ozon_translations import COLLECTION_ID, WARRANTY_ID
    from variant_aspects import colour_name_attribute, maker_size_attribute
    _level, _label, rec, cat, tid, sizes = entry
    colour_id = _load_color_dict().get(oc.oysho_color(rec["colour"]))
    if not colour_id or not photos:
        return []
    usd = round(float(rec["price_try"]) * u.TRY_TO_USD_RATE, 2)
    shoe = oc.is_shoe(tid)
    if shoe:
        dims = dict(oc.SHOE_DIMS)
    else:
        dims = dict(u.TYPE_DIMS.get(tid, u.SINGLE_ITEM_DIMS))
        n = u.pack_count(rec["name"])
        if n > 1:
            dims["weight"] += dims["weight"] * (n - 1)
            dims["depth"] += 2 * (n - 1)
    items = []
    for s in sizes:
        attrs = [
            {"id": s["attr"], "values": [{"dictionary_value_id": s["size_id"]}]},
            {"id": ATTR_COLOR, "values": [{"dictionary_value_id": colour_id}]},
            {"id": ATTR_GENDER, "values": [{"dictionary_value_id": GENDER_FEMALE_ID}]},
            {"id": ATTR_BRAND, "values": [{"dictionary_value_id": oc.BRAND_ID}]},
            {"id": u.MERGE_ATTR_ID, "values": [{"value": oc.group_of(rec)}]},
            {"id": u.ATTR_CARE, "values": [{"value": tr["care_text"]}]},
            {"id": u.ATTR_ANNOTATION, "values": [{"value": tr["description"][:500]}]},
            {"id": u.ATTR_MATERIAL_COMPOSITION, "values": [{"value": tr["material_composition"]}]},
            {"id": u.ATTR_COLLECTION, "values": [{"dictionary_value_id": COLLECTION_ID}]},
            {"id": u.ATTR_WARRANTY, "values": [{"dictionary_value_id": WARRANTY_ID}]},
        ] + hashtag_attribute(u.ATTR_HASHTAGS, tr.get("hashtags"))
        if tr.get("material_id") and not shoe:
            attrs.append({"id": u.ATTR_MATERIAL, "values": [{"dictionary_value_id": tr["material_id"]}]})
        if tr.get("planting_type_id") and not shoe:
            attrs.append({"id": u.ATTR_PLANTING_TYPE, "values": [{"dictionary_value_id": tr["planting_type_id"]}]})
        if shoe or cat == CATEGORY_ID_CLOTHING or tid not in (TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS):
            attrs.append({"id": ATTR_TYPE, "values": [{"dictionary_value_id": tid}]})
        attrs += colour_name_attribute(rec.get("colour")) + maker_size_attribute(s["label"])
        if shoe:
            attrs = [a for a in attrs if a["id"] in oc.SHOE_ATTR_IDS]
        items.append({
            "offer_id": oc.offer_id(rec, s["token"]), "name": f"{oc.BRAND_NAME} {tr['name']}",
            "description_category_id": cat, "type_id": tid, "price": str(usd), "currency_code": "USD",
            "weight": dims["weight"], "weight_unit": "g", "depth": dims["depth"], "width": dims["width"],
            "height": dims["height"], "dimension_unit": "cm", "images": photos, "primary_image": photos[0],
            "attributes": attrs, "vat": "0", "_stock": oc.STOCK_IN, "_label": _label,
        })
    return items


def past_build_mark():
    h, m = map(int, BUILD_UNTIL_LOCAL.split(":"))
    now = datetime.now()
    # the job starts after midnight; a manual daytime run is never cut
    return now.hour < 12 and (now.hour, now.minute) >= (h, m)


def build_new(ordered, cap, dry_run, skips):
    """Builds candidates in plan order until `cap` offers are built. -> (items, built products per label)."""
    import anthropic
    if not ordered or cap <= 0:
        return [], Counter()
    install_translation_hooks({e[2]["name"]: (e[3], e[4]) for e in ordered})
    client = anthropic.Anthropic()
    items, built, i = [], Counter(), 0
    with ThreadPoolExecutor(TRANSLATE_WORKERS) as tpool, ThreadPoolExecutor(PHOTO_WORKERS) as ppool:
        futures = {}

        def ahead(k):
            for j in range(k, min(k + TRANSLATE_WORKERS * 2, len(ordered))):
                if j not in futures:
                    rec = ordered[j][2]
                    futures[j] = (tpool.submit(translate, rec, client), ppool.submit(rehost_photos, rec, dry_run))
        while i < len(ordered) and len(items) < cap:
            if past_build_mark():
                skips["build stopped at " + BUILD_UNTIL_LOCAL] += len(ordered) - i
                break
            ahead(i)
            entry = ordered[i]
            ft, fp = futures.pop(i)
            i += 1
            try:
                tr, err = ft.result()
            except Exception as e:
                tr, err = None, f"{type(e).__name__}: {e}"
            if not tr:
                skips["translation failed"] += 1
                log(f"  ! {entry[2]['article']} {entry[2]['name']}: translation: {str(err)[:160]}")
                continue
            try:
                photos = fp.result()
            except Exception as e:
                photos = []
                log(f"  ! photos of {entry[2]['article']}: {e}")
            new = build_items(entry, tr, photos)
            if not new:
                skips["no photo or colour at build"] += 1
                continue
            if len(items) + len(new) > cap and items:
                skips["over the day's number"] += 1
                continue
            items += new
            built[entry[1]] += 1
        for ft, fp in futures.values():
            ft.cancel()
            fp.cancel()
    return items, built


def upload_and_stock(items, apply):
    """Upload, wait for import + prices, push stock, re-push the refused ones. -> result dict."""
    import run_new_products as rnp
    import update_stocks as us
    import new_brand_examples as nbe
    res = {"sent": len(items), "imported": 0, "not_imported": 0, "stock_pushed": 0, "stock_zero_after": None}
    if not apply or not items:
        return res
    task_ids = rnp.upload(items)
    status, errors = rnp.wait_for_import(task_ids)
    ok = [it for it in items if status.get(it["offer_id"]) == "imported"]
    res["imported"], res["not_imported"] = len(ok), len(items) - len(ok)
    bad = Counter()
    for it in items:
        if it not in ok:
            bad[json.dumps(errors.get(it["offer_id"]), ensure_ascii=False)[:160]] += 1
    for k, n in bad.most_common(8):
        log(f"  not imported x{n}: {k}")
    SUBMITTED_FILE.write_text(json.dumps({"date": datetime.now().strftime("%Y-%m-%d"),
                                          "offer_ids": [it["offer_id"] for it in ok], "task_ids": task_ids},
                                         ensure_ascii=False), encoding="utf-8")
    if not ok:
        return res
    priced = rnp.wait_for_prices([it["offer_id"] for it in ok])
    rows = [{"offer_id": it["offer_id"], "stock": it["_stock"]} for it in ok if it["offer_id"] in priced]
    us.push_stock_updates_for(rows)
    res["stock_pushed"] = len(rows)
    log(f"Waiting {REPUSH_AFTER_S // 60} min, then stock again for the offers Ozon still shows at 0 "
        "(right after an import it refuses part of the push: 'Product is not moderated')")
    time.sleep(REPUSH_AFTER_S)
    back = nbe.read_back([it["offer_id"] for it in ok])
    zero = [it for it in ok if back.get(it["offer_id"], {}).get("sku") and not back[it["offer_id"]]["stock"]]
    if zero:
        us.push_stock_updates_for([{"offer_id": it["offer_id"], "stock": it["_stock"]} for it in zero])
        time.sleep(20)
        back = nbe.read_back([it["offer_id"] for it in zero])
    res["stock_zero_after"] = sum(1 for it in zero if not back.get(it["offer_id"], {}).get("stock"))
    return res


# --- main -----------------------------------------------------------------------------------------------------

def take_lock():
    import os
    try:
        if LOCK_FILE.exists() and time.time() - LOCK_FILE.stat().st_mtime < 9 * 3600:
            pid = int(LOCK_FILE.read_text().strip() or 0)
            try:
                import psutil
                alive = psutil.pid_exists(pid)
            except ImportError:
                alive = True
            if alive:
                return False
        LOCK_FILE.write_text(str(os.getpid()))
        return True
    except Exception:
        return True


def telegram(text):
    try:
        import telegram_notify
        telegram_notify.send_telegram(text)
    except Exception as e:
        log(f"Telegram not sent ({e})")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Oysho nightly job: catalogue, stock, new products")
    ap.add_argument("--apply", action="store_true", help="write to Ozon (default: dry run)")
    ap.add_argument("--catalog", help="use this saved catalogue file instead of reading the shop")
    ap.add_argument("--no-stock", action="store_true")
    ap.add_argument("--no-new", action="store_true")
    ap.add_argument("--offers", type=int, help="new offers today (default: oysho_rules.json daily_offers)")
    ap.add_argument("--no-wait", action="store_true", help="upload at once, do not wait for the Ozon day")
    ap.add_argument("--no-telegram", action="store_true")
    args = ap.parse_args(argv)
    today = datetime.now().strftime("%Y-%m-%d")
    if args.apply and not take_lock():
        log("Another Oysho run is still going (oysho.lock) - nothing done.")
        print(f"Done. Oysho {today} skipped (another run is going).")
        return 0
    hist = {"date": today, "at": datetime.now().isoformat(timespec="seconds"), "apply": args.apply}
    try:
        import oysho_catalog as oc
        import product_rules
        import run_new_products as rnp
        rules = load_rules()
        log(f"Oysho rules: {rules['daily_offers']} new offers a day; priorities "
            + ", ".join(f"{k.split('/', 1)[1]} {v}" for k, v in sorted(rules['priorities'].items())) + "; other "
            f"categories {oc.DEFAULT_LEVEL}")
        if args.catalog:
            doc = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
            doc.setdefault("complete", True)
            log(f"Catalogue from {args.catalog}: {len(doc.get('products') or {})} products")
        else:
            log("Reading the Oysho catalogue (headless Chrome, the shop's own API, one request every 2-3.5 s)...")
            doc = read_catalogue()
            log(f"Catalogue: {len(doc['products'])} products, {len(doc['categories'])} categories, "
                f"{doc['requests']} requests, complete {doc['complete']}" + (f", {doc['error']}" if doc['error'] else ""))
            if doc["products"]:
                save_catalogue(doc)
        recs = colour_records(doc)
        hist["catalogue"] = {"products": len(doc.get("products") or {}), "colours": len(recs),
                             "complete": bool(doc.get("complete")), "error": doc.get("error")}
        if not recs:
            raise RuntimeError(f"no Oysho product read ({doc.get('error')})")
        all_ids = rnp.ozon_offer_ids_incl_archived()
        if not args.no_stock:
            hist["stock"] = run_stock(recs, doc, all_ids, args.apply)
        if not args.no_new:
            index = oc.on_ozon_index(all_ids)
            ordered, skips, avail = candidates(recs, index, rules, product_rules.load_rules())
            cap = args.offers if args.offers is not None else rules["daily_offers"]
            log(f"New products: {len(ordered)} Oysho colour(s) can be added ("
                + ", ".join(f"{k} {v}" for k, v in sorted(avail.items())) + "); skipped: "
                + ", ".join(f"{k} {v}" for k, v in skips.most_common()))
            day = rnp.job_day()
            wait = 0 if args.no_wait else rnp.seconds_until_day(day)
            items, built = build_new(ordered, cap, not args.apply, skips)
            log(f"Built {len(items)} offer(s) of {sum(built.values())} product(s): "
                + ", ".join(f"{k} {v}" for k, v in built.most_common()))
            if not args.apply:
                for it in items[:15]:
                    log(f"  {it['offer_id']} {it['name']} ${it['price']} type {it['type_id']} ({it['_label']})")
            wait = 0 if args.no_wait else rnp.seconds_until_day(day)
            if args.apply and items and wait > 0:
                log(f"Waiting {wait / 60:.0f} min for the Ozon day {day} (03:05 local) before the upload")
                time.sleep(wait)
            left = quota_left() if args.apply else None
            if left is not None and len(items) > left:
                log(f"Ozon quota left today: {left}; {len(items) - left} offer(s) not sent")
                keep, n = [], 0             # whole products: offers of one article stay together
                by_art = OrderedDict()
                for it in items:
                    by_art.setdefault(it["offer_id"].rsplit("-", 1)[0], []).append(it)
                for grp in by_art.values():
                    if n + len(grp) <= left:
                        keep += grp
                        n += len(grp)
                items = keep
            res = upload_and_stock(items, args.apply)
            hist["new"] = {"candidates": len(ordered), "available": avail, "skips": dict(skips),
                           "built_products": dict(built), "quota_left": left, **res}
            log(f"Upload: sent {res['sent']}, imported {res['imported']}, not imported {res['not_imported']}, "
                f"stock pushed {res['stock_pushed']}" + (f", still 0 after the second push {res['stock_zero_after']}"
                                                          if res['stock_zero_after'] is not None else ""))
    except Exception as e:
        import traceback
        traceback.print_exc()
        hist["error"] = f"{type(e).__name__}: {e}"
        log(f"ERROR: Oysho run failed: {e}")
    hist["finished_at"] = datetime.now().isoformat(timespec="seconds")
    if args.apply:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(hist, ensure_ascii=False, default=str) + "\n")
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass
    if hist.get("error"):
        if args.apply and not args.no_telegram:
            telegram(f"Oysho {today}: FAILED - {hist['error'][:300]}")
        return 1
    st, nw = hist.get("stock") or {}, hist.get("new") or {}
    line = (f"Oysho {today}: catalogue {hist['catalogue']['colours']} colour(s) (complete "
            f"{'yes' if hist['catalogue']['complete'] else 'no'}); stock {st.get('live', '-')} live offer(s), "
            f"{st.get('changed', '-')} changed; new: created {nw.get('imported', 0)} offer(s), not imported "
            f"{nw.get('not_imported', 0)}")
    if args.apply and not args.no_telegram:
        telegram(line + ("\nBuilt: " + ", ".join(f"{k} {v}" for k, v in (nw.get('built_products') or {}).items())
                         if nw.get("built_products") else ""))
    print(("Done. " if args.apply else "Done (dry run). ") + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
