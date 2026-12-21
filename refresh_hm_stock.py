"""
Daily H&M stock refresh: reads H&M Turkey's own stock for every live H&M
product on Ozon and pushes it (business decision 2026-11-23; "in stock" was 5
until the owner's stock urgency rule, 2026-12-14, task #394: stock on Ozon is
only 0, 1 or 2):

    in stock on H&M          -> 2 (STOCK_IN = stock_urgency.STOCK_CAP)
    "few pieces left"         -> 1
    sold out                  -> 0
    removed from H&M          -> 0, then archived on Ozon (archived_hm_gone.jsonl)
    size not matched          -> untouched

main() passes the decided stock through stock_urgency.urgency_stock() once more
(a guard) and prints the stock levels before routing; the history line adds
stock_cap (2), stock_levels ({"0", "1", "2"} offer counts) and max_stock_pushed
(the largest stock in the routed rows). hm_stock_last_run.json keeps its shape.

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

Task #338: on 2026-12-08 at 02:00 H&M answered every request with 403 "Access Denied", the home
page included: 946/946 "page 403" -> ABORT -> 0% H&M cost -> 05:00 skipped H&M -> H&M stock and
price 0 on the Overview. The re-warm reloaded the home page without looking at what came back. Now
every home-page load (the first warm-up, each re-warm, the one before the retry pass) goes through
home_check(): HTTP 403 or "Access Denied" in the title = blocked. A blocked home page starts a fresh
session (fresh_session(): the H&M-only profile's cookies cleared, home page again, REWARM_WAIT_MS);
still blocked -> wait BLOCK_PROBE_WAIT_MS (10 min) and start another fresh session, at most
BLOCK_WAIT_MAX_MS (60 min) of waiting per run (BlockGuard). No product page is read while waiting.
When the budget is spent (a hard block), the next REWARM_AFTER_FAILS (10) products are a probe: if
they all fail, every product not read yet gets "not read: H&M blocked (home page 403, title: Access
Denied)", reading stops and the retry pass is skipped ("retry pass skipped: H&M is blocking us
(...)"), so a blocked site no longer gets 900+ requests; one good read means the home-page signal
was wrong and reading goes on. main() then prints "H&M blocked us: home page 403 (title: Access
Denied); N fresh session(s), waited W min; K product(s) not read." just before the unchanged ABORT
line (exit 2, nothing pushed, detail file pushed false), or a one-line note when a run recovered.
The ABORT / 20% (MAX_READ_FAIL_SHARE) rule, the price job's 80% H&M cost freshness rule and the
history keys are unchanged. The H&M Chrome lock (hm_chrome_lock) is held during the wait on
purpose, so the 03:00 new-products H&M part doesn't hit the blocked site meanwhile; the worst case
(5 s + 7 fresh sessions + 60 min, then a full ~65 min read with re-warms, ~2h15m) stays well under
hm_chrome_lock.STALE_S (3 h).

Task #339 (same 2026-12-08 incident, on top of #338): product pages that answer 403 while the home
page itself looks fine. A first-pass failure streak whose failures are all "page 403"
(HARD_BLOCK_ERROR_PREFIX, is_hard_block()) is a hard block, apart from the 200 no-__NEXT_DATA__
challenge (which keeps the #326 behaviour exactly; a mixed streak too). Each first-pass re-warm for
it keeps today's line and first starts a new H&M session: read_all() passes reset_hm_session() (CDP
Network.clearBrowserCookies + Storage.clearDataForOrigin www2.hm.com "all", then detach; never
raises), logged as "  H&M: all 10 answered 403 - clearing the H&M session (cookies, site data)
before the re-warm". Once the MAX_REWARMS re-warms are used, up to MAX_HARD_BLOCK_COOLDOWNS (4)
cool-downs: wait HARD_BLOCK_COOLDOWN_MS (15 min, page.wait_for_timeout), new session, re-warm
(not counted in read_rewarms). The cool-downs share BlockGuard's BLOCK_WAIT_MAX_MS budget with the
home-page waits, so a run never waits more than 60 min in all and the lock bound above holds. Then
the first pass stops: the products not read yet get NOT_READ_BLOCKED_ERROR without a request (the
retry pass is unchanged and may still read them). A permanent 403 block on the product pages costs
100 + 20 page reads and about 65 min instead of ~966 reads. Every home-page load's HTTP status is
kept: read_all() logs "H&M home page: HTTP 200" (or "unknown") after the first load, home_check()
and warm_up() log "  H&M: home page answered HTTP 429" for a status outside 200-399 (a blocked 403
home page is logged by BlockGuard), to tell a per-session block from a per-IP one. On ABORT after
such a streak one line follows the unchanged ABORT line: "H&M block: HTTP 403 on every read (home
page 200); 9 session reset(s), 4 cool-down(s) of 15 min, 846 product(s) not read." The history line
adds session_resets, block_cooldowns, not_read_blocked and home_status (HARD_BLOCK_STATS); the 20%
abort is unchanged.

Task #368 (2026-12-10): H&M now allows each browser session only about 43 product pages. Every new
session read 42-43 products (sessions started at products 1, 54, 107, 167, 220, 272 and the retry
pass), then got "page 403" on every read; after the 2nd such session the home page itself answered
403 for 10-20 min, the 60 min wait budget ran out, the first pass stopped at 324, the retry pass at
62 -> 680/979 failed -> ABORT (exit 2, no "Done."). Now read_products() learns the allowance in the
run: when an all-403 first-pass streak reaches REWARM_AFTER_FAILS (10) after a session read at least
MIN_SESSION_READS (10) products fine, that count is the budget (the smallest seen) and a new H&M
session is started every max(MIN_SESSION_READS, int(budget * SESSION_BUDGET_SHARE (0.7))) products
(43 -> every 30): "  H&M: this session read 43 product(s) before H&M answered 403 - a new H&M session
every 30 product(s) from now on"; the #339 re-warm / cool-down / stop then runs unchanged. The same
in the retry pass: 10 "page 403" in a row after >= 10 good reads in the session -> learn, a new
session right away, the retry streak starts again (otherwise the 20-failure stop is unchanged). A
renewal happens before a product read once the session requested renew_every products: "  H&M: new
H&M session after 30 product read(s) (renewal k/50)", reset_hm_session() (not counted in
session_resets), the guard's home-page check with SESSION_RENEW_WAIT_MS (10 s; a blocked home page
goes through BlockGuard, same 60 min budget), new counters; at most MAX_SESSION_RENEWALS (50) per run
("  H&M: 50 session renewal(s) used - no more this run", once). A session also starts after a #339
reset and after the guard's fresh session (cookies cleared); a plain re-warm doesn't start one.
Without a 403 streak after good reads nothing changes. Renewals never use MAX_REWARMS and aren't in
read_rewarms. main() prints "H&M sessions: H&M answered 403 after 43 product(s) in one session; 31
new session(s), one every 30 product(s)." right after the "Read ..." line when an allowance was
learned; the history line adds session_budget, session_renew_every (null when none was learned) and
session_renewals (SESSION_STATS, session_counts()). The ABORT / 20% rule is unchanged. Renewals add
at most MAX_SESSION_RENEWALS x SESSION_RENEW_WAIT_MS (~8 min) to the lock's worst case (~2h23m),
still under hm_chrome_lock.STALE_S (3 h).

Task #375 (2026-12-10/11: H&M blocked the 02:00 run after 300-400 of ~980 products, ABORT, nothing
pushed, H&M cost for 39-46% -> the price job skipped H&M -> Overview H&M stock and price 0; at 04:09
H&M was readable again, but nothing tried again and every run started from zero). Today's good reads
are kept in TODAY_READS_FILE (hm_stock_reads_today.json, gitignored): {version 1, date (local
YYYY-MM-DD), updated_at, products: {pn: {arts (the articles requested, sorted), read_at, res}}}, res =
read_product()'s result with its sets as sorted lists ("gone": true only when gone; results with an
"error" are never saved). It is written right after reading, BEFORE the 20% decision, so an aborted
run keeps its progress (atomically: a .tmp file, then os.replace; a failed write is a WARNING line);
a dry run saves its reads too, like its cost rows.
A later run the same day (started by hand) reuses a product's earlier read only when its current article list is a subset
of the articles read then (reusable_reads(); a new colour article is re-read, otherwise decide() would
call it colour_gone from old data, push 0 and archive it), prints "N H&M product(s) already read
earlier today (hm_stock_reads_today.json) - reading the other M." and reads only the rest; with
nothing left it doesn't start Chrome or take the H&M lock. Another day's, a corrupt or a malformed
file/entry is ignored. --reread ignores today's reads (the file is still rewritten). The decisions, the
detail file, the unchanged 20% abort, the push and the archive of gone offers use the merged results;
the "Read X of Y ..." line adds " (E read earlier today)". hm_price_history.jsonl: a run that reused
earlier reads appends only rows (of products read now or earlier today) whose offer_id has no row
dated today yet, so no offer_id gets a second row for the day (a run that reused nothing appends its
rows as before, cost_rows_to_write()); "H&M cost captured" / hm_cost_captured /
hm_cost_share count the merged rows (what the price job's todays_hm_cost_offer_ids() sees). A run that
reused earlier reads adds the history keys products_read_earlier_today and products_read_this_run
(products_read = both together); no key renamed or removed.

Task #397 (owner 2026-12-14: short H&M descriptions rewritten from the H&M page's facts, with Состав / Уход
from the H&M label, by the 07:30 content job, which never opens H&M). JS_PAGE parses __NEXT_DATA__ once, as
before, and also returns "facts": per colour article of the page, the variation's description,
compositions, careInstructions, name (the colour) and only the whitelisted productAttributes values
(content_facts.HM_ATTR_KEYS, found at the top, nested up to 3 levels or as {key|id|name|code, values|value}
items; never content_facts.HM_ATTR_SKIP: measurements, the model's height, detailed descriptions), from the
variation, else from productArticleDetails, plus the top-level attribute names (diagnosis). This sits in its
own try/catch: a facts problem gives facts {} and never changes status, variations, prices or the errors.
No new fetch: the same requests per product as before (JS_PAGE once, the 404 colour fallbacks, JS_AVAIL).
read_product() copies a dict facts into res["facts"]; _res_to_json() leaves it out of TODAY_READS_FILE
(format unchanged). main() saves the facts of this run's good reads (fresh reads only, only the articles
requested, products[pn]) into HM_FACTS_FILE (hm_product_facts.json, gitignored) with
content_facts.save_hm_facts (merged, entries not refreshed for 30 days dropped, .tmp then os.replace),
right after TODAY_READS_FILE and before the 20% decision, so an aborted run keeps what it read: "H&M product
facts saved for N article(s) (M with attributes) -> hm_product_facts.json", or a "WARNING: could not write
hm_product_facts.json: ..." line. Decisions, push, ABORT / 20% rule, the Done line, the history keys and
the detail file are unchanged.
"""
import argparse
import json
import os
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
from margin_pricing import HM_PRICE_HISTORY_FILE, todays_hm_cost_offer_ids
from stock_urgency import STOCK_CAP, level_counts, levels_line, max_stock, urgency_stock
import content_facts
import hidden_chrome

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9333
PROFILE = Path(__file__).with_name("hm_chrome_profile")
HM_RE = re.compile(r"^(HM\d?-|\d-HM-)")
# Task #394 (owner 2026-12-14): stock on Ozon is only 0, 1 or 2; "in stock" was 5 before.
STOCK_IN, STOCK_FEW, STOCK_OUT = STOCK_CAP, 1, 0
# read_product()'s error when the product page is 404 but H&M's stock feed still lists sizes for our
# articles. The 02:00 job leaves such offers alone; the rolling job (task #448) reads it as "not for sale
# on H&M": a {"page_unavailable": True} result that decide() turns into stock 0 (never archived).
PAGE_GONE_FEED_ERROR = "page gone but stock feed lists sizes"
MAX_READ_FAIL_SHARE = 0.20
HISTORY_FILE = "hm_stock_update_history.jsonl"
DETAIL_FILE = "hm_stock_last_run.json"
ARCHIVE_LOG = "archived_hm_gone.jsonl"
# Today's good reads (task #375): a later run the same day reads only the products still missing.
TODAY_READS_FILE = "hm_stock_reads_today.json"
TODAY_READS_VERSION = 1
# The H&M page facts for the 07:30 content job's descriptions (task #397, content_facts.save_hm_facts).
HM_FACTS_FILE = content_facts.HM_FACTS_FILE
PAUSE = 0.8
HM_HOME = "https://www2.hm.com/tr_tr/index.html"
# Recovery from a temporary H&M block (task #326), applied before MAX_READ_FAIL_SHARE.
REWARM_AFTER_FAILS = 10       # failed products in a row -> re-warm on the home page
REWARM_WAIT_MS = 30000        # wait on the home page after a re-warm
MAX_REWARMS = 5               # re-warms in the first pass, per run
RETRY_STOP_AFTER_FAILS = 20   # retry pass gives up after this many failures in a row
# A blocked H&M home page (task #338): fresh sessions every 10 min, at most 60 min of waiting per run.
BLOCK_PROBE_WAIT_MS = 10 * 60 * 1000
BLOCK_WAIT_MAX_MS = 60 * 60 * 1000
# Product pages answering HTTP 403 (task #339): a first-pass failure streak that is all "page 403".
HARD_BLOCK_ERROR_PREFIX = "page 403"
HARD_BLOCK_COOLDOWN_MS = 15 * 60 * 1000   # one cool-down once the re-warms are used up
MAX_HARD_BLOCK_COOLDOWNS = 4              # cool-downs per run (inside BLOCK_WAIT_MAX_MS), then stop
NOT_READ_BLOCKED_ERROR = "not read: H&M kept answering 403 (blocked)"
HM_ORIGIN = "https://www2.hm.com"
# H&M allows each browser session only so many product pages (task #368, 2026-12-10: 42-43): the
# allowance is learned in the run from a 403 streak, then a new session starts before it runs out.
MIN_SESSION_READS = 10          # good reads a session needs before its 403 streak counts as its allowance
SESSION_BUDGET_SHARE = 0.7      # a new session after 70% of the learned allowance (43 -> every 30)
SESSION_RENEW_WAIT_MS = 10000   # wait on the home page after a renewal
MAX_SESSION_RENEWALS = 50       # renewals per run

