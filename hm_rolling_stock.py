"""
H&M stock around the clock (task #401, owner 2026-12-14): every live H&M product is checked at least once
every 72 hours by a short run every 30 minutes, with nothing popping up on screen. It replaces the 02:00
burst (refresh_hm_stock.py read ~1,000 product pages in one go; since 2026-12-08 H&M blocked it most
mornings, so nothing was pushed and the price job skipped H&M).

Scheduled as OzonSales_HMRollingStock (install_hm_rolling_task.py; pythonw.exe hidden_launch.pyw
run_hm_rolling_stock.bat [dryrun|apply], every 30 min for 24 h). Dry run by default; --apply pushes.

Each run (settings: product_register DEFAULT_SETTINGS["H&M"]["stock"], optionally product_register_settings.json):
 0. Quiet hours (owner 2026-12-15, settings quiet_hours, default 00:05-05:00 since 2026-12-16, was 02:30-06:00):
    a run starting then is skipped at once ("skipped (quiet hours 00:05-05:00: ...)", a history line, no lock,
    no Ozon or H&M call), so the new-products job (00:10, H&M read slowly until 04:30) has H&M to itself; no run window is planned in them. --ignore-quiet-hours (manual).
 1. Run lock hm_rolling.lock (hm_chrome_lock, no wait): a run still going -> this one is skipped.
 2. Live H&M offers Ozon created (refresh_hm_stock.live_hm_offer_ids, /v3/product/list). The products
    list's H&M rows are synced to them under its lock (product_register.sync_hm_offers: join / leave,
    live_sources["H&M"]); new run windows are planned for products without one (hm_rolling_schedule).
 3. Plan: the due products (unit = the 7-digit H&M product, one product page; never-checked first, then the
    oldest due) and this run's share of the category pages: HM_STOCK_LISTING_PATHS (every women's product,
    277 pages on 2026-12-14), read in full every listing_pass_hours (24): ceil(pages / 48) per run, 1-20
    (about 6). The cursor lives in hm_rolling_state.json. view-all answering 404 or without a listing ->
    the pass reads hm_catalog.HM_SECTIONS instead.
 4. Browser: hm_site.HMBrowser(hidden=True, window=chrome_window ("hidden", task #422), lock_wait_s=60,
    fresh_start=True): Chrome off the screen with its windows hidden (no window, no taskbar button, no focus),
    a new H&M session (cookies cleared) and the home page. The browser's window_stats go to the history
    line's chrome_window (null when no browser was opened). The H&M Chrome held by another job (the
    03:00 new products) for 60 s -> this run is skipped.
 5. Category pages first. Every hit whose articleCode is a live article gives a read_product-shaped result
    (sizes {art: {norm_size(name): sizeCode}}, avail = stock 1 or 2, few = stock 1, prices {art: lowest
    positive TRY price}) and refresh_hm_stock.decide() runs per offer. A category page never gives
    product_gone or colour_gone. A hit without usable sizes is ignored. A listing answering 403/429 -> one
    fresh session and one retry; still blocked -> no more category pages this run (the cursor stays).
 6. Product pages (HMBrowser.read_stock: refresh_hm_stock.read_product with #372's session rules) for the
    due products whose due articles weren't seen on this run's category pages, or that have an article
    without saved page facts in task #397's store (hm_product_facts.json; the facts of every product page
    read are saved there again, refresh_hm_stock.save_page_facts). Stops when product pages are blocked,
    after max_product_pages_per_run (20) or after run_max_minutes (20). No 10/15/60 min block waits.
 7. Not read (blocked, cap, time, read error): the product stays due (next_due unchanged), its check gets
    last_attempt {at, result not_readable, detail}; nothing is pushed for it, its Ozon stock stays. There is
    no 20% abort.
 8. --apply: only the offers of the products checked this run: urgency_stock() (0/1/2) ->
    warehouse_routing.build_routed_stock_updates -> refresh_live_stock.push_stock_updates (Ozon's stock read
    first for the changed count and the examples). Then offers found gone / colour-gone on a product page
    are archived as refresh_hm_stock does (archived_hm_gone.jsonl).
 9. Costs: hm_price_history.jsonl rows for every offer of every checked article with a price (same shape
    plus "at" (local ISO time) and "via"), a dry run too (read-only toward Ozon).
10. The products list (under its lock): --apply -> checks["stock"] = {job "hm_rolling", via, last_at, result,
    last_good_at, pushed, ozon_stock, next_due, detail, scheduled_by, decided}; a dry run -> checks
    ["stock_dry_run"] (same shape, pushed false, ozon_stock = the last pushed values) and schedules from it.
    next_due: t + 72 h floored to its run window; an article's first check gets the least-loaded window.
11. --apply: this run's decisions merged into hm_stock_last_run.json (each with "at" / "via"; offers no
    longer live dropped; date now, apply / pushed true, read_failed_products = products not read, "job"
    "hm_rolling"), so catalog_status.py, task_status.py and account_snapshot.py keep working.
12. History: hm_rolling_stock_history.jsonl, one line per run (HISTORY_KEYS).
13. Output: "Due: ..." line, "Today so far: ..." line, last line "Done. H&M rolling stock check YYYY-MM-DD
    HH:MM: due G, via category page S, via product page R, not read N; pushed K offer(s)." ("Done (dry run).
    ..." in a dry run; "Done. H&M rolling stock check ... skipped (<reason>)." for a skipped run).
    Exit 0 also on a blocked or skipped run; 1 on an error.

    python hm_rolling_stock.py                    # dry run: read, decide, record stock_dry_run, push nothing
    python hm_rolling_stock.py --apply            # push (what OzonSales_HMRollingStock runs after go-live)
    python hm_rolling_stock.py --cross-check 3    # also re-read 3 category-seen products by product page
    python hm_rolling_stock.py --day-summary [--date YYYY-MM-DD]   # a day's totals from the history only
"""
import argparse
import json
import math
import os
import random
import sys
import time
import traceback
from collections import Counter
from datetime import datetime, timedelta

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import hm_chrome_lock
import hm_rolling_schedule as sched
import product_register as pr
from refresh_hm_stock import (PAGE_GONE_FEED_ERROR, clean_price, decide, hm_product_url, norm_size, one_line,
                              parse_offer)
from stock_urgency import STOCK_CAP, level_counts, levels_line, max_stock, urgency_stock

