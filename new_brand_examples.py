"""
One example listing per new brand (owner 2026-12-22: "we will move on to new brands for Ozon ... first create
1 example product for each live at ozon").

Input: one facts file per brand (`<dir>/<slug>.json`), read by hand from the brand's Turkish online shop:
brand, url, gender, title_tr, article, color_tr, price_try, sizes [{label, in_stock}], images, description_tr,
composition_tr, care_tr, attributes. This script never opens a shop page; it only downloads the photos.

The listing is built with the SAME rules as a new H&M listing (hm_catalog.build_items), so an example shows
what the nightly job would make for the brand:
  - Ozon category / type from the Turkish title (ozon_mapping.resolve_category_and_type); no match -> skipped;
  - Russian size by the table the nightly job uses today (hm_catalog.ru_size); unmapped size -> left out;
  - colour by hm_catalog.hm_color; unknown -> skipped (never guessed);
  - Russian name / description / care / composition / hashtags by auto_translate (Haiku, effort low), brand
    words swapped in the prompt; one colour per article, like H&M;
  - price = the shop's price today in TRY x upload_to_ozon.TRY_TO_USD_RATE (the upload rule of every brand);
  - stock 2 for a size the shop shows in stock, sizes not in stock are not created;
  - photos: the shop's own URLs when a plain request (as Ozon's downloader makes it) gets them, otherwise a copy
    on our media host (media_storage).
offer_id: <PREFIX>-<article, letters and digits only>-<size>, one product page per article (8292).

Nothing refreshes these offers afterwards: the stock and price jobs only know M&S and H&M. See CLAUDE.md,
"New brands: example listings".

    python new_brand_examples.py --dir <facts folder>              dry run, prints every item
    python new_brand_examples.py --dir <facts folder> --apply      import, wait, push stock, read back
    python new_brand_examples.py --dir <facts folder> --only lacoste,gap
"""
import argparse
import io
import json
import os
import re
import sys
import time
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
TRANSLATIONS_FILE = HERE / "new_brand_examples_translations.json"   # gitignored state: one entry per offer group
LOG_FILE = HERE / "new_brand_examples_log.jsonl"                    # gitignored: one line per --apply run
PHOTO_DIR = HERE / "new_brand_examples_photos"                      # gitignored: photos copied to the media host

# slug -> Ozon brand (attribute 31 dictionary id, read from Ozon 2026-12-22), name shown before the Russian
# name, offer_id prefix (the prefix the old hand-added offers of the brand used, where there were any).
BRANDS = {
    "intimissimi":      {"name": "Intimissimi",       "brand_id": 970950818, "prefix": "INTIMIS"},
    "victorias-secret": {"name": "Victoria's Secret", "brand_id": 115874445, "prefix": "VS"},
    "tommy-hilfiger":   {"name": "Tommy Hilfiger",    "brand_id": 115874748, "prefix": "TOMMY"},
    "hugo-boss":        {"name": "Boss",              "brand_id": 970984979, "prefix": "BOSS"},
    "levis":            {"name": "Levi's",            "brand_id": 5628201,   "prefix": "LEVIS"},
    "diesel":           {"name": "Diesel",            "brand_id": 115874565, "prefix": "DIESEL"},
    "ralph-lauren":     {"name": "Ralph Lauren",      "brand_id": 115862362, "prefix": "RL"},
    "lacoste":          {"name": "Lacoste",           "brand_id": 115862646, "prefix": "LAC"},
    "massimo-dutti":    {"name": "Massimo Dutti",     "brand_id": 970951522, "prefix": "MASS"},
    "the-north-face":   {"name": "The North Face",    "brand_id": 115862658, "prefix": "TNF"},
    "calzedonia":       {"name": "Calzedonia",        "brand_id": 971126451, "prefix": "CAL"},
    "columbia":         {"name": "Columbia",          "brand_id": 115862666, "prefix": "COL"},
    "under-armour":     {"name": "Under Armour",      "brand_id": 115871602, "prefix": "UA"},
    "bershka":          {"name": "Bershka",           "brand_id": 970744160, "prefix": "BER"},
    "gap":              {"name": "GAP",               "brand_id": 970786953, "prefix": "GAP"},
    "mango":            {"name": "MANGO",             "brand_id": 970800009, "prefix": "MAN"},
    "oysho":            {"name": "Oysho",             "brand_id": 970951605, "prefix": "OYSH"},
    "liu-jo":           {"name": "Liu Jo",            "brand_id": 5090837,   "prefix": "LIU"},
    "pull-and-bear":    {"name": "Pull&Bear",         "brand_id": 971223427, "prefix": "PULL"},
}
STOCK_IN = 2          # the shop shows the size in stock (owner rule: stock on Ozon is only 0, 1 or 2)
MAX_PHOTOS = 10
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36", "Accept-Language": "tr-TR,tr;q=0.9"}
# Photo servers that let our plain test request through but answered Ozon's downloader "forbidden" (Bershka and
# Pull&Bear, 2026-12-22): photos from these hosts are always copied to our media host.
REHOST_HOSTS = ("static.bershka.net", "static.pullandbear.net", "static.massimodutti.net", "static.oysho.net")
OZON_IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def log(msg=""):
    print(msg, flush=True)


