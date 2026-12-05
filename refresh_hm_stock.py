"""
Daily H&M stock refresh: reads H&M Turkey's own stock for every live H&M
product on Ozon and pushes it (business decision 2026-11-23):

    in stock on H&M          -> 5
    "few pieces left"         -> 1
    sold out                  -> 0
    removed from H&M          -> 0, then archived on Ozon (archived_hm_gone.jsonl)
    size not matched          -> untouched

H&M (Akamai) blocks plain HTTP clients and Playwright-launched browsers, so this
starts a normal Chrome with its own profile (hm_chrome_profile/) and remote
debugging, attaches over CDP, warms up on the home page and calls H&M's own
endpoints from inside that page:
  - product page  www2.hm.com/tr_tr/productpage.<article>.html  -> __NEXT_DATA__
    variations/<article>/sizes  (sizeCode <-> size name, e.g. ...003 = "S")
  - ofg.hm.com/pdh-availability/v1/product/tr/availability/<7-digit product>
    -> {"availability": [sizeCodes in stock], "fewPieceLeft": [...]}

offer_id format: HM-<10-digit article>[-<size>] (also HM1-/1-HM- variants).
No size in the offer_id = one-size product: in stock if any size of the article is.

H&M cost (task #154): the same product page also carries each colour article's TRY price
(variations/<article>/whitePriceValue, plus redPriceValue when on sale; checked on real pages
2026-11-30). The lowest positive one (the sale price if there is one, like
hm_catalog.summarize_hit) is appended per live offer to hm_price_history.jsonl, in dry run
and --apply alike (recording a cost is read-only toward Ozon). No usable price -> no row.

Safety: dry run by default (--apply pushes). Products whose page/availability
could not be read are left untouched; if more than 20% of products fail to read
(e.g. H&M blocked us), nothing is pushed at all.
Before that 20% rule is applied, the job tries to recover from a temporary block (task #326;
on 2026-12-05 H&M served "page 200 no __NEXT_DATA__" for the first 234 products in a row, then
read fine): after REWARM_AFTER_FAILS (10) failed products in a row it re-warms the session on the
H&M home page and waits REWARM_WAIT_MS (30 s), at most MAX_REWARMS (5) times; then a retry pass
re-warms once more and re-reads every product that failed, once (products read fine are never
re-read). The retry pass stops after RETRY_STOP_AFTER_FAILS (20) failures in a row ("retry pass
stopped: H&M still not readable"). The 20% rule then counts the final results; the history line
adds read_rewarms / read_retried / read_recovered.

hm_stock_last_run.json (DETAIL_FILE, task #329): {date, decisions, read_failed_products, apply, pushed}.
It is written before the ABORT / dry-run return with pushed false, and again with pushed true once the
--apply push step has run; account_snapshot.py counts H&M stock up to date only when pushed isn't false.

Task #327 (same incident): a page without __NEXT_DATA__ also names its size ("page 200 no
__NEXT_DATA__ (title: Access Denied, 1234 bytes)"), a read error always stays on one log line,
and the history line also carries products_retried / products_recovered_on_retry (= read_retried
/ read_recovered) and block_pauses (the first pass's re-warms, without the retry pass's).
"""
import argparse
import json
import re
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from ozon_client import call
from ozon_offers import is_created
from refresh_live_stock import push_stock_updates, snapshot_ozon_stock, pick_stock_examples, FAILED_OFFER_IDS
from warehouse_routing import build_routed_stock_updates
from archive_helpers import archive_offer_ids, archive_offer_ids_individually
from margin_pricing import HM_PRICE_HISTORY_FILE

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9333
PROFILE = Path(__file__).with_name("hm_chrome_profile")
HM_RE = re.compile(r"^(HM\d?-|\d-HM-)")
STOCK_IN, STOCK_FEW, STOCK_OUT = 5, 1, 0
MAX_READ_FAIL_SHARE = 0.20
HISTORY_FILE = "hm_stock_update_history.jsonl"
DETAIL_FILE = "hm_stock_last_run.json"
ARCHIVE_LOG = "archived_hm_gone.jsonl"
PAUSE = 0.8
HM_HOME = "https://www2.hm.com/tr_tr/index.html"
# Recovery from a temporary H&M block (task #326), applied before MAX_READ_FAIL_SHARE.
REWARM_AFTER_FAILS = 10       # failed products in a row -> re-warm on the home page
REWARM_WAIT_MS = 30000        # wait on the home page after a re-warm
MAX_REWARMS = 5               # re-warms in the first pass, per run
RETRY_STOP_AFTER_FAILS = 20   # retry pass gives up after this many failures in a row