HERE = os.path.dirname(os.path.abspath(__file__))
BRAND = "H&M"
STATE_FILE = "hm_rolling_state.json"
STATE_VERSION = 1
LOCK_FILE = "hm_rolling.lock"
HISTORY_FILE = "hm_rolling_stock_history.jsonl"
DETAIL_FILE = "hm_stock_last_run.json"       # = refresh_hm_stock.DETAIL_FILE
COST_FILE = "hm_price_history.jsonl"         # = margin_pricing.HM_PRICE_HISTORY_FILE
ARCHIVE_LOG = "archived_hm_gone.jsonl"       # = refresh_hm_stock.ARCHIVE_LOG
LOG_NAME = "hm_rolling_stock_{date}.log"     # run_hm_rolling_stock.bat's log
# Every women's product on one listing (277 pages on 2026-12-14). Defined here on purpose: run_new_products.py
# reads the same page, but its view-all change was not committed when this was written.
HM_STOCK_LISTING_PATHS = ["/tr_tr/kadin/urune-gore-satin-al/view-all.html"]
VIEW_ALL, SECTIONS = "view-all", "sections"
NO_LISTING_TEXT = "no product listing"       # hm_site.HMBrowser.listing()'s error for a page without one
MAX_LISTING_PAGES_PER_RUN = 20
BROWSER_LOCK_WAIT_S = 60                     # the H&M Chrome held longer (03:00 new products) -> skip the run
GONE_WHYS = ("product_gone", "colour_gone")
DETAIL_MAX = 200
HISTORY_KEYS = ("date", "at", "finished_at", "apply", "skipped", "live_offers", "live_articles", "live_groups",
                "joined", "left", "due_groups", "due_articles", "listing_pages_planned", "listing_pages_read",
                "listing_hits", "articles_via_category_page", "due_covered_by_category_page",
                "product_pages_read", "product_pages_failed", "groups_not_read", "blocked", "session_renewals",
                "decisions", "push_rows_ok", "push_rows_failed", "stock_changed", "archived_gone", "cost_rows",
                "examples", "stock_cap", "stock_levels", "max_stock_pushed", "cross_check", "today", "overdue",
                "chrome_window", "page_unavailable")


def _iso(dt):
    return dt.isoformat(timespec="seconds") if isinstance(dt, datetime) else None


def _clip(text, limit=DETAIL_MAX):
    return " ".join(str(text or "").split())[:limit] or None


def rolling_settings(cfg):
    """The H&M stock settings this job runs on (product_register settings, defaults filled in)."""
    d = pr.DEFAULT_SETTINGS[BRAND]["stock"]

    def get(name):
        return pr.stock_setting(BRAND, name, cfg, d.get(name))
    sec = pr._section(pr.brand_settings(BRAND, cfg))       # quiet_hours null (= off) must not become the default
    return {"cycle_hours": float(get("cycle_hours")), "grace_hours": float(get("overdue_grace_hours")),
            "interval": float(get("run_interval_minutes")), "pass_hours": float(get("listing_pass_hours")),
            "max_pages": int(get("max_product_pages_per_run")), "run_max_minutes": float(get("run_max_minutes")),
            "window": get("chrome_window") if get("chrome_window") in pr.CHROME_WINDOWS else "hidden",
            "quiet": pr.quiet_minutes(sec.get("quiet_hours") if "quiet_hours" in sec else d.get("quiet_hours"))}


def quiet_text(quiet):
    """(150, 360) -> '02:30-06:00'."""
    return "-".join(f"{m // 60:02d}:{m % 60:02d}" for m in quiet)


# --- category pages -------------------------------------------------------------------------------------

def hit_result(hit, art):
    """A listing hit of one colour article -> a read_product()-shaped result {"sizes": {art: {norm_size(name):
    sizeCode}}, "avail": codes with stock 1 or 2, "few": codes with stock 1, "prices": {art: the lowest
    positive TRY price}}, or None when the hit has no usable sizes (no size, a size without a name or code,
    a stock code other than 0/1/2: skip rather than guess). Never raises."""
    try:
        sizes, avail, few = {}, set(), set()
        for s in hit.get("sizes") or []:
            if not isinstance(s, dict):
                return None
            code, name, stock = s.get("sizeCode"), s.get("name"), s.get("stock")
            if not isinstance(code, (str, int)) or isinstance(code, bool) or code == "":
                return None
            if not isinstance(name, str) or not name.strip():
                return None
            if isinstance(stock, bool) or stock not in (0, 1, 2):
                return None
            sizes[norm_size(name)] = code
            if stock in (1, 2):
                avail.add(code)
            if stock == 1:
                few.add(code)
        if not sizes:
            return None
        prices = [clean_price(p.get("price")) for p in hit.get("prices") or [] if isinstance(p, dict)]
        prices = [p for p in prices if p is not None]
        return {"sizes": {art: sizes}, "avail": avail, "few": few, "prices": {art: min(prices) if prices else None}}
    except Exception:
        return None


def new_state(now):
    return {"version": STATE_VERSION, "source": VIEW_ALL, "path_index": 0, "page": 1, "total_pages": None,
            "pass_started_at": _iso(now), "pass_pages_read": 0, "pass_seen": [], "last_pass": None,
            "updated_at": _iso(now)}


def load_state(path, now):
    """hm_rolling_state.json -> the category-page cursor; a missing, corrupt or other-version file starts a
    new pass. Never raises."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            return new_state(now)
        st = new_state(now)
        st.update({k: data[k] for k in st if k in data})
        if st["source"] not in (VIEW_ALL, SECTIONS):
            st["source"] = VIEW_ALL
        for k in ("path_index", "pass_pages_read"):
            if isinstance(st[k], bool) or not isinstance(st[k], int) or st[k] < 0:
                st[k] = 0
        if isinstance(st["page"], bool) or not isinstance(st["page"], int) or st["page"] < 1:
            st["page"] = 1
        if not isinstance(st["pass_seen"], list):
            st["pass_seen"] = []
        return st
    except Exception:
        return new_state(now)


def save_state(path, state, now):
    state["updated_at"] = _iso(now)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)


def listing_paths(state):
    if state.get("source") == SECTIONS:
        import hm_catalog
        return list(hm_catalog.HM_SECTIONS)
    return list(HM_STOCK_LISTING_PATHS)


def pass_pages(state):
    """The category pages of a whole pass, as far as known: view-all's total, else the last finished pass's
    pages (sections), else the current section's total x the sections. None when unknown."""
    total = state.get("total_pages")
    if state.get("source") != SECTIONS:
        return total if isinstance(total, int) and total > 0 else None
    last = state.get("last_pass") or {}
    if last.get("source") == SECTIONS and isinstance(last.get("pages"), int) and last["pages"] > 0:
        return last["pages"]
    if isinstance(total, int) and total > 0:
        return total * len(listing_paths(state))
    return None