def clean_article(article):
    return re.sub(r"[^A-Za-z0-9]+", "", str(article or ""))


def load_facts(folder, only=None):
    out = []
    for slug in BRANDS:
        if only and slug not in only:
            continue
        p = Path(folder) / f"{slug}.json"
        if not p.is_file():
            out.append((slug, None, "no facts file"))
            continue
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as e:
            out.append((slug, None, f"facts file not readable ({e})"))
            continue
        out.append((slug, rec, rec.get("failed")))
    return out


# --- Russian text ---------------------------------------------------------------------------------------------

def system_prompt(brand_name, men):
    """auto_translate.SYSTEM_PROMPT with the brand words swapped, the way system_prompt_for does it for H&M."""
    import auto_translate as at
    who = f"{brand_name} {'men' if men else 'women'}'s clothing"
    p = (at.SYSTEM_PROMPT
         .replace("Marks & Spencer \\\nwomen's underwear and loungewear", who)
         .replace("Marks & Spencer women's underwear and loungewear", who)
         .replace("a Turkish M&S storefront", f"the Turkish {brand_name} online shop")
         .replace('no "MarksSpencer", no "marks", no "spencer" in any form',
                  f'no "{brand_name}" and no transliteration of it in any form')
         .replace(at.MS_COLOUR_RULE, at.HM_COLOUR_RULE.replace("H&M article (10 digits)", "article")))
    p += (f"\n\nThe brand is {brand_name}. Never write the brand name in \"name\" or \"description\" (it is added "
          "in front of the name separately).")
    if men:
        p += "\n\n" + at.MEN_RULE.replace("(H&M men's department)", "")
    return p


def specs_json(rec):
    return json.dumps({"Açıklama": rec.get("description_tr"), "Materyal": rec.get("composition_tr"),
                       "Bakım": rec.get("care_tr"), "Renk": rec.get("color_tr"),
                       "Özellikler": rec.get("attributes") or {}}, ensure_ascii=False)


def translation_for(group, rec, brand, men, use_cache=True):
    """-> (entry, error). Cached per offer group in TRANSLATIONS_FILE, so a second run costs nothing."""
    cache = {}
    if TRANSLATIONS_FILE.is_file():
        cache = json.loads(TRANSLATIONS_FILE.read_text(encoding="utf-8"))
    if use_cache and group in cache:
        return cache[group], None
    import auto_translate as at
    original = at.system_prompt_for
    at.system_prompt_for = lambda _brand, _men=False: system_prompt(brand["name"], men)
    try:
        entry, err = at.generate_translation(group, type_title(rec), specs_json(rec), brand=brand["name"], men=men)
    finally:
        at.system_prompt_for = original
    if entry:
        cache[group] = entry
        TRANSLATIONS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return entry, err


def type_title(rec):
    """The Turkish title the category rules read. A shop page in English (Hugo Boss) gets the Turkish garment
    word from the facts file's own "type_tr" (written by hand next to the English title), never a guess here."""
    title = rec.get("title_tr") or ""
    return f"{title} {rec['type_tr']}" if rec.get("type_tr") else title


# --- photos ---------------------------------------------------------------------------------------------------