# Stats of the last read_hm() run for main()'s history line: {rewarms, retried, recovered}.
READ_STATS = {}
# The block guard of the last read_all() run (task #338, BlockGuard.summary()), for main()'s
# block line only; never written to the history file.
BLOCK_STATS = {}
# The 403-streak stats of the last read_all() run (task #339): session_resets, block_cooldowns,
# not_read_blocked, home_status, hard_block; for main()'s history line and its "H&M block:" line.
HARD_BLOCK_STATS = {}
# The learned per-session allowance of the last read_all() run (task #368): budget, renew_every,
# renewals; for main()'s history line and its "H&M sessions:" line.
SESSION_STATS = {}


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
    const pad = JSON.parse(m[1]).props.pageProps.productPageProps.aemData.productArticleDetails;
    const v = pad.variations || {};
    const out = {}, prices = {};
    for (const [art, d] of Object.entries(v)) {
      out[art] = (d.sizes || []).map(s => [s.sizeCode, s.name]);
      // lowest current selling price (redPriceValue = sale price); not TRY / no positive number -> null
      const ps = [d.redPriceValue, d.whitePriceValue].map(x => parseFloat(x)).filter(x => isFinite(x) && x > 0);
      prices[art] = (ps.length && (!d.priceCurrency || d.priceCurrency === 'TRY')) ? Math.min(...ps) : null;
    }
    // task #397: the page facts for the content job's descriptions (no extra request). Its own try/catch:
    // a facts problem gives facts {} and never changes status, variations, prices or errors.
    let facts = {};
    try {
      const KEYS = ['fits', 'garmentLength', 'sleeveLength', 'neckLineStyle', 'waistRise', 'clothingStyle',
                    'weight', 'materials'];
      const SKIP = ['detailedDescriptions', 'modelHeightGarmentSize', 'measurement'].map(k => k.toLowerCase());
      const canon = (k) => typeof k === 'string' ? KEYS.find(x => x.toLowerCase() === k.toLowerCase()) : undefined;
      const skipped = (k) => typeof k === 'string' && SKIP.includes(k.toLowerCase());
      const ids = (o) => ['key', 'id', 'name', 'code'].map(f => o[f]);
      const isObj = (o) => !!o && typeof o === 'object' && !Array.isArray(o);
      const small = (x, n) => {
        if (x === undefined || x === null) return null;
        const t = JSON.stringify(x);
        return (t !== undefined && t.length <= n) ? x : (typeof x === 'string' ? x.slice(0, n) : null);
      };
      const empty = (x) => x === undefined || x === null || x === '' ||
                           (Array.isArray(x) && !x.length) || (isObj(x) && !Object.keys(x).length);
      const itemKey = (o) => (isObj(o) && ('values' in o || 'value' in o)) ? ids(o).map(canon).find(Boolean) : undefined;
      const pick = (pa) => {      // whitelisted raw values: top-level keys, nested <= 3, or {key, values} items
        const got = {};
        const put = (k, x) => { if (!(k in got) && !empty(x)) { const y = small(x, 4000); if (y !== null) got[k] = y; } };
        const walk = (node, depth) => {
          if (!node || typeof node !== 'object' || depth > 3) return;
          if (Array.isArray(node)) {
            for (const it of node.slice(0, 200)) {
              if (!isObj(it) || ids(it).some(skipped)) continue;
              const k = itemKey(it);
              if (k) put(k, 'values' in it ? it.values : it.value); else walk(it, depth + 1);
            }
            return;
          }
          if (ids(node).some(skipped)) return;
          const k0 = itemKey(node);
          if (k0) { put(k0, 'values' in node ? node.values : node.value); return; }
          const rest = [];
          for (const [k, x] of Object.entries(node)) {
            if (skipped(k)) continue;
            const ck = canon(k);
            if (ck) put(ck, x); else rest.push(x);
          }
          for (const x of rest) walk(x, depth + 1);
        };
        walk(pa, 0);
        return got;
      };
      const keysOf = (pa) => {    // diagnosis: the names at productAttributes' top level
        const names = [];
        if (Array.isArray(pa)) {
          for (const it of pa.slice(0, 40)) {
            const id = isObj(it) ? ids(it).find(x => typeof x === 'string') : undefined;
            if (id) names.push(id.slice(0, 60));
          }
        } else if (isObj(pa)) {
          for (const k of Object.keys(pa).slice(0, 40)) names.push(k.slice(0, 60));
        }
        return names;
      };
      for (const [art, d] of Object.entries(v)) {
        try {
          if (!isObj(d)) continue;
          let pa = pick(d.productAttributes), src = d.productAttributes;
          if (!Object.keys(pa).length) { pa = pick(pad.productAttributes); src = pad.productAttributes; }
          facts[art] = {description: small(d.description || pad.description, 3000),
                        compositions: small(d.compositions, 4000), careInstructions: small(d.careInstructions, 4000),
                        name: small(d.name, 200), productAttributes: pa, productAttributeKeys: keysOf(src)};
        } catch (e) { /* this colour without facts */ }
      }
    } catch (e) { facts = {}; }
    return {status: 200, variations: out, prices: prices, facts: facts};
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
    (+ "gone": True when H&M removed it) or {"error": ...}. Never raises.
    Task #397: a page read fine also gives "facts" ({article: the page script's facts entry}) when the
    script returned them as a dict; the same evaluate() calls as before, and facts never change the rest."""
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
            try:   # task #397: the page facts for the content job; never part of the stock result
                if isinstance(pg.get("facts"), dict):
                    res["facts"] = pg["facts"]
            except Exception:
                pass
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
                    res = {"error": PAGE_GONE_FEED_ERROR}
    except Exception as e:
        res = {"error": f"{type(e).__name__}: {one_line(e)}"}
    return res


def response_status(resp):
    """HTTP status of a Playwright Response (page.goto's return value) -> int, or None when there
    is none (e.g. page.goto returned None). Never raises (task #339)."""
    try:
        status = getattr(resp, "status", None)
    except Exception:
        return None
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _home_status_line(status):
    """"  H&M: home page answered HTTP 429" for a status outside 200-399, else None (task #339)."""
    if status is not None and not 200 <= status <= 399:
        return f"  H&M: home page answered HTTP {status}"
    return None


def warm_up(page, wait_ms, log=print, seen=None):
    """Open the H&M home page and wait wait_ms there (lets H&M/Akamai re-trust the session).
    -> True, or False when it failed (logged). Never raises.
    Task #339: a home page answering outside 200-399 is logged ("  H&M: home page answered HTTP 403")
    and still counts as a warm-up; when seen is a dict, seen["home_status"] gets the status (if any)."""
    try:
        status = response_status(page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000))
        if status is not None and isinstance(seen, dict):
            seen["home_status"] = status
        line = _home_status_line(status)
        if line:
            log(line)
        page.wait_for_timeout(wait_ms)
        return True
    except Exception as e:
        log(f"  H&M: home-page warm-up failed: {type(e).__name__}: {one_line(e)}")
        return False


def home_check(page, wait_ms, log=print):
    """warm_up() that also looks at what came back (task #338): open the H&M home page, wait wait_ms,
    read the page title -> {"status": int|None, "title": str, "blocked": bool}. Never raises.
    blocked = HTTP 403 or "access denied" in the title. A failed load is logged exactly like
    warm_up() and gives blocked False (no wait); an unknown status/title also gives blocked False.
    Task #339: a status outside 200-399 that isn't a block (e.g. 429, 503) is logged like warm_up()
    does; a blocked home page is logged by BlockGuard."""
    try:
        resp = page.goto(HM_HOME, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(wait_ms)
    except Exception as e:
        log(f"  H&M: home-page warm-up failed: {type(e).__name__}: {one_line(e)}")
        return {"status": None, "title": "", "blocked": False}
    status = response_status(resp)
    try:
        title = " ".join(str(page.title() or "").split())[:80]
    except Exception:
        title = ""
    blocked = status == 403 or "access denied" in title.lower()
    line = None if blocked else _home_status_line(status)
    if line:
        log(line)
    return {"status": status, "title": title, "blocked": blocked}


def is_hard_block(res):
    """True only for a read that failed with HTTP 403 ("page 403...", task #339). Never raises."""
    try:
        return str(res.get("error") or "").startswith(HARD_BLOCK_ERROR_PREFIX)
    except Exception:
        return False


def reset_hm_session(page, log=print):
    """Start a new H&M session in our own Chrome (task #339): clear every cookie and the
    www2.hm.com site storage over a CDP session, then detach. hm_chrome_profile/ is used only by
    our H&M jobs (nothing logs in there), so clearing all cookies is safe.
    -> True, or False when it failed (logged on one line). Never raises."""
    cdp = None
    try:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Network.clearBrowserCookies")
        cdp.send("Storage.clearDataForOrigin", {"origin": HM_ORIGIN, "storageTypes": "all"})
        return True
    except Exception as e:
        log(f"  H&M: clearing the H&M session failed: {type(e).__name__}: {one_line(e)}")
        return False
    finally:
        if cdp is not None:
            try:
                cdp.detach()
            except Exception:
                pass


def fresh_session(page, log=print):
    """Clear the H&M Chrome's cookies (hm_chrome_profile is H&M-only, so nothing else is lost),
    then home_check() with REWARM_WAIT_MS. A failed clear is logged on one line. Never raises."""
    try:
        page.context.clear_cookies()
    except Exception as e:
        log(f"  H&M: could not clear cookies: {type(e).__name__}: {one_line(e)}")
    return home_check(page, REWARM_WAIT_MS, log=log)


def _home_desc(status, title):
    """"home page 403, title: Access Denied" (the not-read error / retry-skip text)."""
    bits = [f"home page {status}" if status is not None else "home page"]
    if title:
        bits.append(f"title: {title}")
    return ", ".join(bits)


class BlockGuard:
    """One per run (task #338): the H&M home page itself is blocked (2026-12-08: 403 Access Denied
    on every request). Counts blocked home loads, fresh sessions and the wait, keeps the last blocked
    status/title. recover() -> True once the home page is readable, False after a hard block."""

    def __init__(self):
        self.blocked_loads = 0
        self.fresh_sessions = 0
        self.waited_ms = 0
        self.status = None
        self.title = ""
        self.hard_block = False   # recover() gave up at least once this run
        self.probe_left = 0       # products left in the post-hard-block probe (0 = no probe running)
        self.not_read = 0         # products never read because H&M kept blocking us
        self.home_status = None   # task #339: HTTP status of the last home load that had one
        self.cooldown_ms = 0      # task #339: 403 cool-downs, inside the same BLOCK_WAIT_MAX_MS budget

    def note(self, check):
        """Record a home_check() result -> its blocked flag."""
        if check.get("status") is not None:
            self.home_status = check.get("status")
        if check.get("blocked"):
            self.blocked_loads += 1
            self.status, self.title = check.get("status"), check.get("title") or ""
            return True
        return False

    def waited_min(self):
        return self.waited_ms // 60000

    def wait_left_ms(self):
        """What is left of the run's BLOCK_WAIT_MAX_MS wait budget (home-page waits + 403 cool-downs)."""
        return max(0, BLOCK_WAIT_MAX_MS - self.waited_ms - self.cooldown_ms)

    def desc(self):
        return _home_desc(self.status, self.title)

    def not_read_error(self):
        return f"not read: H&M blocked ({self.desc()})"

    def recover(self, page, log=print):
        """A fresh session; while still blocked and the 60 min budget allows, wait 10 min and start
        another fresh session. -> True as soon as the home page isn't blocked; False once the budget
        is spent (a hard block: the next REWARM_AFTER_FAILS products are a probe). Never raises."""
        while True:
            self.fresh_sessions += 1
            head = ", ".join(([str(self.status)] if self.status is not None else [])
                             + ([f"title: {self.title}"] if self.title else [])) or "?"
            log(f"  H&M: home page blocked ({head}) - fresh session, cookies cleared ({self.fresh_sessions})")
            check = fresh_session(page, log=log)
            if not self.note(check):
                self.probe_left = 0
                if check.get("status") is None and not check.get("title"):
                    log("  H&M: home page not confirmed readable (no status/title) - reading goes on")
                else:
                    log(f"  H&M: home page readable again (fresh sessions {self.fresh_sessions}, "
                        f"waited {self.waited_min()} min)")
                return True
            if BLOCK_PROBE_WAIT_MS > self.wait_left_ms():
                self.hard_block = True
                self.probe_left = REWARM_AFTER_FAILS
                log(f"  H&M: home page still blocked after {self.fresh_sessions} fresh session(s) and "
                    f"{self.waited_min()} min - reading {REWARM_AFTER_FAILS} product(s) to check")
                return False
            self.waited_ms += BLOCK_PROBE_WAIT_MS
            log(f"  H&M: still blocked - waiting {BLOCK_PROBE_WAIT_MS // 60000} min "
                f"({self.waited_min()} of {BLOCK_WAIT_MAX_MS // 60000} min used)")
            try:
                page.wait_for_timeout(BLOCK_PROBE_WAIT_MS)
            except Exception as e:
                log(f"  H&M: wait failed: {type(e).__name__}: {one_line(e)}")

    def warm(self, page, wait_ms, log=print):
        """home_check(); recover() when the home page is blocked. -> True unless a hard block.
        A home page that isn't blocked ends any probe left over from an earlier hard block."""
        if self.note(home_check(page, wait_ms, log=log)):
            return self.recover(page, log=log)
        self.probe_left = 0
        return True

    def summary(self):
        return {"hard_block": self.hard_block, "blocked_loads": self.blocked_loads,
                "fresh_sessions": self.fresh_sessions, "waited_min": self.waited_min(),
                "status": self.status, "title": self.title, "not_read": self.not_read}


def block_note(stats, aborting):
    """main()'s one line about a blocked home page (task #338), or None. aborting: the 20% rule
    fires. Abort after a hard block -> "H&M blocked us: ..."; a run that went on after a fresh
    session or a wait -> a short note; otherwise None. Never raises."""
    try:
        stats = stats or {}
        n, waited = int(stats.get("fresh_sessions") or 0), int(stats.get("waited_min") or 0)
        status, title = stats.get("status"), stats.get("title") or ""
        if aborting and stats.get("hard_block"):
            home = f"home page {status}" if status is not None else "home page"
            return (f"H&M blocked us: {home}{f' (title: {title})' if title else ''}; {n} fresh session(s), "
                    f"waited {waited} min; {int(stats.get('not_read') or 0)} product(s) not read.")
        if not aborting and (n or waited):
            return (f"H&M home page was blocked ({_home_desc(status, title)}): {n} fresh session(s), "
                    f"waited {waited} min; products read again.")
    except Exception:
        pass
    return None


def _result_text(res):
    return res.get("error") or ("gone" if res.get("gone") else "ok")


def read_products(page, products, sleep=time.sleep, log=print, guard=None, reset_session=None,
                  block_stats=None, session_stats=None):
    """Read every product ({7-digit: [10-digit articles]}) in sorted order -> (out, stats).
    out is read_hm()'s result; stats = {"rewarms", "retried", "recovered"} (task #326):
    - first pass: after REWARM_AFTER_FAILS failed products in a row, re-warm on the home page
      (REWARM_WAIT_MS), at most MAX_REWARMS times;
    - retry pass: if any product failed, re-warm once more and re-read each failed product once;
      a read without an error replaces the old result, a failed one keeps its new error. Stops
      after RETRY_STOP_AFTER_FAILS failures in a row. Products read fine are never re-read.
    stats["rewarms"] counts every re-warm (first pass + the one before the retry pass).
    guard (task #338, a BlockGuard shared with read_all()'s first warm-up; a new one when None):
    each re-warm checks the home page and, when it is blocked, recover()s (fresh session, 10/60 min
    wait). After a hard block the next REWARM_AFTER_FAILS products are a probe: if all of them fail,
    every product not read yet gets {"error": "not read: H&M blocked (home page ...)"}, reading
    stops and the retry pass is skipped; one good read ends the probe and reading goes on.

    Product pages answering HTTP 403 (task #339), only for a first-pass streak whose failures are
    all "page 403" (is_hard_block()):
    - a re-warm keeps today's line and first calls reset_session(page) (when given) for a new H&M
      session; a raise is logged on one line, a False return isn't counted as a reset;
    - once the MAX_REWARMS re-warms are used, up to MAX_HARD_BLOCK_COOLDOWNS cool-downs while the
      guard's wait budget allows: wait HARD_BLOCK_COOLDOWN_MS, reset the session, re-warm (not in
      stats["rewarms"]);
    - after that the first pass stops: every product not read yet gets NOT_READ_BLOCKED_ERROR
      without a request (the retry pass is unchanged and may still read them).
    A streak of other errors (the 200 no-__NEXT_DATA__ challenge, 429, timeouts) or a mixed one
    keeps the task #326 behaviour exactly. block_stats, when a dict, gets session_resets,
    block_cooldowns, not_read_blocked (products still NOT_READ_BLOCKED_ERROR at the end),
    home_status (last home-page HTTP status the guard saw; a value already there is kept when it saw
    none) and hard_block (an all-403 streak reached REWARM_AFTER_FAILS).

    H&M's per-session allowance (task #368; 2026-12-10: every new session read 42-43 product pages,
    then got 403 on every read). session_reads / session_good count the products requested / read
    without an error since the current H&M session started: at the start (the caller's warm-up),
    after a new_session() whose reset didn't fail or return False, after a renewal, and whenever the
    guard started a fresh session (cookies cleared); a plain re-warm doesn't start one.
    - learning: when an all-403 first-pass streak reaches REWARM_AFTER_FAILS (where hard_block is set)
      and session_good >= MIN_SESSION_READS, budget = session_good (the smallest seen) and renew_every
      = min(renew_every, max(MIN_SESSION_READS, int(session_good * SESSION_BUDGET_SHARE))), learned and
      logged once per session (a session that isn't renewed doesn't repeat the line); the #339
      re-warm / cool-down / stop then runs unchanged. In the retry pass, REWARM_AFTER_FAILS "page 403"
      in a row after >= MIN_SESSION_READS good reads in the session learn the same way and renew the
      session at once (a renewal), which resets the retry streak; otherwise the 20-failure stop applies.
    - renewal: before each product read (both passes), only with reset_session, once renew_every is
      learned and session_reads >= renew_every: reset_session(page) (not in session_resets; a raise
      is logged on one line and the renewal still counts), the
      guard's home-page check with SESSION_RENEW_WAIT_MS (a blocked home page goes through the guard,
      same 60 min budget), new session counters. At most MAX_SESSION_RENEWALS per run; the first
      renewal the cap refuses logs "  H&M: 50 session renewal(s) used - no more this run" once.
      Renewals are not in stats["rewarms"] and never use MAX_REWARMS.
    Without a learned allowance (no 403 streak after enough good reads) nothing changes.
    session_stats, when a dict, gets budget (int|None), renew_every (int|None) and renewals (int)."""
    guard = guard if guard is not None else BlockGuard()
    out = {}
    stats = {"rewarms": 0, "retried": 0, "recovered": 0}
    block = block_stats if isinstance(block_stats, dict) else {}
    block.update({"session_resets": 0, "block_cooldowns": 0, "not_read_blocked": 0,
                  "home_status": block.get("home_status"), "hard_block": False})
    # task #368: the current H&M session and the allowance learned in this run
    sess = {"reads": 0, "good": 0, "learned": False, "budget": None, "renew_every": None, "renewals": 0,
            "cap_logged": False}
    sess_out = session_stats if isinstance(session_stats, dict) else {}
    sess_out.update({"budget": None, "renew_every": None, "renewals": 0})

    def start_session():
        sess["reads"] = sess["good"] = 0
        sess["learned"] = False

    def count_read(res):
        sess["reads"] += 1
        if "error" not in res:
            sess["good"] += 1

    def new_session():
        if reset_session is None:
            return
        try:
            ok = reset_session(page)
        except Exception as e:
            log(f"  H&M: clearing the H&M session failed: {type(e).__name__}: {one_line(e)}")
            return
        if ok is not False:
            block["session_resets"] += 1
            start_session()

    def warm(wait_ms):
        """guard.warm(); a fresh session it started (cookies cleared) is a new H&M session too."""
        fresh_before = guard.fresh_sessions
        ok = guard.warm(page, wait_ms, log=log)
        if guard.fresh_sessions > fresh_before:
            start_session()
        return ok

    def learn():
        """This session's 403 streak after >= MIN_SESSION_READS good reads: H&M's allowance.
        -> True when the session read enough; learned (and logged) once per session."""
        good = sess["good"]
        if good < MIN_SESSION_READS:
            return False
        if not sess["learned"]:
            sess["learned"] = True
            sess["budget"] = good if sess["budget"] is None else min(sess["budget"], good)
            every = max(MIN_SESSION_READS, int(good * SESSION_BUDGET_SHARE))
            sess["renew_every"] = every if sess["renew_every"] is None else min(sess["renew_every"], every)
            log(f"  H&M: this session read {good} product(s) before H&M answered 403 - a new H&M session "
                f"every {sess['renew_every']} product(s) from now on")
        return True

    def renew(due_only=True):
        """A new H&M session (renewal) -> True when one was started. due_only: only once renew_every
        products were requested in this session (before a read); False: right away (retry pass)."""
        if reset_session is None or sess["renew_every"] is None:
            return False
        if due_only and sess["reads"] < sess["renew_every"]:
            return False
        if sess["renewals"] >= MAX_SESSION_RENEWALS:
            if not sess["cap_logged"]:
                sess["cap_logged"] = True
                log(f"  H&M: {MAX_SESSION_RENEWALS} session renewal(s) used - no more this run")
            return False
        sess["renewals"] += 1
        log(f"  H&M: new H&M session after {sess['reads']} product read(s) "
            f"(renewal {sess['renewals']}/{MAX_SESSION_RENEWALS})")
        try:
            reset_session(page)
        except Exception as e:
            log(f"  H&M: clearing the H&M session failed: {type(e).__name__}: {one_line(e)}")
        warm(SESSION_RENEW_WAIT_MS)
        start_session()
        return True

    def finish():
        block["not_read_blocked"] = sum(1 for r in out.values() if r.get("error") == NOT_READ_BLOCKED_ERROR)
        if guard.home_status is not None:
            block["home_status"] = guard.home_status
        sess_out.update({"budget": sess["budget"], "renew_every": sess["renew_every"],
                         "renewals": sess["renewals"]})
        return out, stats

    items = sorted(products.items())
    first_pass_rewarms = streak = 0
    all_403 = True            # task #339: every failure of the current streak answered 403
    stopped = False
    for i, (pn, arts) in enumerate(items, 1):
        renew()                   # task #368: a new H&M session before the learned allowance runs out
        res = read_product(page, pn, arts, sleep=sleep)
        count_read(res)
        out[pn] = res
        if i % 25 == 0 or "error" in res:
            log(f"  [{i}/{len(products)}] {pn}: {_result_text(res)}")
        sleep(PAUSE)
        if "error" not in res:
            streak = 0
            guard.probe_left = 0      # a product read fine: the home-page signal was wrong
            continue
        all_403 = (streak == 0 or all_403) and is_hard_block(res)
        streak += 1
        if guard.probe_left:          # after a hard block: stop flooding a site that blocks us
            guard.probe_left -= 1
            if not guard.probe_left:
                rest = items[i:]
                for later, _ in rest:
                    out[later] = {"error": guard.not_read_error()}
                guard.not_read += len(rest)
                stopped = True
                log(f"  H&M: still blocked - the {REWARM_AFTER_FAILS} product(s) after the hard block all "
                    f"failed; stopping, {len(rest)} product(s) not read")
                break
            continue
        if streak < REWARM_AFTER_FAILS:
            continue
        if all_403:
            block["hard_block"] = True
            learn()               # task #368: H&M's per-session allowance, when this session read enough
        if first_pass_rewarms < MAX_REWARMS:
            first_pass_rewarms += 1
            stats["rewarms"] += 1
            log(f"  H&M: {streak} reads failed in a row - re-warming on the home page "
                f"({first_pass_rewarms}/{MAX_REWARMS})")
            if all_403 and reset_session is not None:
                log(f"  H&M: all {streak} answered 403 - clearing the H&M session (cookies, site data) "
                    f"before the re-warm")
                new_session()
            warm(REWARM_WAIT_MS)
            streak = 0
        elif (all_403 and block["block_cooldowns"] < MAX_HARD_BLOCK_COOLDOWNS
              and guard.wait_left_ms() >= HARD_BLOCK_COOLDOWN_MS):
            block["block_cooldowns"] += 1
            guard.cooldown_ms += HARD_BLOCK_COOLDOWN_MS
            log(f"  H&M: still answering 403 after {MAX_REWARMS} re-warm(s) - pausing "
                f"{HARD_BLOCK_COOLDOWN_MS // 60000} min, then a new H&M session "
                f"(cool-down {block['block_cooldowns']}/{MAX_HARD_BLOCK_COOLDOWNS})")
            try:  # Playwright's own wait: time.sleep would block its event loop
                page.wait_for_timeout(HARD_BLOCK_COOLDOWN_MS)
            except Exception as e:
                log(f"  H&M: cool-down wait failed: {type(e).__name__}: {one_line(e)}")
            new_session()
            warm(REWARM_WAIT_MS)
            streak = 0
        elif all_403 and i < len(items):
            rest = items[i:]
            for later, _ in rest:
                out[later] = {"error": NOT_READ_BLOCKED_ERROR}
            log(f"  H&M: still answering 403 after {block['block_cooldowns']} cool-down(s) - stopping "
                f"the first pass, {len(rest)} product(s) not read")
            break

    failed = [pn for pn, _ in items if "error" in out[pn]]
    if not failed:
        return finish()
    if stopped:
        log(f"retry pass skipped: H&M is blocking us ({guard.desc()})")
        return finish()
    log(f"Retry pass: re-reading {len(failed)} failed H&M product(s)...")
    stats["rewarms"] += 1
    warm(REWARM_WAIT_MS)
    streak = streak_403 = 0       # streak_403 (task #368): "page 403" failures in a row
    for j, pn in enumerate(failed, 1):
        renew()
        res = read_product(page, pn, products[pn], sleep=sleep)
        count_read(res)
        stats["retried"] += 1
        out[pn] = res
        if "error" in res:
            streak += 1
            streak_403 = streak_403 + 1 if is_hard_block(res) else 0
        else:
            stats["recovered"] += 1
            streak = streak_403 = 0
            guard.probe_left = 0
        if j % 25 == 0 or "error" in res:
            log(f"  retry [{j}/{len(failed)}] {pn}: {_result_text(res)}")
        sleep(PAUSE)
        if guard.probe_left and "error" in res:
            guard.probe_left -= 1
            if not guard.probe_left and j < len(failed):
                log(f"  retry pass stopped: H&M is blocking us ({guard.desc()}; "
                    f"{len(failed) - j} product(s) not retried)")
                break
        # task #368: this session's allowance ran out in the retry pass -> learn it, new session now
        if streak_403 == REWARM_AFTER_FAILS and learn() and j < len(failed) and renew(due_only=False):
            streak = streak_403 = 0
        if streak >= RETRY_STOP_AFTER_FAILS and j < len(failed):
            log(f"  retry pass stopped: H&M still not readable ({streak} failed in a row; "
                f"{len(failed) - j} product(s) not retried)")
            break
    log(f"Retry pass: {stats['recovered']} of {len(failed)} read on the second try.")
    return finish()


def read_all(page, products, sleep=time.sleep, log=print, reset_session=None):
    """What read_hm() does once Chrome is attached (task #338): the first warm-up on the H&M home
    page (5 s; a blocked home page -> BlockGuard.recover()), then read_products() with the same
    guard. -> (out, stats) like read_products(); the guard's summary goes to BLOCK_STATS.
    Task #339: logs "H&M home page: HTTP <status>" ("unknown" without one) after the first load;
    reset_session (None -> reset_hm_session() with this log) starts a new H&M session for a 403
    streak; the 403-streak stats go to HARD_BLOCK_STATS.
    Task #368: the same reset_session renews the session once H&M's per-session allowance is learned;
    the learned budget / renew_every / renewals go to SESSION_STATS."""
    BLOCK_STATS.clear()
    HARD_BLOCK_STATS.clear()
    SESSION_STATS.clear()

    def live_reset(pg):
        return reset_hm_session(pg, log=log)
    guard = BlockGuard()
    first = home_check(page, 5000, log=log)
    log(f"H&M home page: HTTP {first['status'] if first['status'] is not None else 'unknown'}")
    if guard.note(first):
        guard.recover(page, log=log)
    block, sessions = {}, {}
    out, stats = read_products(page, products, sleep=sleep, log=log, guard=guard,
                               reset_session=reset_session if reset_session is not None else live_reset,
                               block_stats=block, session_stats=sessions)
    BLOCK_STATS.update(guard.summary())
    HARD_BLOCK_STATS.update(block)
    SESSION_STATS.update({"budget": sessions.get("budget"), "renew_every": sessions.get("renew_every"),
                          "renewals": sessions.get("renewals", 0)})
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


def hard_block_counts(stats):
    """HARD_BLOCK_STATS -> the task #339 history keys: session_resets, block_cooldowns,
    not_read_blocked (ints, missing/bad -> 0) and home_status (int HTTP status or None). Never raises."""
    stats = stats if isinstance(stats, dict) else {}

    def num(key):
        try:
            return max(0, int(stats.get(key) or 0))
        except (TypeError, ValueError):
            return 0
    home = stats.get("home_status")
    return {"session_resets": num("session_resets"), "block_cooldowns": num("block_cooldowns"),
            "not_read_blocked": num("not_read_blocked"),
            "home_status": home if isinstance(home, int) and not isinstance(home, bool) else None}


def hard_block_line(stats):
    """The line printed after ABORT when a first-pass streak was all HTTP 403 (task #339)."""
    c = hard_block_counts(stats)
    home = c["home_status"] if c["home_status"] is not None else "unknown"
    return (f"H&M block: HTTP 403 on every read (home page {home}); {c['session_resets']} session reset(s), "
            f"{c['block_cooldowns']} cool-down(s) of {HARD_BLOCK_COOLDOWN_MS // 60000} min, "
            f"{c['not_read_blocked']} product(s) not read.")


def session_counts(stats):
    """SESSION_STATS -> the task #368 history keys: session_budget and session_renew_every (a positive
    int, else None) and session_renewals (an int >= 0, else 0). Bools are rejected. Never raises."""
    try:
        stats = stats if isinstance(stats, dict) else {}

        def is_int(v):
            return isinstance(v, int) and not isinstance(v, bool)
        budget, every, renewals = stats.get("budget"), stats.get("renew_every"), stats.get("renewals")
        return {"session_budget": budget if is_int(budget) and budget > 0 else None,
                "session_renew_every": every if is_int(every) and every > 0 else None,
                "session_renewals": renewals if is_int(renewals) and renewals >= 0 else 0}
    except Exception:
        return {"session_budget": None, "session_renew_every": None, "session_renewals": 0}


def session_line(stats):
    """main()'s "H&M sessions: ..." line (task #368), or None when no per-session allowance was learned."""
    c = session_counts(stats)
    if c["session_budget"] is None:
        return None
    every = c["session_renew_every"] if c["session_renew_every"] is not None else "?"
    return (f"H&M sessions: H&M answered 403 after {c['session_budget']} product(s) in one session; "
            f"{c['session_renewals']} new session(s), one every {every} product(s).")


def read_hm(products):
    """products: {7-digit: [10-digit articles]} ->
    {7-digit: {"sizes": {article: {name: code}}, "prices": {article: TRY|None}, "avail": set, "few": set}
     | {"error": ...}}. The re-warm / retry stats go to READ_STATS (task #326), the home-page block
    guard's summary to BLOCK_STATS (task #338), the 403-streak stats to HARD_BLOCK_STATS (task #339,
    read_all() resets the session with reset_hm_session()), the learned per-session allowance to
    SESSION_STATS (task #368). The H&M Chrome lock stays held during a block wait on purpose: the
    new-products H&M part must not hit the blocked site from the same profile meanwhile.
    Task #375: main() passes only the products not read fine earlier today and doesn't call this at
    all when none is left."""
    READ_STATS.clear()
    from playwright.sync_api import sync_playwright
    import hm_chrome_lock
    PROFILE.mkdir(exist_ok=True)
    # The 03:00 new-products job uses the same Chrome profile/port: wait for it instead of clashing.
    hm_chrome_lock.acquire("refresh_hm_stock")
    # Task #422: hidden like every H&M Chrome (off the screen, never activated, its windows hidden by
    # hidden_chrome.HiddenWatcher until the read ends): no window, no taskbar button, no focus.
    args, kwargs = hidden_chrome.launch_args([CHROME, f"--remote-debugging-port={PORT}",
                                              f"--user-data-dir={PROFILE}", "--no-first-run",
                                              "--no-default-browser-check"])
    # Task #425: on a private, never-shown desktop (fallback: Popen + the hide-watcher, one log line)
    proc, desktop = hidden_chrome.start_hidden(args, kwargs, popen=subprocess.Popen)
    pid = getattr(proc, "pid", None)
    watcher = hidden_chrome.HiddenWatcher(lambda: {pid} if isinstance(pid, int) else set(),
                                          desktop=desktop.handle if desktop is not None else None).start()
    out = {}
    try:
        # Wait until Chrome's debug port answers (a fixed 4 s sleep failed once on 2026-11-24
        # when Chrome started slowly); give up after 30 s and let connect_over_cdp report it.
        import urllib.request
        for _ in range(300):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2).close()
                break
            except OSError:
                time.sleep(0.1)
        with sync_playwright() as p:
            b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
            page = b.contexts[0].pages[0]
            out, stats = read_all(page, products)
            READ_STATS.update(stats)
            b.close()
    finally:
        line = hidden_chrome.stats_line(watcher.stop())
        if line:
            print(line)
        proc.terminate()
        if desktop is not None:
            desktop.close()
        hm_chrome_lock.release()
    return out


def decide(oid, art, size, info):
    """-> (stock, reason) or (None, reason) to leave untouched."""
    if "error" in info:
        return None, "read_failed"
    if info.get("page_unavailable"):   # task #448: page 404, stock feed lists sizes -> 0, never archived
        return STOCK_OUT, "page_unavailable"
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


# --- today's reads (task #375) -------------------------------------------------------------------

def _code(value):
    """A size / availability code as JSON carries it: a str or a plain int (bools are not)."""
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def _code_list(value):
    """A list of codes -> that list, else None."""
    if isinstance(value, list) and all(_code(x) for x in value):
        return list(value)
    return None


def _res_to_json(res):
    """A read_product() result without "error" -> its JSON form (the sets as sorted lists). The page facts
    (task #397) stay out: they go to HM_FACTS_FILE (content_facts.save_hm_facts)."""
    out = {"sizes": {a: dict(s) for a, s in (res.get("sizes") or {}).items()},
           "prices": dict(res.get("prices") or {}),
           "avail": sorted(res.get("avail") or (), key=str), "few": sorted(res.get("few") or (), key=str)}
    if res.get("gone"):
        out["gone"] = True
    return out


def _res_from_json(raw):
    """_res_to_json()'s form back to a read_product() result (sets again) -> dict, or None when it is
    malformed or carries an "error"."""
    if not isinstance(raw, dict) or "error" in raw:
        return None
    sizes, prices = raw.get("sizes"), raw.get("prices")
    avail, few = _code_list(raw.get("avail")), _code_list(raw.get("few"))
    if not isinstance(sizes, dict) or not isinstance(prices, dict) or avail is None or few is None:
        return None
    clean_sizes = {}
    for art, codes in sizes.items():
        if not isinstance(codes, dict) or not all(isinstance(k, str) and _code(v) for k, v in codes.items()):
            return None
        clean_sizes[art] = dict(codes)
    if any(p is not None and clean_price(p) is None for p in prices.values()):
        return None
    res = {"sizes": clean_sizes, "prices": {a: clean_price(p) for a, p in prices.items()},
           "avail": set(avail), "few": set(few)}
    if raw.get("gone") is True:
        res["gone"] = True
    return res


def load_today_reads(path=None, today=None):
    """Today's saved good reads -> {pn: {"arts": [sorted articles], "read_at": str|None, "res": result}}.
    Used only when the file's date is `today` (local YYYY-MM-DD, default now) and its version is
    TODAY_READS_VERSION; malformed entries are dropped one by one; a missing, unreadable or corrupt file
    gives {}. Never raises."""
    try:
        today = str(today or datetime.now().strftime("%Y-%m-%d"))
        data = json.loads(Path(path or TODAY_READS_FILE).read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or data.get("version") != TODAY_READS_VERSION
                or data.get("date") != today or not isinstance(data.get("products"), dict)):
            return {}
        out = {}
        for pn, entry in data["products"].items():
            try:
                if not isinstance(entry, dict):
                    continue
                arts = entry.get("arts")
                if not isinstance(arts, list) or not arts or not all(isinstance(a, str) for a in arts):
                    continue
                res = _res_from_json(entry.get("res"))
                if res is None:
                    continue
                read_at = entry.get("read_at")
                out[pn] = {"arts": sorted(set(arts)), "read_at": read_at if isinstance(read_at, str) else None,
                           "res": res}
            except Exception:
                continue
        return out
    except Exception:
        return {}


def reusable_reads(saved, products):
    """{pn: result} of today's earlier reads (load_today_reads()) for the current products ({pn:
    [articles]}) whose article list is a subset of the articles read then. A product with a new colour
    article is left out, so it is read again: decide() would otherwise call that article colour_gone
    from old data, push 0 and archive it. Never raises (a problem -> {}: everything is read)."""
    out = {}
    try:
        for pn, arts in (products or {}).items():
            entry = (saved or {}).get(pn)
            if (isinstance(entry, dict) and isinstance(entry.get("res"), dict) and arts
                    and set(arts) <= set(entry.get("arts") or ())):
                out[pn] = entry["res"]
    except Exception:
        return {}
    return out


def save_today_reads(fresh, products, earlier, today, path=None, now=None):
    """Write today's good reads to TODAY_READS_FILE (a .tmp file, then os.replace) -> how many products
    it holds. earlier: load_today_reads()'s entries, kept as they are (read_at unchanged; {} with
    --reread); fresh: this run's read_hm() results: only those without "error" are saved (gone
    included), under the articles requested (products[pn]), replacing an earlier entry. Raises OSError
    when the file can't be written."""
    stamp = (now if isinstance(now, datetime) else datetime.now()).isoformat(timespec="seconds")
    entries = {}
    for pn, entry in (earlier or {}).items():
        entries[pn] = {"arts": sorted(entry["arts"]), "read_at": entry.get("read_at"),
                       "res": _res_to_json(entry["res"])}
    for pn, res in (fresh or {}).items():
        arts = sorted((products or {}).get(pn) or ())
        if not isinstance(res, dict) or "error" in res or not arts:
            continue
        entries[pn] = {"arts": arts, "read_at": stamp, "res": _res_to_json(res)}
    payload = {"version": TODAY_READS_VERSION, "date": str(today), "updated_at": stamp,
               "products": dict(sorted(entries.items()))}
    target = Path(path or TODAY_READS_FILE)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)
    return len(entries)