def quiet_share(quiet):
    """The share of the day inside the quiet hours (0.0 without)."""
    if not quiet:
        return 0.0
    f, u = quiet
    return ((u - f) % 1440) / 1440.0


def pages_per_run(state, interval_min, pass_hours, quiet=None):
    """ceil(pass pages / runs per pass), clamped 1..MAX_LISTING_PAGES_PER_RUN; 1 while the total is unknown
    (it is known after the first page). The runs skipped in the quiet hours don't count (277 pages, 30 min,
    24 h, 02:30-06:00: 41 runs -> 7 a run), so a pass still takes listing_pass_hours. Only for a pass of a
    day or more: a shorter pass (tests, a manual setting) may not cross the quiet hours at all."""
    total = pass_pages(state)
    if not total:
        return 1
    share = quiet_share(quiet) if float(pass_hours) >= 24 else 0.0
    runs = max(1.0, float(pass_hours) * 60.0 / float(interval_min) * (1.0 - share))
    return max(1, min(MAX_LISTING_PAGES_PER_RUN, math.ceil(total / runs)))


def _advance(state, total, now, live_articles):
    """Moves the cursor past the page just read (total = that path's pages); a finished pass is recorded in
    last_pass and a new one starts (on view-all again). -> True when a pass finished."""
    state["page"] += 1
    if isinstance(total, int) and total > 0 and state["page"] <= total:
        return False
    state["path_index"] += 1
    state["page"], state["total_pages"] = 1, None
    if state["path_index"] < len(listing_paths(state)):
        return False
    state["last_pass"] = {"started": state.get("pass_started_at"), "finished": _iso(now),
                          "source": state.get("source"), "pages": state.get("pass_pages_read", 0),
                          "our_articles_seen": len(set(state.get("pass_seen") or ())),
                          "live_articles": live_articles}
    state.update(source=VIEW_ALL, path_index=0, page=1, total_pages=None, pass_started_at=_iso(now),
                 pass_pages_read=0, pass_seen=[])
    return True


def read_category_pages(hm, state, live_arts, settings, time_left, now_fn, log):
    """This run's share of the category pages -> {"planned", "read", "hits", "ours": {art: (t, result)},
    "blocked": None | text, "passes_finished"}. Advances the cursor in `state`. Never raises past an H&M
    error (an unexpected one stops the category pages for this run)."""
    from hm_site import HMBlocked, HMError
    out = {"planned": pages_per_run(state, settings["interval"], settings["pass_hours"], settings.get("quiet")), "read": 0, "hits": 0,
           "ours": {}, "blocked": None, "passes_finished": 0, "errors": 0}
    known = pass_pages(state) is not None
    guard = 0
    while out["read"] < out["planned"] and guard < MAX_LISTING_PAGES_PER_RUN * 3:
        guard += 1
        if time_left() <= 0:
            log("  category pages: run time limit reached")
            break
        paths = listing_paths(state)
        path, page_no = paths[min(state["path_index"], len(paths) - 1)], state["page"]
        hits = total = None
        try:
            hits, total = hm.listing(path, page=page_no)
        except HMBlocked as e:
            log(f"  H&M: category page {page_no} answered {e.status} - fresh session, one retry")
            hm.fresh_session(log=log)
            try:
                hits, total = hm.listing(path, page=page_no)
            except HMBlocked as e2:
                out["blocked"] = f"category pages answered {e2.status}"
                log(f"  H&M: category page {page_no} still answers {e2.status} after a fresh session - no more "
                    f"category pages this run (the next run starts at this page)")
                break
            except HMError as e2:
                hits, total, err = None, None, e2
            else:
                err = None
        except HMError as e:
            err = e
        except Exception as e:  # never let a strange page stop the run
            log(f"  category page {page_no}: {type(e).__name__}: {one_line(e)} - no more category pages this run")
            out["errors"] += 1
            break
        else:
            err = None
        no_listing = (err is not None and NO_LISTING_TEXT in str(err)) or (err is None and not hits)
        if no_listing and state["source"] == VIEW_ALL and page_no == 1:
            out["fallbacks"] = out.get("fallbacks", 0) + 1     # not one of the run's planned pages
            why = one_line(err) if err is not None else "404 or no listing"
            log(f"  H&M: {path} answered without a listing ({why}) - reading the category sections "
                f"(hm_catalog.HM_SECTIONS) this pass")
            state.update(source=SECTIONS, path_index=0, page=1, total_pages=None)
            out["planned"] = max(out["planned"], pages_per_run(state, settings["interval"], settings["pass_hours"], settings.get("quiet")))
            known = pass_pages(state) is not None
            continue
        out["read"] += 1
        if err is not None:
            out["errors"] += 1
            if not isinstance(state.get("total_pages"), int) and state["source"] == VIEW_ALL:
                # the pass's size is still unknown: try this page again next run (the cursor stays)
                log(f"  category page {page_no}: {one_line(err)} - no more category pages this run")
                break
            log(f"  category page {path} {page_no}: {one_line(err)} - skipped")
            total = state.get("total_pages")
            if not isinstance(total, int):
                total = 0       # a section whose size is unknown: go on with the next section
        elif not hits:
            total = 0          # past the last page (the listing shrank): this path is done
        else:
            t = now_fn()
            ours = 0
            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                out["hits"] += 1
                art = hit.get("articleCode")
                if art in live_arts:
                    res = hit_result(hit, art)
                    if res is not None:
                        out["ours"][art] = (t, res)
                        state["pass_seen"].append(art)
                        ours += 1
            state["total_pages"] = total if isinstance(total, int) and total > 0 else state.get("total_pages")
            log(f"  category page {page_no}/{total or '?'}: {len(hits)} hit(s), {ours} ours")
        state["pass_pages_read"] = state.get("pass_pages_read", 0) + 1
        if not known and pass_pages(state) is not None:      # the first page tells the pass's size
            known = True
            out["planned"] = max(out["planned"], pages_per_run(state, settings["interval"], settings["pass_hours"], settings.get("quiet")))
        if _advance(state, total, now_fn(), len(live_arts)):
            out["passes_finished"] += 1
            log("  category pages: a full pass is done; the next run starts again at page 1")
    state["pass_seen"] = sorted(set(state["pass_seen"]))
    return out