# Stats of the last read_hm() run for main()'s history line: {rewarms, retried, recovered}.
READ_STATS = {}


# Live H&M offers that Ozon never created (sku 0): skipped, counted in the summary.
NOT_CREATED_SKIPPED = set()
# offer_id -> Ozon's numeric SKU from /v3/product/list; only for the history `examples`.
SKU_BY_OFFER_ID = {}


def hm_product_url(article):
    """H&M Turkey product page for an article code (10-digit article + colour)."""
    return f"https://www2.hm.com/tr_tr/productpage.{article}.html"


def build_hm_examples(before, stock_map, parsed, skipped, rng=None):
    """Up to 3 random stock-updated offers for the history line (task #200). Never raises."""
    try:
        skipped_ids = {s if isinstance(s, str) else (s.get("offer_id") if isinstance(s, dict) else str(s))
                       for s in (skipped or [])}
        url_for = {o: hm_product_url(parsed[o][0]) for o in stock_map if parsed.get(o) and parsed[o][0]}
        # Size = the offer_id size token from parse_offer (task #226), e.g. "S", "36", "XS/S".
        size_for = {o: parsed[o][1] for o in stock_map if parsed.get(o) and parsed[o][1]}
        return pick_stock_examples(before, stock_map, url_for=url_for, sku_for=SKU_BY_OFFER_ID,
                                   exclude=set(FAILED_OFFER_IDS) | skipped_ids, rng=rng,
                                   size_for=size_for)
    except Exception as e:
        print(f"(summary) couldn't build stock examples: {e}")
        return []


def live_hm_offer_ids():
    """Live H&M offer_ids that Ozon created (owner rule 2026-11-30: stock only for offers live
    and created on Ozon; pushes to sku-0 offers fail with "Product is not created")."""
    ids, last = [], ""
    NOT_CREATED_SKIPPED.clear()
    SKU_BY_OFFER_ID.clear()
    while True:
        params = {"filter": {"visibility": "ALL"}, "limit": 1000}
        if last:
            params["last_id"] = last
        res = call("/v3/product/list", params)["result"]
        for i in res["items"]:
            if i.get("archived") or not HM_RE.match(i["offer_id"]):
                continue
            if is_created(i):
                ids.append(i["offer_id"])
                if i.get("sku"):
                    SKU_BY_OFFER_ID[i["offer_id"]] = i.get("sku")
            else:
                NOT_CREATED_SKIPPED.add(i["offer_id"])
        last = res.get("last_id")
        if not last or not res["items"]:
            return ids


def parse_offer(oid):
    m = re.search(r"(\d{10})(?:-(.+))?$", oid)
    if not m:
        return None, None
    return m.group(1), (m.group(2) or "").upper().replace(" ", "")


def norm_size(name):
    return (name or "").upper().replace(" ", "")


# Every fetch has a 30 s timeout: one hung request once stalled a whole run (2026-11-23).
JS_PAGE = """async (article) => {
  const c = new AbortController(); setTimeout(() => c.abort(), 30000);
  const r = await fetch(`/tr_tr/productpage.${article}.html`, {credentials: 'include', signal: c.signal});
  if (r.status !== 200) return {status: r.status};
  // H&M redirects a delisted article to a category page
  if (r.redirected && !r.url.includes('productpage.')) return {status: 404, redirect: r.url};
  const html = await r.text();
  const m = html.match(/<script id="__NEXT_DATA__"[^>]*>([\\s\\S]*?)<\\/script>/);
  if (!m) {
    // diagnosis (task #326): a block/challenge page usually has its own <title>
    const t = html.match(/<title[^>]*>([\\s\\S]*?)<\\/title>/i);
    return {status: r.status, error: 'no __NEXT_DATA__', title: t ? t[1].trim().slice(0, 80) : '',
            size: html.length};
  }
  try {
    const v = JSON.parse(m[1]).props.pageProps.productPageProps.aemData.productArticleDetails.variations || {};
    const out = {}, prices = {};
    for (const [art, d] of Object.entries(v)) {
      out[art] = (d.sizes || []).map(s => [s.sizeCode, s.name]);
      // lowest current selling price (redPriceValue = sale price); not TRY / no positive number -> null
      const ps = [d.redPriceValue, d.whitePriceValue].map(x => parseFloat(x)).filter(x => isFinite(x) && x > 0);
      prices[art] = (ps.length && (!d.priceCurrency || d.priceCurrency === 'TRY')) ? Math.min(...ps) : null;
    }
    return {status: 200, variations: out, prices: prices};
  } catch (e) { return {status: 200, error: 'parse: ' + e}; }
}"""