# --- page facts for the content job (task #397) ---------------------------------------------------------

def facts_to_save(fresh, products):
    """{10-digit article: page facts entry} of this run's good reads (fresh results without "error"),
    only for the articles requested (products[pn]). Never raises."""
    out = {}
    try:
        for pn, res in (fresh or {}).items():
            if not isinstance(res, dict) or "error" in res or not isinstance(res.get("facts"), dict):
                continue
            for art in (products or {}).get(pn) or ():
                entry = res["facts"].get(art)
                if isinstance(entry, dict):
                    out[art] = entry
    except Exception:
        return {}
    return out


def save_page_facts(fresh, products, path=None, now=None, log=print):
    """Merges this run's page facts into HM_FACTS_FILE (content_facts.save_hm_facts) and prints "H&M product
    facts saved for N article(s) (M with attributes) -> hm_product_facts.json"; any problem is a WARNING
    line. Never raises."""
    target = path or HM_FACTS_FILE
    name = Path(target).name
    try:
        saved, with_attributes = content_facts.save_hm_facts(facts_to_save(fresh, products), target, now)
        log(f"H&M product facts saved for {saved:,} article(s) ({with_attributes:,} with attributes) -> {name}")
    except Exception as e:
        log(f"WARNING: could not write {name}: {type(e).__name__}: {one_line(e)}")