# --- decisions ------------------------------------------------------------------------------------------

def page_unavailable_result():
    """A read_product-shaped result for a product page that answered 404 while H&M's stock feed still
    lists sizes (task #448): decide() gives every offer stock 0 with why "page_unavailable"."""
    return {"page_unavailable": True, "sizes": {}, "prices": {}, "avail": set(), "few": set()}


def article_result(whys):
    """An article's check result from its offers' decision reasons (a Counter): no offer decided ->
    size_not_matched; else in_stock / few_left / gone / sold_out (product_register's rule)."""
    decided = Counter({w: n for w, n in whys.items() if w not in ("size_not_matched", "read_failed")})
    if not decided:
        return "size_not_matched"
    return pr._hm_result(decided)


def decide_articles(arts_res, offers_of_art, parsed):
    """{art: (t, via, result)} -> ({offer_id: {"stock", "why", "at", "via"}}, {art: {"t", "via", "result",
    "whys", "detail", "price", "decided": {oid: stock}}}, Counter of reasons)."""
    decisions, articles, reasons = {}, {}, Counter()
    for art, (t, via, res) in sorted(arts_res.items()):
        whys = Counter()
        decided = {}
        for oid in offers_of_art.get(art, ()):
            _a, size = parsed[oid]
            stock, why = decide(oid, art, size, res)
            whys[why] += 1
            reasons[why] += 1
            if stock is not None:
                decisions[oid] = {"stock": stock, "why": why, "at": _iso(t), "via": via}
                decided[oid] = stock
        price = None
        if not res.get("gone") and art in (res.get("sizes") or {}):
            price = clean_price((res.get("prices") or {}).get(art))
        detail = ", ".join(f"{k} {v}" for k, v in sorted(whys.items()))
        articles[art] = {"t": t, "via": via, "result": article_result(whys), "whys": whys, "detail": detail,
                         "price": price, "decided": decided}
    return decisions, articles, reasons


def cost_rows(articles, offers_of_art):
    """hm_price_history.jsonl rows: one per offer of every checked article with a price (all sizes share
    the article's price, size_not_matched too), plus "at" and "via"."""
    rows = []
    for art, a in sorted(articles.items()):
        if a["price"] is None:
            continue
        for oid in offers_of_art.get(art, ()):
            rows.append({"date": a["t"].strftime("%Y-%m-%d"), "offer_id": oid, "url": hm_product_url(art),
                         "price": a["price"], "currency": "TRY", "at": _iso(a["t"]), "via": a["via"]})
    return rows


def append_jsonl(path, rows):
    if not rows:
        return
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def merge_detail(old, decisions, live_offers, not_read, now):
    """hm_stock_last_run.json after this run (--apply): the file's decisions for offers still live (an older
    decision without "at" gets the file's date), this run's on top; date now, apply / pushed true,
    read_failed_products = the products not read this run, job "hm_rolling"."""
    old = old if isinstance(old, dict) else {}
    old_date = old.get("date") if isinstance(old.get("date"), str) else None
    live = set(live_offers)
    merged = {}
    for oid, d in (old.get("decisions") or {}).items() if isinstance(old.get("decisions"), dict) else ():
        if oid in live and isinstance(d, dict):
            d = dict(d)
            if not d.get("at") and old_date:
                d["at"] = old_date
            merged[oid] = d
    for oid, d in decisions.items():
        merged[oid] = dict(d)
    return {"date": _iso(now), "decisions": dict(sorted(merged.items())), "read_failed_products": sorted(not_read),
            "apply": True, "pushed": True, "job": pr.ROLLING_JOB}


# --- the products list ----------------------------------------------------------------------------------

def today_counts(reg, key, now):
    """{"products_checked", "live_products", "via_category_page", "via_product_page", "share_category"} of
    the H&M groups whose newest check (`key`) is from today (local date of now); via = the via of that
    newest check."""
    day = now.strftime("%Y-%m-%d")
    newest = {}
    groups = set()
    for row in ((reg or {}).get("products") or {}).values():
        if not isinstance(row, dict) or row.get("brand") != BRAND or not row.get("group"):
            continue
        groups.add(row["group"])
        chk = (row.get("checks") or {}).get(key)
        last = pr.parse_time(chk.get("last_at")) if isinstance(chk, dict) else None
        if last is None or last.strftime("%Y-%m-%d") != day:
            continue
        prev = newest.get(row["group"])
        if prev is None or last > prev[0]:
            newest[row["group"]] = (last, chk.get("via"))
    via_cat = sum(1 for _, v in newest.values() if v == "category_page")
    checked = len(newest)
    return {"products_checked": checked, "live_products": len(groups), "via_category_page": via_cat,
            "via_product_page": checked - via_cat,
            "share_category": round(100.0 * via_cat / checked, 1) if checked else 0.0}


def overdue_groups(groups, now, grace_hours):
    """Groups whose due time + grace has passed."""
    limit = timedelta(hours=float(grace_hours))
    n = 0
    for arts in groups.values():
        due = sched.group_due(arts)
        if due is not None and due + limit < now:
            n += 1
    return n


def today_line(today):
    t = today or {}
    return (f"Today so far: {t.get('products_checked', 0):,} of {t.get('live_products', 0):,} live H&M products "
            f"checked - via category page {t.get('via_category_page', 0):,} ({t.get('share_category', 0.0):.0f}%), "
            f"via product page {t.get('via_product_page', 0):,}")


# --- Ozon, H&M and the clock (tests pass their own Env) --------------------------------------------------

