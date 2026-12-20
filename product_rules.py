"""
New-product rules: what the 03:00 new-products job adds, and the live plan the app shows.
Owner design 2026-11-26:
  * one daily number of offers to add (the reserve is extra and hidden -- daily_plan.reserve_for;
    15% until 2026-12-18, now 100%: a 2,000 day prepares 2,000 + 2,000 spare)
  * one min sale price (USD, Ozon price) and one max cost price (TL, M&S / H&M site price) for
    everything; 0 = no limit
  * a priority per brand x category: urgent / medium (default) / never -- only these three since
    2026-12-14 (owner: "in the category priority list only urgent, medium and never"); a saved
    low / high / top from before reads as medium
The job reads the LAST SAVED rules at run time and decides then; during the day the app shows
the products these rules would add right now, and the plan changes as the rules change. On the
websites the job may see something different (sold out, new prices) -- the reserve covers that.

The products (candidates) come from the job's last read of the two all-products pages
(LISTING_FILE, written by run_new_products.scan_listings: M&S tum-urunler, H&M women view-all),
minus what is on Ozon now. A brand missing from that file falls back to the older cached data
(products.csv for M&S, hm_inventory.json for H&M).

How the daily number is split: urgent categories take ALL their products first (up to the daily
number; several urgent categories that don't all fit share the day by their size); medium
categories share the rest equally, never more than a category has available (after the price
limits); what a category can't use goes to the other medium ones; never = nothing. Inside a
category products are taken whole (all their in-stock sizes), in site order.
"""
import json
import math
import os
import tempfile
from datetime import datetime, timezone

RULES_FILE = "new_product_rules.json"
LISTING_FILE = "new_products_listing.json"   # the job's last read of the all-products pages
LEVELS = ("urgent", "medium", "never")       # the app's dropdown order
DEFAULT_LEVEL = "medium"
# urgent is served first by allocate() (all of its products); the weight only orders and shares the rest
WEIGHTS = {"never": 0, "medium": 1, "urgent": 2}
OLD_LEVELS = {"low": "medium", "high": "medium", "top": "medium"}   # saved before 2026-12-14
MAX_DAILY = 2000          # Ozon daily_create limit
TRY_TO_USD = 0.083        # same as upload_to_ozon.TRY_TO_USD_RATE (both brands' first price)
BRANDS = ("M&S", "H&M")


# --- rules file -----------------------------------------------------------------------------

# Owner's defaults (2026-11-27): what the app shows when no rules were saved yet / the file is broken.
DEFAULT_DAILY_OFFERS, DEFAULT_MIN_SALE_USD, DEFAULT_MAX_COST_TRY = 500, 15, 8000
# Task #429 (owner 2026-12-18, "max price to usd"): the max is a SALE price in USD, on the same scale as the min
# (cost x TRY_TO_USD, offline). The old 8000 TL cost max = $664 sale. max_cost_try is still written next to it
# (max_sale_usd / TRY_TO_USD) so an older reader keeps working.
DEFAULT_MAX_SALE_USD = round(DEFAULT_MAX_COST_TRY * TRY_TO_USD, 2)
# Owner 2026-12-16 ("add a limit for HM 500 per day"): H&M blocks the job after about 100-140 product pages
# read quickly, so the job reads H&M slowly and H&M gets at most this many of the day's offers; M&S gets the
# rest. None (the app's field left empty) = no H&M limit.
DEFAULT_HM_DAILY_OFFERS = 500
HM_BRAND = "H&M"


def default_rules():
    return {"version": 1, "daily_offers": DEFAULT_DAILY_OFFERS, "hm_daily_offers": DEFAULT_HM_DAILY_OFFERS,
            "min_sale_usd": DEFAULT_MIN_SALE_USD, "max_sale_usd": DEFAULT_MAX_SALE_USD, "priorities": {}}


def max_sale_from_cost(max_cost_try):
    """An old max cost (TL) -> the same limit as a max sale price ($): round(cost x TRY_TO_USD, 2). A value that
    isn't a number comes back unchanged (validate() then refuses it)."""
    if isinstance(max_cost_try, bool) or not isinstance(max_cost_try, (int, float)):
        return max_cost_try
    return round(max_cost_try * TRY_TO_USD, 2)


def max_cost_from_sale(max_sale_usd):
    """max_sale_usd -> the max_cost_try still written for older readers: round(sale / TRY_TO_USD)."""
    return int(round(float(max_sale_usd or 0) / TRY_TO_USD))


def max_sale_limit(rules):
    """The rules' max sale price in USD (0 = no limit): max_sale_usd, else an old in-memory max_cost_try."""
    rules = rules or {}
    if "max_sale_usd" in rules:
        return rules.get("max_sale_usd") or 0
    v = max_sale_from_cost(rules.get("max_cost_try") or 0)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def hm_cap(rules):
    """The day's H&M limit in offers (never above the day's number), or None when there is none."""
    cap = (rules or {}).get("hm_daily_offers")
    if cap is None or isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
        return None
    return min(cap, max(0, int((rules or {}).get("daily_offers") or 0)))