def plain_fetch_ok(url):
    """True when a request without browser headers (Ozon's downloader) gets an image Ozon accepts."""
    import requests
    try:
        r = requests.get(url, timeout=30, stream=True)
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        return r.status_code == 200 and ctype in OZON_IMAGE_TYPES
    except Exception:
        return False


def rehost(url, group, index):
    """Download with browser headers, save as JPEG, copy to our media host -> public URL, or None."""
    import requests
    from PIL import Image
    import media_storage
    try:
        r = requests.get(url, headers=UA, timeout=40)
        if r.status_code != 200:
            return None, f"HTTP {r.status_code}"
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        folder = PHOTO_DIR / group
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{index:02d}.jpg"
        im.save(path, "JPEG", quality=92)
        return media_storage.upload_shared_photo(path, f"new-brand-{group}"), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def photos_for(rec, group, dry_run):
    """-> (urls, notes). Shop URLs Ozon can fetch are used as they are; others are copied to our media host
    (in a dry run only reported)."""
    urls, notes = [], []
    for i, u in enumerate([u for u in rec.get("images") or [] if str(u).startswith("https://")][:MAX_PHOTOS]):
        if not any(h in u for h in REHOST_HOSTS) and plain_fetch_ok(u):
            urls.append(u)
        elif dry_run:
            notes.append(f"photo {i + 1} needs a copy on our media host")
            urls.append(u)
        else:
            new, err = rehost(u, group, i + 1)
            if new:
                urls.append(new)
                notes.append(f"photo {i + 1} copied to our media host")
            else:
                notes.append(f"photo {i + 1} left out ({err})")
    return urls, notes


# --- items ----------------------------------------------------------------------------------------------------