class Env:
    """Everything that reaches Ozon, H&M, Chrome or the clock. Tests subclass it with fakes."""

    def __init__(self, repo=HERE, log=print):
        self.repo = repo
        self.log = log
        self.sku = {}

    def now(self):
        return datetime.now()

    def clock(self):
        return time.monotonic()

    def path(self, name):
        return name if os.path.isabs(name) else os.path.join(self.repo, name)

    def live_offers(self):
        import refresh_hm_stock
        offers = refresh_hm_stock.live_hm_offer_ids()
        self.sku = dict(refresh_hm_stock.SKU_BY_OFFER_ID)
        if refresh_hm_stock.NOT_CREATED_SKIPPED:
            self.log(f"{len(refresh_hm_stock.NOT_CREATED_SKIPPED)} live H&M offer(s) were never created on Ozon "
                     f"(sku 0) - skipped.")
        return offers

    def browser(self, settings):
        import hm_site
        return hm_site.HMBrowser(hidden=True, window=settings["window"], lock_wait_s=BROWSER_LOCK_WAIT_S,
                                 fresh_start=True, log=self.log)

    def route(self, stock_map):
        from warehouse_routing import build_routed_stock_updates
        return build_routed_stock_updates(stock_map)

    def snapshot(self, offer_ids):
        from refresh_live_stock import snapshot_ozon_stock
        return snapshot_ozon_stock(list(offer_ids))

    def push(self, routed):
        import refresh_live_stock
        refresh_live_stock.FAILED_OFFER_IDS.clear()
        ok, bad = refresh_live_stock.push_stock_updates(routed)
        return ok, bad, set(refresh_live_stock.FAILED_OFFER_IDS)

    def archive(self, offer_ids):
        from archive_helpers import archive_offer_ids, archive_offer_ids_individually
        log_path = self.path(ARCHIVE_LOG)
        archived, failed, _ = archive_offer_ids(offer_ids, log_path)
        refused = []
        if failed:
            ok_ind, refused, other = archive_offer_ids_individually(offer_ids, log_path)
            archived += len(ok_ind)
            refused = list(refused) + [o for o, _ in other]
        return archived, refused

    def examples(self, before, stock_map, parsed, exclude):
        from refresh_live_stock import pick_stock_examples
        url_for = {o: hm_product_url(parsed[o][0]) for o in stock_map if parsed.get(o) and parsed[o][0]}
        size_for = {o: parsed[o][1] for o in stock_map if parsed.get(o) and parsed[o][1]}
        return pick_stock_examples(before, stock_map, url_for=url_for, sku_for=self.sku, exclude=exclude,
                                   size_for=size_for)

    def _facts_path(self):
        import refresh_hm_stock
        return self.path(refresh_hm_stock.HM_FACTS_FILE)

    def facts_articles(self):
        """The articles with saved H&M page facts (task #397's hm_product_facts.json, content_facts.load_hm_facts;
        a missing file gives none), or None when the store can't be read at all (then a category sighting is
        enough). Never raises."""
        try:
            import content_facts
            return set(content_facts.load_hm_facts(self._facts_path()))
        except Exception:
            return None

    def save_facts(self, fresh, products):
        """Saves the page facts of this run's product-page reads into task #397's store
        (refresh_hm_stock.save_page_facts, which logs its own line and never raises)."""
        if not fresh:
            return
        try:
            import refresh_hm_stock
            refresh_hm_stock.save_page_facts(fresh, products, path=self._facts_path(), log=self.log)
        except Exception as e:
            self.log(f"WARNING: H&M page facts not saved: {type(e).__name__}: {one_line(e)}")


def window_stats(browser):
    """The H&M Chrome's window stats after __exit__ (task #422: hm_site.HMBrowser.window_stats, a dict in
    window "hidden") -> a JSON-safe dict, or None. Never raises."""
    try:
        stats = getattr(browser, "window_stats", None)
        if not isinstance(stats, dict):
            return None
        scalar = (str, int, float, bool)
        out = {k: v for k, v in stats.items() if isinstance(v, scalar) or v is None}
        # task #425: foreground_detail {at_s, class, visible} (a dict of scalars) is kept too
        detail = stats.get("foreground_detail")
        if isinstance(detail, dict):
            out["foreground_detail"] = {str(k): v for k, v in detail.items()
                                        if isinstance(v, scalar) or v is None}
        return out
    except Exception:
        return None


# --- one run --------------------------------------------------------------------------------------------

def _history_base(started, apply):
    rec = {k: None for k in HISTORY_KEYS}
    rec.update(date=started.strftime("%Y-%m-%d"), at=_iso(started), apply=bool(apply))
    return rec


def _write_history(env, rec):
    try:
        append_jsonl(env.path(HISTORY_FILE), [rec])
    except OSError as e:
        env.log(f"WARNING: could not write {HISTORY_FILE}: {e}")


def _skip(env, rec, started, reason):
    rec.update(skipped=reason, finished_at=_iso(env.now()))
    _write_history(env, rec)
    env.log(f"Done. H&M rolling stock check {started:%Y-%m-%d %H:%M} skipped ({reason}).")
    return 0


def run(args, env):
    """One run (see the module doc) -> exit code. Every Ozon / H&M / clock access goes through env."""
    started = env.now()
    rec = _history_base(started, args.apply)
    quiet = rolling_settings(pr.settings(env.repo))["quiet"]
    if sched.in_quiet(started, quiet) and not getattr(args, "ignore_quiet_hours", False):
        return _skip(env, rec, started, f"quiet hours {quiet_text(quiet)}: the new products job has H&M "
                                        f"to itself")
    lock_path = env.path(LOCK_FILE)
    try:
        hm_chrome_lock.acquire("hm_rolling_stock", wait_s=0, path=lock_path, log=env.log)
    except hm_chrome_lock.ChromeBusy:
        return _skip(env, rec, started, "another H&M rolling run is still going")
    try:
        return _run_locked(args, env, started, rec)
    except Exception as e:
        env.log(traceback.format_exc().rstrip())
        env.log(f"ERROR: {type(e).__name__}: {one_line(e, 300)}")
        rec.update(finished_at=_iso(env.now()), error=f"{type(e).__name__}: {one_line(e, 300)}")
        _write_history(env, rec)
        return 1
    finally:
        hm_chrome_lock.release(lock_path)