JS_AVAIL = """async (pn) => {
  const c = new AbortController(); setTimeout(() => c.abort(), 30000);
  const r = await fetch(`https://ofg.hm.com/pdh-availability/v1/product/tr/availability/${pn}`, {signal: c.signal});
  return {status: r.status, body: r.status === 200 ? await r.json() : null};
}"""


def clean_price(value):
    """A positive finite TRY price as float, else None (skip, never guess)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if 0 < value < float("inf") else None


def one_line(text, limit=120):
    """First non-empty line of text, stripped and cut to limit chars (task #327: a Playwright
    AbortError once spilled its JS stack over 3 log lines)."""
    for line in str(text if text is not None else "").splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


def page_error_text(pg):
    """Error text for a product page that wasn't readable, e.g. "page 403" or
    "page 200 no __NEXT_DATA__ (title: Access Denied, 1234 bytes)" (size: task #327)."""
    text = one_line(f"page {pg.get('status')} {pg.get('error', '')}", 200)
    title = " ".join(str(pg.get("title") or "").split())[:80]
    size = pg.get("size")
    bits = [f"title: {title}"] if title else []
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        bits.append(f"{size} bytes")
    return f"{text} ({', '.join(bits)})" if bits else text


def read_product(page, pn, arts, sleep=time.sleep):
    """Read one H&M product (7-digit pn, its 10-digit colour articles) in the warmed-up page ->
    {"sizes": {article: {name: code}}, "prices": {article: TRY|None}, "avail": set, "few": set}
    (+ "gone": True when H&M removed it) or {"error": ...}. Never raises."""
    res = {"sizes": {}, "prices": {}, "avail": set(), "few": set()}
    try:
        for art in arts:  # a delisted colour redirects; another colour may still have the page
            pg = page.evaluate(JS_PAGE, art)
            if pg["status"] != 404:
                break
            sleep(PAUSE)
        if pg["status"] == 404:
            res["gone"] = True
        elif pg["status"] != 200 or "error" in pg:
            res = {"error": page_error_text(pg)}
        else:
            res["sizes"] = {a: {norm_size(n): c for c, n in s} for a, s in pg["variations"].items()}
            res["prices"] = {a: clean_price(v) for a, v in (pg.get("prices") or {}).items()}
        if "error" not in res:
            av = page.evaluate(JS_AVAIL, pn)
            if av["status"] == 404 and res.get("gone"):
                pass
            elif av["status"] != 200:
                res = {"error": f"availability {av['status']}"}
            else:
                res["avail"] = set(av["body"].get("availability") or [])
                res["few"] = set(av["body"].get("fewPieceLeft") or [])
                # page gone but H&M's stock feed still lists sizes for our articles -> don't guess
                if res.get("gone") and any(c[:10] in arts for c in res["avail"]):
                    res = {"error": "page gone but stock feed lists sizes"}
    except Exception as e:
        res = {"error": f"{type(e).__name__}: {one_line(e)}"}
    return res


def warm_up(page, wait_ms, log=print):
    """Open the H&M home page and wait wait_ms there (lets H&M/Akamai re-trust the session).
    -> True, or False when it failed (logged). Never raises."""
    try:
        page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(wait_ms)
        return True
    except Exception as e:
        log(f"  H&M: home-page warm-up failed: {type(e).__name__}: {one_line(e)}")
        return False


def _result_text(res):
    return res.get("error") or ("gone" if res.get("gone") else "ok")


def read_products(page, products, sleep=time.sleep, log=print):
    """Read every product ({7-digit: [10-digit articles]}) in sorted order -> (out, stats).
    out is read_hm()'s result; stats = {"rewarms", "retried", "recovered"} (task #326):
    - first pass: after REWARM_AFTER_FAILS failed products in a row, re-warm on the home page
      (REWARM_WAIT_MS), at most MAX_REWARMS times;
    - retry pass: if any product failed, re-warm once more and re-read each failed product once;
      a read without an error replaces the old result, a failed one keeps its new error. Stops
      after RETRY_STOP_AFTER_FAILS failures in a row. Products read fine are never re-read.
    stats["rewarms"] counts every re-warm (first pass + the one before the retry pass)."""
    out = {}
    stats = {"rewarms": 0, "retried": 0, "recovered": 0}
    items = sorted(products.items())
    first_pass_rewarms = streak = 0
    for i, (pn, arts) in enumerate(items, 1):
        res = read_product(page, pn, arts, sleep=sleep)
        out[pn] = res
        if i % 25 == 0 or "error" in res:
            log(f"  [{i}/{len(products)}] {pn}: {_result_text(res)}")
        sleep(PAUSE)
        if "error" not in res:
            streak = 0
            continue
        streak += 1
        if streak >= REWARM_AFTER_FAILS and first_pass_rewarms < MAX_REWARMS:
            first_pass_rewarms += 1
            stats["rewarms"] += 1
            log(f"  H&M: {streak} reads failed in a row - re-warming on the home page "
                f"({first_pass_rewarms}/{MAX_REWARMS})")
            warm_up(page, REWARM_WAIT_MS, log=log)
            streak = 0

    failed = [pn for pn, _ in items if "error" in out[pn]]
    if not failed:
        return out, stats
    log(f"Retry pass: re-reading {len(failed)} failed H&M product(s)...")
    stats["rewarms"] += 1
    warm_up(page, REWARM_WAIT_MS, log=log)
    streak = 0
    for j, pn in enumerate(failed, 1):
        res = read_product(page, pn, products[pn], sleep=sleep)
        stats["retried"] += 1
        out[pn] = res
        if "error" in res:
            streak += 1
        else:
            stats["recovered"] += 1
            streak = 0
        if j % 25 == 0 or "error" in res:
            log(f"  retry [{j}/{len(failed)}] {pn}: {_result_text(res)}")
        sleep(PAUSE)
        if streak >= RETRY_STOP_AFTER_FAILS and j < len(failed):
            log(f"  retry pass stopped: H&M still not readable ({streak} failed in a row; "
                f"{len(failed) - j} product(s) not retried)")
            break
    log(f"Retry pass: {stats['recovered']} of {len(failed)} read on the second try.")
    return out, stats


def block_retry_counts(stats):
    """read_products() stats -> the task #327 history keys (added next to read_*):
    products_retried (= retried), products_recovered_on_retry (= recovered) and block_pauses
    (the first pass's block re-warms: rewarms without the one before the retry pass, which runs
    whenever a product was retried). Never raises; missing/bad values count as 0."""
    def num(key):
        try:
            return max(0, int((stats or {}).get(key) or 0))
        except (TypeError, ValueError, AttributeError):
            return 0
    retried = num("retried")
    return {"products_retried": retried, "products_recovered_on_retry": num("recovered"),
            "block_pauses": max(0, num("rewarms") - (1 if retried else 0))}


def read_hm(products):
    """products: {7-digit: [10-digit articles]} ->
    {7-digit: {"sizes": {article: {name: code}}, "prices": {article: TRY|None}, "avail": set, "few": set}
     | {"error": ...}}. The re-warm / retry stats go to READ_STATS (task #326)."""
    READ_STATS.clear()
    from playwright.sync_api import sync_playwright
    import hm_chrome_lock
    PROFILE.mkdir(exist_ok=True)
    # The 03:00 new-products job uses the same Chrome profile/port: wait for it instead of clashing.
    hm_chrome_lock.acquire("refresh_hm_stock")
    proc = subprocess.Popen([CHROME, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                             "--no-first-run", "--no-default-browser-check", "--window-size=1100,800",
                             "--window-position=40,40", "about:blank"])
    out = {}
    try:
        # Wait until Chrome's debug port answers (a fixed 4 s sleep failed once on 2026-11-24
        # when Chrome started slowly); give up after 30 s and let connect_over_cdp report it.
        import urllib.request
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2).close()
                break
            except OSError:
                time.sleep(0.5)
        with sync_playwright() as p:
            b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
            page = b.contexts[0].pages[0]
            page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)
            out, stats = read_products(page, products)
            READ_STATS.update(stats)
            b.close()
    finally:
        proc.terminate()
        hm_chrome_lock.release()
    return out