def build(slug, rec, dry_run=True):
    """-> (items, notes, reason). items = /v3/product/import items with "_stock"; reason set = nothing built."""
    import hm_catalog as hc
    import upload_to_ozon as u
    from ozon_mapping import (ATTR_BRAND, ATTR_COLOR, ATTR_GENDER, ATTR_SIZE, ATTR_TYPE, CATEGORY_ID_CLOTHING,
                              GENDER_FEMALE_ID, GENDER_MALE_ID, TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS,
                              _load_color_dict, hashtag_attribute)
    from ozon_translations import COLLECTION_ID, WARRANTY_ID
    from variant_aspects import colour_name_attribute, maker_size_attribute

    brand, notes = BRANDS[slug], []
    men = rec.get("gender") == "men"
    article = clean_article(rec.get("article"))
    if not article:
        return [], notes, "no article code"
    group = f"{brand['prefix']}-{article}"
    cat, type_id = hc.classify(type_title(rec))
    if not type_id:
        return [], notes, f"category not mapped from the title {type_title(rec)!r}"
    # "color_simple_tr": the plain Turkish word, written into the facts file by hand only where the shop's own
    # colour name is English and literally says it ("TNF Black" -> siyah)
    colour = hc.hm_color(rec.get("color_simple_tr") or rec.get("color_tr"))
    colour_id = _load_color_dict().get(colour) if colour else None
    if not colour_id:
        return [], notes, f"colour not mapped: {rec.get('color_tr')!r}"
    if not isinstance(rec.get("price_try"), (int, float)) or rec["price_try"] <= 0:
        return [], notes, "no price"
    sizes = []
    for s in rec.get("sizes") or []:
        # "2XL" is the same label as "XXL" (Columbia); the table knows XXL, 3XL, 4XL, 5XL
        label = "XXL" if str(s.get("label") or "").strip().upper() == "2XL" else s.get("label")
        sid, ru, token = hc.ru_size(label, is_socks=(type_id == TYPE_ID_SOCKS), men=men, type_id=type_id)
        if not sid:
            notes.append(f"size {s.get('label')!r} not mapped, left out")
        elif s.get("in_stock"):
            sizes.append({"label": s["label"], "size_id": sid, "ru": ru, "token": token})
    if not sizes:
        return [], notes, "no in-stock size that maps to a Russian size"
    tr, err = translation_for(group, rec, brand, men)
    if not tr:
        return [], notes, f"no Russian text: {err}"
    images, photo_notes = photos_for(rec, group, dry_run)
    notes += photo_notes
    if not images:
        return [], notes, "no usable photo"
    usd = round(float(rec["price_try"]) * u.TRY_TO_USD_RATE, 2)
    dims = u.package_dimensions(type_title(rec))
    items = []
    for s in sizes:
        attrs = [
            {"id": ATTR_SIZE, "values": [{"dictionary_value_id": s["size_id"]}]},
            {"id": ATTR_COLOR, "values": [{"dictionary_value_id": colour_id}]},
            {"id": ATTR_GENDER, "values": [{"dictionary_value_id": GENDER_MALE_ID if men else GENDER_FEMALE_ID}]},
            {"id": ATTR_BRAND, "values": [{"dictionary_value_id": brand["brand_id"]}]},
            {"id": u.MERGE_ATTR_ID, "values": [{"value": group}]},
            {"id": u.ATTR_CARE, "values": [{"value": tr["care_text"]}]},
            {"id": u.ATTR_ANNOTATION, "values": [{"value": tr["description"][:500]}]},
            {"id": u.ATTR_MATERIAL_COMPOSITION, "values": [{"value": tr["material_composition"]}]},
            {"id": u.ATTR_COLLECTION, "values": [{"dictionary_value_id": COLLECTION_ID}]},
            {"id": u.ATTR_WARRANTY, "values": [{"dictionary_value_id": WARRANTY_ID}]},
        ] + hashtag_attribute(u.ATTR_HASHTAGS, tr.get("hashtags"))
        if tr.get("material_id"):
            attrs.append({"id": u.ATTR_MATERIAL, "values": [{"dictionary_value_id": tr["material_id"]}]})
        if tr.get("planting_type_id"):
            attrs.append({"id": u.ATTR_PLANTING_TYPE, "values": [{"dictionary_value_id": tr["planting_type_id"]}]})
        if cat == CATEGORY_ID_CLOTHING or type_id not in (TYPE_ID_PANTIES, TYPE_ID_PANTIES_SET, TYPE_ID_SOCKS):
            attrs.append({"id": ATTR_TYPE, "values": [{"dictionary_value_id": type_id}]})
        attrs += colour_name_attribute(rec.get("color_tr")) + maker_size_attribute(s["label"])
        items.append({
            "offer_id": f"{group}-{s['token']}", "name": f"{brand['name']} {tr['name']}",
            "description_category_id": cat, "type_id": type_id, "price": str(usd), "currency_code": "USD",
            "weight": dims["weight"], "weight_unit": "g", "depth": dims["depth"], "width": dims["width"],
            "height": dims["height"], "dimension_unit": "cm", "images": images, "primary_image": images[0],
            "attributes": attrs, "vat": "0", "_stock": STOCK_IN, "_ru": s["ru"], "_slug": slug,
        })
    return items, notes, None


def already_on_ozon(offer_ids):
    """offer_ids Ozon already knows (for sale or archived): the 'ALL' list leaves archived offers out."""
    from ozon_client import call
    found = set()
    for vis in ("ALL", "ARCHIVED"):
        for i in range(0, len(offer_ids), 1000):
            r = call("/v3/product/list", {"filter": {"offer_id": offer_ids[i:i + 1000], "visibility": vis},
                                          "limit": 1000}).get("result", {})
            found |= {it["offer_id"] for it in r.get("items", [])}
    return found