def _run_locked(args, env, started, rec):
    t0 = env.clock()
    cfg = pr.settings(env.repo)
    s = rolling_settings(cfg)
    key = sched.check_key(args.apply)

    def time_left():
        return s["run_max_minutes"] * 60 - (env.clock() - t0)

    # 2. live offers and the products list ---------------------------------------------------------------
    offers = sorted(set(env.live_offers()))
    parsed = {o: parse_offer(o) for o in offers}
    offers_of_art = {}
    for o, (art, _size) in parsed.items():
        if art:
            offers_of_art.setdefault(art, []).append(o)
    live_arts = set(offers_of_art)
    rec.update(live_offers=len(offers), live_articles=len(live_arts),
               live_groups=len({a[:7] for a in live_arts}))

    def plan(reg):
        joined, left = pr.sync_hm_offers(reg, offers, started, repo=env.repo)
        groups = sched.group_view(reg, key)
        slots = sched.plan_slots(groups, started, s["cycle_hours"], s["interval"], s["quiet"])
        for pn, slot in slots.items():
            for art, st in groups[pn].items():
                if st["next_due"] == slot:
                    pr.record_check(reg, st["key"], key, next_due=slot, scheduled_by=sched.SCHEDULER)
        return joined, left, groups, slots

    planned, err = pr.update(plan, repo=env.repo)
    if err:
        return _skip(env, rec, started, f"products list not updated: {err}")
    joined, left, groups, slots = planned
    rec.update(joined=joined, left=left)
    if slots:
        env.log(f"Run windows planned for {len(slots):,} H&M product(s) without one (spread over the next "
                f"{s['cycle_hours']:g} h).")

    # 3. due products ------------------------------------------------------------------------------------
    due = sched.due_groups(groups, started)
    due_arts = {pn: sched.due_articles(groups[pn], started) for pn in due}
    rec.update(due_groups=len(due), due_articles=sum(len(v) for v in due_arts.values()))

    # 4-6. H&M --------------------------------------------------------------------------------------------
    state_path = env.path(STATE_FILE)
    state = load_state(state_path, started)
    facts = env.facts_articles()
    cat = {"planned": pages_per_run(state, s["interval"], s["pass_hours"], s.get("quiet")), "read": 0, "hits": 0, "ours": {},
           "blocked": None, "passes_finished": 0, "errors": 0}
    product_reads, product_failed, not_read_why = {}, {}, {}
    page_unavailable = 0
    cross = None
    blocked = []
    renewals = 0
    todo = []
    try:
        browser = env.browser(s)
        hm = browser.__enter__()
    except hm_chrome_lock.ChromeBusy as e:
        env.log(f"H&M Chrome busy: {one_line(e, 200)}")
        return _skip(env, rec, started, "the H&M Chrome is in use by another job")
    try:
        cat = read_category_pages(hm, state, live_arts, s, time_left, env.now, env.log)
        try:
            save_state(state_path, state, env.now())
        except OSError as e:
            env.log(f"WARNING: could not write {STATE_FILE}: {e}")
        if cat["blocked"]:
            blocked.append(cat["blocked"])
        seen = cat["ours"]
        for pn in due:
            arts = sorted(groups[pn])
            unseen = [a for a in due_arts[pn] if a not in seen]
            no_facts = facts is not None and any(a not in facts for a in arts)
            if unseen or no_facts:
                todo.append((pn, arts, bool(unseen)))
        rec["facts_missing_product_pages"] = sum(1 for _, _, u in todo if not u) if facts is not None else None
        stop = None
        for i, (pn, arts, _unseen) in enumerate(todo, 1):
            if getattr(hm, "product_pages_blocked", False):
                stop = "product pages blocked (403)"
            elif len(product_reads) + len(product_failed) >= s["max_pages"]:
                stop = f"product page cap ({s['max_pages']}) reached"
            elif time_left() <= 0:
                stop = f"run time limit ({s['run_max_minutes']:g} min) reached"
            if stop:
                for later, _a, _u in todo[i - 1:]:
                    not_read_why.setdefault(later, stop)
                break
            res = hm.read_stock(pn, arts)
            t = env.now()
            if res.get("error") == PAGE_GONE_FEED_ERROR:
                # task #448: page 404 while the stock feed lists sizes = not for sale on H&M -> stock 0,
                # a good check (next due in 72 h), never archived; a later read restores the stock
                product_reads[pn] = (t, page_unavailable_result())
                page_unavailable += 1
                env.log(f"  product {pn}: H&M product page gone (404) while H&M's stock feed still lists sizes"
                        f" - not for sale on H&M, stock 0 (not archived)")
            elif "error" in res:
                product_failed[pn] = res["error"]
                not_read_why[pn] = _clip(res["error"], 120)
                env.log(f"  product {pn}: {res['error']}")
            else:
                product_reads[pn] = (t, res)
        if getattr(hm, "product_pages_blocked", False):
            blocked.append("product pages blocked (403)")
        if args.cross_check and not getattr(hm, "product_pages_blocked", False) and time_left() > 0:
            cross = cross_check(hm, seen, product_reads, offers_of_art, parsed, args.cross_check, time_left,
                                env.log)
        renewals = getattr(hm, "renewals", 0) if isinstance(getattr(hm, "renewals", 0), int) else 0
    finally:
        browser.__exit__(None, None, None)
        rec["chrome_window"] = window_stats(browser)
    env.save_facts({pn: r for pn, (_t, r) in product_reads.items()},
                   {pn: sorted(groups[pn]) for pn in product_reads if pn in groups})

    # decisions: category pages, then product pages on top -------------------------------------------------
    arts_res = {art: (t, "category_page", res) for art, (t, res) in cat["ours"].items()}
    for pn, (t, res) in product_reads.items():
        for art in groups.get(pn, {}):
            arts_res[art] = (t, "product_page", res)
    decisions, articles, reasons = decide_articles(arts_res, offers_of_art, parsed)
    via_cat = sum(1 for a in articles.values() if a["via"] == "category_page")
    covered = [pn for pn in due if pn not in product_reads and all(a in cat["ours"] for a in due_arts[pn])]
    not_read = sorted(pn for pn in due if any(a not in articles for a in due_arts[pn]))
    for pn in not_read:
        not_read_why.setdefault(pn, "not read")
    rec.update(listing_pages_planned=cat["planned"], listing_pages_read=cat["read"], listing_hits=cat["hits"],
               articles_via_category_page=via_cat, due_covered_by_category_page=len(covered),
               product_pages_read=len(product_reads), product_pages_failed=len(product_failed),
               groups_not_read=len(not_read), blocked="; ".join(blocked) or None, session_renewals=renewals,
               decisions=dict(reasons), cross_check=cross, page_unavailable=page_unavailable)

    # 8. push (--apply) ------------------------------------------------------------------------------------
    stock_map = {o: urgency_stock(d["stock"]) for o, d in decisions.items()}
    stock_levels = level_counts(stock_map.values())
    routed, skipped, failed_ids = [], [], set()
    ok = bad = changed = archived = 0
    examples = []
    pushed_ids = set()
    if args.apply and stock_map:
        env.log(levels_line(stock_levels))
        routed, skipped = env.route(stock_map)
        before = env.snapshot(stock_map.keys())
        ok, bad, failed_ids = env.push(routed)
        pushed_ids = {u["offer_id"] for u in routed} - set(failed_ids)
        changed = sum(1 for o, v in stock_map.items()
                      if o in pushed_ids and (before or {}).get(o) is not None and before[o] != v)
        examples = env.examples(before, stock_map, parsed, set(failed_ids) | set(skipped or ()))
        import keep_zero_stock   # owner 2026-12-17: a kept 5-star review offer is never archived
        keep = keep_zero_stock.offer_ids()
        gone = sorted(o for o, d in decisions.items() if d["why"] in GONE_WHYS and d["via"] == "product_page"
                      and o not in failed_ids and o not in keep)
        if gone:
            env.log(f"Archiving {len(gone)} offer(s) removed from H&M (log: {ARCHIVE_LOG})...")
            archived, refused = env.archive(gone)
            env.log(f"Archived {archived}; {len(refused)} refused by Ozon (e.g. Ozon-warehouse stock).")
    rec.update(push_rows_ok=ok, push_rows_failed=bad, stock_changed=changed, archived_gone=archived,
               examples=examples, stock_cap=STOCK_CAP, stock_levels=stock_levels,
               max_stock_pushed=max_stock(routed) if args.apply else 0)

    # 9. costs ----------------------------------------------------------------------------------------------
    rows = cost_rows(articles, offers_of_art)
    try:
        append_jsonl(env.path(COST_FILE), rows)
    except OSError as e:
        env.log(f"WARNING: could not write {COST_FILE}: {e}")
    rec["cost_rows"] = len(rows)

    # 10. the products list ---------------------------------------------------------------------------------
    finished = env.now()
    record, err = pr.update(lambda reg: record_checks(reg, key, articles, offers_of_art, stock_map, pushed_ids,
                                                      args.apply, not_read, due_arts, not_read_why, s, finished),
                            repo=env.repo)
    if err:
        env.log(f"WARNING: products list not updated: {err}")
        record = {"today": None, "overdue": None}
    rec.update(today=record["today"], overdue=record["overdue"])

    # 11. hm_stock_last_run.json (--apply) -------------------------------------------------------------------
    if args.apply:
        detail_path = env.path(DETAIL_FILE)
        try:
            with open(detail_path, encoding="utf-8") as f:
                old = json.load(f)
        except Exception:
            old = None
        try:
            payload = merge_detail(old, decisions, offers, not_read, finished)
            tmp = detail_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, detail_path)
        except OSError as e:
            env.log(f"WARNING: could not write {DETAIL_FILE}: {e}")

    # 12-13. history and output ------------------------------------------------------------------------------
    rec["finished_at"] = _iso(env.now())
    _write_history(env, rec)
    reasons_text = ", ".join(f"{w} {n}" for w, n in sorted(Counter(not_read_why[pn] for pn in not_read).items()))
    env.log(f"Due: {len(due):,} product(s) ({rec['due_articles']:,} colour article(s)); category pages: "
            f"{cat['read']} of {cat['planned']} read ({cat['hits']:,} hits, {len(cat['ours']):,} ours) -> "
            f"{via_cat:,} checked via category page ({len(covered):,} of the due); product pages: "
            f"{len(product_reads):,} read, {len(product_failed):,} failed; not read: {len(not_read):,}"
            + (f" ({reasons_text})" if reasons_text else ""))
    if cross:
        env.log(cross_line(cross))
    if record.get("today"):
        env.log(today_line(record["today"]))
    pushed = len(pushed_ids)
    head = "Done." if args.apply else "Done (dry run)."
    tail = f"pushed {pushed:,} offer(s)." if args.apply else f"nothing pushed (dry run: {len(stock_map):,} decided)."
    env.log(f"{head} H&M rolling stock check {started:%Y-%m-%d %H:%M}: due {len(due):,}, via category page "
            f"{via_cat:,}, via product page {len(product_reads):,}, not read {len(not_read):,}; {tail}")
    return 0