def cat_key(brand, label):
    return f"{brand}/{label}"


def default_level(key):
    """medium for the job's own categories ("<brand>/<label>"); never for the product-list rows the job can't
    add ("<department>/<brand>/<category>", site_categories.row_key, owner 2026-12-15)."""
    key = str(key)
    if key.startswith(BRANDS):
        label = key.split("/", 1)[1]
        # a men's job category ("H&M/Men T-Shirt", 2026-12-15) starts at never: men's items are new on Ozon;
        # so does a category the job learned on 2026-12-15 (Shirt, Jeans, Bra, ...): the owner switches it on
        return "never" if label.startswith(MEN_PREFIX) or label in _new_labels() else DEFAULT_LEVEL
    return "never" if key.count("/") >= 2 else DEFAULT_LEVEL


MEN_PREFIX = "Men "   # = site_categories.MEN_PREFIX
# the product list's category names before 2026-12-15 -> the job label they became
OLD_CATEGORY_NAMES = {
    "Swimwear & beachwear": "Swimwear", "Swim shorts": "Swim Shorts", "Down / padded jacket": "Down Jacket",
    "Clothing set": "Clothing Set", "Waistcoat / vest": "Waistcoat", "Poncho / cape": "Poncho",
    "Windbreaker / raincoat": "Windbreaker", "Hoodie / sweatshirt": "Hoodie", "Slip / underskirt": "Underskirt",
}   # "Sweatpants" / "Pajama bottoms" joined Trousers / Pajama: their old priority is dropped, not carried over


def _new_labels():
    try:
        import ozon_mapping
        return ozon_mapping.EXTRA_TYPES
    except Exception:
        return {}


def _migrate_key(key):
    """A row saved before the job could add its category -> its job key, when the category is one the job
    builds now: "Men/H&M/T-Shirt" -> "H&M/Men T-Shirt", "Women/M&S/Shirt" -> "M&S/Shirt" (2026-12-15; an old
    category name through OLD_CATEGORY_NAMES). Any other key unchanged."""
    parts = str(key).split("/", 2)
    if len(parts) == 3 and parts[1] in BRANDS and (parts[0] == "Women" or (parts[0], parts[1]) == ("Men", "H&M")):
        try:
            import daily_plan
            label = OLD_CATEGORY_NAMES.get(parts[2], parts[2])
            if label in daily_plan.CATEGORY_LABELS.values():
                return f"{parts[1]}/{MEN_PREFIX if parts[0] == 'Men' else ''}{label}"
        except Exception:
            pass
    return key


def priority_of_key(rules, key):
    return level((rules.get("priorities") or {}).get(key, default_level(key)))


def _num(v, kind):
    if isinstance(v, bool):
        return None
    try:
        x = kind(v)
    except (TypeError, ValueError):
        return None
    return x if x >= 0 else None


def validate(rules):
    """-> list of error strings ([] = ok)."""
    errs = []
    if not isinstance(rules, dict):
        return ["rules must be an object"]
    d = rules.get("daily_offers")
    if not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= MAX_DAILY:
        errs.append(f"daily offers must be a whole number 0-{MAX_DAILY}")
    h = rules.get("hm_daily_offers")
    if h is not None and (not isinstance(h, int) or isinstance(h, bool) or not 0 <= h <= MAX_DAILY):
        errs.append(f"H&M max per day must be a whole number 0-{MAX_DAILY} (or empty = no limit)")
    for k in ("min_sale_usd", "max_sale_usd"):
        v = rules.get(k) if k in rules or k == "min_sale_usd" else max_sale_limit(rules)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0:
            errs.append(f"{k} must be a number >= 0")
    mn, mx = rules.get("min_sale_usd") or 0, max_sale_limit(rules)
    if not errs and mn and mx and mx < mn:
        errs.append(f"no product can pass: max sale price ${mx:g} is below the min sale price ${mn:g}")
    for k, lvl in (rules.get("priorities") or {}).items():
        if lvl not in LEVELS:
            errs.append(f"{k}: unknown priority {lvl!r}")
    return errs


def load_rules(path=RULES_FILE):
    """Saved rules merged over the defaults; a missing / broken file -> defaults."""
    out = default_rules()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        for k in ("daily_offers", "hm_daily_offers", "min_sale_usd", "max_sale_usd"):
            if k in data:
                out[k] = data[k]
        if "max_sale_usd" not in data and "max_cost_try" in data:   # saved before task #429: TL cost max
            out["max_sale_usd"] = max_sale_from_cost(data["max_cost_try"])
        if isinstance(data.get("priorities"), dict):
            out["priorities"] = {_migrate_key(k): OLD_LEVELS.get(v, v) for k, v in data["priorities"].items()
                                 if OLD_LEVELS.get(v, v) in LEVELS}
        if data.get("updated_at"):
            out["updated_at"] = data["updated_at"]
    return out if not validate(out) else {**default_rules(), "priorities": out["priorities"]}


def rules_exist(path=RULES_FILE):
    return os.path.exists(path)