def read_back(offer_ids):
    """offer_id -> {sku, price, statuses, errors, stock} as Ozon shows it now."""
    from ozon_client import call
    out = {}
    for it in call("/v3/product/info/list", {"offer_id": offer_ids}).get("items", []):
        st = it.get("statuses") or {}
        sku = next((s.get("sku") for s in it.get("sources") or [] if s.get("sku")), None) or it.get("sku")
        out[it["offer_id"]] = {
            "sku": sku, "price": it.get("price"), "status": st.get("status_name") or st.get("status"),
            "moderate": st.get("moderate_status"), "errors": [e.get("code") for e in it.get("errors") or []],
            "stock": sum(s.get("present", 0) for s in (it.get("stocks") or {}).get("stocks", []))}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--dir", required=True, help="folder with <slug>.json facts files")
    ap.add_argument("--only", help="comma-separated slugs")
    ap.add_argument("--apply", action="store_true", help="create the offers on Ozon (default: dry run)")
    ap.add_argument("--reimport", action="store_true",
                    help="with --apply: send the built offers again even when Ozon already has them (an edit, "
                         "e.g. after its photo download failed)")
    ap.add_argument("--stock", action="store_true",
                    help="push stock again for the built offers Ozon created that still show 0 (right after an "
                         "import Ozon refuses part of the first push: 'Product is not moderated')")
    args = ap.parse_args(argv)
    only = {s.strip() for s in args.only.split(",")} if args.only else None

    all_items, summary = [], {}
    for slug, rec, failed in load_facts(args.dir, only):
        if rec is None or failed:
            summary[slug] = {"built": 0, "reason": failed}
            log(f"-- {slug}: not built: {failed}")
            continue
        items, notes, reason = build(slug, rec, dry_run=not args.apply or args.stock)
        summary[slug] = {"built": len(items), "reason": reason, "notes": notes, "url": rec.get("url")}
        if reason:
            log(f"-- {slug}: not built: {reason}" + (f" ({'; '.join(notes)})" if notes else ""))
            continue
        it = items[0]
        log(f"-- {slug}: {it['name']}")
        log(f"   {rec.get('title_tr')} | {rec.get('color_tr')} | {rec['price_try']} TL -> ${it['price']} | "
            f"type {it['type_id']} | {len(it['images'])} photo(s) | {it['weight']} g")
        log("   offers: " + ", ".join(f"{x['offer_id']} (RU {x['_ru']})" for x in items))
        for n in notes:
            log(f"   note: {n}")
        all_items += items

    log(f"\n{len(all_items)} offer(s) of {sum(1 for s in summary.values() if s['built'])} brand(s) built.")
    if args.stock:
        import update_stocks as us
        back = read_back([it["offer_id"] for it in all_items])
        zero = [it for it in all_items if back.get(it["offer_id"], {}).get("sku")
                and not back[it["offer_id"]]["stock"]]
        log(f"{len(zero)} created offer(s) at stock 0 on Ozon.")
        if zero:
            us.push_stock_updates_for([{"offer_id": it["offer_id"], "stock": it["_stock"]} for it in zero])
            time.sleep(20)
        back = read_back([it["offer_id"] for it in all_items])
        for oid, b in sorted(back.items()):
            log(f"   {oid}: sku {b['sku']} price {b['price']} stock {b['stock']} status {b['status']} / "
                f"{b['moderate']} errors {b['errors']}")
        return 0
    if not args.apply:
        log("Dry run: nothing sent to Ozon.")
        return 0
    if not all_items:
        return 1

    import run_new_products as rnp
    import update_stocks as us
    known = set() if args.reimport else already_on_ozon([it["offer_id"] for it in all_items])
    if known:
        log(f"{len(known)} offer(s) already on Ozon, left alone: {', '.join(sorted(known))}")
    todo = [it for it in all_items if it["offer_id"] not in known]
    if not todo:
        return 0
    task_ids = rnp.upload(todo)
    status, errors = rnp.wait_for_import(task_ids)
    ok = [it for it in todo if status.get(it["offer_id"]) == "imported"]
    log(f"Ozon import: {len(ok)} imported, {len(todo) - len(ok)} not imported")
    for it in todo:
        if it not in ok:
            log(f"   {it['offer_id']}: {status.get(it['offer_id'])} {json.dumps(errors.get(it['offer_id']), ensure_ascii=False)[:400]}")
    if ok:
        priced = rnp.wait_for_prices([it["offer_id"] for it in ok])
        us.push_stock_updates_for([{"offer_id": it["offer_id"], "stock": it["_stock"]} for it in ok
                                   if it["offer_id"] in priced])
    back = read_back([it["offer_id"] for it in todo])
    for oid, b in sorted(back.items()):
        log(f"   {oid}: sku {b['sku']} price {b['price']} stock {b['stock']} status {b['status']} / "
            f"{b['moderate']} errors {b['errors']}")
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "task_ids": task_ids, "summary": summary,
                            "import_status": status, "import_errors": errors, "read_back": back},
                           ensure_ascii=False, default=str) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