def record_checks(reg, key, articles, offers_of_art, stock_map, pushed_ids, apply, not_read, due_arts,
                  not_read_why, s, now):
    """Step 10 (inside the products list's lock): the checks of this run's articles, last_attempt for the
    due articles not read, the next_due of everything checked. -> {"today", "overdue"}."""
    groups = sched.group_view(reg, key)
    checked = {}
    for art, a in articles.items():
        checked.setdefault(art[:7], {})[art] = a["t"]
    nds = sched.after_checks(groups, checked, s["cycle_hours"], s["interval"], s["quiet"])
    products = reg["products"]
    for art, a in articles.items():
        row = products.get(f"H&M:{art}")
        if not isinstance(row, dict):
            continue
        checks = row.get("checks") if isinstance(row.get("checks"), dict) else {}
        row["checks"] = checks
        real = checks.get(sched.CHECK_LIVE) if isinstance(checks.get(sched.CHECK_LIVE), dict) else {}
        prev = checks.get(key) if isinstance(checks.get(key), dict) else {}
        base = prev if apply else real
        offers = set(row.get("offers") or ())
        ozon = {o: v for o, v in (base.get("ozon_stock") or {}).items() if o in offers} \
            if isinstance(base.get("ozon_stock"), dict) else {}
        decided = {o: stock_map.get(o, v) for o, v in a["decided"].items()}
        sent = [o for o in decided if o in pushed_ids] if apply else []
        ozon.update({o: decided[o] for o in sent})
        nd = (nds.get(art[:7]) or {}).get(art) or sched.next_due_after_check(a["t"], s["cycle_hours"], s["interval"],
                                                                                    s["quiet"])
        checks[key] = {"last_at": _iso(a["t"]), "result": a["result"], "via": a["via"], "job": pr.ROLLING_JOB,
                       "last_good_at": _iso(a["t"]), "pushed": bool(apply and decided and len(sent) == len(decided)),
                       "ozon_stock": dict(sorted(ozon.items())), "next_due": _iso(nd), "detail": _clip(a["detail"]),
                       "scheduled_by": sched.SCHEDULER, "decided": dict(sorted(decided.items()))}
        if a["price"] is not None:
            row["cost"] = {"try": a["price"], "date": a["t"].strftime("%Y-%m-%d")}
    for pn in not_read:
        for art in due_arts.get(pn, ()):
            if art in articles:
                continue
            pr.record_check(reg, f"H&M:{art}", key, last_attempt={
                "at": _iso(now), "result": "not_readable", "detail": _clip(not_read_why.get(pn), 120)})
    return {"today": today_counts(reg, key, now), "overdue": overdue_groups(sched.group_view(reg, key), now,
                                                                           s["grace_hours"])}


# --- cross-check (dry-run measure: category page vs product page) ----------------------------------------