def save_rules(rules, path=RULES_FILE):
    """Validated atomic write. -> (saved rules, errors)."""
    errs = validate(rules)
    if errs:
        return None, errs
    out = {"version": 1, "daily_offers": rules["daily_offers"],
           "hm_daily_offers": rules.get("hm_daily_offers", DEFAULT_HM_DAILY_OFFERS),
           "min_sale_usd": rules["min_sale_usd"], "max_sale_usd": max_sale_limit(rules),
           "max_cost_try": max_cost_from_sale(max_sale_limit(rules)),   # for older readers
           "priorities": {k: v for k, v in sorted((rules.get("priorities") or {}).items()) if v != default_level(k)},
           "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".rules", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return out, []


def level(value):
    """A saved priority -> one of LEVELS (an old low/high/top -> medium; unknown -> medium)."""
    value = OLD_LEVELS.get(value, value)
    return value if value in LEVELS else DEFAULT_LEVEL


def priority_of(rules, brand, label):
    return priority_of_key(rules, cat_key(brand, label))


# --- price limits ---------------------------------------------------------------------------

def sale_usd(cost_try):
    return round(float(cost_try) * TRY_TO_USD, 2)


def price_block(cost_try, rules):
    """None if the product passes the price limits, else the reason."""
    try:
        cost = float(cost_try)
    except (TypeError, ValueError):
        return "no price"
    if cost != cost or cost <= 0:
        return "no price"
    mx, mn = max_sale_limit(rules), rules.get("min_sale_usd") or 0
    if mx and sale_usd(cost) > mx:
        return "sale price above max"
    if mn and sale_usd(cost) < mn:
        return "sale price below min"
    return None


# --- splitting the daily number -------------------------------------------------------------

def allocate(total, available, levels):
    """{cat: offers} -- urgent categories first (all their products), then the rest split by
    priority weight (medium shares equally), capped by available[cat], leftovers to the others by
    weight (largest remainder). Never / nothing available get 0."""
    levels = {c: level(levels.get(c, DEFAULT_LEVEL)) for c in available}
    out = {c: 0 for c in available}
    left = max(0, int(total or 0))
    # urgent = every product of the category (owner 2026-11-26), before anything else; several
    # urgent categories that don't all fit share the day by their size
    urgent = [c for c in available if levels.get(c) == "urgent" and available[c] > 0]
    if urgent and left:
        need = sum(available[c] for c in urgent)
        if need <= left:
            for c in urgent:
                out[c] = available[c]
        else:
            exact = {c: left * available[c] / need for c in urgent}
            for c in urgent:
                out[c] = int(exact[c])
            for c in sorted(urgent, key=lambda c: (-(exact[c] - out[c]), c))[:left - sum(out[c] for c in urgent)]:
                out[c] += 1
        left -= sum(out[c] for c in urgent)
    cats = [c for c in available if WEIGHTS.get(levels.get(c, DEFAULT_LEVEL), 0) > 0 and available[c] > 0
            and levels.get(c) != "urgent"]
    open_cats = list(cats)
    while left > 0 and open_cats:
        wsum = sum(WEIGHTS[levels.get(c, DEFAULT_LEVEL)] for c in open_cats)
        exact = {c: left * WEIGHTS[levels.get(c, DEFAULT_LEVEL)] / wsum for c in open_cats}
        give = {c: int(v) for c, v in exact.items()}
        rest = left - sum(give.values())
        for c in sorted(open_cats, key=lambda c: (-(exact[c] - give[c]), -WEIGHTS[levels.get(c, DEFAULT_LEVEL)], c))[:rest]:
            give[c] += 1
        used = 0
        for c in open_cats:
            room = available[c] - out[c]
            g = min(give[c], room)
            out[c] += g
            used += g
        left -= used
        open_cats = [c for c in open_cats if out[c] < available[c]]
        if used == 0:
            break
    return out


# --- candidates (cached data) and the plan --------------------------------------------------

def live_ms_tokens(live_offer_ids):
    """Article codes / parent SKUs of every live M&S offer, under any prefix (MS-, MARKS-, MAR-,
    SML-...): the token after 'MS-' plus whatever extract_article_code_from_offer_id finds."""
    try:
        from ozon_mapping import extract_article_code_from_offer_id as extract
    except Exception:
        extract = None
    out = set()
    for oid in live_offer_ids or []:
        if not isinstance(oid, str):
            continue
        if oid.startswith("MS-"):
            out.add(oid[3:].split("-", 1)[0])
        if extract and not oid.startswith("HM"):
            code = extract(oid)
            if code:
                out.add(code)
    return out


def ms_candidates_from_csv(products_csv, live_tokens, label_for_name):
    """Crawled M&S products not on Ozon, in file order: one per product page (url)."""
    import csv
    by_url = {}
    try:
        with open(products_csv, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                url = row.get("url")
                if not url:
                    continue
                p = by_url.get(url)
                if p is None:
                    art = (row.get("ms_article_code") or "").strip()
                    psku = (row.get("parent_sku") or "").strip()
                    p = by_url[url] = {"brand": "M&S", "key": url, "url": url, "article": art,
                                       "live": bool((art and art in live_tokens) or (psku and psku in live_tokens)),
                                       "name": row.get("name") or "", "label": label_for_name(row.get("name")),
                                       "cost_try": _num(row.get("price"), float), "offers": 0}
                try:
                    if float(row.get("stock_count") or 0) > 0:
                        p["offers"] += 1
                except ValueError:
                    pass
    except OSError:
        return []
    return [p for p in by_url.values() if not p["live"] and p["label"] and p["offers"] > 0]


def live_hm_tokens(live_offer_ids):
    """10-digit H&M articles of the offers on Ozon (HM-<article>-<size>)."""
    out = set()
    for oid in live_offer_ids or []:
        if isinstance(oid, str) and oid.startswith("HM-"):
            out.add(oid[3:].split("-", 1)[0])
    return out


def hm_candidates_from_inventory(hm_inventory, live_articles=()):
    """H&M inventory candidates; articles already on Ozon (live_articles) are left out -- the
    inventory file is older than the uploads since it was built."""
    out = []
    for c in (hm_inventory or {}).get("candidates") or []:
        if str(c.get("article")) in live_articles:
            continue
        if c.get("label") and c.get("offers"):
            out.append({"brand": "H&M", "key": c.get("article"), "article": c.get("article"),
                        "url": f"https://www2.hm.com/tr_tr/productpage.{c.get('article')}.html",
                        "name": c.get("title") or "", "label": c["label"], "cost_try": c.get("price_try"),
                        "offers": int(c.get("offers") or 0)})
    return out


def build_plan(rules, candidates):
    """The products these rules would add now. -> {
       "categories": [{brand, label, level, available, products_available, planned}],
       "products": [{..candidate.., planned order}], "total": n, "blocked": {reason: products}}
    Every category in `candidates` appears, also 'never' ones (so the owner can raise them)."""
    blocked = {}
    ok_by_cat = {}
    all_cats = []
    for c in candidates:
        cat = cat_key(c["brand"], c["label"])
        if cat not in ok_by_cat:
            ok_by_cat[cat] = []
            all_cats.append(cat)
        why = price_block(c.get("cost_try"), rules)
        if why:
            blocked[why] = blocked.get(why, 0) + 1
            continue
        ok_by_cat[cat].append(c)
    levels = {cat: priority_of(rules, *cat.split("/", 1)) for cat in all_cats}
    available = {cat: sum(p["offers"] for p in ps) for cat, ps in ok_by_cat.items()}
    daily = rules.get("daily_offers") or 0
    alloc = allocate(daily, available, levels)
    # H&M limit (owner 2026-12-16): H&M's categories share at most the limit (urgent ones first, as always),
    # M&S's categories share the rest of the day
    cap = hm_cap(rules)
    is_hm = lambda cat: cat.split("/", 1)[0] == HM_BRAND   # noqa: E731
    if cap is not None and sum(n for cat, n in alloc.items() if is_hm(cat)) > cap:
        hm_alloc = allocate(cap, {c: n for c, n in available.items() if is_hm(c)}, levels)
        rest = allocate(daily - sum(hm_alloc.values()), {c: n for c, n in available.items() if not is_hm(c)}, levels)
        alloc = {**hm_alloc, **rest}
    order = sorted(all_cats, key=lambda c: (-WEIGHTS[levels[c]], c))
    picked, used = {}, {}
    for cat in order:
        room, got = alloc.get(cat, 0), []
        for p in ok_by_cat[cat]:
            if room <= 0:
                break
            if p["offers"] <= room:
                got.append(p)
                room -= p["offers"]
        picked[cat], used[cat] = got, alloc.get(cat, 0) - room
    # whole products leave gaps -> fill the day's number from the next products, best priority first
    gap = daily - sum(used.values())
    hm_room = None if cap is None else cap - sum(n for cat, n in used.items() if is_hm(cat))
    for cat in order:
        if gap <= 0 or WEIGHTS[levels[cat]] == 0:
            continue
        for p in ok_by_cat[cat]:
            if gap <= 0:
                break
            if is_hm(cat) and hm_room is not None and p["offers"] > hm_room:
                continue
            if p not in picked[cat] and p["offers"] <= gap:
                picked[cat].append(p)
                used[cat] += p["offers"]
                gap -= p["offers"]
                if is_hm(cat) and hm_room is not None:
                    hm_room -= p["offers"]
    cats = []
    for cat in order:
        b, l = cat.split("/", 1)
        cats.append({"brand": b, "label": l, "level": levels[cat], "available": available.get(cat, 0),
                     "products_available": len(ok_by_cat[cat]), "planned": used.get(cat, 0),
                     "planned_products": len(picked[cat])})
    products = [dict(p, level=levels[cat]) for cat in order for p in picked[cat]]
    return {"categories": cats, "products": products, "total": sum(used.values()), "blocked": blocked,
            "allocation": {cat: used.get(cat, 0) for cat in order if used.get(cat, 0)}}


# --- the plan from the product database (task #440, epic #435 phase 5) -------------------------------------
# Pure, Tk-free, never raise. `db` is the list product_db.plan_rows gives (the app re-plans from that cached
# list, so a priority click opens no file), or a path / None / connection that plan_rows reads (read-only).

PLAN_FALLBACK_NOTE = "Plan from the site list (product database not ready)"
_BY_KEY_ZERO = {"ready_products": 0, "ready_offers": 0, "usable_products": 0, "usable_offers": 0,
                "needs_details": 0, "needs_mapping": 0}
_TOTAL_KEYS = ("ready_products", "ready_offers", "needs_details", "needs_mapping")


def _db_rows(db):
    if isinstance(db, (list, tuple)):
        return [r for r in db if isinstance(r, dict)]
    import product_db
    return product_db.plan_rows(db)


def _empty_candidates():
    return {"candidates": [], "by_key": {}, "totals": dict.fromkeys(_TOTAL_KEYS, 0)}


def db_candidates(db, rules=None):
    """The database's products per plan key. -> {
      "candidates": build_plan-shaped dicts {brand, label, key, article, url, name, cost_try, offers} of the
                    READY products with at least one offer (in-stock sizes the build maps), database order;
      "by_key": {'<brand>/<label>': {ready_products, ready_offers, usable_products, usable_offers (ready and
                 inside the rules' price limits), needs_details, needs_mapping}};
      "totals": {ready_products, ready_offers, needs_details, needs_mapping}}
    The ready / waiting counts are before the price limits (build_plan applies those). Never raises."""
    out = _empty_candidates()
    try:
        rules = rules if isinstance(rules, dict) else {}
        for r in _db_rows(db):
            brand, label, status = r.get("brand"), r.get("label"), r.get("status")
            if brand not in BRANDS or not label:
                continue
            key = cat_key(brand, label)
            if status in ("needs_details", "needs_mapping"):
                out["by_key"].setdefault(key, dict(_BY_KEY_ZERO))[status] += 1
                continue
            offers = r.get("offers")
            if status != "ready" or isinstance(offers, bool) or not isinstance(offers, int) or offers <= 0:
                continue
            s = out["by_key"].setdefault(key, dict(_BY_KEY_ZERO))
            s["ready_products"] += 1
            s["ready_offers"] += offers
            if not price_block(r.get("cost_try"), rules):
                s["usable_products"] += 1
                s["usable_offers"] += offers
            out["candidates"].append({"brand": brand, "label": label,
                                      "key": r.get("product_key") or r.get("article") or r.get("url"),
                                      "article": r.get("article"), "url": r.get("url"),
                                      "name": r.get("name") or "", "cost_try": r.get("cost_try"),
                                      "offers": offers})
        for s in out["by_key"].values():
            for k in _TOTAL_KEYS:
                out["totals"][k] += s[k]
        return out
    except Exception:
        return _empty_candidates()


def _empty_db_plan(error=None):
    return {"categories": [], "products": [], "total": 0, "blocked": {}, "allocation": {}, "by_key": {},
            "reserve_total": 0, "reserve_target": 0, "reserve_products": [],
            "totals": dict.fromkeys(_TOTAL_KEYS, 0), "daily": 0, "source": "db", "error": error}


def _wanted_shares(daily, cap, levels, usable):
    """What each switched-on category would get if no medium category could run out: allocate() with every
    medium category unlimited and the urgent ones at their real usable offers, H&M limit as in build_plan."""
    avail = {k: (usable.get(k, 0) if lvl == "urgent" else daily if lvl == "medium" else 0)
             for k, lvl in levels.items()}
    alloc = allocate(daily, avail, levels)
    is_hm = lambda k: k.split("/", 1)[0] == HM_BRAND   # noqa: E731
    if cap is not None and sum(n for k, n in alloc.items() if is_hm(k)) > cap:
        hm_alloc = allocate(cap, {k: n for k, n in avail.items() if is_hm(k)}, levels)
        rest = allocate(daily - sum(hm_alloc.values()), {k: n for k, n in avail.items() if not is_hm(k)}, levels)
        alloc = {**hm_alloc, **rest}
    return alloc


def db_plan(db, rules, daily=None, keys=None):
    """Tonight's plan from the product database: build_plan (unchanged rules: urgent first, medium shares,
    never nothing, the H&M daily limit, the price limits, whole products) over db_candidates, plus
      "by_key": {key: {ready_products, ready_offers, usable_products, usable_offers, needs_details,
                 needs_mapping, level, tonight, tonight_products, reserve, reserve_products, wanted, short}},
      "reserve_total", "reserve_target" (daily_plan.reserve_for(daily), 100%), "reserve_products" (the
      products, each with its level), "totals", "daily", "source": "db", "error": None.
    daily: the day's number (default the rules' daily_offers). keys: more plan keys to judge (default: the
    keys with a ready or waiting product in the database).
    Reserve: whole ready products the plan did not pick, inside the price limits, never from a 'never'
    category: first each planned category's next products up to its own tonight number, then the next
    products of the switched-on categories (urgent first) until the target or the ready products run out.
    The reserve is not counted against the H&M limit (it is never uploaded above the day's number).
    short: a switched-on category whose share (`wanted`: its share if no medium category could run out)
    is above its usable ready offers, or an urgent one with nothing ready: the category runs out.
    Always: total <= daily; H&M tonight <= the H&M limit; tonight + reserve <= ready_offers per key;
    reserve_total <= reserve_target; no product both picked and reserve. Never raises (an empty plan with
    "error" instead)."""
    try:
        import daily_plan
        rules = dict(rules) if isinstance(rules, dict) else default_rules()
        if daily is not None:
            rules["daily_offers"] = daily
        day = rules.get("daily_offers")
        day = day if isinstance(day, int) and not isinstance(day, bool) and day > 0 else 0
        rules["daily_offers"] = day
        cands = db_candidates(db, rules)
        plan = build_plan(rules, cands["candidates"])
        by_key = {k: dict(v) for k, v in cands["by_key"].items()}
        for k in keys or ():
            if isinstance(k, str) and k.startswith(BRANDS) and k.count("/") >= 1:
                by_key.setdefault(k, dict(_BY_KEY_ZERO))
        levels = {k: priority_of_key(rules, k) for k in by_key}
        planned = {cat_key(c["brand"], c["label"]): c for c in plan["categories"]}
        for k, s in by_key.items():
            c = planned.get(k) or {}
            s.update(level=levels[k], tonight=c.get("planned") or 0, tonight_products=c.get("planned_products") or 0,
                     reserve=0, reserve_products=0)
        # reserve: the next ready products, whole
        ident = lambda p: (p.get("brand"), p.get("label"), p.get("key"))   # noqa: E731
        picked = {ident(p) for p in plan["products"]}
        spare = {}
        for p in cands["candidates"]:
            k = cat_key(p["brand"], p["label"])
            if levels.get(k) != "never" and ident(p) not in picked and not price_block(p.get("cost_try"), rules):
                spare.setdefault(k, []).append(p)
        order = sorted(spare, key=lambda k: (-WEIGHTS[levels[k]], k))
        target = daily_plan.reserve_for(day)
        left, reserve = target, []

        def take(k, room):
            nonlocal left
            rest = []
            for p in spare[k]:
                if left > 0 and p["offers"] <= min(room, left):
                    reserve.append(dict(p, level=levels[k]))
                    by_key[k]["reserve"] += p["offers"]
                    by_key[k]["reserve_products"] += 1
                    room -= p["offers"]
                    left -= p["offers"]
                else:
                    rest.append(p)
            spare[k] = rest

        for k in order:                      # pass 1: a planned category's own spares, up to its tonight number
            take(k, by_key[k]["tonight"])
        for k in order:                      # pass 2: what is still missing, urgent first
            take(k, left)
        usable = {k: s["usable_offers"] for k, s in by_key.items()}
        wanted = _wanted_shares(day, hm_cap(rules), levels, usable)
        for k, s in by_key.items():
            s["wanted"] = wanted.get(k, 0)
            s["short"] = bool(day) and levels[k] != "never" and (
                s["wanted"] > s["usable_offers"] or (levels[k] == "urgent" and s["usable_offers"] == 0))
        plan.update(by_key=by_key, reserve_total=target - left, reserve_target=target, reserve_products=reserve,
                    totals=cands["totals"], daily=day, source="db", error=None)
        return plan
    except Exception as e:
        return _empty_db_plan(f"{type(e).__name__}: {e}")


def db_plan_problems(plan, rules=None):
    """The rules a database plan must keep, as texts ([] = fine): tonight <= the day's number, H&M tonight <=
    the H&M limit, tonight + reserve <= the ready offers per category, reserve <= the reserve target, no
    product both planned and reserve. Used by the new-products-db-plan check. Never raises."""
    try:
        if not isinstance(plan, dict) or plan.get("source") != "db":
            return ["not a database plan"]
        if plan.get("error"):
            return [f"the database plan failed: {plan['error']}"]
        out = []
        day, by_key = plan.get("daily") or 0, plan.get("by_key") or {}
        tonight = sum(s.get("tonight") or 0 for s in by_key.values())
        if plan.get("total") != tonight:
            out.append(f"the plan's total {plan.get('total')} is not the categories' sum {tonight}")
        if tonight > day:
            out.append(f"tonight {tonight:,} offers is above the day's number {day:,}")
        cap = hm_cap(dict(rules or {}, daily_offers=day))
        hm = sum(s.get("tonight") or 0 for k, s in by_key.items() if k.split("/", 1)[0] == HM_BRAND)
        if cap is not None and hm > cap:
            out.append(f"H&M tonight {hm:,} offers is above the H&M limit {cap:,}")
        for k, s in sorted(by_key.items()):
            if (s.get("tonight") or 0) + (s.get("reserve") or 0) > (s.get("ready_offers") or 0):
                out.append(f"{k}: tonight {s.get('tonight')} + reserve {s.get('reserve')} is above its "
                           f"{s.get('ready_offers')} ready offers")
            if s.get("level") == "never" and ((s.get("tonight") or 0) or (s.get("reserve") or 0)):
                out.append(f"{k}: set to never but planned")
        res = sum(s.get("reserve") or 0 for s in by_key.values())
        if res != plan.get("reserve_total"):
            out.append(f"reserve total {plan.get('reserve_total')} is not the categories' sum {res}")
        if res > (plan.get("reserve_target") or 0):
            out.append(f"reserve {res:,} is above its target {plan.get('reserve_target') or 0:,}")
        ident = lambda p: (p.get("brand"), p.get("label"), p.get("key"))   # noqa: E731
        both = {ident(p) for p in plan.get("products") or []} & {ident(p) for p in plan.get("reserve_products") or []}
        if both:
            out.append(f"{len(both)} product(s) are both planned and reserve")
        return out
    except Exception as e:
        return [f"the database plan could not be checked ({type(e).__name__}: {e})"]


DB_COLUMNS = ("ready", "planned", "reserve", "wait_details", "wait_mapping")   # the tab's database columns


def db_cell_text(stats, col, supported, level):
    """A category row's cell in the database plan. stats = its db_plan by_key entry (None: nothing of it in
    the database). 'planned' (heading Tonight): 'not yet' for a row the job can't build, '' for never, the
    number, '120 of 250 ⚠' when the category runs out (short). 'ready': '312 / 1,240' = products / offers.
    'reserve', 'wait_details', 'wait_mapping': the number. A row the job can't build has '' in all but
    Tonight. Pure, never raises."""
    try:
        if not supported:
            return "not yet" if col == "planned" else ""
        s = stats if isinstance(stats, dict) else {}
        n = lambda k: int(s.get(k) or 0)   # noqa: E731
        if col == "ready":
            return f"{n('ready_products'):,} / {n('ready_offers'):,}"
        if col == "wait_details":
            return f"{n('needs_details'):,}"
        if col == "wait_mapping":
            return f"{n('needs_mapping'):,}"
        if level == "never":
            return ""
        if col == "reserve":
            return f"{n('reserve'):,}"
        if col == "planned":
            return f"{n('tonight'):,} of {n('wanted'):,} ⚠" if s.get("short") else f"{n('tonight'):,}"
    except Exception:
        pass
    return ""


def db_sort_value(stats, col):
    """The number a database column sorts by (ready: the ready offers). Never raises."""
    try:
        field = {"ready": "ready_offers", "planned": "tonight", "reserve": "reserve",
                 "wait_details": "needs_details", "wait_mapping": "needs_mapping"}[col]
        return int((stats or {}).get(field) or 0)
    except Exception:
        return 0


def db_ready_text(totals):
    """'Ready in the database: 312 products (1,240 offers) · waiting for details 5,100 · waiting for mapping
    99'. Never raises."""
    try:
        t = totals if isinstance(totals, dict) else {}
        n = lambda k: int(t.get(k) or 0)   # noqa: E731
        return (f"Ready in the database: {n('ready_products'):,} products ({n('ready_offers'):,} offers) · "
                f"waiting for details {n('needs_details'):,} · waiting for mapping {n('needs_mapping'):,}")
    except Exception:
        return "Ready in the database: ?"


def db_asof_text(last_sync):
    """'database as of 2026-12-20 01:42' ('database as of ?' without a readable time). Never raises."""
    dt = _parse_built(last_sync) if last_sync else None
    return f"database as of {dt:%Y-%m-%d %H:%M}" if dt else "database as of ?"


def plan_fallback_text(reason=""):
    """The note shown while the tab plans from the site list: PLAN_FALLBACK_NOTE + ' (<reason>)'."""
    reason = str(reason or "").strip()
    return PLAN_FALLBACK_NOTE + (f" ({reason})" if reason else "")


LIVE_SNAPSHOT_FILE = "catalog_live_offer_ids.json"
LIVE_SNAPSHOT_MAX_AGE_HOURS = 6


def _parse_built(built):
    """'built' ISO text -> naive local datetime, or None."""
    try:
        dt = datetime.fromisoformat(str(built))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _read_live_snapshot(repo):
    """-> (offer_ids or None, built or None); None ids when missing/corrupt."""
    try:
        with open(os.path.join(repo, LIVE_SNAPSHOT_FILE), encoding="utf-8") as f:
            data = json.load(f)
        ids = data.get("offer_ids")
        if not isinstance(ids, list):
            return None, None
        return ids, data.get("built")
    except (OSError, ValueError, AttributeError):
        return None, None


def live_snapshot_info(repo="."):
    """-> (built_iso or None, count or None) of catalog_live_offer_ids.json, for display."""
    ids, built = _read_live_snapshot(repo)
    return (built, None if ids is None else len(ids))


def refresh_live_snapshot(repo=".", max_age_hours=LIVE_SNAPSHOT_MAX_AGE_HOURS, now=None, fetch=None):
    """Task #202: keep the 'already on Ozon' list behind 'Available' fresh. catalog_status.py (the
    old 10:00 job, retired 2026-11-30) no longer writes it every day. If the snapshot is missing,
    corrupt or older than max_age_hours, page Ozon read-only (/v3/product/list via
    catalog_status.live_offer_ids, or `fetch`) and rewrite it atomically.
    -> (offer_ids or None, built_iso or None, error or None). Never raises; on a failed read the
    old file stays as it is and its ids come back with the error."""
    now = now or datetime.now()
    ids, built = _read_live_snapshot(repo)
    dt = _parse_built(built) if ids is not None else None
    if dt is not None and (now - dt).total_seconds() < max_age_hours * 3600:
        return ids, built, None
    try:
        import catalog_status
        fresh = list((fetch or catalog_status.live_offer_ids)())
        new_built = now.isoformat(timespec="seconds")
        catalog_status.write_live_ids(os.path.join(repo, LIVE_SNAPSHOT_FILE), fresh, new_built)
        return sorted(fresh), new_built, None
    except Exception as e:
        return ids, built, f"{type(e).__name__}: {e}"


def load_listing(repo="."):
    """LISTING_FILE -> {"M&S": {...}, "H&M": {...}} (a brand that was never read is missing); {} when
    the file is missing or broken. Each brand: {read_at, source, pages_read, total_pages,
    products_on_site, complete, stopped, skips, candidates: [...]}. Never raises."""
    try:
        with open(os.path.join(repo, LISTING_FILE), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {b: v for b, v in data.items() if b in BRANDS and isinstance(v, dict)
            and isinstance(v.get("candidates"), list)}


def save_listing(brands, repo="."):
    """Writes the brands read now ({"M&S": {...}}) into LISTING_FILE atomically; a brand not read
    this time keeps its earlier entry. -> the whole saved dict."""
    data = load_listing(repo)
    data.update({b: v for b, v in brands.items() if b in BRANDS})
    data["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = os.path.join(repo, LISTING_FILE)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".listing", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)
    return data


def listing_info(repo="."):
    """{brand: {"read_at", "complete", "products_on_site", "candidates"}} for the app's data label."""
    return {b: {"read_at": v.get("read_at"), "complete": v.get("complete"),
                "products_on_site": v.get("products_on_site"), "candidates": len(v.get("candidates") or [])}
            for b, v in load_listing(repo).items()}


def load_candidates(repo=".", products_csv="products.csv", live_offer_ids=None):
    """Candidates for the plan (the app's preview and the 03:00 job), minus the products already on
    Ozon. Per brand: the last read of its all-products page (LISTING_FILE) when there is one, else
    the older cached data (M&S products.csv, H&M hm_inventory.json). live_offer_ids: a fresh list
    from Ozon (the 03:00 job) -- else the catalog_live_offer_ids.json snapshot, plus the offers
    created today (new_items_submitted.json). Real run 2026-11-27: the snapshot was from the day
    before, the plan still counted ~800 offers uploaded that day and gave the whole 1000 to underwear."""
    import daily_plan
    live = list(live_offer_ids or [])
    if live_offer_ids is None:
        try:
            with open(os.path.join(repo, LIVE_SNAPSHOT_FILE), encoding="utf-8") as f:
                live = json.load(f).get("offer_ids") or []
        except (OSError, ValueError, AttributeError):
            pass
        try:
            with open(os.path.join(repo, daily_plan.NEW_ITEMS_LOG), encoding="utf-8") as f:
                live += json.load(f).get("new_offer_ids") or []
        except (OSError, ValueError, AttributeError):
            pass
    listing = load_listing(repo)
    if "M&S" in listing:
        import ms_listing
        tokens = ms_listing.ozon_tokens(live)
        ms = [c for c in listing["M&S"]["candidates"] if not ms_listing.on_ozon(c, tokens)]
    else:
        ms = ms_candidates_from_csv(os.path.join(repo, products_csv), live_ms_tokens(live),
                                    daily_plan.category_label_for_name)
    if "H&M" in listing:
        arts = live_hm_tokens(live)
        hm = [c for c in listing["H&M"]["candidates"] if str(c.get("article")) not in arts]
    else:
        inv = None
        try:
            with open(os.path.join(repo, "hm_inventory.json"), encoding="utf-8") as f:
                inv = json.load(f)
        except (OSError, ValueError):
            pass
        hm = hm_candidates_from_inventory(inv, live_hm_tokens(live))
    return ms + hm


def plan_day_from_rules(rules, candidates):
    """The daily_plan-shaped day the job uses: {"total", "allocations": {brand: {label: n}},
    "fill_remainder": False}."""
    plan = build_plan(rules, candidates)
    allocs = {}
    for cat, n in plan["allocation"].items():
        b, l = cat.split("/", 1)
        allocs.setdefault(b, {})[l] = n
    return {"total": rules.get("daily_offers") or 0, "allocations": allocs, "fill_remainder": False}, plan
