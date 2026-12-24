"""
Local product list of the M&S and H&M sites (owner 2026-12-15: "make a list of products and keep local so
daily job doesnt look for what to add"). Scheduled task OzonSales_ProductList, daily 00:15
(run_product_list.bat, registered by install_product_list_task.py).

Reads LISTING pages only (no product page):
  M&S  https://www.marksandspencer.com.tr/tum-urunler/                       (ms_listing.scan, ~185 pages)
  H&M  SOURCES_HM: women view-all, men view-all, women / men accessories, women / men sport (~407 pages)
and writes:
  * site_products.json (gitignored, atomic): {version, built_at, sources {url: {brand, pages_read,
    total_pages, products, complete, stopped}}, products [one per product: brand, key, article, sku, url,
    name, department, category, ozon_type, ozon_type_id, label, supported, sizes, offers, price_try,
    on_ozon, source]}, table [the app's rows, see table_rows()], ozon {live, live_in_stock, read_at}}
  * site_products_hm_pages.json: the H&M women view-all pages as read ({"<page>": [hits], "total": n}); the
    03:00 job's hm_candidates() reads them through CachedListing instead of H&M (pages_for_job()).
  * new_products_listing.json (product_rules.save_listing, the same entry the 03:00 job's scan wrote): each
    brand's candidates = supported (Women, a category the job builds) products not on Ozon (archived offers
    count as on Ozon) with a size in stock. So run_new_products.py, the app's plan preview and the
    new-products-all-products check work unchanged.
Ozon (read-only): every offer_id incl. archived (/v3/product/list ALL + ARCHIVED) for "on Ozon", and
/v3/product/info/list over the non-archived ones for the table's "Ozon live" / "Ozon live in stock" per brand
x type_id.

A brand whose pages can't be read keeps its last saved products / listing entry. H&M reads stop after
HM_BLOCK_STOP blocked (403/429) reads in a row (one fresh session in between) -- the 30-min H&M stock job
needs H&M too. The H&M Chrome lock is shared with that job (HMBrowser waits for it).

    python site_products.py              read the sites + Ozon, save everything
    python site_products.py --table      rebuild the table from the saved list (no site / Ozon call)
Last line: "Done. Product list <date>: M&S N products (C candidates), H&M M products (D candidates), ..."
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
LIST_FILE = "site_products.json"
HM_PAGES_FILE = "site_products_hm_pages.json"
MS_SOURCE = "https://www.marksandspencer.com.tr/tum-urunler/"
HM_BASE = "https://www2.hm.com"
HM_WOMEN_ALL = "/tr_tr/kadin/urune-gore-satin-al/view-all.html"   # = run_new_products.HM_ALL_PRODUCTS_PATH
HM_MEN_ALL = "/tr_tr/erkek/urune-gore-satin-al/view-all.html"     # = run_new_products.HM_MEN_ALL_PRODUCTS_PATH
JOB_PATHS = (HM_WOMEN_ALL, HM_MEN_ALL)   # the pages the 03:00 job reads its H&M products from (cached here)
SOURCES_HM = [HM_WOMEN_ALL,
              "/tr_tr/erkek/urune-gore-satin-al/view-all.html",
              "/tr_tr/kadin/aksesuar/hepsini-incele.html",
              "/tr_tr/kadin/spor/hepsini-incele.html",
              "/tr_tr/erkek/spor/hepsini-incele.html",
              "/tr_tr/erkek/aksesuar/hepsini-incele.html"]
HM_MAX_PAGES = 400
HM_BLOCK_STOP = 10
# Task #474 (2026-12-24: H&M view-all pages 118/125/127 hung 8-14 min each, the parent killed the step at 60 min
# and nothing was saved, M&S included). The list stops reading H&M SITE_LIST_MAX_MINUTES after it started and
# still saves everything; run_new_products.PRODUCT_LIST_TIMEOUT_S stays well above it.
SITE_LIST_MAX_MINUTES = 70
HM_STUCK_RETRIES = 5      # listing pages per run that get one fresh session + one retry after a stuck tab
FRESH_HOURS = 30          # the 03:00 job uses the list when it was built at most this long ago


def log(msg=""):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _path(name, repo=None):
    return os.path.join(repo or HERE, name)


def _write_json(path, data, indent=None):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".siteproducts",
                               suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def load(repo=None):
    """The saved list, or {} (missing / broken). Never raises."""
    try:
        with open(_path(LIST_FILE, repo), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def age_hours(data, now=None):
    try:
        built = datetime.fromisoformat(data["built_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return ((now or datetime.now()) - built).total_seconds() / 3600


def pages_for_job(repo=None, max_age_hours=FRESH_HOURS, now=None):
    """-> ({(HM_WOMEN_ALL, page): (hits, total)}, built_at) for run_new_products' CachedListing when the list is
    fresh and its women view-all read was complete, else ({}, None). Never raises."""
    data = load(repo)
    a = age_hours(data, now)
    src = (data.get("sources") or {}).get(HM_BASE + HM_WOMEN_ALL) or {}
    if a is None or a > max_age_hours or not src.get("complete"):
        return {}, None
    try:
        with open(_path(HM_PAGES_FILE, repo), encoding="utf-8") as f:
            raw = json.load(f)
        by_path = raw.get("paths") or {HM_WOMEN_ALL: raw}   # before 2026-12-15 16:00: the women's pages only
        pages = {}
        for path, d in by_path.items():
            total = int(d["total"])
            pages.update({(path, int(p)): (hits, total) for p, hits in d["pages"].items()})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, None
    return pages, data.get("built_at")


def listing_is_fresh(repo=None, max_age_hours=FRESH_HOURS, now=None):
    """True when the list (and so new_products_listing.json) was built at most max_age_hours ago and both
    brands' main pages were read completely: the 03:00 job then doesn't read the sites to find products."""
    data = load(repo)
    a = age_hours(data, now)
    if a is None or a > max_age_hours:
        return False
    srcs = data.get("sources") or {}
    return all((srcs.get(u) or {}).get("complete") for u in (MS_SOURCE, HM_BASE + HM_WOMEN_ALL))


# --- Ozon (read-only) -------------------------------------------------------------------------------------

def ozon_ids(call, visibility):
    ids, last = [], ""
    while True:
        p = {"filter": {"visibility": visibility}, "limit": 1000}
        if last:
            p["last_id"] = last
        res = call("/v3/product/list", p)["result"]
        ids += [i["offer_id"] for i in res["items"]]
        last = res.get("last_id")
        if not last or not res["items"]:
            return ids


def ozon_live_by_type(call, live_ids):
    """{(brand, type_id): [live, live_in_stock]} over the non-archived offers."""
    import daily_plan
    out = defaultdict(lambda: [0, 0])
    for i in range(0, len(live_ids), 1000):
        res = call("/v3/product/info/list", {"offer_id": live_ids[i:i + 1000]})
        for it in res.get("items") or []:   # flat response (CLAUDE.md "Known Ozon API quirks")
            b = daily_plan.brand_for_offer_id(it.get("offer_id"))
            stocks = (it.get("stocks") or {}).get("stocks") or []
            c = out[(b, it.get("type_id"))]
            c[0] += 1
            c[1] += sum(s.get("present", 0) or 0 for s in stocks) > 0
    return out


# --- sites ------------------------------------------------------------------------------------------------

def read_ms(log=log):
    import crawler
    import ms_listing

    def get(url):
        r = crawler.scraper.get(url, timeout=30)
        r.raise_for_status()
        return r.text
    cards, st = ms_listing.scan(get, log=log)
    return cards, st


def ms_products(cards):
    import site_categories as sc
    out = []
    for c in cards:
        cat = sc.classify("M&S", c.get("name"), url=c.get("url"))
        out.append({"brand": "M&S", "key": c["url"], "article": c.get("article"), "sku": c.get("sku"),
                    "colour": c.get("colour") or "",
                    "url": c["url"], "name": c.get("name") or "", **cat, "sizes": len(c.get("sizes") or []),
                    "offers": c.get("offers") or 0, "price_try": c.get("price"), "source": MS_SOURCE})
    return out


def _stuck_tab(e, blocked_cls):
    """A listing read that failed because the tab got stuck (status 0: AbortError, "Execution context was
    destroyed", a timeout), not a block and not a page without a listing."""
    if isinstance(e, blocked_cls):
        return False
    text = str(e)
    if "no product listing" in text:
        return False
    return "'status': 0" in text or not text.startswith("/")


def read_hm(log=log, paths=SOURCES_HM, deadline=None, max_minutes=None, clock=time.monotonic):
    """-> (hits {article: (hit, [paths])} in first-seen order, the JOB_PATHS pages {path: {page: hits}}, their
    total pages {path: n}, sources {url: stats}).
    deadline: a clock() value; past it no further listing page is read, the current source and every later one
    get stopped "time limit (N min)" and what was read is returned (task #474). A page that fails with a stuck
    tab (status 0) gets one fresh session and one retry, at most HM_STUCK_RETRIES times a run."""
    from hm_site import HMBrowser, HMBlocked
    hits, women_pages, women_total, sources = {}, {}, {}, {}
    limit_text = f"time limit ({max_minutes} min)" if max_minutes else "time limit"
    with HMBrowser(hidden=True) as hm:
        streak, fresh_used, stop, stuck_used = 0, False, False, 0
        for i, path in enumerate(paths):
            st = {"brand": "H&M", "pages_read": 0, "total_pages": None, "products": 0, "complete": False,
                  "stopped": None}
            sources[HM_BASE + path] = st
            if stop:
                st["stopped"] = stop if stop == limit_text else "H&M blocked an earlier page"
                continue
            page, total, retried = 1, 1, False
            while page <= min(total, HM_MAX_PAGES):
                if deadline is not None and clock() >= deadline:
                    st["stopped"] = stop = limit_text
                    log(f"  H&M: stopping the listing read, the product list has run {max_minutes or '?'} min "
                        f"(limit {max_minutes or '?'} min); {len(paths) - i} source(s) not finished")
                    break
                try:
                    page_hits, total = hm.listing(path, page)
                except Exception as e:
                    log(f"  ! H&M {path} page {page}: {str(e)[:160]}")
                    if not retried and stuck_used < HM_STUCK_RETRIES and _stuck_tab(e, HMBlocked):
                        stuck_used += 1
                        retried = True
                        log(f"  H&M: the tab got stuck - fresh session and one retry of page {page} "
                            f"({stuck_used}/{HM_STUCK_RETRIES})")
                        try:
                            hm.fresh_session()
                        except Exception as e2:
                            log(f"  H&M: fresh session failed: {type(e2).__name__}: {str(e2)[:120]}")
                        continue
                    retried = False
                    if isinstance(e, HMBlocked):
                        streak += 1
                        if streak >= HM_BLOCK_STOP:
                            if fresh_used:
                                st["stopped"] = stop = "blocked"
                                break
                            fresh_used, streak = True, 0
                            hm.fresh_session()
                            continue
                    if st["total_pages"] is None:
                        st["stopped"] = "first page unreadable"
                        break
                    page += 1
                    continue
                streak, retried = 0, False
                if not page_hits and not total:
                    st["stopped"] = "no product listing"
                    break
                st["pages_read"] += 1
                st["total_pages"] = total
                if path in JOB_PATHS:
                    women_pages.setdefault(path, {})[page] = page_hits
                    women_total[path] = total
                for h in page_hits:
                    a = h.get("articleCode")
                    if not a:
                        continue
                    if a not in hits:
                        hits[a] = (h, [])
                    if path not in hits[a][1]:
                        hits[a][1].append(path)
                        st["products"] += 1
                if page % 25 == 0:
                    log(f"  H&M {path}: page {page}/{total}, {len(hits)} products so far")
                page += 1
            st["complete"] = bool(st["total_pages"]) and page > st["total_pages"] and not st["stopped"]
            log(f"H&M {path}: {st['pages_read']}/{st['total_pages'] or '?'} pages, {st['products']} products"
                + ("" if st["complete"] else f" -- NOT complete ({st['stopped'] or 'unreadable pages'})"))
    return hits, women_pages, women_total, sources


def hm_products(hits):
    import hm_catalog as hc
    import site_categories as sc
    out = []
    for article, (h, paths) in hits.items():
        men = all("/erkek/" in p for p in paths)
        rec = hc.summarize_hit(h, men=men)
        cat = sc.classify("H&M", rec.get("title"), rec.get("type_id"), men=men)
        out.append({"brand": "H&M", "key": article, "article": article, "sku": None,
                    "url": f"{HM_BASE}/tr_tr/productpage.{article}.html", "name": rec.get("title") or "", **cat,
                    "sizes": len(rec["sizes"]), "offers": sum(1 for s in rec["sizes"] if s["stock"] > 0),
                    "price_try": rec.get("price_try"), "source": HM_BASE + paths[0],
                    "women_all": HM_WOMEN_ALL in paths, "men_all": HM_MEN_ALL in paths, "_rec": rec})
    return out


# --- candidates and table ---------------------------------------------------------------------------------

def ms_candidates(products, all_ids, live_ids=None, repo=None, log=None):
    """The 03:00 job's M&S candidates (same shape as ms_listing.candidates) and skip counts.
    Owner 2026-12-22: "on Ozon" is decided per colour (colour_on_ozon.RULE_TEXT). Each product gets `on_ozon`
    and `ozon_colour` (why); a new colour of a product already on Ozon is a candidate like a new product. The
    colour names of this list are added to the known M&S colour names first (ms_colour_names.json)."""
    import colour_on_ozon as co
    import ms_listing
    colours = [p.get("colour") for p in products if p.get("colour")]
    if colours:
        _n, err = co.save_known(colours, repo, now=datetime.now().isoformat(timespec="seconds"))
        if err and log:
            log(f"WARNING: {co.KNOWN_FILE} not saved: {err}")
    tokens = ms_listing.with_colours(ms_listing.ozon_tokens(all_ids), all_ids, live_ids, colours)
    out, skips = [], Counter()
    for p in products:
        card = {"article": p["article"], "sku": p["sku"], "colour": p.get("colour")}
        p["on_ozon"], p["ozon_colour"] = ms_listing.ozon_verdict(card, tokens)
        if p["on_ozon"]:
            skips["already on Ozon"] += 1
        elif not p["supported"]:
            skips["not a category the job adds" if p["label"] is None else f"{p['department']} product"] += 1
        elif p["offers"] <= 0:
            skips["no size in stock"] += 1
        else:
            out.append({"brand": "M&S", "key": p["url"], "url": p["url"], "article": p["article"], "sku": p["sku"],
                        "name": p["name"], "label": p["label"], "cost_try": p["price_try"], "offers": p["offers"]}
                       | ms_listing.new_colour_keys(card, p["ozon_colour"]))
    if log:
        log(co.summary_line(co.summary(products)))
    return out, dict(skips)


def colour_check(products):
    """What the list says about "on Ozon per colour" (saved as the list's ozon.colour_check; the health check
    on-ozon-colour reads it): the rule's date, M&S counts by reason (colour_on_ozon.summary) and, for H&M, the
    products on Ozon whose key is not a 10-digit article (must be 0: an H&M article is one colour)."""
    import colour_on_ozon as co
    ms = [p for p in products if p.get("brand") == "M&S"]
    hm = [p for p in products if p.get("brand") == "H&M"]
    return {"rule": co.RULE_DATE, "M&S": co.summary(ms),
            "H&M": {"products": len(hm), "on_ozon": sum(1 for p in hm if p.get("on_ozon")),
                    "not_by_article": sum(1 for p in hm if p.get("on_ozon")
                                          and not re.fullmatch(r"\d{10}", str(p.get("article") or "")))}}


def hm_candidates(products, all_ids):
    """The 03:00 job's H&M candidates (same shape as run_new_products.hm_scan's): women view-all products the
    job can build, not on Ozon (archived included), with hm_catalog.skip_reason() None."""
    import hm_catalog as hc
    import hm_inventory as hi
    import product_rules as pr
    import site_categories as sc
    live = set(hi.live_hm_articles()) | pr.live_hm_tokens(all_ids)
    out, skips = [], Counter()
    for p in products:
        rec = p["_rec"]
        p["on_ozon"] = p["article"] in live
        why = hc.skip_reason(rec, live)
        on_job_page = p["women_all"] if p["department"] == sc.WOMEN else p.get("men_all")
        if not why and not (p["supported"] and on_job_page):
            why = "not a category the job adds" if p["label"] is None else f"{p['department']} product"
        if why:
            skips[why] += 1
            continue
        out.append({"brand": "H&M", "key": p["article"], "article": p["article"], "url": p["url"],
                    "name": p["name"], "label": p["label"], "cost_try": rec.get("price_try"),
                    "offers": len(hc.sellable_sizes(rec))})
    return out, dict(skips)


def table_rows(products, live_by_type):
    """One row per department x category x brand, in the app's / Excel's order: Women, Men, Kids, Shoes,
    Accessories, Beauty, Home, Pets; inside a department by offers in stock, then Ozon live. live_by_type
    {(brand, type_id): [live, in_stock]} is shown on the Women row of that type (the job's own category first;
    another row with the same Ozon type -- e.g. Sweatpants -> Trousers -- shows 0), and an Ozon type with live
    offers but no product on the sites gets an "on Ozon only" row. Pure."""
    import site_categories as sc
    agg = {}
    for p in products:
        k = (p["department"], p["category"], p["brand"])
        r = agg.get(k)
        if r is None:
            r = agg[k] = {"department": k[0], "category": k[1], "brand": k[2], "ozon_type": p["ozon_type"],
                          "label": p.get("label"),
                          "ozon_type_id": p["ozon_type_id"], "supported": p["supported"], "products": 0,
                          "offers": 0, "offers_in_stock": 0, "not_on_ozon": 0, "live": 0, "live_in_stock": 0,
                          "sources": Counter(), "examples": []}
        r["products"] += 1
        r["offers"] += p.get("sizes") or 0
        r["offers_in_stock"] += p.get("offers") or 0
        r["not_on_ozon"] += not p.get("on_ozon")
        r["sources"][p["source"]] += 1
        if len(r["examples"]) < 3 and p["name"] and p["name"] not in r["examples"]:
            r["examples"].append(p["name"])
    left = {k: list(v) for k, v in (live_by_type or {}).items()}
    order = sorted(agg.values(), key=lambda r: (not r["supported"], r["category"] != r["ozon_type"]))
    for r in order:
        if r["department"] != sc.WOMEN or r["ozon_type_id"] is None:
            continue
        got = left.pop((r["brand"], r["ozon_type_id"]), None)
        if got:
            r["live"], r["live_in_stock"] = got
    names = {}
    for p in products:
        if p.get("ozon_type_id") is not None:
            names.setdefault(p["ozon_type_id"], p["ozon_type"])
    for (brand, tid), (live, ins) in left.items():
        if not live or brand not in ("M&S", "H&M"):
            continue
        label = names.get(tid) or sc.LABEL_TYPE_NAMES.get(tid) or f"Ozon type {tid}"
        agg[(sc.WOMEN, label, brand, "ozon")] = {
            "department": sc.WOMEN, "category": label, "brand": brand, "ozon_type": label, "ozon_type_id": tid,
            "supported": False, "products": 0, "offers": 0, "offers_in_stock": 0, "not_on_ozon": 0, "live": live,
            "live_in_stock": ins, "sources": Counter(), "examples": []}
    dep = {d: i for i, d in enumerate(sc.DEPARTMENTS)}
    rows = []
    for r in agg.values():
        r = dict(r)
        r["url"] = r.pop("sources").most_common(1)[0][0] if r["sources"] else ""
        r["key"] = sc.row_key(r["department"], r["brand"], r["category"], r["supported"], r.get("label"))
        rows.append(r)
    rows.sort(key=lambda r: (dep.get(r["department"], 99), -r["offers_in_stock"], -r["live"], r["category"],
                             r["brand"]))
    return rows


# --- run --------------------------------------------------------------------------------------------------

def build(repo=None, log=log, max_minutes=SITE_LIST_MAX_MINUTES, clock=time.monotonic):
    """Read the sites and Ozon, save the list, the H&M pages and the job's listing. -> summary dict.
    max_minutes (task #474): the H&M listing read stops that long after the build started (None = no limit);
    the M&S entry of new_products_listing.json is saved as soon as M&S has been read."""
    import product_rules as pr
    from ozon_client import call
    started = datetime.now()
    deadline = clock() + max_minutes * 60 if max_minutes else None
    old = load(repo)
    old_products = old.get("products") or []
    summary = {"M&S": None, "H&M": None, "errors": []}
    log("Ozon: reading every offer_id (incl. archived) ...")
    live_ids = ozon_ids(call, "ALL")
    all_ids = live_ids + ozon_ids(call, "ARCHIVED")
    log(f"Ozon: {len(live_ids):,} live, {len(all_ids) - len(live_ids):,} archived")
    sources = dict(old.get("sources") or {})
    brands_listing, products = {}, []

    try:
        log(f"M&S: reading {MS_SOURCE} ...")
        t0 = time.time()
        cards, st = read_ms(log)
        if not st.get("pages_read"):
            raise RuntimeError(f"no page read ({st.get('stopped') or 'no products'})")
        ms = ms_products(cards)
        cands, skips = ms_candidates(ms, all_ids, live_ids, repo, log)
        sources[MS_SOURCE] = {"brand": "M&S", "pages_read": st["pages_read"], "total_pages": st.get("total_pages"),
                              "products": len(ms), "complete": bool(st.get("complete")), "stopped": st.get("stopped")}
        brands_listing["M&S"] = dict(st, read_at=started.isoformat(timespec="seconds"), source=MS_SOURCE,
                                     products_read=len(cards), skips=skips,
                                     minutes=round((time.time() - t0) / 60, 1), candidates=cands,
                                     via="site_products.py")
        products += ms
        summary["M&S"] = (len(ms), len(cands))
        log(f"M&S: {len(ms):,} products, {len(cands):,} candidates; skipped {skips}")
        try:   # task #474: a later H&M stall or kill no longer loses the M&S read
            pr.save_listing({"M&S": brands_listing["M&S"]}, repo or HERE)
            log("M&S listing saved (new_products_listing.json)")
        except Exception as e:
            log(f"WARNING: M&S listing not saved early: {type(e).__name__}: {str(e)[:200]}")
    except Exception as e:
        log(f"! M&S not read: {type(e).__name__}: {str(e)[:200]} -- keeping the last saved M&S products")
        summary["errors"].append(f"M&S: {type(e).__name__}: {str(e)[:200]}")
        products += [p for p in old_products if p.get("brand") == "M&S"]

    try:
        log("H&M: reading the 6 all-products pages ...")
        t0 = time.time()
        hits, women_pages, women_total, hm_sources = read_hm(log, deadline=deadline, max_minutes=max_minutes,
                                                             clock=clock)
        sources.update(hm_sources)
        if not hits:
            raise RuntimeError("no product read")
        hm = hm_products(hits)
        cands, skips = hm_candidates(hm, all_ids)
        w = hm_sources.get(HM_BASE + HM_WOMEN_ALL) or {}
        if women_pages.get(HM_WOMEN_ALL):
            _write_json(_path(HM_PAGES_FILE, repo), {
                "read_at": started.isoformat(timespec="seconds"),
                "paths": {path: {"total": women_total[path], "pages": {str(k): v for k, v in pp.items()}}
                          for path, pp in women_pages.items()}})
            brands_listing["H&M"] = {"read_at": started.isoformat(timespec="seconds"),
                                     "source": HM_BASE + HM_WOMEN_ALL, "pages_read": w.get("pages_read"),
                                     "total_pages": w.get("total_pages"),
                                     "products_read": sum(1 for p in hm if p["women_all"]),
                                     "men_products_read": sum(1 for p in hm if p.get("men_all")),
                                     "complete": bool(w.get("complete")), "stopped": w.get("stopped"),
                                     "skips": skips, "minutes": round((time.time() - t0) / 60, 1),
                                     "candidates": cands, "via": "site_products.py"}
        for p in hm:
            p.pop("_rec", None)
        products += hm
        summary["H&M"] = (len(hm), len(cands))
        log(f"H&M: {len(hm):,} products, {len(cands):,} candidates; skipped {skips}")
    except Exception as e:
        log(f"! H&M not read: {type(e).__name__}: {str(e)[:200]} -- keeping the last saved H&M products")
        summary["errors"].append(f"H&M: {type(e).__name__}: {str(e)[:200]}")
        products += [p for p in old_products if p.get("brand") == "H&M"]

    log("Ozon: reading live offers' categories and stock ...")
    try:
        live_by_type = ozon_live_by_type(call, live_ids)
    except Exception as e:
        log(f"! Ozon categories not read: {type(e).__name__}: {e}")
        summary["errors"].append(f"Ozon info: {type(e).__name__}")
        live_by_type = {}
    rows = table_rows(products, live_by_type)
    data = {"version": 1, "built_at": started.isoformat(timespec="seconds"),
            "finished_at": datetime.now().isoformat(timespec="seconds"), "sources": sources,
            "ozon": {"live": len(live_ids), "archived": len(all_ids) - len(live_ids),
                     "colour_check": colour_check(products)},
            "table": rows, "products": products}
    _write_json(_path(LIST_FILE, repo), data)
    if brands_listing:
        pr.save_listing(brands_listing, repo or HERE)
    summary["rows"] = len(rows)
    _sync_product_db(data, [b for b in ("M&S", "H&M") if summary[b] is not None], True, repo, log)
    return summary


def _sync_product_db(data, brands, mark_seen, repo=None, log=log):
    """Task #436: bring product_db.sqlite in line with the list (no site / Ozon call). One log line, the
    summary or a WARNING; never raises and never changes the job's result."""
    try:
        import product_db
        result, err = product_db.sync_from_site_products(data, datetime.now(), path=product_db.db_path(repo),
                                                         brands=brands, mark_seen=mark_seen)
        if err:
            raise RuntimeError(err)
        log(product_db.summary_line(result))
    except Exception as e:
        try:
            log(f"WARNING: product database not updated: {type(e).__name__}: {str(e)[:200]}")
        except Exception:
            pass


def recount(repo=None, log=log):
    """--recount: after a category rule change, the table AND the job's candidates again from the saved
    products and the saved H&M pages. Reads no M&S or H&M page; reads Ozon's offer ids (read-only) to leave
    out what is on Ozon. -> {brand: candidates}."""
    import product_rules as pr
    from ozon_client import call
    rebuild_table(repo)
    data = load(repo)
    live_ids = ozon_ids(call, "ALL")
    all_ids = live_ids + ozon_ids(call, "ARCHIVED")
    listing, out, new = pr.load_listing(repo or HERE), {}, {}
    ms = [p for p in data.get("products") or [] if p.get("brand") == "M&S"]
    if ms and isinstance(listing.get("M&S"), dict):
        cands, skips = ms_candidates(ms, all_ids, live_ids, repo, log)
        new["M&S"] = dict(listing["M&S"], candidates=cands, skips=skips)
        out["M&S"] = len(cands)
    try:
        with open(_path(HM_PAGES_FILE, repo), encoding="utf-8") as f:
            saved = json.load(f).get("paths") or {}
    except (OSError, ValueError):
        saved = {}
    hits = {}
    for path, entry in saved.items():
        for _page, page_hits in sorted((entry.get("pages") or {}).items(), key=lambda kv: int(kv[0])):
            for h in page_hits:
                a = h.get("articleCode")
                if a:
                    hits.setdefault(a, (h, []))
                    if path not in hits[a][1]:
                        hits[a][1].append(path)
    hm_fresh = []
    if hits and isinstance(listing.get("H&M"), dict):
        hm_fresh = hm_products(hits)
        cands, skips = hm_candidates(hm_fresh, all_ids)
        new["H&M"] = dict(listing["H&M"], candidates=cands, skips=skips)
        out["H&M"] = len(cands)
    if new:
        pr.save_listing(new, repo or HERE)
    log(f"Recount: candidates {out}")
    # task #436: the product database follows the new classification and "on Ozon" (no site was read, so
    # last_seen / gone are left alone); the fresh H&M on_ozon is copied in memory only
    try:
        on_ozon = {p["article"]: p.get("on_ozon") for p in hm_fresh}
        for p in data.get("products") or []:
            if p.get("brand") == "H&M" and on_ozon.get(p.get("article")) is not None:
                p["on_ozon"] = on_ozon[p["article"]]
    except Exception:
        pass
    # owner 2026-12-22: the per-colour "on Ozon" answers of this recount are saved with the list
    try:
        data.setdefault("ozon", {})["colour_check"] = colour_check(data.get("products") or [])
        _write_json(_path(LIST_FILE, repo), data)
    except Exception as e:
        log(f"WARNING: colour check not saved with the list: {type(e).__name__}: {e}")
    _sync_product_db(data, None, False, repo, log)
    return out


def rebuild_table(repo=None):
    """--table: the table again from the saved products (e.g. after a category rule change); keeps the Ozon
    live numbers of the saved rows. No site or Ozon call."""
    data = load(repo)
    live = {}
    for r in data.get("table") or []:
        if r.get("live") and r.get("ozon_type_id") is not None:
            k = (r["brand"], r["ozon_type_id"])
            live[k] = [live.get(k, [0, 0])[0] + r["live"], live.get(k, [0, 0])[1] + r["live_in_stock"]]
    import hm_catalog as hc
    import site_categories as sc
    for p in data.get("products") or []:
        type_id = hc.classify(p["name"])[1] if p["brand"] == "H&M" else None
        men = p["brand"] == "H&M" and "/erkek/" in (p.get("source") or "") and not p.get("women_all")
        p.update(sc.classify(p["brand"], p["name"], type_id, men=men, url=p.get("url")))
    data["table"] = table_rows(data.get("products") or [], live)
    _write_json(_path(LIST_FILE, repo), data)
    return len(data["table"])


EXCEL_COLUMNS = (("department", "Department", 12), ("category", "Category", 24), ("brand", "Brand", 7),
                 ("ozon_type", "Ozon category", 26), ("products", "Products", 10), ("offers", "Offers", 9),
                 ("offers_in_stock", "Offers w stock>0", 15), ("live", "Ozon live", 10),
                 ("live_in_stock", "Ozon live in stock", 16), ("url", "Category URL", 45),
                 ("examples", "Examples", 90))


def export_excel(path, repo=None, rules=None):
    """The table as an .xlsx (owner's column order, the URL a clickable link) plus the job's priority."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    import product_rules as pr
    data = load(repo)
    rules = rules or pr.load_rules(_path(pr.RULES_FILE, repo))
    wb = Workbook()
    ws = wb.active
    ws.title = "By brand"
    ws.append([h for _k, h, _w in EXCEL_COLUMNS] + ["Priority"])
    for r in data.get("table") or []:
        ws.append([" | ".join(r.get(k) or []) if k == "examples" else r.get(k) for k, _h, _w in EXCEL_COLUMNS]
                  + [pr.priority_of_key(rules, r["key"])])
        url = r.get("url")
        if url:
            c = ws.cell(row=ws.max_row, column=[k for k, _h, _w in EXCEL_COLUMNS].index("url") + 1)
            c.hyperlink, c.font = url, Font(color="0563C1", underline="single")
    for i, (_k, _h, w) in enumerate(EXCEL_COLUMNS + (("p", "", 10),), 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    ws.freeze_panes, ws.auto_filter.ref = "A2", ws.dimensions
    wb.save(path)
    return ws.max_row - 1


def done_line(summary, today=None):
    def part(b):
        v = summary.get(b)
        return f"{b} {v[0]:,} products ({v[1]:,} candidates)" if v else f"{b} not read (last list kept)"
    tail = f"; errors: {'; '.join(summary['errors'])}" if summary.get("errors") else ""
    return (f"Done. Product list {today or datetime.now():%Y-%m-%d}: {part('M&S')}, {part('H&M')}, "
            f"{summary.get('rows', 0)} table rows{tail}.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--table", action="store_true", help="rebuild only the table from the saved list")
    ap.add_argument("--recount", action="store_true",
                    help="table and the job's candidates again from the saved list (no M&S / H&M read)")
    ap.add_argument("--repo", default=HERE)
    ap.add_argument("--excel", metavar="PATH", help="write the saved table as an .xlsx (no site / Ozon call)")
    ap.add_argument("--max-minutes", type=int, default=SITE_LIST_MAX_MINUTES,
                    help=f"stop reading H&M listing pages this many minutes after the start and save what was "
                         f"read (default {SITE_LIST_MAX_MINUTES}; 0 = no limit)")
    a = ap.parse_args(argv)
    sys.path.insert(0, a.repo)
    os.chdir(a.repo)
    if a.excel:
        print(f"Done. {export_excel(a.excel, a.repo)} rows -> {a.excel}")
        return 0
    if a.recount:
        out = recount(a.repo)
        print(f"Done. Product list recount: {out}")
        return 0
    if a.table:
        n = rebuild_table(a.repo)
        print(f"Done. Product list table rebuilt: {n} rows.")
        return 0
    summary = build(a.repo, max_minutes=a.max_minutes or None)
    print(done_line(summary), flush=True)
    return 1 if summary["M&S"] is None and summary["H&M"] is None else 0


if __name__ == "__main__":
    sys.exit(main())