def decide(oid, art, size, info):
    """-> (stock, reason) or (None, reason) to leave untouched."""
    if "error" in info:
        return None, "read_failed"
    if info.get("gone"):
        return STOCK_OUT, "product_gone"
    sizes = info["sizes"].get(art)
    if sizes is None:
        return STOCK_OUT, "colour_gone"
    if not size:
        codes = list(sizes.values())
    elif size in sizes:
        codes = [sizes[size]]
    elif size in (bare := {re.sub(r"[^0-9A-Z]", "", k): c for k, c in sizes.items()}):
        # socks: offer_id token is the size name without separators ("36-38" -> "3638",
        # hm_catalog.ru_size); found 2026-11-27 -- these were never matched, so never got stock
        codes = [bare[size]]
    else:
        # e.g. HM-0868220003-4: the "-4" is likely a pack count, not an H&M size name — don't guess
        return None, "size_not_matched"
    if any(c in info["avail"] and c not in info["few"] for c in codes):
        return STOCK_IN, "in_stock"
    if any(c in info["few"] for c in codes):
        return STOCK_FEW, "few_left"
    return STOCK_OUT, "sold_out"


def hm_cost_rows(parsed, info, today):
    """parsed: {offer_id: (article, size)}, info: read_hm() result -> hm_price_history.jsonl rows.
    One row per live H&M offer whose product was read without error, is not gone, and whose own
    10-digit article has a price. All sizes share the article's price (size_not_matched too)."""
    rows = []
    for oid, (art, _size) in parsed.items():
        if not art:
            continue
        res = info.get(art[:7])
        if not res or "error" in res or res.get("gone"):
            continue
        if art not in (res.get("sizes") or {}):
            continue  # colour gone
        price = clean_price((res.get("prices") or {}).get(art))
        if price is None:
            continue
        rows.append({"date": str(today), "offer_id": oid,
                     "url": f"https://www2.hm.com/tr_tr/productpage.{art}.html",
                     "price": price, "currency": "TRY"})
    return rows