def cross_check(hm, seen, product_reads, offers_of_art, parsed, n, time_left, log, rng=None):
    """Re-reads n products seen on this run's category pages by product page and compares, per offer, the
    stock both would push and, per product, the cost. -> {"products", "offers", "same", "differ",
    "cost_same", "failed", "differences": [up to 5 "offer_id: category X, product page Y"]}. The category
    decisions stay as they are (a measure only)."""
    rng = rng or random.Random()
    by_group = {}
    for art in seen:
        by_group.setdefault(art[:7], []).append(art)
    pool = sorted(pn for pn in by_group if pn not in product_reads)
    picks = rng.sample(pool, min(max(0, int(n)), len(pool)))
    out = {"products": 0, "offers": 0, "same": 0, "differ": 0, "cost_same": 0, "failed": 0, "differences": []}
    for pn in sorted(picks):
        if time_left() <= 0 or getattr(hm, "product_pages_blocked", False):
            break
        arts = sorted(by_group[pn])
        res = hm.read_stock(pn, sorted({a for a in offers_of_art if a[:7] == pn}))
        if "error" in res:
            out["failed"] += 1
            log(f"  cross-check {pn}: {res['error']}")
            continue
        out["products"] += 1
        cost_same = True
        for art in arts:
            _t, cat_res = seen[art]
            for oid in offers_of_art.get(art, ()):
                size = parsed[oid][1]
                a, _ = decide(oid, art, size, cat_res)
                b, _ = decide(oid, art, size, res)
                if a is None and b is None:
                    continue
                out["offers"] += 1
                if a == b:
                    out["same"] += 1
                else:
                    out["differ"] += 1
                    if len(out["differences"]) < 5:
                        out["differences"].append(f"{oid}: category {a}, product page {b}")
            pa = (cat_res.get("prices") or {}).get(art)
            pb = clean_price((res.get("prices") or {}).get(art))
            if pa is None or pb is None or abs(pa - pb) > 0.005:
                cost_same = False
        out["cost_same"] += 1 if cost_same else 0
    return out


def cross_line(c):
    line = (f"cross-check: {c['products']} product(s), {c['offers']} offer(s): same stock {c['same']}, differ "
            f"{c['differ']}; cost same {c['cost_same']}/{c['products']}")
    if c.get("failed"):
        line += f"; {c['failed']} not read"
    if c.get("differences"):
        line += " (" + "; ".join(c["differences"]) + ")"
    return line


# --- --day-summary (no H&M or Ozon call) ------------------------------------------------------------------

def read_history(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def _n(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def day_summary(records, day, state=None):
    """The day's totals from the history lines -> list of output lines."""
    recs = [r for r in records if r.get("date") == day]
    if not recs:
        return [f"H&M rolling stock {day}: no run recorded."]
    runs = [r for r in recs if not r.get("skipped") and not r.get("error")]
    skipped = sum(1 for r in recs if r.get("skipped"))
    errors = sum(1 for r in recs if r.get("error"))
    blocked = sum(1 for r in runs if r.get("blocked"))
    modes = {bool(r.get("apply")) for r in runs}
    mode = "apply" if modes == {True} else ("dry run" if modes == {False} else "dry run and apply")

    def total(k):
        return sum(_n(r.get(k)) for r in runs)
    lines = [f"H&M rolling stock {day}: {len(recs)} run(s): {len(runs)} done ({mode}), {skipped} skipped, "
             f"{errors} failed, {blocked} blocked"]
    lines.append(f"  due {total('due_groups'):,} product(s) ({total('due_articles'):,} colour article(s)); covered "
                 f"by category pages {total('due_covered_by_category_page'):,}; not read {total('groups_not_read'):,}")
    lines.append(f"  category pages read {total('listing_pages_read'):,} of {total('listing_pages_planned'):,} "
                 f"planned ({total('listing_hits'):,} hits) -> {total('articles_via_category_page'):,} colour "
                 f"article check(s) via category page")
    lines.append(f"  product pages read {total('product_pages_read'):,}, failed {total('product_pages_failed'):,}; "
                 f"new H&M sessions {total('session_renewals'):,}")
    lines.append(f"  pushed rows ok {total('push_rows_ok'):,}, failed {total('push_rows_failed'):,}; stock changed "
                 f"{total('stock_changed'):,}; archived {total('archived_gone'):,}; cost rows {total('cost_rows'):,}")
    cc = [r["cross_check"] for r in runs if isinstance(r.get("cross_check"), dict)]
    if cc:
        agg = {k: sum(_n(c.get(k)) for c in cc) for k in ("products", "offers", "same", "differ", "cost_same", "failed")}
        agg["differences"] = []
        lines.append("  " + cross_line(agg))
    last = (state or {}).get("last_pass") if isinstance(state, dict) else None
    if isinstance(last, dict) and last.get("finished"):
        lines.append(f"  last full category pass: {last.get('started')} -> {last.get('finished')}, "
                     f"{_n(last.get('pages'))} page(s), {_n(last.get('our_articles_seen')):,} of "
                     f"{_n(last.get('live_articles')):,} live colour article(s) seen")
    newest = next((r for r in reversed(runs) if isinstance(r.get("today"), dict)), None)
    if newest:
        lines.append(f"  {today_line(newest['today'])} (as of {str(newest.get('finished_at') or '')[11:16]}); "
                     f"overdue {_n(newest.get('overdue'))}")
    return lines


# --- CLI --------------------------------------------------------------------------------------------------

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="H&M stock around the clock (task #401): one short run of the "
                                             "every-30-minute check. Dry run by default.")
    ap.add_argument("--apply", action="store_true", help="push the stock to Ozon (default: dry run)")
    ap.add_argument("--cross-check", type=int, default=0, metavar="N",
                    help="also re-read N category-seen products by product page and compare (a measure)")
    ap.add_argument("--ignore-quiet-hours", action="store_true",
                    help="run even inside the quiet hours (a manual run; the scheduled runs never pass it)")
    ap.add_argument("--day-summary", action="store_true",
                    help="print a day's totals from the run history (no H&M or Ozon call)")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD for --day-summary (default: today)")
    ap.add_argument("--repo", default=HERE, help="folder with the job files (default: this folder)")
    return ap.parse_args(argv)


def main(argv=None, env=None):
    args = parse_args(argv)
    env = env or Env(repo=args.repo)
    if args.day_summary:
        day = args.date or env.now().strftime("%Y-%m-%d")
        state = None
        try:
            with open(env.path(STATE_FILE), encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            pass
        for line in day_summary(read_history(env.path(HISTORY_FILE)), day, state):
            env.log(line)
        return 0
    return run(args, env)


if __name__ == "__main__":
    sys.exit(main())