def cost_rows_to_write(fresh_rows, earlier_rows, today, path=None):
    """The hm_price_history.jsonl rows this run appends (task #375). earlier_rows None (the run reused
    no earlier read: the normal 02:00 run, --reread) -> fresh_rows, as before. Otherwise (a list, the
    rows of products read earlier today) only the rows, of both lists, whose offer_id has no row dated
    `today` yet: the earlier run wrote those, so no offer_id gets a second row for the day, and an offer
    that went live since then gets its row now. The history file can't be read -> fresh_rows only.
    Never raises."""
    fresh_rows = list(fresh_rows or ())
    if earlier_rows is None:
        return fresh_rows
    try:
        have = set(todays_hm_cost_offer_ids(path or HM_PRICE_HISTORY_FILE, today))
    except Exception:
        return fresh_rows
    out = []
    for r in fresh_rows + list(earlier_rows):
        if r.get("offer_id") not in have:
            have.add(r.get("offer_id"))
            out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="push to Ozon (default: dry run)")
    ap.add_argument("--limit", type=int, default=0, help="only read the first N H&M products (testing)")
    ap.add_argument("--reread", action="store_true",
                    help=f"read every product again, ignoring today's earlier reads in {TODAY_READS_FILE}")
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

    # Task #375: products read fine earlier today (an aborted run's progress) are not read again.
    today = datetime.now().strftime("%Y-%m-%d")
    reads_name = Path(TODAY_READS_FILE).name
    saved = {} if args.reread else load_today_reads(TODAY_READS_FILE, today)
    earlier = reusable_reads(saved, products)
    to_read = {pn: arts for pn, arts in products.items() if pn not in earlier}
    if earlier:
        print(f"{len(earlier):,} H&M product(s) already read earlier today ({reads_name}) - "
              f"reading the other {len(to_read):,}.")

    BLOCK_STATS.clear()
    HARD_BLOCK_STATS.clear()
    SESSION_STATS.clear()
    READ_STATS.clear()
    if to_read:
        fresh = read_hm(to_read)
    else:
        fresh = {}           # no Chrome, no H&M lock
        if products:
            print(f"Nothing left to read: all {len(products):,} H&M product(s) were read earlier today.")
    try:                     # before the 20% decision: an aborted run keeps its progress
        save_today_reads(fresh, products, saved, today)
    except OSError as e:
        print(f"WARNING: could not write {reads_name}: {e}")
    save_page_facts(fresh, products)   # task #397: the content job's H&M facts, also before the 20% decision
    info = {pn: fresh[pn] if pn in fresh else earlier[pn] for pn in products if pn in fresh or pn in earlier}
    failed = [pn for pn, r in info.items() if "error" in r]
    print(f"Read {len(info) - len(failed):,} of {len(info):,} H&M product(s); {len(failed)} failed."
          + (f" (after {READ_STATS.get('rewarms', 0)} re-warm(s) and a retry pass:"
             f" {READ_STATS.get('recovered', 0)} of {READ_STATS.get('retried', 0)} re-read ok)"
             if READ_STATS.get("retried") else "")
          + (f" ({len(earlier):,} read earlier today)" if earlier else ""))
    sessions = session_line(SESSION_STATS)   # task #368: only when H&M's per-session allowance was learned
    if sessions:
        print(sessions)

    cost_today = datetime.now().strftime("%Y-%m-%d")
    fresh_rows = hm_cost_rows(parsed, fresh, cost_today)
    earlier_rows = hm_cost_rows(parsed, earlier, cost_today)
    cost_rows = fresh_rows + earlier_rows    # task #375: what todays_hm_cost_offer_ids() will see
    try:
        append_cost_rows(cost_rows_to_write(fresh_rows, earlier_rows if earlier else None, cost_today))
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

    aborting = bool(info) and len(failed) / len(info) > MAX_READ_FAIL_SHARE
    note = block_note(BLOCK_STATS, aborting)  # task #338: a blocked H&M home page, one line or None
    if note:
        print(note)
    if aborting:
        print(f"ABORT: {len(failed)}/{len(info)} products could not be read (> {MAX_READ_FAIL_SHARE:.0%}) — "
              f"H&M may be blocking us. Nothing pushed.")
        if HARD_BLOCK_STATS.get("hard_block"):   # task #339: product pages kept answering 403
            print(hard_block_line(HARD_BLOCK_STATS))
        return 2
    if not args.apply:
        print(f"DRY RUN — nothing pushed. Details in {DETAIL_FILE}.")
        return 0

    # Task #394: only 0, 1 or 2 (decide() already gives 2/1/0; urgency_stock() is the guard).
    stock_map = {o: urgency_stock(d["stock"]) for o, d in decisions.items()}
    stock_levels = level_counts(stock_map.values())
    print(levels_line(stock_levels))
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
    import keep_zero_stock   # owner 2026-12-17: a kept 5-star review offer is never archived
    keep = keep_zero_stock.offer_ids()
    gone = sorted(o for o, d in decisions.items()
                  if d["why"] in ("product_gone", "colour_gone") and o not in FAILED_OFFER_IDS and o not in keep)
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
    summary.update(hard_block_counts(HARD_BLOCK_STATS))  # task #339, additive
    summary.update(session_counts(SESSION_STATS))  # task #368, additive
    if earlier:   # task #375, additive: this run reused reads from earlier today
        summary.update({"products_read_earlier_today": len(earlier),
                        "products_read_this_run": sum(1 for r in fresh.values() if "error" not in r)})
    # task #394, additive: stock on Ozon is only 0, 1 or 2 (the stock-levels health check reads these)
    summary.update({"stock_cap": STOCK_CAP, "stock_levels": stock_levels, "max_stock_pushed": max_stock(routed)})
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(summary) + "\n")
    print("Done.", json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