def append_cost_rows(rows, path=HM_PRICE_HISTORY_FILE):
    if not rows:
        return
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def detail_payload(decisions, failed, apply, pushed, now=None):
    """DETAIL_FILE content. date / decisions / read_failed_products keep their shape (account_snapshot.py,
    catalog_status.py and task_status.py read them). Task #329, additive: apply (the run had --apply) and
    pushed (true only once the --apply push step has run), so the Overview doesn't count an aborted or
    dry run's decisions as H&M stock up to date."""
    now = now if isinstance(now, datetime) else datetime.now()
    return {"date": now.isoformat(timespec="seconds"), "decisions": decisions,
            "read_failed_products": failed, "apply": bool(apply), "pushed": bool(pushed)}


def write_detail(payload, path=DETAIL_FILE):
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="push to Ozon (default: dry run)")
    ap.add_argument("--limit", type=int, default=0, help="only read the first N H&M products (testing)")
    args = ap.parse_args()

    offers = live_hm_offer_ids()
    if NOT_CREATED_SKIPPED:
        print(f"{len(NOT_CREATED_SKIPPED)} live H&M offer(s) were never created on Ozon (sku 0) — skipped.")
    parsed = {o: parse_offer(o) for o in offers}
    no_article = [o for o, (a, _) in parsed.items() if not a]
    products = defaultdict(set)
    for o, (a, _) in parsed.items():
        if a:
            products[a[:7]].add(a)
    products = {k: sorted(v) for k, v in sorted(products.items())}
    if args.limit:
        products = dict(list(products.items())[:args.limit])
    print(f"{len(offers):,} live H&M offer_id(s), {len(products):,} H&M product(s) to read"
          f"{f' (limited to {args.limit})' if args.limit else ''}; {len(no_article)} without a 10-digit article (untouched).")

    info = read_hm(products)
    failed = [pn for pn, r in info.items() if "error" in r]
    print(f"Read {len(info) - len(failed):,} of {len(info):,} H&M product(s); {len(failed)} failed."
          + (f" (after {READ_STATS.get('rewarms', 0)} re-warm(s) and a retry pass:"
             f" {READ_STATS.get('recovered', 0)} of {READ_STATS.get('retried', 0)} re-read ok)"
             if READ_STATS.get("retried") else ""))

    cost_rows = hm_cost_rows(parsed, info, datetime.now().strftime("%Y-%m-%d"))
    try:
        append_cost_rows(cost_rows)
    except OSError as e:
        print(f"WARNING: could not write {HM_PRICE_HISTORY_FILE}: {e}")
    cost_share = round(100 * len(cost_rows) / len(offers), 1) if offers else 0.0
    print(f"H&M cost captured for {len(cost_rows):,} of {len(offers):,} live H&M offer(s) ({cost_share}%)"
          f" -> {HM_PRICE_HISTORY_FILE}")

    decisions, reasons = {}, defaultdict(int)
    for o, (a, s) in parsed.items():
        if not a or a[:7] not in info:
            continue
        stock, why = decide(o, a, s, info[a[:7]])
        reasons[why] += 1
        if stock is not None:
            decisions[o] = {"stock": stock, "why": why}
    print("Decision per offer:", dict(reasons))
    # Written before the abort / dry-run returns with pushed false; rewritten with pushed true after the push.
    detail = detail_payload(decisions, failed, args.apply, pushed=False)
    write_detail(detail)

    if info and len(failed) / len(info) > MAX_READ_FAIL_SHARE:
        print(f"ABORT: {len(failed)}/{len(info)} products could not be read (> {MAX_READ_FAIL_SHARE:.0%}) — "
              f"H&M may be blocking us. Nothing pushed.")
        return 2
    if not args.apply:
        print(f"DRY RUN — nothing pushed. Details in {DETAIL_FILE}.")
        return 0

    stock_map = {o: d["stock"] for o, d in decisions.items()}
    routed, skipped = build_routed_stock_updates(stock_map)
    before = snapshot_ozon_stock(stock_map.keys())
    ok, bad = push_stock_updates(routed)
    try:
        write_detail(dict(detail, pushed=True))
    except OSError as e:
        print(f"WARNING: could not update {DETAIL_FILE} (pushed): {e}")
    changed = sum(1 for o, v in stock_map.items() if (before or {}).get(o) is not None and before[o] != v)
    examples = build_hm_examples(before, stock_map, parsed, skipped)

    # Business rule 2026-11-23: offers removed from H&M (whole product or that colour) are archived.
    # Only after their stock is 0 on Ozon (Ozon refuses to archive items with warehouse stock).
    gone = sorted(o for o, d in decisions.items()
                  if d["why"] in ("product_gone", "colour_gone") and o not in FAILED_OFFER_IDS)
    archived, archive_blocked = 0, []
    if gone:
        print(f"\nArchiving {len(gone)} offer(s) removed from H&M (log: {ARCHIVE_LOG})...")
        archived, archive_failed, _ = archive_offer_ids(gone, ARCHIVE_LOG)
        if archive_failed:
            ok_ind, archive_blocked, other = archive_offer_ids_individually(gone, ARCHIVE_LOG)
            archived += len(ok_ind)
            archive_blocked += [o for o, _ in other]
        print(f"Archived {archived}; {len(archive_blocked)} refused by Ozon (e.g. Ozon-warehouse stock).")

    summary = {"date": datetime.now().strftime("%Y-%m-%d"), "offers_live": len(offers),
               "skipped_not_created": len(NOT_CREATED_SKIPPED),
               "products_read": len(info) - len(failed), "products_read_failed": len(failed),
               "decisions": dict(reasons), "routing_skipped": len(skipped or []),
               "push_rows_ok": ok, "push_rows_failed": bad, "products_push_failed": len(FAILED_OFFER_IDS),
               "stock_changed": changed, "archived_gone": archived, "archive_refused": len(archive_blocked),
               "hm_cost_captured": len(cost_rows), "hm_cost_share": cost_share,
               "examples": examples,
               # task #326, additive: re-warms and the retry pass of failed reads
               "read_rewarms": READ_STATS.get("rewarms", 0), "read_retried": READ_STATS.get("retried", 0),
               "read_recovered": READ_STATS.get("recovered", 0)}
    summary.update(block_retry_counts(READ_STATS))  # task #327, additive
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(summary) + "\n")
    print("Done.", json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
