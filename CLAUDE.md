# CLAUDE.md — M&S Turkey → Ozon Pipeline

This repo crawls Marks & Spencer Turkey (marksandspencer.com.tr), maps products
onto Ozon's (Russian marketplace) category/attribute dictionaries, translates
listing content to Russian, and keeps stock/price/campaign-enrollment in sync
daily. Business owner: Tugberk (tugberk.keselioglu@gmail.com). GitHub:
keselioglu/Ozon (daily reports posted to issue #13 from a separate `Tugberk-AI`
bot account — self-mentions don't trigger GitHub notifications, a second
account does).

For open task tracking and the daily run log, see `TASKS.md`.

## Mental model

Everything is a standalone script, chained by `daily_run.py` via subprocess
calls (not imports) so one step's crash never corrupts another's process
state. Each script is independently runnable and idempotent — re-running any
step after a partial failure is always safe. State lives in gitignored
`*.json`/`*.jsonl`/`*.log`/`*.txt` files at the repo root (see `.gitignore`),
never in a database.

## Current daily jobs (owner decision 2026-11-30)

Ozon Sales runs exactly these scheduled jobs (Task Scheduler, `OzonSales_*`, Interactive,
start-when-available, no parallel instance):

| Time | Task | Launcher | What |
|---|---|---|---|
| (00:15, retired 2026-12-16) | `OzonSales_ProductList` | `run_product_list.bat` (manual use only) | **Task removed 2026-12-16**: the local product list (`site_products.py`, see "Local product list") is now the first step of the 00:10 new products job. Log `product_list_YYYY-MM-DD.log`, last line `Done. Product list <date>: ...` |
| 01:00 | `OzonSales_DailyStockUpdate` | `run_stock_update.bat` | `stock_preflight.py` + `refresh_live_stock.py`: M&S stock; then writes `ms_stock_last_run.json` and rebuilds the products list (task #400, see "Product list"); also saves each page's price + identity to `ms_page_prices_today.json` for the 05:00 price refresh (task #466, see "M&S prices from the stock job's reads"); stops reading after 255 min and pushes what it read, the rest is read first the next night (task #471, see "M&S stock read budget") |
| 02:00 (retired at go-live, task #401) | `OzonSales_DailyHMStockUpdate` | `run_hm_stock_update.bat` | **Disabled by `python install_hm_rolling_task.py --go-live`** (until then it still runs nightly); now a manual full read. `refresh_hm_stock.py --apply`: H&M stock 2/1/0, H&M cost capture, and (task #397) the H&M page facts for the content job's descriptions in `hm_product_facts.json`, from the pages it already reads (no extra H&M request; log line `H&M product facts saved for N article(s) (M with attributes) -> hm_product_facts.json`); then `product_register.py` rebuilds the products list (task #400; the end line keeps refresh_hm_stock.py's exit code) |
| every 30 min, 24 h (00:05, 00:35, ...) | `OzonSales_HMRollingStock` | `hidden_launch.pyw` -> `run_hm_rolling_stock.bat [dryrun\|apply]` | `hm_rolling_stock.py` (task #401): H&M stock around the clock, every live H&M product at least once every 72 h, nothing on screen. Each run reads its share of H&M's women's category pages (all of them every 24 h, ~6 pages) and product pages only for products still unseen at their 72 h deadline (max 20 a run, 20 min); pushes 2/1/0 for what it read (no 20% abort), writes H&M cost rows with `at` and the products list's checks. Registered in dry-run mode by `python install_hm_rolling_task.py` (pushes nothing; `--cross-check 3`), with `--apply` after `--go-live`. Log `hm_rolling_stock_YYYY-MM-DD.log`, last line `Done. H&M rolling stock check YYYY-MM-DD HH:MM: due G, via category page S, via product page R, not read N; pushed K offer(s).` (see "H&M stock around the clock") |
| every 30 min, 24 h (00:20, 00:50, ...) | `OzonSales_ProductDetails` | `hidden_launch.pyw` -> `run_product_details.bat` | `product_details_reader.py` (task #438, epic #435 phase 3): the product pages of products NOT on Ozon yet are read slowly into `product_db.sqlite` (sizes + stock, colours, price, photos, description facts, composition, care, attributes), urgent categories first, "never" categories skipped. M&S up to 300 pages / 12 min a run, not 00:05-07:00; H&M one group of at most 15 pages a run, 20-30 s apart, not 00:05-05:00, a 403 ends the group. No Ozon call, nothing on screen. Registered automatically by the H&M rolling job's launcher (`run_hm_rolling_stock.bat` -> `ensure_scheduled_tasks.py` -> `install_product_details_task.py` when the task is missing; no owner action). Log `product_details_YYYY-MM-DD.log`, last line `Done. Product details YYYY-MM-DD HH:MM: M&S read a (failed b), H&M read c (failed d, blocked yes/no); still waiting: M&S x, H&M y.` (see "Product details reader") |
| 00:10, at most until 08:00 (was 03:00 until 2026-12-16) | `OzonSales_DailyNewProducts` | `hidden_launch.pyw` -> `run_new_products.bat` | `run_new_products.py --product-list` (task #441: ready products come from `product_db.sqlite`, only their price / stock is refreshed, the site read is the fallback; owner 2026-12-16, see "New products: 00:10 start, slow H&M read, H&M limit"): product list, H&M product pages slowly until 04:30, then M&S (which also makes up what H&M did not deliver), upload after 03:00. Before: new M&S + H&M offers from the two all-products pages (M&S tum-urunler, H&M women view-all), urgent categories first (2026-12-14). Each new product's description is 300-480 characters, written from the full source page facts (M&S: description paragraph, detail bullets, composition, care; H&M: description, composition, care, colour, product attributes; task #398, see "New products' descriptions"). Log ends with `Done. New products <date>: ...` (task #370) |
| 08:30 | `OzonSales_NewProductsStock` | `hidden_launch.pyw` -> `run_new_products_stock.bat [dryrun\|apply]` | `push_new_products_stock.py` (owner 2026-12-18): stock for the day's new M&S offers still at 0 on Ozon. The new products job pushes stock 30 s after the import, while Ozon is still moderating; 500-1,100 rows a day failed "Product is not moderated" (12-18: 664 of 958 new M&S offers at 0 until 01:00). Takes today's M&S ids from `new_items_submitted.json` (UTC date must be today), keeps those created (sku) with 0 in every warehouse, reads their M&S pages with `refresh_live_stock.build_stock_updates_for_url` (same identity rules), caps 0/1/2, routes, pushes with `refresh_live_stock.push_stock_updates`. Never writes `stock_update_history.jsonl` / `ms_stock_last_run.json` (the Overview reads those); one line per run in `new_products_stock_history.jsonl`. H&M new offers are left to the rolling job. Log `new_products_stock_YYYY-MM-DD.log` ends `Done. New products stock <date>: ...`. Installer `install_new_products_stock_task.py` (`--go-live` = apply). Checks `job-new-products-stock`, `log-new-products-stock` |
| 00:30, at most 7 h | `OzonSales_Oysho` | `hidden_launch.pyw` -> `run_oysho.bat [dryrun\|apply]` | `oysho_daily.py` (owner 2026-12-22, the third brand): Oysho Turkey catalogue through the shop's own API (headless Chrome, ~8 min), stock 2/0 for the `OYSH-` offers, new Oysho products (panties / panty sets / pajamas / slippers / flip-flops urgent, bras never, others medium; `oysho_rules.json` 500 offers a night) uploaded after 03:05. Log `oysho_YYYY-MM-DD.log` ends `Done. Oysho <date>: ...` (see "Oysho: the third brand") |
| 05:00 | `OzonSales_DailyPriceUpdate` | `run_price_update.bat` | `refresh_prices.py` (reuses the 01:00 stock job's page reads, task #466), `find_missing_costs.py`, `daily_price_update.py --apply` (ladder + Elastic Boosting price, owner 2026-12-15; rule of 2026-12-17), `price_verify.py` (every offer read back from Ozon), `archive_pending.py`, `price_management.py` |
| 06:30 | `OzonSales_DailyFixProductErrors` | `run_fix_product_errors.bat` | `fix_product_errors.py --apply`: fix or archive offers not for sale because of Ozon card errors; first rule: an error offer created more than 3 months (90 days) ago is archived whatever the code, except taken-off-sale offers and ones we fixed < 2 days ago (see below). Log ends with `Done. N with Ozon errors (...)` |
| 07:30 | `OzonSales_DailyContent` | `run_content.bat` | `improve_content.py --only annotation --limit-offers 100 --max-minutes 100`, then (task #397) `improve_content_hm.py --only annotation --limit-offers 50 --max-minutes 50` (150 offers a day in all, inside the task's PT3H limit; both parts always run, same log): content development, goal rating >= 80 for every product. Phase 1 (owner 2026-12-01): descriptions only, 300-480 characters, where Ozon's 100-500 condition is unmet or (task #396) the live text is under 300 characters and the source page has real facts, written from them (fabric mix, fit, length, sleeve, care, colour); the same push sets Состав / Уход to the source label where they differ. M&S facts: the M&S page; H&M facts: `hm_product_facts.json` from the H&M stock job's product-page reads (the 02:00 job until task #401's go-live, then `hm_rolling_stock.py`; the H&M part never opens H&M). Each part's log ends with `Descriptions (M&S): ...` / `Descriptions (H&M): candidates N offer(s), rewritten M offer(s), ...` then its `Done.` line (see Content rating); the Yandex media host Ozon downloads from is live since 2026-12-19 (MEDIA_S3_* in .env, `media_storage.py`, see "Size charts in Russian"), so photo/video uploads to Ozon are solved; this job still pushes descriptions only (`--only annotation`) until the owner turns photos/video on. A part whose brand's batch lowered the rating yesterday pushes nothing (`STOP:`, exit 2); the .bat exits with the first non-zero code of the two and writes one `Finished with exit code N` line |
| Sun 12:00 | `OzonSales_WeeklyProductCheck` | `hidden_launch.pyw` -> `run_product_weekly.bat` | `product_weekly_check.py` (task #442, epic #435 phase 7): the week's new, reopened and gone products per brand from `product_db.sqlite` and its `product_events` (no site read, no Ozon call), products not on Ozon with details older than 14 days and reopened ones queued for the detail reader (`reread_requested_at`), `product_weekly_report.json` + `product_weekly_history.jsonl`, one Telegram message, the Product DB tab's Weekly check card. Registered automatically (task #450) by the H&M rolling job's `ensure_scheduled_tasks.py`, which also starts one first run while `product_weekly_report.json` is missing (08:00-22:00). Log `product_weekly_YYYY-MM-DD.log`, last line `Done. Weekly product check <date>: new N, reopened R, gone G, queued for re-read Q.` (see "Weekly product check") |
| 05:45 | `OzonSales_DailyLookalikeMerge` | `hidden_launch.pyw` -> `run_lookalike_merge.bat [dryrun\|apply]` | `lookalike_merge.py` (task #407): single-colour Ozon pages of the same design in another colour (another source article) are put on one page, photo-checked by Claude vision; at most 30 pages a day and 20% of the remaining daily_update; earlier days' merges Ozon refused or split are reverted. Log `lookalike_merge_YYYY-MM-DD.log` ends with `Done. Lookalike merge <date>: candidates N pair(s), judged J (yes Y, no X), merged M page(s) (K offer(s)), refused R, reverted V.` (see "Lookalike colour merge") |

`daily_run.py` and the old `MandsOzon*` tasks (campaign enrollment, margin re-scan, 10:00 report,
quota top-up/fill, today's stock check) are **retired**: not scheduled on this PC and not wanted.
The section below describes that legacy pipeline.
`OzonSales_ResumeCutOffJobs` (tasks #351/#353, the same-day re-run of a job cut off by a restart) was
**removed 2026-12-15** at the owner's request: a job cut off by a restart or sign-out now just waits for its
next scheduled run.
`OzonSales_HMRollingStock` (task #401, owner 2026-12-14) replaces the 02:00 `OzonSales_DailyHMStockUpdate`
burst, which H&M blocked most mornings since 2026-12-08.

Rules shared by the jobs (2026-11-30):
- **Live and for sale only.** Stock and price only touch offers Ozon created (`/v3/product/list`
  `sku != 0`, `ozon_offers.py`). Never-created offers (failed import/moderation) are skipped and
  counted as `skipped_not_created` in `stock_update_history.jsonl`, `hm_stock_update_history.jsonl`
  and `price_update_history.jsonl` (there a per-brand dict).
- **Stock is only 0, 1 or 2** (owner 2026-12-14, task #394, "stock urgency feel"). After every stock
  check a product's stock on Ozon is 2 when the source has 2 or more, 1 when it has 1, 0 when it is
  sold out or gone. The rule lives in `stock_urgency.py`: `STOCK_CAP` 2 and `urgency_stock()`, pure and
  never raises; None, NaN, bool or text that isn't a number gives 0.
  It is applied where each job decides its stock, so the run history and the app's "Current stock in
  Ozon" examples show the value really pushed:
  - `refresh_live_stock.main()` (M&S, 01:00) caps the page counts (`cap_stock_map()`) before routing;
    `build_stock_updates_for_url()` still returns the raw counts.
  - `refresh_hm_stock.STOCK_IN` is 2 (was 5); few left 1, sold out / gone 0.
  - `hm_catalog.STOCK_BY_CODE` is `{2: 2, 1: 1, 0: 0}` (new H&M offers, 03:00).
  - `update_stocks.push_stock_updates_for()` caps the new-products job's first push of new M&S offers,
    plus the legacy `update_stocks.main` (its `FALLBACK_STOCK` 20 becomes 2) and `check_todays_stock.py`.
  - `warehouse_routing.build_routed_stock_updates()` applies `urgency_stock()` to the target row: the
    last guard for every stock push.
  Each job prints "Stock levels (at most 2, task #394): 2 -> a offer(s), 1 -> b, 0 -> c" (the M&S and
  update_stocks lines add "; N offer(s) with more than 2 at the source set to 2") before routing.
  History keys (additive, no key renamed or removed): `stock_update_history.jsonl` adds `stock_cap` (2),
  `stock_levels` (`{"0", "1", "2"}` counts of the decided stock), `stock_capped` (offers whose page count
  was above 2) and `max_stock_pushed` (the largest stock in the routed rows; 0 on the nothing-to-push
  line); `hm_stock_update_history.jsonl` adds `stock_cap`, `stock_levels` and `max_stock_pushed`.
  `hm_stock_last_run.json` keeps its exact keys (its decisions now carry 2/1/0); the `Done.` lines and
  the new-products report are unchanged.
  Offers no job pushes keep their Ozon stock until the next push: no known URL, unverifiable page, H&M
  read failed or size not matched, routing skipped for no price, Other brand, and every H&M offer on a
  morning H&M blocks the 02:00 run. The first run after the merge lowers thousands of offers at once
  (e.g. 15 -> 2, 5 -> 2), so `comparison.decreased`, `units_after` and the Daily tasks "SKU stock
  updated" count spike for one day; that is expected. With at most 2 on Ozon a fast seller can show sold
  out after 2 orders until the next 01:00 / 02:00 run: the owner's trade-off. Check `stock-levels`.
- **One user of the H&M Chrome at a time** (`hm_chrome_lock.py`, `hm_chrome.lock`): the H&M stock
  job and the H&M part of new products wait for each other (90 min max; dead/3 h old locks are
  taken over). After a power cut, Task Scheduler starts all missed jobs at once; this keeps them apart.
- **H&M reads recover from a temporary block** (task #326, Dev Manager #328, `refresh_hm_stock.py`). On
  2026-12-05 at 02:00 H&M (Akamai) answered the first 234 product pages in a row with "page 200 no
  __NEXT_DATA__", then read fine again; nothing re-read the failed ones, so 235 of 862 products (27%)
  failed → ABORT (> 20%, exit 2, no stock pushed) → H&M cost captured for only 63% of offers → the
  05:00 price job skipped H&M (80% freshness rule) → the Overview's H&M price up to date was 0. Now
  `read_products()` re-warms the session on the H&M home page (`warm_up()`, wait `REWARM_WAIT_MS` 30 s,
  never raises) after `REWARM_AFTER_FAILS` (10) failed products in a row, at most `MAX_REWARMS` (5)
  times per run; then, if any product failed, a retry pass re-warms once more and re-reads each failed
  product once (`read_product()`, same rules as before; products read fine are never re-read). The retry
  pass stops after `RETRY_STOP_AFTER_FAILS` (20) failures in a row ("retry pass stopped: H&M still not
  readable") and ends with "Retry pass: M of N read on the second try.". A page without __NEXT_DATA__
  now logs its `<title>` ("page 200 no __NEXT_DATA__ (title: ...)"). The 20% abort
  (`MAX_READ_FAIL_SHARE`, counted on the final results) and the price job's 80% H&M cost freshness rule
  are unchanged. The history line adds `read_rewarms` (all re-warms, the retry pass's included),
  `read_retried`, `read_recovered`; no key renamed or removed. Task #327 (same incident, on top of
  #328): the no-__NEXT_DATA__ error also names the page size ("page 200 no __NEXT_DATA__ (title:
  Access Denied, 1234 bytes)"), a read or warm-up error always stays on one log line (`one_line()`;
  a Playwright AbortError once spilled its JS stack over 3 lines), and the history line also adds
  `products_retried` (= `read_retried`), `products_recovered_on_retry` (= `read_recovered`) and
  `block_pauses` (first-pass block re-warms only, `block_retry_counts()`). `run_hm_stock_update.bat`
  now writes `Starting H^&M stock refresh` (the bare `&` split the command, so the start line never
  reached the log; it now shows when the job really started, lock wait included). A block that
  outlasts the re-warms and the retry pass still aborts and fails `log-hm-stock`, as it should.
  Task #338 (Dev Manager #340): on 2026-12-08 at 02:00 H&M answered every request with 403 "Access
  Denied", the home page included: 946/946 "page 403" → ABORT → 0% H&M cost → 05:00 skipped H&M →
  H&M stock and price 0 on the Overview. The re-warm reloaded the home page without looking at it.
  Now every home-page load (the first warm-up in `read_all()`, which `read_hm()` calls after connecting;
  each first-pass re-warm; the one before the retry pass) goes through `home_check()` (never raises):
  HTTP 403 or "Access Denied" in the title = blocked (unknown status/title = not blocked). A blocked
  home page starts a fresh session (`fresh_session()`: `page.context.clear_cookies()`, safe because
  hm_chrome_profile is H&M-only, then the home page again with `REWARM_WAIT_MS`); still blocked → wait
  `BLOCK_PROBE_WAIT_MS` (10 min) and another fresh session, at most `BLOCK_WAIT_MAX_MS` (60 min) of
  waiting per run (`BlockGuard`, one per run). No product page is read while waiting; the H&M Chrome
  lock stays held on purpose (worst case ~2h15m with a full read, plus at most
  `MAX_SESSION_RENEWALS` × `SESSION_RENEW_WAIT_MS` (~8 min) of #368 session renewals, ~2h23m, still
  under `hm_chrome_lock.STALE_S` 3 h).
  Log lines: "H&M: home page blocked (403, title: Access Denied) - fresh session, cookies cleared (n)",
  "H&M: still blocked - waiting 10 min (W of 60 min used)", "H&M: home page readable again (fresh
  sessions n, waited W min)". Budget spent = a hard block: if the next 10 products all fail too, every
  product not read yet gets "not read: H&M blocked (home page 403, title: Access Denied)", reading stops
  and the retry pass is skipped ("retry pass skipped: H&M is blocking us (...)"), so a blocked site no
  longer gets 900+ requests; one good read means the home-page signal was wrong and reading goes on.
  `main()` then prints "H&M blocked us: home page 403 (title: Access Denied); N fresh session(s), waited
  W min; K product(s) not read." just before the unchanged ABORT line (exit 2, nothing pushed, detail
  file `pushed` false), or one note line when a run went on after a fresh session or a wait. The ABORT,
  the 20% rule, the price job's 80% H&M cost rule and the history keys are unchanged. A block longer
  than the hour still aborts and fails `log-hm-stock` / `overview`, as it should.
  Task #341: the new-products H&M browser (`hm_site.HMBrowser.__enter__` → `open_home()`, same rule)
  starts one fresh session when its warm-up home page is blocked ("H&M: home page blocked (403, title:
  Access Denied) - fresh session, cookies cleared", then "H&M: still blocked after a fresh session" if
  so); no wait, no retry, no raise on a block (unreadable sections are skipped and reported as before);
  a failing home-page load still raises.
  Task #367: the new-products H&M part stops when H&M blocks it. On 2026-12-09 (14:54-00:11, the run
  started again after the restart) it logged 1,817 H&M product pages as "unreadable ... {'status': 403}",
  and on 2026-12-10 from 04:07 another 1,400. Each was tried 3 times (~18 s), about 5,000 blocked requests.
  Our IP stayed flagged, so the 12-10 02:00 H&M stock job was blocked (680/979 failed → ABORT, cost for 39%)
  → 05:00 skipped H&M → Overview H&M stock and price 0. Now `hm_site.HMBrowser._next` raises `HMBlocked`
  (an `HMError`, `.status`) after one request for a status in `BLOCK_STATUSES` (403, 429): no retry, no
  2/5/8 s back-off; status 0, 200 without __NEXT_DATA__ and other statuses keep their retries, 404 is
  still None. This also applies to hm_inventory.py and improve_content_hm.py, which already catch `HMError`.
  `HMBrowser` keeps `open_home()`'s result as `home_state`. `HMBrowser.fresh_session()` calls
  `refresh_hm_stock.fresh_session()` and never raises.
  `run_new_products.hm_candidates()` (`HMBlockStop`) counts every listing/product read answered
  `HMBlocked`. A good read or a 404/gone resets the run of blocked reads in a row; other errors (AbortError)
  neither count nor reset it. After `HM_BLOCK_STREAK` (10) blocked reads in a row it logs "  H&M: 10 reads
  in a row answered 403 - fresh session, cookies cleared" and starts one fresh session. It stops at once
  instead when `home_state` was already blocked (open_home() used its fresh session) or the new session's
  home page is still blocked. The next 10 in a row → stop. The H&M part also stops after
  `HM_PART_MAX_MINUTES` (60; normally ~5 min), checked before each listing page and product read. On a
  stop it logs "  H&M: still answering 403 after a fresh session - stopping the H&M part (N read(s)
  answered 403, K section(s) not read)" or "  H&M: the H&M part has run 60 min - stopping (K section(s)
  not read)" (K = sections not started or cut short), sends no further H&M request and keeps what it found.
  Leaving the browser releases the H&M Chrome lock early. The M&S part, pick/build/upload, `Done.` and the
  exit codes are unchanged. So a fully blocked run sends at most 20 blocked reads (plus one fresh session).
  Each blocked read keeps its own "! H&M ... unreadable: ... {'status': 403}" line. Report/history keys
  (additive): `hm_blocked_reads` (whenever the H&M part ran) and `hm_stopped` = `{reason: "blocked" |
  "time_limit", blocked_reads, sections_not_read, at: "HH:MM:SS"}` (only when it stopped). The Telegram
  message adds "H&M stopped early: H&M answered 403 (N read(s)) - K section(s) not read" (or "60 min limit")
  only then. A stopped H&M part means fewer H&M new offers that day; that is accepted, to protect the 02:00
  stock job. refresh_hm_stock.py, its 20% abort and the price job's 80% rule are unchanged. Check
  `new-products-hm-flood`.
  Task #372 (Dev Manager #368, the new-products side): since the afternoon of 2026-12-09 H&M answers 403
  once one browser session has read about 42-44 product pages (2026-12-10 04:08: the very first product was
  403, the profile still held the 02:00 job's cookie). `hm_site.HMBrowser.product()` now handles it:
  a new H&M session (`renew_session()`: `refresh_hm_stock.reset_hm_session()`, then the home page and
  `SESSION_RENEW_WAIT_MS` 10 s; a blocked home page gets `open_home()`'s single `fresh_session()`, no
  wait loop; never raises) every `RENEW_EVERY` (30) product pages, at most `MAX_RENEWALS` (20) per
  browser ("  H&M: new H&M session after 30 product page(s) (renewal k)"). A product page answering 403:
  after `MIN_SESSION_READS` (10)+ good pages in the session the interval shrinks to max(10, int(good ×
  `SESSION_BUDGET_SHARE` 0.7)) (20 → 14, logged); then one new session and one retry of that product
  (no renewal left: no retry). Still 403 → `HMBlocked`; `PRODUCT_403_STOP` (3) such products in a row set
  `product_pages_blocked` ("  H&M: product pages answer 403 even right after a new session (3 products in a
  row) - no more H&M product pages this run", once) and every later `product()` raises `HMBlocked` ("H&M
  product pages blocked (403) - not read") without a request; a good page or a 404 resets the run. A 429,
  `_next()` (403/429 never retried, #367), `listing()`, `open_home()` and `__enter__` are unchanged;
  `HMBrowser.fresh_session()` also restarts the session count. `run_new_products.hm_candidates` then
  stops the H&M part at once (no further listing or product read; a stand-in without the attribute
  behaves as before): "  ! H&M product pages blocked (403): H&M part stopped, N product(s) found before
  the block", `hm_skips["product pages blocked (403)"]`, report/history key `hm_blocked` (additive, the
  text in `HM_PRODUCT_PAGES_BLOCKED`); the per-label lines and `hm_found` are written and the products
  found are kept. The Telegram message adds "H&M stopped early: <hm_blocked>" only then (task #370; it
  said "H&M stopped:" before). A permanent product
  403 now costs 6 product-page requests (3 products, each after a new session) instead of 7-9 hours.
  improve_content_hm.py gets the same `product()`. health_checks.json is unchanged (`log-new-products`,
  `job-new-products`, `new-products-hm-flood`).
  Task #339 (same incident, on top of #340): product pages answering 403 while the home page looks
  fine. The #328 re-warms re-opened the home page with the same cookies, so 6 re-warms and the retry
  pass all got 403. Now a first-pass failure streak whose failures are all "page 403" (`is_hard_block()`,
  `HARD_BLOCK_ERROR_PREFIX`) is handled apart from the 200 no-__NEXT_DATA__ challenge (which keeps the
  #328 behaviour exactly; a mixed streak too). Each first-pass re-warm for it keeps today's line and is
  followed by "  H&M: all 10 answered 403 - clearing the H&M session (cookies, site data) before the
  re-warm": `read_all()` passes `reset_hm_session()` (CDP `Network.clearBrowserCookies` +
  `Storage.clearDataForOrigin` www2.hm.com `all`, then detach; never raises; `read_products()` takes it as
  `reset_session`). Once the 5 re-warms are used, up to `MAX_HARD_BLOCK_COOLDOWNS` (4) cool-downs: wait
  `HARD_BLOCK_COOLDOWN_MS` (15 min, `page.wait_for_timeout`), new session, re-warm ("still answering 403
  after 5 re-warm(s) - pausing 15 min, then a new H&M session (cool-down k/4)"; not in `read_rewarms`).
  The cool-downs come out of the same `BLOCK_WAIT_MAX_MS` budget as #340's home-page waits
  (`BlockGuard.cooldown_ms`, `wait_left_ms()`), so a run never waits more than 60 min in all and the
  lock bound above holds. Then the first pass stops ("still answering 403 after N cool-down(s) - stopping
  the first pass, K product(s) not read"): the rest get `NOT_READ_BLOCKED_ERROR` ("not read: H&M kept
  answering 403 (blocked)") without a request; the retry pass is unchanged (at most 20 reads). A
  permanent 403 on the product pages costs 100 + 20 page reads and about 65 min instead of ~966 reads.
  The home page's status is logged ("H&M home page: HTTP 200" after the first load, "unknown" without
  one; "  H&M: home page answered HTTP 429" for a status outside 200-399 that isn't a block) to tell a
  per-session block from a per-IP one (403 right after a session reset points at the IP: then the owner
  needs a new public IP or a proxy). After such a streak the unchanged ABORT line is followed by "H&M
  block: HTTP 403 on every read (home page 200); 9 session reset(s), 4 cool-down(s) of 15 min, 846
  product(s) not read.". The history line adds `session_resets`, `block_cooldowns`, `not_read_blocked`
  (products still not read at the end) and `home_status` (last home-page HTTP status, null if none),
  from `HARD_BLOCK_STATS`; no key renamed or removed. The 20% abort, the #326 constants and the
  `log-hm-stock` / `job-hm-stock` checks are unchanged.
  Task #368 (Dev Manager #368): H&M now allows each browser session only about 43 product pages. On
  2026-12-10 every new session read 42-43 products (sessions started at products 1, 54, 107, 167, 220,
  272 and the retry pass), then got "page 403" on every read; after the 2nd such session the home page
  itself answered 403 for 10-20 min, `BlockGuard`'s 60 min ran out, the first pass stopped at 324 and the
  retry pass at 62 → 680/979 failed → ABORT, no `Done.`. Now `read_products()` learns the allowance in
  the run (nothing is saved between runs): it counts the products requested / read fine since the
  current H&M session started (at the start, after a #339 reset that didn't fail, after a renewal, after
  the guard's fresh session; a plain re-warm doesn't start one). When an all-403 first-pass streak
  reaches 10 (where `hard_block` is set) after `MIN_SESSION_READS` (10) good reads in the session, that
  count is the budget (smallest seen) and a new session starts every max(10, int(budget ×
  `SESSION_BUDGET_SHARE` 0.7)) products, 43 → 30 ("  H&M: this session read 43 product(s) before H&M
  answered 403 - a new H&M session every 30 product(s) from now on", once per session); the #339
  re-warm / cool-down / stop then runs unchanged. Same in the retry pass: 10 "page 403" in a row after
  10+ good reads in the session → learn, a new session at once, the retry streak starts again (else the
  20-failure stop is unchanged). A renewal (before a product read, both passes, only with a
  `reset_session`): "  H&M: new H&M session after 30 product read(s) (renewal k/50)",
  `reset_hm_session()` (not in `session_resets`), the guard's home-page check with
  `SESSION_RENEW_WAIT_MS` (10 s; a blocked home page goes through `BlockGuard`, same 60 min budget), new
  counters; at most `MAX_SESSION_RENEWALS` (50) per run ("  H&M: 50 session renewal(s) used - no more
  this run", once). Renewals aren't re-warms (`read_rewarms`, `MAX_REWARMS` untouched). Without a 403
  streak after good reads nothing changes (the 12-08 permanent 403 still costs 120 page reads). `main()`
  prints "H&M sessions: H&M answered 403 after 43 product(s) in one session; 31 new session(s), one
  every 30 product(s)." right after the "Read ..." line when an allowance was learned; the history line
  adds `session_budget`, `session_renew_every` (null when none was learned) and `session_renewals`
  (`SESSION_STATS`, `session_counts()`); no key renamed or removed. The ABORT / 20% rule, the #326 /
  #339 constants and the `log-hm-stock` / `job-hm-stock` / `overview` checks are unchanged. The
  new-products H&M part (`hm_site.py`, `run_new_products.py`) is not changed by this task.
  Task #375 (health check `overview` 2026-12-11: H&M stock and price up to date 0): on 2026-12-10 and 12-11
  H&M blocked the 02:00 run after 299 / 392 of ~980 products → ABORT (exit 2), nothing pushed, H&M cost for
  39% / 46% → the price job skipped H&M (80% rule). At 04:09 on 12-11 H&M was readable again, but nothing
  tried again and every run started from zero. Now `refresh_hm_stock.py` keeps today's good reads in
  `hm_stock_reads_today.json` (`TODAY_READS_FILE`, gitignored; `{version 1, date (local), updated_at,
  products: {pn: {arts, read_at, res}}}`, `res` = `read_product()`'s result with its sets as sorted lists,
  `"gone": true` only when gone; an `"error"` result is never saved). It is written right after reading,
  before the 20% decision, so an aborted run keeps its progress (a .tmp file then `os.replace`; a failed
  write is a `WARNING: could not write hm_stock_reads_today.json: ...` line; a manual dry run saves its reads
  too, like its cost rows). A later run the same local day
  reuses a product's read only when its current article list is a subset of the articles read then
  (`reusable_reads()`: a new colour article is re-read, never `colour_gone` from old data), prints "N H&M
  product(s) already read earlier today (hm_stock_reads_today.json) - reading the other M." and reads only
  the rest (none left: "Nothing left to read: ...", no Chrome, no H&M lock). Another day's, a corrupt or a
  malformed file/entry is ignored. `--reread` ignores today's reads (the file is still rewritten). The
  decisions, the detail file, the 20% abort, the push and the archive of gone offers use the merged results;
  the "Read X of Y H&M product(s); F failed." line adds " (E read earlier today)". A run that reused earlier
  reads appends to `hm_price_history.jsonl` only rows whose offer_id has no row dated today yet (no second
  row for the day; `cost_rows_to_write()`), a run that reused nothing appends as before; "H&M cost captured"
  / `hm_cost_captured` / `hm_cost_share` count the merged rows (what the price job's
  `todays_hm_cost_offer_ids()` sees). History keys (additive, only on a run that reused reads):
  `products_read_earlier_today`, `products_read_this_run` (`products_read` = both). The resume helper
  starts such a blocked run again (see "A job cut off by a restart or sign-out is started again"), so a block
  morning gets the 02:00 run plus up to 2 retries (about 03:45 and 05:15) before the price job's H&M cost
  check at about 06:35. `MAX_READ_FAIL_SHARE` (0.20), the price job's `MIN_FRESH_SHARE` (0.80), the
  #326/#338/#339/#368 constants and every health check are unchanged. If H&M blocks all morning (12-08),
  the retries abort too and `overview` / `log-hm-stock` still fail: then only a new public IP or a proxy
  helps (the owner's decision).
  Task #397 (the H&M facts for the 07:30 content job, see Content rating): `JS_PAGE` parses `__NEXT_DATA__`
  once, as before, and also returns `facts` per colour article of the page: the variation's `description`,
  `compositions`, `careInstructions`, `name` (colour) and only the whitelisted `productAttributes` values
  (`content_facts.HM_ATTR_KEYS`: fits, garmentLength, sleeveLength, neckLineStyle, waistRise, clothingStyle,
  weight, materials; never `HM_ATTR_SKIP`: detailedDescriptions, modelHeightGarmentSize, measurement), from
  the variation, else from productArticleDetails, plus the attribute names at the top (diagnosis). That code
  sits in its own try/catch: a facts problem gives `facts` {} and never changes status, variations, prices or
  errors. No new fetch: the same requests per product (JS_PAGE once, the 404 colour fallbacks, JS_AVAIL).
  `read_product()` copies a dict `facts` into `res["facts"]`; `_res_to_json()` keeps it out of
  `hm_stock_reads_today.json` (format unchanged). `main()` saves the facts of this run's good reads (fresh
  only, only the articles requested) right after `hm_stock_reads_today.json`, before the 20% decision (an
  aborted run keeps what it read), with `content_facts.save_hm_facts` into `hm_product_facts.json`
  (`HM_FACTS_FILE`, gitignored; `{version 1, updated_at, articles: {<10-digit article>: {read_at, facts,
  attributes_raw, attribute_keys}}}`; merged, entries not refreshed for `FACTS_KEEP_DAYS` (30) dropped, .tmp
  then `os.replace`). `facts` = `{description, composition[], care[], colour, attributes{}}`;
  `attributes_raw` = the whitelisted raw values, so a parser fix needs no new H&M read (`load_hm_facts()`
  parses them again). Log: `H&M product facts saved for N article(s) (M with attributes) ->
  hm_product_facts.json`, or `WARNING: could not write hm_product_facts.json: ...`. Decisions, push, ABORT /
  20% rule, the Done line, history keys and the detail file are unchanged; `log-hm-stock` / `job-hm-stock`
  too. The real `productAttributes` shape was not seen during development (nobody read H&M for it): the
  parser takes the keys at the top, nested up to 3 levels, or a list of {key|id|name|code, values|value}.
  Live check after the first 02:00 run: most articles read have an entry and most entries have attributes;
  if attributes are empty everywhere, fix `content_facts.hm_attribute_facts` from `attributes_raw` /
  `attribute_keys`.
- **H&M stock around the clock** (owner 2026-12-14, task #401; replaces the 02:00 burst above, which H&M
  blocked most mornings since 2026-12-08: nothing pushed, H&M cost for under 80%, the price job skipped H&M).
  `hm_rolling_stock.py` runs every 30 min, 24 h (`OzonSales_HMRollingStock`), every live H&M product is checked
  at least once every 72 h, and nothing pops up on screen. Settings: `product_register.DEFAULT_SETTINGS["H&M"]
  ["stock"]` = `{mode "rolling", cycle_hours 72, overdue_grace_hours 2, run_interval_minutes 30,
  listing_pass_hours 24, max_product_pages_per_run 20, run_max_minutes 20, chrome_window "hidden"}` (plus
  `nightly_at` for a switch back; the optional `product_register_settings.json` overrides them, validated);
  M&S stays nightly 24 h.
  - **Schedule** (`hm_rolling_schedule.py`, pure): unit = the H&M group (7-digit product = one product page);
    an article's schedule is its products-list check (`checks["stock"]` with `--apply`, `checks["stock_dry_run"]`
    in a dry run). Run windows of 30 min from midnight, 144 per cycle. A rolling next_due is one the job set
    (`scheduled_by "hm_rolling"`). A group without one gets the least-loaded window in (now, last_good_at + 72 h]
    (ties to the earliest; go-live spreads the 02:00 checks evenly: on 2026-12-14's data 1,056 groups over 122
    windows, 8-9 each); a never-checked group (new offer, no cost yet) is due at once and read first, then gets
    the least-loaded window in (t, t + 72 h]; after any later good check at t (category or product page)
    next_due = t + 72 h floored to its run window (so the run 72 h later reads it, no 30 min drift). Due order:
    never checked, then the oldest due.
  - **A run**: run lock `hm_rolling.lock` (no wait: a run still going -> skipped); live created H&M offers
    (`refresh_hm_stock.live_hm_offer_ids`) synced into the products list under its lock
    (`product_register.sync_hm_offers`: join/leave, `live_sources["H&M"]` = `hm_rolling_stock.py`, which a rebuild
    keeps while it is newer than `catalog_live_offer_ids.json`); new windows planned and saved. Category pages first:
    `HM_STOCK_LISTING_PATHS` = women's view-all (277 pages on 12-14; defined in the job, not imported from
    `run_new_products.py`), ceil(pages / 48) a run (1-20, ~6), cursor in `hm_rolling_state.json` (`{version,
    source, path_index, page, total_pages, pass_started_at, pass_pages_read, pass_seen, last_pass{started,
    finished, source, pages, our_articles_seen, live_articles}}`); view-all answering 404 / no listing -> that
    pass reads `hm_catalog.HM_SECTIONS`. Browser `hm_site.HMBrowser(hidden=True, lock_wait_s=60,
    fresh_start=True)`: the 03:00 job holding the H&M Chrome for 60 s -> skipped; every run a new H&M session
    (cookies cleared). Each hit whose `articleCode` is a live article -> a `read_product`-shaped result (sizes by
    `norm_size(name)` -> sizeCode, avail = stock 1 or 2, few = stock 1, the lowest positive TRY price; a hit
    with no / odd sizes is ignored) -> `refresh_hm_stock.decide()` per offer (never product/colour gone). A listing
    answering 403/429: one `fresh_session()` and one retry, still blocked -> no more category pages this run
    (the cursor stays). Product pages (`HMBrowser.read_stock`: `read_product` with #372's renewals / 403 retry /
    `PRODUCT_403_STOP`) only for due groups whose due articles weren't seen this run, or (task #397's store) with
    an article without saved facts in `hm_product_facts.json` (their facts are saved again); stop at
    product_pages_blocked, 20 pages or 20 min. No BlockGuard waits (never 10/15/60 min). Not read -> still due
    (next_due unchanged), `last_attempt {at, result not_readable, detail}`, nothing pushed, its Ozon stock stays;
    no 20% abort.
    Task #448: a product page answering 404 while H&M's stock feed still lists sizes
    (`refresh_hm_stock.PAGE_GONE_FEED_ERROR`; 1343824 / 1343825 / 1343807 were re-read every run from 12-18 and
    failed `hm-rolling-stock` (b)) counts as a read: "not for sale on H&M", its offers get stock 0 (why
    `page_unavailable`, never archived, no cost row), a good check (result sold_out) and next due in 72 h; a later
    category / product page read restores the stock. Log line "product N: H&M product page gone (404) while H&M's
    stock feed still lists sizes - not for sale on H&M, stock 0 (not archived)", history key `page_unavailable`
    (products handled so). The 02:00 job's `read_product` / `main()` still leave such offers alone.
  - **--apply**: only the offers of products checked this run -> `urgency_stock` -> `build_routed_stock_updates`
    -> `push_stock_updates` (Ozon stock read before for `stock_changed` / examples); gone / colour-gone offers
    found on a product page are archived (`archived_hm_gone.jsonl`). Then this run's decisions are merged into
    `hm_stock_last_run.json` (each with `at` / `via`, offers no longer live dropped, an older decision without
    `at` gets the file's date; `date` now, `apply` / `pushed` true, `read_failed_products` = groups not read,
    `"job": "hm_rolling"`), so `catalog_status.py` / `task_status.py` / `account_snapshot.py` keep working.
  - **Costs**: `hm_price_history.jsonl` rows for every offer of every checked article with a price, same shape
    plus `at` (local ISO) and `via`; a dry run writes them too (read-only toward Ozon).
  - **Products list**: `--apply` -> `checks["stock"]` = `{job "hm_rolling", via, last_at, result, last_good_at,
    pushed, ozon_stock, next_due, detail, scheduled_by, decided}`; a dry run -> `checks["stock_dry_run"]` (same
    shape, pushed false, ozon_stock = the last pushed values) and schedules from it, so the list's real stock
    check stays the pushed one. The row's `cost` follows the price read.
  - **History** `hm_rolling_stock_history.jsonl`, one line per run: `date, at, finished_at, apply, skipped,
    live_offers, live_articles, live_groups, joined, left, due_groups, due_articles, listing_pages_planned,
    listing_pages_read, listing_hits, articles_via_category_page, due_covered_by_category_page,
    product_pages_read, product_pages_failed, groups_not_read, blocked, session_renewals, decisions,
    push_rows_ok, push_rows_failed, stock_changed, archived_gone, cost_rows, examples, stock_cap, stock_levels,
    max_stock_pushed, cross_check, today, overdue, chrome_window` (+ `facts_missing_product_pages`, and `error` on
    a failed run; `chrome_window` (task #422) = the hidden Chrome's window stats, null when no browser was opened).
  - **Output**: `Due: G product(s) (A colour article(s)); category pages: P of Q read (H hits, S ours) -> S
    checked via category page (D of the due); product pages: R read, F failed; not read: N (<reason>)`, then
    `Today so far: X of Y live H&M products checked - via category page C (Z%), via product page D`, last line
    `Done. H&M rolling stock check ...` (`Done (dry run). ...`; skipped: `Done. H&M rolling stock check
    YYYY-MM-DD HH:MM skipped (<reason>).`). Exit 0 also when blocked or skipped, 1 on an error.
    `--cross-check N` re-reads N category-seen products by product page (a measure; decisions unchanged):
    `cross-check: N product(s), M offer(s): same stock K, differ L; cost same C/N`. `--day-summary [--date]`
    prints a day's totals from the history only (no H&M or Ozon call).
  - **Extra first step** (task #438): `run_hm_rolling_stock.bat` first runs `ensure_scheduled_tasks.py`, which
    registers the scheduled tasks in its `ENSURE` list when missing, and (task #468) enables one again when it is disabled (`schtasks /change /enable`, line "... was disabled - enabled again", retried at most every 6 h; task #469: not when its state entry has `keep_disabled`) (today OzonSales_ProductDetails and, task #450,
    OzonSales_WeeklyProductCheck); one line in the log, never changes the exit code. Task #450 (`FIRST_RUN`): a listed
    task whose output file is missing (the weekly check's `product_weekly_report.json`) is started once with `schtasks
    /run` (08:00-22:00 local, at most once every 24 h, `first_run_at` in the state file; "Scheduled tasks: <name>
    first run started (<file> missing)"). This makes the launcher a scheduler writer for the listed tasks.
  - **Nothing on screen**: `hidden_launch.pyw` (stdlib, started by pythonw.exe, so no console) runs `cmd.exe /d /c
    <bat> [args]` with CREATE_NO_WINDOW in the repo folder and exits with its code. `run_hm_rolling_stock.bat`:
    log `hm_rolling_stock_%D%.log`, `Starting H^&M rolling stock check`, argument `apply` -> `--apply`, anything
    else `--cross-check 3`, `Finished with exit code N`, `exit /b %RC%`.
  - **The H&M Chrome is hidden** (task #422, Dev Manager #419, owner 2026-12-17: "Chrome windows opens on top of
    everything i want it to work in the background"). Task #401's "minimized" start was not enough: Chrome still
    showed its window and took the focus before the CDP minimize. Window mode **"hidden"** is now the default of
    `hm_site.chrome_launch(True)` / `HMBrowser(hidden=True)` and of the setting `chrome_window`. Chrome starts with
    `--disable-backgrounding-occluded-windows --disable-renderer-backgrounding --disable-background-timer-throttling
    --hide-crash-restore-bubble --window-size=1100,800 --window-position=-32000,-32000` and STARTUPINFO
    STARTF_USESHOWWINDOW + SW_SHOWMINNOACTIVE (7) (`hidden_chrome.launch_args`).
    - `hidden_chrome.py` (stdlib + ctypes, imports nothing from the repo, a no-op off Windows, never raises; the
      Win32 layer is an injectable `api`): `HiddenWatcher` hides every visible top-level, unowned
      `Chrome_WidgetWin_1` window of the Chrome pid with Win32 ShowWindow(SW_HIDE). It starts right after the
      launch and runs every 0.25 s until `__exit__`. The result: no window, no taskbar button, no focus. It never
      activates a window. In this mode the debug port is polled every 0.1 s, the browser pid from CDP
      `SystemInfo.getProcessInfo` is added after the connect (an existing H&M Chrome that took the launch over; a
      failure is one log line), and `minimize_window()` is NOT called (a CDP minimize shows the window again).
    - `__exit__` stops the watcher before Chrome ends and keeps `HMBrowser.window_stats` = `{mode, watched, scans,
      windows_hidden, visible_seen, visible_at_close, foreground_taken}` (None in the other modes). It logs
      `H&M Chrome: hidden (N window(s) hidden, foreground taken: no)`, plus `, visible at close: K` (windows still
      shown after the last hide pass) or `YES` when a Chrome window was the foreground at a scan.
    - **Private desktop** (task #425, health check `hm-rolling-stock` (d) 2026-12-18: every run since #422 logged
      `foreground taken: YES`; Chrome activated its first window at startup, before the first 0.25 s scan). In
      window "hidden", `hidden_chrome.start_hidden()` starts Chrome on a private, never-shown Win32 desktop
      `WinSta0\OzonSalesHMChrome` (`CreateDesktopW`, an existing one is opened, never `SwitchDesktop`;
      `spawn()` = ctypes `CreateProcessW` with `STARTUPINFOW.lpDesktop`, the same command line and show flags, a
      Popen-like `DesktopProcess` with pid / poll / wait / terminate / kill / returncode). Its windows can never
      show on the owner's screen or take the focus. If the desktop or the process can't be made: one line `H&M
      Chrome: private desktop not available (<error>) - hiding windows instead` and today's Popen + watcher. The
      watcher still hides shared-desktop windows (e.g. an existing H&M Chrome that took the launch over) and only
      counts the private desktop's (`EnumDesktopWindows`; messages don't cross desktops). Stats add `desktop`
      ("private" | "shared"), `desktop_windows` and `foreground_detail` ({at_s, class, visible} of the first scan
      that saw a Chrome foreground, else None; kept in the history's `chrome_window`); the log line reads `H&M
      Chrome: hidden (N window(s) hidden, foreground taken: no, desktop: private)`. The desktop handle is closed
      after Chrome ends. Live check: the next rolling runs show `desktop: private`, `foreground taken: no`, the
      category pages still give hits / ours, and `python health_hm_rolling_check.py` ends `H&M rolling stock OK`.
      If pages read nothing on the private desktop, the quick undo is `chrome_window` "offscreen" (rolling job).
    - **Every H&M Chrome start uses it**: the rolling job, the 00:10 new-products slow read (`open_hm_browser`; report
      `hm_slow.chrome_foreground_taken`, additive, when a browser reported stats) and its view-all fallback scan,
      `site_products.py`, `hm_inventory.py`, `improve_content_hm.py`'s browser path, and `refresh_hm_stock.read_hm`
      (the same args through `hidden_chrome`, plus a watcher on its pid; it does not import hm_site).
    - **Headless Chrome is not used** on purpose: H&M (Akamai) has blocked us readily since 2026-12-08, and a
      headless fingerprint is a real block risk. A hidden window, like a minimized one, is `document.hidden` to the
      page, and the anti-throttling flags keep it reading at full speed.
    - "minimized" (task #401: SW_SHOWMINNOACTIVE at 40,40, CDP minimize after the connect) and "offscreen"
      (-32000,-32000, SW_SHOWNOACTIVATE) keep their exact command lines. They are the quick undo if hidden windows
      ever read nothing: `product_register_settings.json` `{"H&M": {"stock": {"chrome_window": "offscreen"}}}` (the
      rolling job only). `hidden=False` also keeps its exact command line (no job uses it now). Never
      `bring_to_front`.
    - conftest makes `hidden_chrome.get_api()` None, so no test touches a real window. Tests:
      `tests/test_hidden_chrome.py`, `tests/test_hm_site_hidden.py`. Live check after the merge: the next
      `hm_rolling_stock_<date>.log` run shows `H&M Chrome: hidden (... foreground taken: no)` and still ends with
      its `Done. H&M rolling stock check ...` line, with category / product pages read as before.
  - **Install / go-live** (`install_hm_rolling_task.py`, no admin, never elevates): task `OzonSales_HMRollingStock`,
    current user, InteractiveToken, LeastPrivilege, daily from 00:05 repeating PT30M for P1D, StartWhenAvailable,
    IgnoreNew, PT45M, runs on battery; Exec = pythonw.exe next to the Python running it, Arguments
    `"<repo>\hidden_launch.pyw" "<repo>\run_hm_rolling_stock.bat" dryrun|apply`. Default = dry-run mode;
    `--go-live` = apply AND `schtasks /change /tn OzonSales_DailyHMStockUpdate /disable` (prints the undo,
    `/enable`); `--dry-run` prints the XML and the commands, registers nothing. Its only scheduler writes.
    Owner: `python install_hm_rolling_task.py` (dry-run day), next day after `python hm_rolling_stock.py
    --day-summary` shows the coverage and the cross-check: `python install_hm_rolling_task.py --go-live`.
  - **Quiet hours** (owner 2026-12-15: "add the quiet window"): settings `quiet_hours` `{from "02:30", until
    "06:00"}` (local; over midnight when from > until; `null` in `product_register_settings.json` = off;
    `product_register.quiet_minutes()` -> `(150, 360)`, validated). A run starting then is skipped at once, before
    the run lock and any Ozon / H&M call: `Done. H&M rolling stock check YYYY-MM-DD HH:MM skipped (quiet hours
    02:30-06:00: the 03:00 new products job has H&M to itself).` plus a history line, so `hm-rolling-stock` (a)
    stays green. `hm_rolling_schedule.in_quiet()` / `out_of_quiet()`: `least_loaded()` never picks a window whose
    start is quiet (plan_slots, a first check) and `next_due_after_check()` moves a quiet next_due to the until
    time. `pages_per_run(..., quiet)` leaves the skipped runs out for a pass of 24 h or more (277 pages: 41
    runs, 7 pages a run instead of 6), so the category pass still takes a day. `--ignore-quiet-hours` runs anyway
    (manual). On 2026-12-15 the 163 groups already planned in the quiet
    hours were re-planned once by hand (0 left). Tests: `tests/test_hm_rolling_quiet_hours.py`.
  - **Known limits**: H&M facts (task #397) are refreshed only by product-page reads, so a product always seen
    on category pages keeps its facts until they age out (30 days) and isn't re-read for them unless it falls
    due; the 01:00 M&S job and this job both merge-save `warehouse_assignments.json` (a small race if they
    overlap); about 1,000 read-only `/v3/product/list` calls a day.
- **Card errors are fixed daily** (`fix_product_errors.py`, owner rules 2026-12-01, Dev Manager #190).
  Only offers Ozon shows as "Не продаётся" with an ERROR_LEVEL_ERROR code; "Убран из продажи"
  (taken off sale on purpose) is never touched. **First rule** (owner task #236, task #240): an
  offer with any error code whose Ozon `created_at` is more than 90 days (`OLD_ERROR_DAYS`, "3 months")
  before the run is archived (`older_than_3_months`, decision `old_error: true` + `age_days`), whatever
  the code: it wins over every rule below (fixable codes, SPU foreign duplicates, needs_owner, codes
  with no fix). Two exceptions: "Убран из продажи"/`price_sent` offers, and an offer we fixed or nudged
  less than 2 days ago (`SETTLE_DAYS`, it waits for Ozon: `skip_old`). A missing/unparseable
  `created_at` never triggers it; offers of 90 days or less and offers without an error code keep the
  rules below. `--codes older_than_3_months` acts on just these (pilot). `ML_INCORRECT_VOLUME_WEIGHT` → re-import with
  `upload_to_ozon.TYPE_DIMS` size and **weight × 0.7** (no rule for the type → reported, not guessed);
  `SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT` → archive only if every named duplicate is ours (848091) and
  one of them is for sale/ready, otherwise reported; `DESCRIPTION_DECLINE` → #hashtags removed from
  4191; `BR_hashtags_symbols_validation` / `BR_hashtag_brand` → hashtags (23171) removed;
  `error_attribute_values_out_of_range` → archive; no error but stuck (>7 days old, status unchanged
  >3 days) → small description change, still stuck 3 days later (or no price) → archive. A fixed offer
  waits 2 days; a code back after 2 fixes is reported as needs_owner. FBO-blocked archives go to
  `archive_pending.txt`. Dry run without `--apply`; state `product_error_fixes.json`, log
  `product_error_fixes_log.jsonl`, run history `product_error_fixes_history.jsonl` (counts keys
  `archive_old:<codes>` / `skip_old:<codes>` for the age rule; since task #240 also `date` (local),
  `with_errors` (offers with an error code), `old_errors` (age-rule archive decisions), `reported`, and
  with `--apply` `archived_old` (age-rule offers really archived); older keys unchanged). The last
  stdout line is `Done. <with_errors> with Ozon errors (<N> not for sale): archived A (B older than 3
  months), re-imported R, left for the owner O.` (dry run: `dry run: would archive ...`); the
  `log-fix-errors` health check needs it. Undo an archive
  with `/v1/product/unarchive`. The script is in Dev Manager's merge guard (`busy_check.scripts`).
- **One code version per run.** `run_new_products.py` imports all its lazily-used modules at start
  (`PRELOAD`), because this folder is the live install and Dev Manager merges into it. An H&M
  failure (including an import error) never stops the M&S part.
- **New products come from the two all-products pages; priorities are urgent / medium / never**
  (owner, 2026-12-14: "here are all products in MS ... use this url for MS and in the category priority
  list only urgent, medium and never ... For HM view-all"). Before, M&S came from `products.csv` plus a
  walk of ~430 site sections per category (67 min a night; it found ~230 products a night and all of them
  failed at build: ~170 were archived on Ozon, "offer_id already exists"), and H&M from per-category
  sections (`HM_SECTIONS_FOR`: elbise, ust, ic-camasir, ...).
  - **Step 0, `scan_listings()`** (before `targets_for_today`): reads every page of M&S
    https://www.marksandspencer.com.tr/tum-urunler/ (`ms_listing.py`: 40 cards a page, ~236 pages, ~10 min;
    a card gives url, parent SKU, article code, colour, name, sale price and the sizes in stock) and of H&M
    women `/tr_tr/kadin/urune-gore-satin-al/view-all.html` (`hm_scan()`, 36 a page, ~277 pages, same
    `HMBlockStop` rules). Listing pages only. A product is a candidate when it is not on Ozon (M&S: article
    code or SKU in any offer_id, archived ones too, `ozon_offer_ids_incl_archived()` +
    `ms_listing.ozon_tokens()`; H&M: `hm_inventory.live_hm_articles()` plus the archived H&M offer ids),
    has a category we list and a size in stock. Ozon's `/v3/product/list` visibility "ALL" leaves out
    archived offers (2026-12-14: 20,188 vs 45,358 archived), so `ozon_offer_ids_incl_archived()` reads
    "ALL" and "ARCHIVED"; with only "ALL", ~140 creates a night failed "offer_id already exists". Saved to gitignored `new_products_listing.json` (`product_rules.save_listing()`, per brand
    `{read_at, source, pages_read, total_pages, products_read, complete, stopped, skips, candidates}`; a brand
    that can't be read keeps its last entry and the run goes on). Skipped when nothing can be created today
    (`day_has_room()`). report/history `listing` (per brand, candidates as a count), `ms_listing_error`,
    `hm_listing_error`; Telegram "all products read: ..." plus a line when a read is incomplete or failed
    (`listing_text()`). If H&M blocks the read (or the run is past 2h30m), `hm_stopped` is set and the H&M
    product reads are skipped, so a run still sends at most 20 blocked H&M reads.
  - **The plan** (`product_rules.load_candidates`, used by the job and the app) takes each brand's
    candidates from `new_products_listing.json` (minus what went on Ozon since), else the older cached data
    (`products.csv`, `hm_inventory.json`). `product_rules.LEVELS = ("urgent", "medium", "never")`:
    urgent categories get all their products first (several urgent ones that don't fit share the day by
    size), medium ones share the rest equally, never gets nothing. A saved low / high / top reads as medium
    (`OLD_LEVELS`) and can't be saved any more.
  - **Product reads.** `ms_candidates()` re-reads the planned M&S candidates' pages in site order, urgent
    categories first, until share + reserve x `MS_OVERSHOOT` (1.5, was 3.0) is covered, at most
    `MAX_MS_PAGES_PER_LABEL` (400) a category; no M&S product read after `MS_READ_UNTIL_S` (1h30m from the
    run start; report `ms_stopped`). The section walk (`ms_sections`, `iter_new_products_in_category`) is
    no longer used by the job. `hm_candidates()` reads the view-all section (every label in
    `HM_SECTIONS_FOR` maps to it; `HM_PAGES_PER_SECTION` 400) through `CachedListing`, so step 0's pages
    are not read again, in passes by priority (urgent labels first); `sections_not_read` counts (pass,
    section) reads.
  - **Health check** `new-products-all-products` (`health_all_products_check.py`): each brand read in the
    last 30 h, complete, at least 2,000 products; OK on a `nothing_planned` day.
  - Tests: `tests/test_new_products_all_products.py`, `tests/test_health_all_products_check.py`; conftest
    stubs `scan_listings` (the real one is `run_new_products._real_scan_listings`) and points
    `product_rules.LISTING_FILE` at a tmp file.
- **New products: 00:10 start, slow H&M read, H&M limit** (owner 2026-12-16: "add a limit for HM 500 per day and
  start the job at 00.10 and run till 08:00 and check HM site slowly so it doesnt block"). 2026-12-16 the 03:00 run
  created 1,323 of the 1,800 offers set: H&M answered 403 after ~100 product pages read in 12 min (one every 7 s),
  delivered 272 of its 945, and nothing made up for it (12-15: blocked after 140 pages, 1,581 of 2,000). This
  replaces the older timings in the bullets below (03:00, 2h30m, 4 h; their stop rules still exist).
  - **Task**: `OzonSales_DailyNewProducts` daily 00:10, `PT7H50M` (08:00), hidden, `python
    install_new_products_task.py` (`--dry-run` prints the XML). `run_new_products.bat` runs `run_new_products.py
    --product-list`. `LOCK_STALE_S` 9 h. `OzonSales_ProductList` (00:15) was deleted.
  - **Order and marks** (seconds from the start; `main()` passes its own start, before the list step):
    1. `refresh_product_list()`: `site_products.py --max-minutes 70` as a subprocess (about 45-60 min; timeout 100 min,
    `PRODUCT_LIST_TIMEOUT_S` = `PRODUCT_LIST_MAX_MINUTES` + 30 min, task #474) into
    `product_list_<local date>.log` with the lines `log-product-list` needs; a list built under 3 h ago is kept; a
    failure only means `scan_listings()` falls back. 2. H&M product pages through `SlowHM` until `HM_READ_UNTIL_S`
    (15600 = 04:30). 3. `ms_top_up()`. 4. M&S product pages until `MS_READ_UNTIL_S` (18000 = 05:10), fresh
    prices / stock for the upload. 5. `pick_and_build` until `BUILD_UNTIL_S` (24000 = 06:50,
    `remaining["build_deadline"]`; then `report["build_stopped"]` and the upload goes ahead with what is built).
    6. upload, import wait, stock push, reject check.
  - **Hard end** (task #473; 2026-12-24 a slow night ran to 08:26 and Task Scheduler stopped the task at 08:00,
    result 0x41306: the DB refresh took 89 min, the build 4h11m for ~90 products, the upload tail 95 min, the
    product list step hit its 60 min timeout on 3 hung H&M listing pages). `RUN_END_S` (27000 = 07:40 for a 00:10
    start, 20 min under the 7h50m limit). The build stops at min(`BUILD_UNTIL_S`, `RUN_END_S` -
    `UPLOAD_TAIL_RESERVE_S` 3000) (equal today; `build_stopped.mark` "build_until" | "run_end", additive). After
    the build every wait is cut at the run end (`time_left_s()`, `wait_budget()`, `may_run()`): the import waits
    and the price wait are shortened (`wait_for_import(..., max_wait_s=)`, `wait_for_prices(..., timeout=)`, only
    passed when cut), the moderation wait before the reject check too; the stock push (`STOCK_PUSH_MIN_S` 120),
    the reject check (60), the reserve re-uploads, the re-send without hashtags and the photo re-send
    (`RESERVE_UPLOAD_MIN_S` 900) and Telegram (`TELEGRAM_MIN_S` 60, decided before the history line) are skipped
    when they don't fit. The first upload itself always goes out. Each cut is one line `! run end 07:40 reached:
    <step> skipped|shortened (...; the 08:30 new products stock job pushes stock for new M&S offers still at 0)`;
    the status / history line, the Done line and exit 0 still come. Report / history keys (additive):
    `run_end_reached` {at, end, skipped [steps], shortened [steps]} (only when a step was cut),
    `stock_not_pushed_run_end` [offer_ids] (stock push skipped; the state is then completed_with_errors),
    `step_seconds` {step: s} (DB refresh, build, "before the upload (Ozon day, quota)", upload, "upload:
    new_items_submitted.json", "upload: products.csv", "upload: import wait", price wait, stock push, reject check,
    photo re-send, product database update, and the reserve upload's). Log lines `  step time: <step> took N min M
    s` and `  slow product: <brand>/<label> <url|article> took N s (translation a s, Ozon offer-id check b s, build
    c s)` for a build over `SLOW_PRODUCT_S` (60), `  slow product: <brand>/<key> refresh took N s (...)` for a DB
    refresh. products.csv (`save_ms_rows`, read and rewritten whole) is now written right after the upload, not
    before it; a failure there is a WARNING line. The Telegram message adds "run end HH:MM reached: skipped ...;
    shortened ..." and `new-products-day-filled`'s summary line "; run end 07:40 reached (...)". A product-list
    timeout logs "site_products.py did not finish within 100 min -- the job goes on without a fresh list" (`PRODUCT_LIST_TIMEOUT_S`).
    **H&M page limit**: `hm_site.JS_FETCH_NEXT` races the whole in-page read against a `FETCH_GUARD_MS` (35 s)
    timer (answers {status 0, error timeout}, no extra request) and `HMBrowser._next` gives a page at most
    `PAGE_LIMIT_S` (90 s) with its retries and tab reload (`limit_s=`; "page given up after N s, limit 90 s");
    every H&M user of `_next` gets it (a normal read is unchanged). Tests: `tests/test_new_products_run_end.py`.
  - **The Ozon day**: Ozon's daily_create limit and `daily_plan`'s dates follow the UTC day (03:00 local).
    `job_day()` = the UTC date 3 h ahead (`OZON_DAY_LOOKAHEAD_H`), so a 00:10 start works for the day that begins
    at 03:00: `targets_for_today(..., day_started=False)` plans with the full daily limit (the quota shown then is
    the old day's), the upload waits for `seconds_until_day()` (00:05 UTC = 03:05 local), then the real quota is
    read and `trim_to_quota()` drops whole products that no longer fit (`plan.quota_left_at_upload`,
    `over_quota`). A start at any other time behaves as before.
  - **Slow H&M read** (`SlowHM`, used like an HMBrowser by `hm_candidates`): groups of `HM_GROUP_PAGES` (15)
    product pages, `HM_PAGE_GAP_S` (20-30 s) apart, a group every `HM_GROUP_EVERY_S` (20 min) = about 45 pages an
    hour, each group in a new browser and H&M session opened like the half-hourly stock job's
    (`open_hm_browser()`: hidden, `fresh_start`, `renew=False` = hm_site never renews or retries a 403 itself; that
    job read 451 product pages on 2026-12-15 without a block). Between groups the browser is closed and the H&M
    Chrome lock released. A 403 (or a blocked home page) ends the group, the next starts `HM_BLOCK_REST_S` (30
    min) later; `HM_BLOCKED_GROUPS_STOP` (3) blocked groups in a row end the H&M part (`product_pages_blocked`,
    `stop_text` -> `report["hm_blocked"]`), so a blocked night sends 3 blocked requests. A rest never runs past
    the 04:30 mark. Listing pages come from the product list's saved pages. Goal per category = its share x
    `HM_OVERSHOOT` (1.15, no reserve: M&S builds the reserve). `HM_PART_MAX_MINUTES` is 240. Report
    `hm_slow {groups, product_pages}`. Never make this read faster to "catch up": a longer window is the safe way.
  - **H&M limit**: rule `hm_daily_offers` (`new_product_rules.json`, default 500, null = no limit; app field "H&M
    max per day", empty = no limit). `product_rules.build_plan`: when H&M's categories would get more, they share
    the limit (urgent first) and M&S's categories share the rest; the gap fill never takes H&M past it.
  - **M&S makes up for H&M** (`ms_top_up`, after the H&M read): each H&M category's share minus the offers found
    is shared among the M&S categories with products beyond their own share, by the owner's priorities
    (`allocate`); `want` grows for them, report `ms_top_up {hm_short, added}` and `plan.allocations_final`.
  - **Reserve 100%** (owner 2026-12-18: "increase the spare amount by 100% so if the limit is 2000 plan for
    2000+2000 spare"; 12-18 made 1,590 of 2,000 after 190 M&S products failed at build, 54 of the 89 M&S "T-Shirt"
    candidates being T-shirt bras): `daily_plan.RESERVE_PCT` 1.0 (was 0.15), `RESERVE_TEXT` "100%" in the app, the
    log line `Reserve (+100%): ...` and Telegram. M&S reads each category to (share + share) x `MS_OVERSHOOT` (1.5);
    H&M is unchanged (`HM_OVERSHOOT`, no reserve). The upload still never goes above the day's number: spares only
    complete short categories and replace offers Ozon did not import. `pick_and_build` now builds every category's
    share before any spare (a full category's other products wait in `later`), so the 06:50 build mark cuts spares,
    not shares. The `new-products-day-filled` summary line adds `reserve built B of P, used U for short categories`.
    Verify after the next run: `Reserve (+100%): planned 2000`, built well above 300, the M&S read still done before
    05:10 and the build before 06:50.
  - **Bras and mappable sizes** (task #424; 12-18 made 1,590 of 2,000: 190 M&S products dropped at build with "no
    size/colour could be mapped"). (1) A bra word (`ozon_mapping.BRA_KEYWORDS`: sütyen, bralet, büstiyer, plus
    "bra" as a whole word) in the last-noun-wins cascade sends "T-Shirt Sütyeni" to the Bra type (93065, label Bra,
    default never) instead of T-Shirt; a lingerie-accessory name (`BRA_ACCESSORY_RE`) is left to the product list's
    rules. Over the 12,674 products.csv / site_products.json names only 12 changed type, all bras. (2)
    `ms_candidates` counts only offers the build can map (`upload_to_ozon.mappable_offer_count` / `row_mappable`,
    which share `map_row_size()` and the colour / type calls with `build_ozon_item`; no translation looked at), so
    a category whose products have leg-length sizes ("SHT" / "LNG") or no number reads on to more products. A
    product in stock with no mappable size is skipped: per-label log "..., K product(s) skipped: no size could be
    mapped", report/history key `ms_unmappable` {label: products} (additive). If the helper can't load or fails,
    the in-stock size count as before. `ms_top_up`'s room still uses the listing's offer counts (the cards carry
    no size labels). Tests: `tests/test_new_products_mappable.py`.
  - **Product database path** (task #441, epic #435 phase 6; the only task of the epic that writes to Ozon, and only
    through the existing upload path). After step 1 (product list, which syncs `product_db.sqlite`) `run()` asks
    `product_db.load_plan` / `usable_for_plan` (the tab's own freshness rule, 30 h, ready products). Usable ->
    **DB path** (`report["source"] = "product_db"`): `db_prepare` plans with `product_rules.db_plan` (saved priorities,
    daily number, `hm_daily_offers`, price rules, 100% reserve); no `scan_listings`, no `SlowHM`, no `hm_candidates`,
    no `ms_candidates`, no `ms_top_up`. `DBRefresh` refreshes ONLY the picked products (every category's picks first,
    then the reserve, so the time mark cuts spares): M&S = product page through `product_details_reader.read_ms_product`
    (identity rule #342, `DB_MS_PAUSE_S` pace, `MS_READ_UNTIL_S` mark; fresh rows also update the DB's details); H&M = the
    saved listing hits of `site_products_hm_pages.json` (`hm_catalog.summarize_hit`, no H&M request at all; a pick with no
    hit / no stock data is dropped for tonight, its row left alone). A pick that is sold out / gone / outside the price
    rules / has no mappable size is dropped, its DB row updated (`product_db.mark_not_ready` when the map status is not
    re-worked out) and its category's next reserve product takes its place. Then `pick_and_build` and the upload as
    before; created products are marked on_ozon (`product_db.mark_on_ozon`, a failure is one WARNING line).
    Not usable, zero ready products or any exception before the build -> `Product database not usable (<reason>) - using
    the site read` and the old path exactly (`source` "listing", `db_fallback`). Report / history (additive): `source`,
    `db` {ready_before, ready_offers_before, picked, reserve_picked, refreshed, dropped_at_refresh {reason: n},
    replaced_from_reserve, ran_out [keys], ran_out_detail {key: {wanted, ready}} (offers), short_offers,
    marked_on_ozon}. Log / Telegram name the categories that ran out ("ran out: M&S/Pajama (wanted 120, ready 64)"); the
    Telegram created line reads "created N of T offer(s)" (T = the day's number: plan left, or the quota at upload when
    lower), the Done line is unchanged, and the Daily tasks "New products upload" card shows created N / the day's number
    plus a ran-out note. **Size chart photo + Russian sizes** on new items (`add_size_chart`, `report["charts_added"]`,
    `ru_sizes`) only while `ru_size_rules.NEW_PRODUCTS_LIVE` is True (the owner's go; still False): chart as the LAST
    image, never on a children's-size product, never at 15 photos, a missing chart never drops a product.
    `new-products-day-filled`: on a `product_db` line a shortfall whose whole gap is explained by `ran_out_detail` is a
    NOTE naming the categories; any other shortfall under 85% stays a PROBLEM. Tests: `tests/test_new_products_from_db.py`.
  - **No Ozon call per product in the build** (task #475; health check `new-products-day-filled` 2026-12-24: 284
    of 1,995 created, the build made 66 products in 4h11m on a slow-network night, 12-23 made 392 in 9 min, while
    564 ready products were waiting). `pick_and_build` checks "offer_id already exists on Ozon" against the
    account's offer_ids read ONCE before the build (`account_offer_ids_for_build()` = `ozon_offer_ids_incl_archived`,
    ALL + ARCHIVED; a failed read is one line, conftest stubs it to an empty set); it was one
    `find_existing_offer_ids` call per product. `run()` makes ONE batched `find_existing_offer_ids` over the chosen
    and spare offer_ids right before the upload (`drop_existing_before_upload`, after `trim_to_quota`): a product with
    a hit is dropped whole (same skip reason in `skipped_at_build`) and spares take its place; a failing check is one
    line and everything is uploaded (Ozon refuses a duplicate offer_id at import). The Anthropic client is
    `Anthropic(timeout=TRANSLATE_TIMEOUT_S 120, max_retries=1)` (was the SDK's 600 s and 2 retries). Build time:
    a progress line `  build: N product(s) in M min (...)` every `BUILD_PROGRESS_EVERY` (50) products, then `Build:
    N product(s) in M min; waited for translations X min, size charts Y min, other Z min; slowest product <key> S s`
    and the additive report/history key `build_timing` {products, minutes, translation_wait_min, chart_min,
    other_min, slowest_s}, which `new-products-day-filled` adds to its summary line (its rules unchanged). A product
    list that times out (`PRODUCT_LIST_TIMEOUT_S`, 100 min since task #474) is ended with its whole process tree (`kill_process_tree`: `taskkill /PID <pid> /T
    /F`, so its H&M Chrome goes too; another job's Chrome is not in that tree): log `Product list: timed out after
    N min - stopped it and its browser`. The #473 "slow product" line now names translation and build only
    (there is no per-product Ozon check any more). Tests: `tests/test_new_products_build_speed.py`.
  - **H&M stock job quiet hours** are 00:05-05:00 (were 02:30-06:00); the 177 groups planned in 00:05-02:30
    were re-planned once on 2026-12-16.
  - A translation answer cut off mid-text or empty is asked for once more with `RETRY_MAX_TOKENS` (3000);
    14 products were lost to that on 2026-12-16.
  - **Translations in parallel** (task #413). One translation takes about 14 s (12-15: 450 in 103 min, 12-16: 299
    in 72 min). A 2,000-offer night needs about 500 new ones, about 120 min one at a time, and the window from the
    end of the M&S reads (~04:40) to 06:50 is about 130 min. `pick_and_build` now translates the next
    `TRANSLATE_AHEAD` (8) products of its own build order in the background, up to `TRANSLATE_WORKERS` (4) at a time
    (`Translations`, a `ThreadPoolExecutor` started with the first translation). The build loop still handles one
    product at a time, in the same order: it waits for that product's translation, and every pick / reserve /
    overflow / dedupe / variant-clash decision stays in it, so chosen and spares are the same as one at a time.
    - **One call per article key**, ("M&S", T-code) or ("H&M", 10-digit article), per run. This includes a failed
      one: a second colour page of the article gets the same result, skip reason `translation: ...` as before.
    - **Deadline**: nothing is started once `BUILD_UNTIL_S` is reached.
    - **Locking**: `translate()` appends to `ozon_translations.py` (read and rewritten whole) and updates
      `PRODUCT_TRANSLATIONS` / `new_descriptions` under `_TRANSLATION_LOCK`. The Anthropic client is made once
      (`anthropic_client()`, `_CLIENT_LOCK`). `translate` is looked up at call time, so tests can still replace it.
    - **Leftovers**: at the end, translations not started are dropped and running ones finish. Products translated
      ahead but not built stay candidates, and their translation is used on a later night.
    - **Dry run**, or `TRANSLATE_WORKERS` 1: no thread, one at a time in the loop as before.
    - **Report / history** (additive): `translations` = `{workers, generated, failed, ahead_unused}`, plus the log
      line `Translations: N generated (up to 4 at a time), F failed, U translated ahead but not built (kept for a
      later run)`. The Done line, the Telegram text and the exit codes are unchanged.
    - Lower `TRANSLATE_WORKERS` if Anthropic rate limits show up as more `translation:` skips. Tests:
      `tests/test_new_products_parallel_translate.py`.
  - **Known limits**: one upload at about 06:30, so a restart during the night costs the whole day (no
    checkpoint yet); M&S had about 2,100 addable products on 2026-12-16 (about a week at 1,300 offers a night).
  - Check `new-products-day-filled`. Tests: `tests/test_new_products_slow_run.py`; conftest sets the rests and
    `OZON_DAY_LOOKAHEAD_H` to 0 for every other test.
- **A cut-off new-products run is recoverable** (task #350). On 2026-12-09 at 03:59 Windows Update
  restarted the PC during the 03:00 run: no `Done.`, no offers, a dead pid in `new_products.lock`
  that blocked any re-run for 6 h, and `new_products_status.json` stuck on "running". Now
  `lock_state()` takes over a lock whose pid isn't running, written before the last boot
  (`hm_chrome_lock.last_boot_ts()`, GetTickCount64), unreadable / no pid, or 6 h+ old ("new_products.lock
  from pid N (since HH:MM) is stale (<reason>) -- taking it over"); a live one still exits 3. A real
  run that finds the status still "running" appends one `"state": "interrupted"` line (`date`,
  `started_at` copied, `finished_at` null, `detected_at`, `note`) to `new_products_history.jsonl`
  before its own. `hm_chrome_lock.is_stale()` also treats a lock taken before the last boot as stale.
- **New products ends inside its 4 h limit** (task #369, on top of task #367). On 2026-12-09 and 12-10
  H&M's listing pages read fine but every product page answered 403 (about 18 s a page with the old
  retries); the H&M loop went through every listing page of every section and ran 7 to 10 h. At 07:00
  Task Scheduler ended the 03:00 job at its `PT4H` limit (0x41306, which `job-new-products` reports and
  the resume helper skips); the python process kept running and still held `new_products.lock` and the
  H&M Chrome lock. Task #367 (see the H&M bullet above: 403/429 not retried, 10 blocked reads → one fresh
  session → 10 more → stop, 60 min cap on the H&M part) stops a blocked H&M read; #369 adds a cap from the
  RUN's start, so a slow M&S part or long waits can't push the job past 4 h either:
  - **2h30m mark.** All H&M reading ends `HM_READ_UNTIL_S` (9000 s, 2h30m) after the run started,
    checked by `HMBlockStop.time_up()` before each listing page and each product read
    (`hm_candidates(..., deadline=)`, a `time.monotonic()` value; the #367 60 min cap still applies, the
    first one reached wins). Log: "  H&M: stopping the H&M read, the run is 2h30m old (task time limit
    4h); K section(s) not read". Past the mark when the H&M part would start, or once the Chrome-port
    wait has used up the time, H&M is skipped without a read: "H&M skipped: the run is already 2h30m old
    (task time limit 4h)". 1h30m stays for pick, translate, upload, the import/price waits and the reject
    check.
  - **Bounded waits.** The Chrome-port wait is `wait_for_hm_port(max_wait_s=min(1800, time left))` (its
    error now names that wait, "after 30 min" on a normal run), the H&M Chrome lock wait
    `HMBrowser(lock_wait_s=min(hm_chrome_lock.WAIT_S, time left))`, at least 60 s (`lock_wait_s` None =
    `WAIT_S`, so hm_inventory / improve_content_hm are unchanged).
  - **Report keys** (additive, no key renamed or removed): `hm_stopped.reason` can also be
    `"run_time_limit"` (same dict as #367: `blocked_reads`, `sections_not_read` = all sections on a skip,
    `at`). `hm_skips` counts a product page H&M refused (HMBlocked, 403/429) as "product page blocked
    (403/429)"; "product page gone" keeps 404 / article not among the variations / other read errors.
  - **Telegram line**, only on that stop: "H&M stopped early: the run reached 2h30m (task limit 4h) - K
    section(s) not read" (#367's "H&M answered 403" / "60 min limit" lines unchanged).
  - **Unchanged:** the products already found are kept, the M&S part, the state rules and exit code 0
    (an H&M stop is not an `hm_error`), the task's 4 h limit, `job-new-products` / `log-new-products`.
    This does not unblock H&M: while it answers 403, the day's H&M new offers stay 0.
- **New products: the Done line, H&M read counts, one Telegram wording** (task #370, on top of #367,
  #369 and #372 above, which stop a blocked H&M read, end all H&M reading 2h30m after the run started and
  renew the H&M session every 30 product pages). On 2026-12-09/10 the 03:00 run read 403 product pages
  for hours; at 07:00 Task Scheduler's PT4H limit ended only `run_new_products.bat`'s cmd.exe (python ran
  on until 19:06), so the log had no `Finished with exit code 0` and the result was 0x41306. It also had no
  `^Done\.` line: until then only `update_stocks`' "Done. N updated" line matched, so a run that pushed no
  stock (nothing found, nothing planned, every import failed) failed `log-new-products` too. Now:
  - **The Done line.** On exit code 0, `main()` prints `Done. New products <date>: <state>, created N
    offer(s), not imported M` as its last stdout line (`done_line()`, plain `print`, never raises; a
    strange report still gives `Done. New products <date> (<error>).`), also on a `nothing_planned` or
    `nothing_found` day. When they apply it adds `; H&M stopped early (blocked: H&M answered 403)` or
    `; H&M stopped early (time limit)` for `hm_stopped` (#367's 60 min `time_limit` and #369's
    `run_time_limit` alike, `HM_STOP_REASONS`; the log and Telegram lines say which), else
    `; H&M stopped early (blocked: H&M answered 403)` for #372's `hm_blocked`; then `; H&M skipped
    (<hm_error, 120 chars>)`. A dry run prints `Done (dry run). ...`, which the check doesn't count. Exit 1
    (FAILED) and the exit-3 lock path print no Done line.
  - **`hm_reads`** (report/history, additive, whenever the H&M reads ran; not when no H&M label is
    planned): `{product_reads, failed, failed_403, session_resets}` = product pages requested
    (`hm.product()` calls), those that raised, those answered 403, and the new H&M sessions during the
    reads: #367's fresh sessions (`HMBlockStop.fresh_sessions`) + #372's renewals (`hm.renewals` after
    minus before, `hm_renewals()`; a stand-in without an int `renewals` gives 0; `open_home()`'s fresh
    session at browser start isn't counted). A permanent product 403 gives `{3, 3, 3, 3}` (#372's 6
    page requests). No key renamed or removed.
  - **One Telegram wording.** Every H&M stop's line starts `H&M stopped early`: #367 / #369's lines are
    unchanged, #372's is now "H&M stopped early: <hm_blocked>" (was "H&M stopped: ..."), added only when
    there is no `hm_stopped` line, so a message has at most one such line.
  - #372's one new session + one retry per 403 product stays (`hm_site.py` is not changed by this task).
    No separate 45 min read cap: #367's 60 min H&M part cap and #369's 2h30m mark already bound the reads.
  - **Unchanged:** the stop rules, `health_checks.json` (`log-new-products`, `job-new-products`,
    `new-products-hm-flood`; the new line matches `^Done\.`), `run_new_products.bat`, the scheduled task
    and its PT4H limit.
- **New products' descriptions** (task #398, owner 2026-12-14). The 03:00 job's translation step
  (`run_new_products.translate` → `auto_translate.generate_translation`, only for products with no translation
  on file) writes the description at **300-480 characters from the full source page facts**, not two short
  generic sentences. Every other field of the entry (name, material_id, material_text, material_composition,
  care_text, hashtags, planting_type_id) keeps its rules, and so do the schema and
  `append_translation_to_file`'s output.
  - **Facts**: M&S = `rows[0]["specs_json"]` from `crawler.extract_product`, passed through unchanged (since
    task #396 it carries `Ürün Açıklaması`, `Ürün Detayı`, `Kumaş İçeriği`, `Bakım Talimatları` next to the
    JSON-LD properties); H&M = `hm_catalog.specs_for_translation(detail)`, which adds `"Özellikler"`:
    `content_facts.hm_attribute_facts()` of the variation's `productAttributes`, else the product's
    (fits, garmentLength, sleeveLength, neckLineStyle, waistRise, clothingStyle, weight, materials; never
    measurement / modelHeightGarmentSize / detailedDescriptions). Its other keys are unchanged.
  - **Prompt** (`SYSTEM_PROMPT`): 300-480 characters (aim ~400) only from those facts; fibre percentages only
    exactly as given; temperatures in words; no measurements, sizes or the model's height; no construction
    details the specs don't mention. It says the few-shot examples' descriptions are shorter than required
    ("match the tone and sentence structure", no longer "length"). `max_tokens` 1500. **Colour, by brand**
    (`system_prompt_for`): the M&S prompt says "Do not name the colour: one M&S description is used for every
    colour of the article" (`MS_COLOUR_RULE`): an M&S translation is stored per article code and reused for
    every colour page of that T-code, and two new colour pages of one T-code can be built in the same run, so a
    named colour would be wrong on the other colour's offers; the H&M prompt asks to name the colour ("Renk")
    in Russian (`HM_COLOUR_RULE`), since one 10-digit H&M article is one colour.
  - **Check**: `_validate_translation(entry, is_underwear, source_text=None)` keeps every old check and adds
    `content_text.validate(description, source_text=<the specs text the model was given>)` (lazy import:
    content_text imports `MODEL` from auto_translate): 300-480 characters, Cyrillic only, no measurements /
    sizes / model height, and no percentage the specs don't give (no specs: none at all). One retry with the
    error and how far the length is off; if both answers are only too long, the description is cut back to
    its whole leading sentences (`content_text.trim_to_sentences`, nothing added, the whole entry checked
    again). Otherwise the product is skipped ("translation: ...", never guessed), as before.
  - **Report / history** (additive): `new_descriptions` = `{generated, min_chars, max_chars}` over the
    translations generated in the run (`note_new_description()`, never raises), only when at least one was;
    log line "New descriptions (task #398): N generated, a-b characters". The Done line, the Telegram text and
    the exit codes are unchanged. `content_text` and `content_facts` are in `PRELOAD`.
  - **Health check**: `content-descriptions` part (c) reads it (see Health checks). Live check after the next
    03:00 run that creates offers: its history line has `new_descriptions` with min_chars >= 300 and
    max_chars <= 480.
  - New products' Состав / Уход still follow today's house rules (e.g. 30°C); their descriptions are 300+
    characters, so the content job never rewrites them later.
  - Tests: `tests/test_auto_translate_description.py`, `tests/test_run_new_products_descriptions.py`,
    `tests/test_hm_catalog.py`, `tests/test_health_content_check.py`.
- **Variant aspects on every new upload** (task #223, after the #197 report: offers sharing one
  8292 page must differ in an aspect). H&M (`hm_catalog.build_items`) and M&S
  (`upload_to_ozon.build_ozon_item`) items now also carry colour name **10097** (source colour text
  as written, e.g. "Koyu kırmızı/Puantiyeli", "DARK GREEN MIX") and maker size **9533** (source size
  label, e.g. "36/38", "42 (UK 14REG)"), via `variant_aspects.py` (pure; empty/NaN/>100 chars → not
  set). 8292 stays `HM-<7 digits>` / `mands-<article>`. Both ids are in
  `content_attributes.PROTECTED_ATTR_IDS`. `run_new_products.py` refuses a product whose
  `variant_key` (8292, type, colour id, colour name, RU size, maker size) matches an item already
  built in the same run ("variant clash with an item already built in this run").
- **M&S page identity** (task #342: #343-#346). 2026-12-02..08: about 510 M&S pages had no
  `data-unique-product-id`. The 01:00 stock job read "page is article None" and pushed their ~1,800
  offers as stock 0 ("wrong URL") for 6 days, and the price job counted 516 failed URLs a day.
  Nothing alerted. Now `crawler.extract_ms_article_code()` (used by `extract_product`) takes the code
  from `data-unique-product-id` (as before), then the inline `productBaseCode`, then the
  `product-info__brand` span text after the last "|". A fallback code must look like an M&S T-code
  (`T\d{5,9}[A-Z]{0,2}`). `SOPHI_PDP_ITEM_ID` is never used: it carries a colour suffix. Rows carry
  `ms_article_code_source`. **Unverifiable**: the page reads fine but lacks the identifier the offer
  needs (the article code for a T-coded offer, `parent_sku` for a legacy numeric-SKU offer;
  `page_identity_missing`). Such a page is re-fetched once after 3 s, at most 100 re-fetches per run
  in each job. If it still has no identifier, nothing is pushed for its offers: they keep their Ozon
  stock. `refresh_live_stock.py` counts them in the history key `unverifiable_left_unchanged`,
  appends one line per page to `stock_refresh_unverifiable.jsonl` and lists them in
  `unverifiable_offer_ids.txt` (rewritten every run). `refresh_prices.py` records no price for them
  and counts the page in `urls_unverifiable` (not in `urls_failed`). A page whose code belongs to a
  DIFFERENT product is still "wrong URL" → stock 0, as before. The `ms-identity` health check
  alarms above 50.
- **M&S colour check** (owner 2026-12-22, `refresh_live_stock.COLOUR_CHECK`, ON). 4 Ozon orders that day were
  for M&S colours sold out on the site: a colour page's size buttons fill a size that colour lacks with ANOTHER
  colour's variant and stock (the BLUE MIX 5-pack page: size 42 = the BLACK pack, stock 31), and products.csv gave
  every colour of a T-code one page (771 pages carried several colours' offers). Now:
  - **Page per colour**: `load_pipeline_url_map` gives an `MS-<T-code>-<COLOUR>-<size>` offer the page of its own
    T-code AND colour (`colour_key`, Turkish letters folded), else the code's first page (4,905 pages, was ~4,200).
  - **Data view**: every page is also read as `<page>?format=json` (`fetch_page_colours`, M&S's Akinon shop;
    redirects followed by hand, since a 302 drops `format=json`): the page's own colour, every size option's
    variant SKU + colour, every colour's page.
  - `apply_colour_check`: a size whose variant is another colour counts **0** (`COLOUR_ZEROED`); an offer whose
    colour token is exactly one OTHER colour of the product is read on that colour's page (`COLOUR_MOVED`, main()'s
    page queue); a token matching several colours, or a page whose data view can't be read, pushes **nothing** for
    those offers (`COLOUR_SKIPPED`, they keep their Ozon stock; never zeroed blindly). A token that names no colour
    of the product (old Turkish tokens such as MAVI for "BLUE MIX") trusts the URL mapping, as before.
  - Log line `Colour check (owner 2026-12-22): N offer(s) at 0 because their size is only shown in another colour,
    M read on their own colour's page, K not pushed ...`; history key `colour_check` {on, zeroed, moved,
    not_pushed} (additive). The 08:30 `push_new_products_stock.py` uses `build_stock_updates_for_url` with the
    check (no page queue: an offer of another colour is not pushed there).
  - `python refresh_live_stock.py --compare`: the whole run with the check, pushes nothing, writes
    `stock_colour_compare.json` against `ms_stock_last_run.json`. 2026-12-22 (09:56-13:39, 5,280 pages, about 40
    min longer than before): same 18,644, to 0 850, lower 199, higher 1,071, new 304; by colour 515 to 0 (size only
    in another colour), 425 changed on their own colour page; 0 not pushed. The 940 colour changes were pushed by
    hand that day (`colour_fix_push_2026-12-22.json`).
  - Undo: `COLOUR_CHECK = False` (exactly the old behaviour). Known gap: an offer whose colour M&S removed while
    its token matches no colour name is still read on a sister colour's page (as before the check).
  - Check `ms-stock-colour` (`health_ms_colour_check.py`). Tests: `tests/test_stock_colour_check.py`,
    `tests/test_health_ms_colour_check.py`.
- **M&S stock read budget** (task #471, health check `job-ms-stock` 2026-12-24: 0x41306). On a slow-network night
  (12-24 about 00:30-08:00, M&S / H&M / Oysho all slow) `refresh_live_stock.py` read 20-100 pages an hour, ran 10+ h
  and Task Scheduler stopped `OzonSales_DailyStockUpdate` at its PT5H limit before the push (python kept running; a
  normal night is already ~4h10 for ~5,300 pages read twice for the colour check). Now `main()` stops reading new
  pages `MAX_READ_MINUTES` (255) after its own start (`_now_s()`, monotonic), then pushes, writes the history line,
  `ms_stock_last_run.json` and the products list as usual. Offers of pages not read get NO update (never zeroed, like
  unverifiable ones). Log `Time limit: stopped reading after 255 min (MAX_READ_MINUTES), K page(s) not read (M offer(s)
  keep their Ozon stock) - read first next run.` (at the stop and again before the unchanged `Done.` line). The URLs
  not read (colour-move entries included) go to gitignored `ms_stock_unread_pages.json` (`{version 1, date,
  run_started_at, pages [...]}`, atomic; an empty list after a full run); the next run moves those still in its page
  map to the front in their saved order (`N page(s) not read in the last run (<date>) - reading them first.`; a
  missing, corrupt or over 3 days old file is ignored). `ms_stock_last_run.json` marks such a page `{warning "not
  read: time limit", read_failed false, not_read true}` and `product_register.import_ms_checks` skips it (the row keeps
  its last check). History keys (additive): `pages_not_read_time_limit`, `read_minutes`, `read_limit_minutes` (null =
  no limit), `pages_read_carried_over`; `pages_checked` is now the pages actually read (= all on a full run).
  `--max-read-minutes N` for a manual run (0 = no limit); `--compare` has no limit unless given. The task's PT5H is
  unchanged. Check `ms-stock-coverage` (`health_ms_stock_coverage_check.py`: over 20% of the pages not read is a
  problem, fewer a note). Tests: `tests/test_ms_stock_time_limit.py`; conftest points `UNREAD_PAGES_FILE` at tmp.
  Task #472 (health check `log-ms-stock` the same morning: no `Done. N updated` line) adds on top, all additive:
  history keys `read_stopped` (bool), `pages_not_read` (= `pages_not_read_time_limit`), `pages_planned` (pages
  queued, colour moves included) and `read_budget_s` (null = no limit); `ms_stock_last_run.json` keys
  `pages_not_read` (URLs, queue order) and `offers_not_read` ({url: offers}). `ms-stock-coverage` also fails when the
  last line is dated before yesterday (no run) or the last two runs both stopped at the limit; a line from before
  the read limit is a note (`--date`, `--history`). `log-ms-stock` is unchanged: a cut-short run ends with `Done.`
  and exit 0. Tests: `tests/test_stock_read_budget.py`.
- **A job cut off by a restart or sign-out is not re-run** (owner 2026-12-15; the resumer of tasks #351/#353
  was removed). Its log has no end line and its `log-*` check fails that day; the next scheduled run picks up.
  `task_status` still shows last result 0x40010004 as "Stopped by a restart or sign-out".

## Local product list (`site_products.py`, `site_categories.py`, owner 2026-12-15)

Owner: "map everything in the urls", the category list as one table in New Product Adding with priority urgent /
medium / never, and "make a list of products and keep local so daily job doesnt look for what to add".
- **Sources** (listing pages only): M&S `tum-urunler/` and H&M `SOURCES_HM` = women view-all, men view-all, women /
  men `aksesuar/hepsini-incele`, women / men `spor/hepsini-incele` (2026-12-15: 7,399 M&S and 12,983 H&M
  products, ~25 min, H&M not blocked). Ozon read-only: offer ids ALL + ARCHIVED, `/v3/product/info/list` for
  live / live-in-stock per brand x type_id.
- **Categories** (`site_categories.classify`): a product the upload's cascade knows (`daily_plan.CATEGORY_LABELS`)
  keeps that label; Kids (`KIDS_RE`: çocuk, bebek, yaş, ...) and Men (H&M products only on `/erkek/` pages) are their
  own departments; every other kind gets a category / Ozon category from `RULES` (first match, Turkish + English
  words; "(to confirm)" = no Ozon type looked up yet). Only **supported** = Women + a job label can be added by the
  03:00 job; everything else is shown so the owner can prioritise what to build next. Kids products are no longer
  candidates (before, "Çocuk T-shirt" counted as a women's T-Shirt).
- **H&M men** (owner 2026-12-15): an H&M men's product with a job label gets label `Men <label>`, key `H&M/Men <label>`
  (old `Men/H&M/<cat>` keys are migrated), default **never**; set to urgent/medium and the 03:00 job builds it from the
  men view-all page with gender 22880 and a men's translation prompt. Sizes: the same table as women (the human-added
  men's offers on Ozon use M = 46), plain numbers under 44 (waist sizes) skipped. Tests: `tests/test_hm_men.py`.
- **More clothing types** (owner 2026-12-15: "all categories priority editable and planned numbers active").
  `ozon_mapping.EXTRA_TYPES` (label -> description category, type): Shirt, Polo, Shorts, Jeans, Leggings, Blazer,
  Cardigan, Coat, Parka, Windbreaker, Down Jacket, Waistcoat, Dungarees, Jumpsuit, Hoodie, Sweatshirt, Clothing Set,
  Nightgown, Bathrobe, Underskirt, Poncho, Pareo, Bodysuit, Swimwear, Swim Shorts, Bra, Tights. Read from Ozon that
  day: each requires only gender / colour / brand / RU size / type (8229 value id = the type_id), like the first 13.
  `resolve_category_and_type()` asks `site_categories.rule_type(name)` (first `RULES` match, adult clothing only)
  when its keyword cascade finds nothing, so the M&S build, the H&M build, the labels (`daily_plan.CATEGORY_LABELS`),
  `TYPE_DIMS` and the translation hint ("other clothing (Shirt)") all follow. Tights are no longer skipped
  (Pantyhose); a sweatshirt is no longer a T-Shirt ("sweat-shirt_" held "t-shirt"). A new label starts at **never**
  (`product_rules.default_level`); saved rows move to the job key (`Women/M&S/Shirt` -> `M&S/Shirt`,
  `OLD_CATEGORY_NAMES`). Sizes: H&M bra cup sizes ("75B") and M&S "75 (UK 34B)" -> the Bra type's own list
  (`load_size_dict_for`, `map_bra_size_to_ozon`; cups A-DD only, UK E and above skipped, offer_id token "75B");
  ONESIZE -> universal for Poncho / Pareo; men's jeans waist sizes ("30/32") stay skipped. Kids are also told by
  the M&S page address (`KIDS_URL_RE`: 904 more products than by name), `ev-` / `kozmetik-` addresses are Home /
  Beauty. **Not yet addable** (table rows grey, Planned "not yet"): Kids, Shoes (RU shoe size 4298),
  Accessories, Home (brand attribute 85), Beauty (Ozon requires country, shelf life, composition), Pets,
  Shapewear, Thermal, Lingerie accessory. M&S men's products still sit in the M&S rows (gender from the URL).
  `python site_products.py --recount`: table and candidates again from the saved list (Ozon ids only).
- **Files** (gitignored): `site_products.json` `{version, built_at, finished_at, sources {url: {pages_read,
  total_pages, products, complete, stopped}}, ozon, table [rows], products [one per product]}`,
  `site_products_hm_pages.json` (women view-all pages as read, for the job's `CachedListing`), and the same
  `new_products_listing.json` entry the job's own scan wrote (`via` "site_products.py"), so the app's plan
  preview and `new-products-all-products` work unchanged. A brand that can't be read keeps its last products.
- **Table row**: department, category, brand, Ozon category, products, offers (all sizes), offers_in_stock, live,
  live_in_stock (Ozon numbers on the Women row of that type_id, the job's own category first; an Ozon type with
  live offers but no site product gets an "on Ozon only" row), url (the listing page most of its products came
  from), examples, key. Order: Women, Men, Kids, Shoes, Accessories, Beauty, Home, Pets, then offers in stock.
- **Priorities**: key `<brand>/<label>` for supported rows (unchanged), `<department>/<brand>/<category>` for the
  others (`site_categories.row_key`); `product_rules.default_level(key)` = medium / never, `save_rules` keeps every
  value that differs from its key's default, `priority_of_key`. Only supported rows reach `build_plan`.
- **The 03:00 job**: `scan_listings()` first checks `site_products.listing_is_fresh()` (built < 30 h ago, M&S and
  H&M women view-all complete): then no site is read to find products (log "Products from the local product
  list ..."), `_HM_PAGES` = the saved pages, report `listing` from `new_products_listing.json` plus
  `listing_source`. Otherwise (missing, old, incomplete, error) the old scan runs (now also without kids). The
  picked products' own pages are still read (today's price, stock, details).
- **App** (New Product Adding): the category table is `CATEGORY_TABLE_COLUMNS` (the owner's Excel headings + Priority
  + Planned), full width with both scrollbars, the planned products under it; rows from `category_table_rows()`
  (the saved table plus any missing supported row), fixed order (a priority change doesn't move rows), the URL
  opens the listing page, unsupported rows dimmed with Planned "n/a". Loaded on the worker thread with the
  candidates; rows not drawn keep their saved priority.
- **Tab texts** (owner 2026-12-15): top right "Next run: Wed 16 Dec 03:00 · in 9 h 13 min" (Task Scheduler's own
  next run through `task_status`, else the next 03:00; `next_run_at` / `next_run_label`, re-drawn every minute; a
  disabled task says so in red), "Planned: N offers from M products", then Ozon's daily limit with what is left
  today and `last_run_text(new_products_status.json)`. The lower title is "Planned for the next run: N offers · M
  products (H&M a · M&S b)" (`planned_totals_text`). The Planned column shows every plan category (men's too), 0
  for a switched-on row that gets nothing that day, "not yet" for rows the job can't build.
- **The tab plans from the product database** (task #440, epic #435 phase 5; view only: no Ozon call, no site
  request, no database write; **`run_new_products.py` is unchanged: the 00:10 job still plans from the site list
  until phase 6**, so tonight's real result can differ from the tab's Tonight numbers).
  - **Feed**: `product_db.plan_rows(db)` (read-only `open_readonly`, the only code that knows the schema): every
    product with status ready / needs_details / needs_mapping as `{brand, label, key "<brand>/<label>", status,
    offers, cost_try, name, url, article, product_key}` in the database's order. `offers` of a ready product = its
    in-stock sizes the build maps (`size_map_detail.mapped`); cost = the page's current price (the lower of price /
    sale price in `product_details`), else the list's.
  - **One freshness rule**: `product_db.usable_for_plan(db, now)` -> `(ok, reason, info {last_sync,
    ready_products, ready_offers})`: False when the file is missing, unreadable / locked, has no sync time, the
    last sync is older than `PLAN_MAX_AGE_HOURS` (30; exactly 30 h passes) or no product is ready with an offer.
    Phase 6's job must call the same function. `load_plan(db, now)` = both from one read (`{ok, reason, info,
    rows}`), what the tab's worker thread calls.
  - **Plan** (`product_rules`, pure, never raise; `db` = the cached rows, or a path): `db_candidates(db, rules)` ->
    `{candidates (build_plan-shaped, ready products with offers), by_key {key: ready_products, ready_offers,
    usable_products, usable_offers (inside the price limits), needs_details, needs_mapping}, totals}`;
    `db_plan(db, rules, daily=None, keys=None)` = `build_plan` over them (same urgent-first / medium-share /
    never rules, `hm_daily_offers`, price limits) plus `by_key[key]` `level, tonight, tonight_products, reserve,
    reserve_products, wanted, short`, `reserve_total`, `reserve_target` (`daily_plan.reserve_for`, 100%),
    `reserve_products`, `totals`, `daily`, `source "db"`, `error`. **Reserve**: whole ready products the plan did
    not pick, inside the price limits, never from a never row: first each planned category's next products up to
    its own tonight number, then the switched-on categories' next products (urgent first) up to the target; not
    counted against the H&M limit. **short** (the category runs out): `wanted` = the row's share if no medium
    category could run out (urgent rows at their real ready offers, H&M limit applied); short = switched on and
    wanted above its usable ready offers, or urgent with nothing ready. `db_plan_problems(plan, rules)` names a
    plan that breaks its rules (the health check uses it).
  - **Columns** (the one `cat_tree`; `CATEGORY_DB_KEYS` = `product_rules.DB_COLUMNS`, after Priority): Ready in
    DB ("312 / 1,240" = products / offers, before the price limits), Tonight (the old `planned` key; "120 of 250
    ⚠" on a short row), Reserve, Waiting for details, Waiting for mapping; cells from `db_cell_text(stats, col,
    supported, level)`; a row the job can't build keeps "not yet", a never row shows ready / waiting only. A short
    row has the Treeview tag `short` (warning colour). The columns sort numerically (`filter_sort_category_rows(...,
    stats=)`).
  - **Summary**: "Planned: N offers from M products · + R reserve (100%)" with the reserve really found
    (`planned_summary_text(..., reserve=)`), then "Ready in the database: X products (Y offers) · waiting for
    details A · waiting for mapping B" and "database as of <last sync>" (`db_ready_text`, `db_asof_text`); the
    lower list shows the picked database products, its title the database reserve.
  - **Fallback**: database not usable (or `db_plan` fails) -> the site-list plan exactly as before (`build_plan`
    over `load_candidates`; the new columns empty) and the note "Plan from the site list (product database not
    ready) (<reason>)" in the warning colour (`PLAN_FALLBACK_NOTE`, `plan_fallback_text`).
  - **Speed**: the rows are read once per load (worker thread, with the other tab data, every 15 min); a priority
    change re-plans from the cached rows (`_plan_for`: no file opened on the Tk thread; 15,000 rows well under a
    second) and still saves through `product_rules.save_rules`.
  - Check `new-products-db-plan`. Tests: `tests/test_db_plan.py`.
- **'i' icons, reserve, max sale price in USD** (task #429, owner 2026-12-18). The long explanations are behind
  small clickable 'ⓘ' labels (`_WidgetHelpers.info_icon(parent, text)`: hand cursor, accent colour, a popup under
  it, closed by a second click, a click on it or Escape; UI thread only; `set_info_text` changes it): the
  `CATEGORY_LEGEND` next to "Categories", the footnote (`NEW_PRODUCTS_FOOTNOTE`, "How the list is used ⓘ"), the
  field hints (`RULES_FIELD_HINTS`), the reserve explanation (`RESERVE_INFO`) and the Ozon-limit sentence
  (`OZON_LIMIT_INFO`). Visible: the short Ozon limit ("Ozon limit 2,000 new offers a day · 1,500 left today",
  `ozon_limit_text`), the last run line and `self.msg` (errors / Saved). The planned line shows the reserve
  ("Planned: 2,000 offers from N products · + 2,000 reserve (100%)", `planned_summary_text`, from
  `daily_plan.reserve_for(offers per day)` / `RESERVE_TEXT`) and the lower title adds "· reserve +N"
  (`planned_title_text`). The max price field is **Max sale price ($)**: rule key `max_sale_usd` (same sale-price
  scale as the min: cost x `TRY_TO_USD` 0.083, offline); `price_block` gives "sale price above max" when
  `sale_usd(cost)` > it (was "cost above max" on `max_cost_try`). `load_rules` migrates a file with only
  `max_cost_try` (8000 TL -> $664.0, `DEFAULT_MAX_SALE_USD`); `validate` wants a number >= 0, not below the min
  (0 = no limit); `save_rules` writes `max_sale_usd` and still `max_cost_try` = round(max_sale_usd / 0.083) for
  older readers; `max_sale_limit(rules)` also reads an old in-memory `max_cost_try`. The job's "Rules: ..." log
  line prints "max sale $664.0".
- **Table speed** (owner 2026-12-15: "there are some performance issues"): the category table is ONE `ttk.Treeview`
  (`cat_tree`, style `Cat.Treeview`), not a grid of ~3,500 widgets (tab build 1.1 s -> 0.1 s, data load 20 s -> 0.2 s,
  filter / search / sort 5-9 s -> under 50 ms). Priority: click the row's Priority cell (or right-click, or keys U / M /
  N) -> urgent / medium / never; with several rows selected (Ctrl / Shift) the choice applies to all of them
  (`_set_level`). State: `self.levels` {key: level}, `self.cat_rows`; filters detach / re-attach rows
  (`_regrid_categories`), nothing is rebuilt. Never go back to one widget per cell.
- **CLI**: `python site_products.py` (the job), `--table` (table again from the saved products, no site / Ozon
  call, after a `RULES` change), `--excel PATH` (the table as .xlsx with the priorities, clickable URLs).
- **Always saves what it read** (task #474; 2026-12-24 H&M view-all pages 118/125/127 hung 8-14 min each, the
  parent killed the step at its 60 min timeout and nothing was saved, M&S included, so `new-products-all-products`
  failed with both brands 35 h old): the M&S entry of `new_products_listing.json` is saved as soon as M&S is read
  ("M&S listing saved (new_products_listing.json)"); `read_hm(deadline=)` reads no H&M listing page once the build is
  `--max-minutes` old (`SITE_LIST_MAX_MINUTES` 70, 0 = no limit): the current and later sources get stopped "time
  limit (70 min)" ("  H&M: stopping the listing read, ..."), complete false (nothing marked gone), and the build still
  writes every file, syncs the database and prints its Done line; a listing page that fails with a stuck tab (status
  0, AbortError, not a block) gets one `fresh_session()` and one retry, at most `HM_STUCK_RETRIES` (5) a run. A cut
  H&M read still fails the check that day, with "only partly (stopped: time limit)" instead of a stale date.
- **Task**: none since 2026-12-16 (`OzonSales_ProductList`, 00:15, was deleted): the 00:10 new products job builds the list as its first step. Manual: `run_product_list.bat` / `python site_products.py`; `install_product_list_task.py` would register the old task again (not wanted). Was: daily 00:15 (hidden, PT2H, IgnoreNew, start when available), `python
  install_product_list_task.py` (`--dry-run`); undo `schtasks /delete /tn OzonSales_ProductList /f`. A missing list only means the 03:00 job reads the sites itself. Checks `job-product-list`, `log-product-list`, `new-products-all-products`.
- **Product database** (task #436): `build()` ends by syncing `product_db.sqlite` from the list it just saved (only
  the brands it read in that run), and `recount()` does the same without touching last_seen / gone. One log line,
  `Product database: ...` or `WARNING: product database not updated: ...`; the Done line and exit code never change.
  `--table` does not sync. See "Product database" below.
- Tests: `tests/test_site_products.py`.

## Product database (`product_db.py`, task #436)

Epic #435, phase 1 (owner 2026-12-20: "i need sth bigger to solve this product adding shortage everyday"; the 00:10
run made 1,202 of 2,000). Goal of the epic: stop discovering and reading products inside the night window; keep every
product of both sites in a local database, read details slowly over days, map them, and let the nightly job only
pick ready products. **This phase builds the database only: no job reads from it yet.**
- **File** `product_db.sqlite` (gitignored, repo root; `product_db.DB_PATH` overrides it, conftest points it at a
  tmp file). SQLite in WAL mode with a 30 s busy timeout, so a reader (the app) never blocks a job. Its
  `-wal` / `-shm` files sit next to it: copy all three, or a copy made while a job writes can be stale.
  `product_db.py` is stdlib only (no site, Ozon, pandas, playwright or Tk import; `ozon_mapping` is imported lazily
  for the description category id). It never calls a site or Ozon. Public helpers never raise.
- **Feed**: `site_products.json` (the local product list). No second listing read.
- **Row unit**: one row per entry of the list, primary key (`brand`, `product_key`).
  - H&M: the 10-digit article (one colour). `product_key` = `code` = the article.
  - M&S: one colour page. The list has one entry per page with its own page SKU, and several pages share one T-code
    (2026-12-20: 9,645 pages, 7,038 T-codes), so `product_key` = the page SKU (else the url) and `code` = the T-code.
    An M&S entry whose article is not a T-code (`T\d{5,9}[A-Z]{0,2}`; 8 on 12-20, e.g. "013") gets `code` = its
    page SKU, else its url. `code` is indexed: group by it for one row per T-code.
- **Columns**: brand, product_key, code, sku, url, name, department, category, label, ozon_type, ozon_category_id
  (from `ozon_mapping.TYPE_CATEGORY` by type id; empty when it is not a type the job builds, never guessed),
  ozon_type_id, supported, on_ozon, price_try, sizes, offers_in_stock, source, first_seen, last_seen, gone_at,
  status, status_reason, details_read_at, category_map_status / size_map_status and (schema 3, task #439)
  colour_map_status, category_map_detail, size_map_detail, colour_map_detail, price_block, mapped_at (see "Map
  status"), updated_at (changes only when the row changed). Table `meta`: `last_sync_at`, `source_built_at`,
  `last_sync_result` (JSON per brand: rows, on_site, new, gone, reopened, changed, complete, by_status, plus notes),
  `counts` (JSON brand x status).
- **Schema versions**: table `schema_version` and `product_db.MIGRATIONS` = `[(1, [sql...]), (2, [...])]`
  (2 = task #438's `product_details` table, 3 = task #439's map columns, 4 = task #442's `product_events` table and
  `reread_requested_at`); `migrate()` applies
  every migration above the stored version in one transaction. A later task appends `(4, [...])`. A database with
  a higher version than the code knows is refused and left alone.
- **Status**, exactly one of `STATUSES`, from the pure `compute_status(row, now)`, first match:
  `on_ozon` (the list's on_ozon flag, per colour since 2026-12-22, see "On Ozon per colour": this product's own
  colour is live or archived on Ozon, or can't be told apart from a listed colour; it wins even when the
  product left the site), `gone` (gone_at set), `not_supported` (not `supported` in site_categories terms: Kids,
  Shoes, Accessories, Home, Beauty, ...; reason "<department> product" / "not a category the job adds"),
  `needs_details` (details never read or older than `DETAILS_MAX_AGE_DAYS` 14), `needs_mapping`, `ready`.
  **ready** (task #439, `mapping_gaps(row)`) = details fresh, category "ok", colour "ok", size "ok" or
  "partial" (at least one in-stock size maps: the product is added with those sizes), and `price_block` empty
  (the owner's min / max sale price, `product_rules.price_block`, stored by the remap so compute_status stays
  pure). Otherwise needs_mapping, and status_reason names each part: "category to confirm (...)", 'colour: "X"
  not mapped', "size: none of 5 in-stock size(s) mapped (30 (UK 3029), ...)", "size: no size in stock", "price:
  sale price above max", or "mapping not worked out yet".
- **Map status** (task #439, epic #435 phase 4, `product_mapping.py`; no site or Ozon request). For every product
  with stored details, worked out with the build's OWN functions so the database and the build can't drift (a
  test builds a product both ways):
  - `category_map_status` ok / check / not_supported: M&S `ozon_mapping.resolve_category_and_type(name,
    is_multi_pack)`, H&M `hm_catalog.classify(title)`; no type in a department the job adds = check; Kids, Shoes,
    Accessories, ... = not_supported.
  - `size_map_status` ok (every in-stock size maps) / partial (some) / check (none, or no size in stock): M&S
    `upload_to_ozon.map_row_size` on the stored crawler rows (`raw_json`), H&M `hm_catalog.ru_size` as
    `summarize_hit` calls it (an H&M product without saved listing stock is judged over all its sizes).
    `size_map_detail` (JSON) = `{mapped, unmapped, in_stock, stock_known, ru {label: the Russian size the build
    gives today}, ru_rules {label: the size by the approved rules, through ru_size_rules.new_item_sizes},
    note}`; `ru` becomes the rules' size once `ru_size_rules.NEW_PRODUCTS_LIVE` is True.
  - `colour_map_status` ok / check (`map_color_to_ozon` / `hm_color`), `colour_map_detail` = the colour text.
  - **When**: after every detail read (`product_details_reader.store_ok` -> `mapping_of`), at the end of every
    sync (`sync_from_site_products`, result key `mapping`), and `python product_db.py --remap [--dry-run]` (one
    transaction, a second run changes no row; meta `mapping` = the last remap, with `dictionaries` true /
    false). Last line `Product mapping: M&S ready a, needs_mapping b; H&M ready c, needs_mapping d; saved
    product_db.sqlite`.
  - **Category status without details** (`product_mapping.category_of`): the type is an offline keyword
    cascade on the name, so every sync / remap also sets `category_map_status` (+ detail) of EVERY product that
    is not on Ozon and not gone, from its list name, with no stored details and no dictionary cache (supported
    -> ok / check, a department the job does not add -> not_supported; result keys `category_rows`,
    `category_changed` per brand). A product with details gets it from the page's name as before. Size and
    colour status still need stored details and the dictionaries. So the worklist's category groups and the
    tab's "category mapped" bar carry real numbers from the first sync. Status rules are unchanged (no details
    -> needs_details); a product with details but no size / colour status yet says "mapping not worked out yet".
    About 15,000 rows, well under a second per sync (the whole 22,000-row demo build takes 11 s).
  - **Dictionaries offline**: `ozon_mapping` saves the size / colour / per-type size dictionaries a job loads to
    gitignored `ozon_dictionaries.json` (`use_cached_dictionaries()`, `offline_dictionaries()`: no loader calls
    Ozon inside it). **No manual step**: the 00:10 new products job writes the file the first time its build
    maps a size or a colour (a test runs the build's `map_row_size` over a fake Ozon read). Without the file a
    sync still succeeds and sets the category status; sizes and colours wait, one line `Sizes and colours not
    mapped: Ozon dictionaries not cached yet (ozon_dictionaries.json, written by the 00:10 new products job;
    ...); category status of N product(s) worked out` (`python product_db.py --remap` then exits 1), and
    products read meanwhile say "mapping not worked out yet". `python product_mapping.py --cache-dictionaries
    [--out FILE]` reads them by hand (read-only). A bra is "check" ("Ozon's bra size list not cached yet")
    until the Bra list is on file.
    Tests (task #465): conftest resets ozon_mapping's in-process dictionary caches for every test (besides
    redirecting `DICT_CACHE_FILE`), and `oysho_rules.tab_data` reads the code folder's dictionaries through
    `ozon_mapping.DICT_CACHE_FILE` (`dictionaries_file`), so the live file never leaks into a test.
  - **Worklist** `product_mapping.mapping_worklist(db)` (pure, [] on any problem; `worklist_cells(row)` = the
    Treeview cells Brand | Kind | Group | Products | Labels | Examples) and `python product_db.py --worklist`:
    unmapped size labels grouped by pattern (`size_group`: petite, leg length, men's waist+leg, length in
    inches, age sizes, bra cups, XXXL letters, men's collar sizes, men's waist sizes, shoe sizes, one size,
    other with the raw labels), unmapped
    colours and categories, per brand, most products first, each with its top labels and 3 examples.
    Men's waist+leg is ONE group for "30 (UK 3029)", the inch-tail form "34 (UK 3431) - 31 in" (the tail = the
    code's last two digits) and the form without a leading number (" (UK 3231)", waist 26-56 and leg 27-37);
    "36 (UK 819) - 19 in" (a 3-digit code) stays "length in inches". "15 (UK 15)" / "16.5 (UK 16.5)" (leading
    number = the UK value, 14-20) is "men's collar sizes (shirts)", and "38 (UK 38REG)" / "48 (UK 32REG)" (UK
    value 26-56 = the waist, leading number the same or + 16) is "men's waist sizes"; neither carries the owner
    note (the owner's answer covered waist+leg, kids, shoes, accessories). Grouping only: no mapper changed.
    `mapping_progress(db)` = per brand with_details / category_ok / size_ok (ok + partial) / colour_ok / ready.
  - **Not added yet, owner 2026-12-20 "All four"**: men's waist+leg trousers ("30 (UK 3029)"), kids, shoes and
    accessories are approved as the next things to add (follow-up tasks of epic #435). Here they stay check /
    not_supported and show in the worklist with their counts and the note "approved by the owner 2026-12-20 -
    to be added next".
  - **Product DB tab**: the Category map / Size map / Colour map columns, the "sizes mapped" bar (ok + partial)
    and the "Mapping worklist" view read these columns (see "Product DB tab" below).
  - **First days on this PC** (nothing here writes to Ozon; no owner step: task #438's task registers itself
    through the H&M rolling job's `ensure_scheduled_tasks.py` within about 30 min of the merge): the first 00:10 job after the merge builds the database in its product
    list step (category status and the worklist's category groups at once: 2026-12-20, live list: M&S Kids
    1,483, Accessories 217, Shoes 83; H&M Accessories 640, Shoes 307, Kids 11) and writes the dictionary cache
    when it builds its first product; from then every detail read and every sync maps sizes and colours, so
    "sizes mapped" and "ready to push" rise as the details task reads pages. No `--remap` or
    `--cache-dictionaries` by hand is needed.
  - **Offline proof database** (dev tool, never scheduled): `python product_mapping.py --demo-db PATH [--repo
    LIVE_FOLDER] [--dictionaries FILE] [--old-mappers]` builds a throwaway database at PATH from the folder's
    `site_products.json` (the normal sync) and stores the crawler rows of its `products.csv` as the details of
    the M&S products that wait for details (matched by page SKU or url, identity-checked and stored with the
    reader's own `ms_identity` / `ms_details` / `store_ok`, `stock_source` "products.csv"); H&M gets no
    details (no offline source). No site or Ozon request; it writes only PATH and refuses (exit 2) the live
    database of the folder or of the code folder and any existing file inside them. Dictionaries: the folder's
    `ozon_dictionaries.json`, else `--dictionaries`; none -> the no-dictionaries line, exit 1. It prints the
    worklist, the `Product mapping: ...` line and `Demo database: M&S N products with details, ready R,
    needs_mapping M`. `--old-mappers` = fit sizes map to nothing, as before the task (the BEFORE numbers).
    `python product_db.py --remap | --worklist | --summary --db PATH` and `python health_product_db_check.py
    --db PATH` then work on it.
  - **Now added, shown last**: the worklist ends with `KIND_ADDED` ("size (now added)") groups, "petite (PET)"
    and "leg length (...)", counting the products that have such a size in stock and mapped (note `ADDED_NOTE`).
    They are done, not work. A petite / leg-length label that still does not map (a men's "34 (UK 34LNG) -
    Long": UK 34 is outside the chart) stays in the plain "size" group of the same name.
  - 2026-12-20: the live folder had no product_db.sqlite and no stored details yet (the reader's task was not
    registered), so the live database's ready count is 0 before and after. Measured instead with `--demo-db`
    on the live product list and products.csv: 422 M&S products that wait for details have a page there that
    passes the identity check (stand-in dictionaries from local files: the 196 colours of
    colors_dictionary.txt, Russian sizes 38-62 and "universal", so men's sizes above 62 count as unmapped;
    default price rules): **ready M&S 314 before (`--old-mappers`) -> 323 after** (needs_mapping 108 -> 99;
    sizes ok 313, partial 16), a second `--remap` changed no row, and `health_product_db_check.py --db` ended
    `Product database OK` with M&S category mapped 99%, sizes mapped 78%, ready to push 323 of 1,832. The gain
    is small there because the products already crawled and not on Ozon are mostly men's trousers (waist+leg 51
    products, men's waist sizes 24, men's leg lengths outside the chart 24); 69 products have a leg-length and
    8 a petite size in stock that maps now. The wider products.csv numbers are under "Size handling". The real
    numbers come once the reader has read pages.
- **Sync** `sync_from_site_products(doc, now, path=None, brands=None, mark_seen=True, dry_run=False)` ->
  `(result, error)`, one transaction, idempotent:
  - every entry is upserted; first_seen is kept; last_seen and gone_at use the list's `built_at` (when the sites
    were read), so importing the same list twice changes no row (only `meta.last_sync_at`);
  - **gone**: a product missing from a COMPLETE brand read gets gone_at. Complete = the brand has at least one
    source in the list and every one is `complete` and not `stopped` (H&M: all 6). An incomplete read marks
    nothing gone. Safety guard: a read that would mark more than `GONE_MAX_SHARE` (40%) of a brand gone marks
    none and leaves a note ("M&S: N of M products missing from the list - not marked gone (over 40%)");
  - a gone product seen again in a newer list loses gone_at and keeps first_seen (`reopened`);
  - `brands`: `site_products.build()` passes only the brands it read in that run (a failed brand keeps its old
    products and its old "complete" source entry in the list, which must not refresh or drop anything);
  - `mark_seen=False` (after `--recount`: no site was read): classification, on_ozon and status only;
  - `dry_run` works on an in-memory copy and never creates or changes the file.
- **Log line** (site_products.py, the CLI): `Product database: M&S N products (+a new, -b gone), H&M M products
  (+c, -d); saved product_db.sqlite` (N = rows not gone; `M&S not synced` for a brand left out; `; dry run, nothing
  saved`).
- **CLI**: `python product_db.py` imports the folder's site_products.json (one line per brand, notes, the line
  above); `--dry-run`; `--summary` (last sync and brand x status, no write); `--repo PATH`, `--db PATH`. A missing
  list: `Product database not updated: site_products.json missing or unreadable`, exit 1.
- **Queries** (read-only connection, [] / {} on any problem): `counts()`, `meta()`, `rows(brand, status,
  department, category, code, search, limit, offset, order)`, `due_for_details(brand, now, limit, max_age_days)`
  (supported, not on Ozon, not gone; never read first, then the oldest read).
- 2026-12-20 dry run on the live list: M&S 9,645 rows (on_ozon 5,203, needs_details 1,832, not_supported 2,610),
  H&M 12,330 (on_ozon 1,904, needs_details 9,371, not_supported 1,055).
- **Known limits**: 5 M&S T-codes have colour pages classified differently (supported vs not), so one T-code can
  show two statuses; H&M `supported` includes men's and sport-page products the job only builds from its two
  view-all pages.
- Check `product-db`. Tests: `tests/test_product_db.py`, `tests/test_product_mapping.py`.

### Product DB tab (`planner_ui.ProductDBTab`, task #437)

Epic #435, phase 2: the owner's live view of the database, right after the Products tab. View only: no Ozon call, no
site request, no subprocess, no write to the database; Refresh (the tab's only button) just reads it again.
- **Read-only open**: `product_db.open_readonly(path)` = SQLite URI `?mode=ro` (a write through it fails; never
  `immutable=1`, which would show stale data while jobs write; a missing file is never created -> None). The
  database is WAL, so the read never waits for a job's write transaction (a test holds one open).
  `product_db.load_view(path)` reads it once and closes: `{status ok | missing | unreadable, error, synced_at
  (meta last_sync_at), source_built_at, rows}`; a row carries the table's texts (an empty details / map / price
  value is "—") plus key, url and the raw values the filters use. This snapshot is the `db` of every helper below.
- **'Product DB progress' card**: rows M&S, H&M, Total x six bars (`PROGRESS_BARS`), each a Canvas bar in the
  brand colour (`BRAND_COLORS`, Total in `ACCENT`) with `progress_text(bar)` above it ("5,203 of 7,035 · 73%",
  "9,645 · 100%", "—" when there is nothing to count; under 1% reads "<1%", never rounds up to 100%). The 18
  canvases are made once and only re-drawn. `progress_summary(db)` -> `{brands: {M&S, H&M}, total, gone}`, each
  entry the six bars `{n, of, pct}` plus `gone` and `codes` (distinct codes; an M&S T-code can have several colour
  pages). **Denominators**, with site = rows not gone and supported = site rows with status on_ozon / ready /
  needs_details / needs_mapping (not_supported left out):
  - unique products (was "codes found", renamed by the owner 2026-12-21): n = of = site (the number is the point);
  - details read: on Ozon + status ready or needs_mapping (details read and not older than 14 days), of supported;
  - category mapped: on Ozon + not on Ozon with `category_map_status` "ok", of **site** (owner 2026-12-21: the bar
    read 100% while the table showed not_supported categories; a not-supported category is not mapped, so it counts
    against the bar: 2026-12-21 M&S 73%, H&M 91%);
  - sizes mapped: on Ozon + not on Ozon with `size_map_status` "ok" or "partial" (`SIZE_MAPPED`, task #439: at
    least one in-stock size maps, the product can be added), of supported;
  - ready to push: status ready, of supported not on Ozon (ready + needs_details + needs_mapping);
  - on Ozon: status on_ozon, of site.
  A product already on Ozon counts as done for details and mapping, so a finished database reads 100% on details,
  sizes and ready, and on category once no category is left unsupported. Its Category / Size / Colour map cells
  read "on Ozon" (`ON_OZON_MAP`, owner 2026-12-21; it was a dash) because it was added by the old path and is
  never mapped here; the Map status filter still treats it as empty. Gone products are left out of every bar (the note under the bars,
  `product_db.PROGRESS_NOTE`, names them: "No longer on the site ...: M&S 12"). Until later phases read details
  and map, the three middle bars sit at the on-Ozon share (2026-12-20 live list: M&S 73%, H&M 16%, total 38%) and
  ready to push at 0%.
- **Table**: ONE `ttk.Treeview` (`PRODUCT_DB_TABLE_COLUMNS`: Brand | Code | Name | Category | Status | Category
  map | Size map | Colour map | Price (TRY) | Last details read | Link; Colour map since task #439, a dash on a
  database from before that column), about 22,000 rows. `db_rows(db, filters, search, sort)`
  filters and sorts in memory (about 10 ms; the 22,000-row load about 0.2 s on the worker thread), then `_fill`
  inserts `PRODUCT_DB_INSERT_CHUNK` (2,000) rows per UI tick; a newer filter / load cancels an older fill
  (`_fill_gen`), so the window never freezes or mixes two filters. **Never go back to one widget per cell.**
  Double-click opens the product's source URL. Statuses in plain words (`STATUS_LABELS`: On Ozon, Ready, Needs
  details, Needs mapping, Not supported, Gone); gone products stay in the table (Status = Gone).
- **Filters** (comboboxes from `filter_options(db)`, the current choice kept when still there): Brand, Status,
  Category, Map status (matches any of the three map columns; "empty" = category or size map not filled yet), Search (250 ms after
  the last key; every word must be in code / name / page key, Turkish İ / ı folded), Sort (`DB_SORTS`: Code,
  Name, Status, Price, Last details read). Count line `count_text` "N of M products".
- **Mapping worklist view** (task #439): the **View** box (Product table / Mapping worklist, `PRODUCT_DB_VIEWS`)
  swaps the product table for a second Treeview in the same place (`PRODUCT_DB_WORKLIST_COLUMNS`: Brand | Kind |
  Group | Products | Labels | Examples; a few dozen rows, most products first; double-click opens the group's
  first example). The groups are `product_mapping.mapping_worklist(path)`, read on the same worker thread into
  the snapshot's `worklist`; cells from `worklist_cells`; `product_db_worklist_rows(worklist, brand)` applies the
  Brand filter (the other filters and the search belong to the product table) and
  `product_db_worklist_count(rows)` gives "12 groups · 1,204 products". Same groups as `python product_db.py
  --worklist`. The line under the table explains the view, or says there is nothing to map yet.
- **Header**: `db_asof(db, now)` "database as of 2026-12-20 00:41", in the warning colour with " (older than 26h)"
  past 26 h or without a sync time; no file -> "No product database yet" (header, count line and the line under
  the table, bars "—", no traceback); a broken file -> "product_db.sqlite is unreadable".
- **Loads**: worker thread -> `app.post`, never two at once (`self.busy`); on open and every 15 min
  (`PRODUCT_DB_AUTO_EVERY_MS`) keeping the scroll position and selection.
- `planner_ui` exposes `progress_summary`, `db_rows`, `progress_text`, `db_asof`, and (task #439)
  `mapping_worklist`, `worklist_cells`, `mapping_progress` under the same names. All
  helpers are pure, Tk-free and never raise (None / garbage gives empty results).
- Check `product-db` (its "Product DB tab" part). Tests: `tests/test_product_db_tab.py` (22,000 synthetic rows:
  load + filter under 2 s, each filter / search / sort under 1 s; two Treeviews (table + worklist), one button, no
  widget made outside `__init__`).

## On Ozon per colour (`colour_on_ozon.py`, owner 2026-12-22)

Owner 2026-12-22: "build it ... and add this logic to everywhere that it wont be missed again for any brand".
Until then an M&S colour page counted as "on Ozon" as soon as ANY offer of its T-code was on Ozon
(`ms_listing.on_ozon`: article code or SKU in any offer id), so a colour that was never listed was never offered
for adding. Measured 2026-12-22: at least 532 of the 5,704 M&S pages marked on Ozon had no offer of their colour
(489 in a category the job adds with a size in stock, about 1,500 offers), while the database had 32 ready M&S
products. H&M was never affected: its key is the 10-digit article, which is one colour.
- **The rule** (`colour_on_ozon.RULE_TEXT`): a product page is on Ozon only when ITS OWN COLOUR has an offer
  there, live or archived. A new colour of a product already on Ozon is added like a new product (it lands on the
  same 8292 page as a new colour tile: the offer id carries the colour, `MS-<T-code>-<COLOUR>-<size>`).
- **M&S, `colour_on_ozon.ms_verdict(article, sku, colour, index, tokens)`** -> `(on_ozon, reason)`, first match
  for a page whose T-code is on Ozon: (1) the page SKU is in an offer id -> on Ozon (`SAME_SKU`); (2) an offer of
  the T-code carries the page's colour token (`colour_token()` = `upload_to_ozon.build_sku`'s: upper case, no
  spaces; "BLUEMIX-395" for a sock size also counts) -> on Ozon (`SAME_COLOUR`); (3) the list gave no colour ->
  on Ozon (`NO_COLOUR`), and a code that is not a T-code (T51R16544) -> on Ozon (`NO_TCODE`); (4) the T-code is LIVE under an older offer family (SML-, MAR-, ...) -> on Ozon
  (`OTHER_FAMILY`; the build refuses it too, "already live under another prefix"); (5) every other offer colour of
  the T-code is a KNOWN M&S colour name (another name = another colour) or of a clearly different colour family
  (`color_dedup`: white vs SIYAH) -> **not on Ozon** (`NEW_COLOUR`); (6) otherwise -> on Ozon (`UNCLEAR`).
  Rule 6 keeps the owner's duplicate decision of 2026-09-03 ("not creating duplicate is much more important"): a
  legacy Turkish token (MAVI, BEJ ...) and an English page colour are only told apart when their families are
  clearly different. A page whose T-code is not on Ozon is never affected (`NOT_ON_OZON`). Any problem inside the
  rule gives the old T-code-level answer (`CODE_ONLY`), which the health check reports.
- **Known M&S colour names**: gitignored `ms_colour_names.json` (`load_known` / `save_known`; the product list
  adds each night's names, the file never shrinks; seeded 2026-12-22 from the listing and products.csv). Only a
  name in it is trusted as "an English M&S colour name, so a different one is a different colour".
- **Where it is applied (one function, every path)**:
  - `ms_listing.ozon_tokens(offer_ids, live_ids=None, known=None)` returns the same set as before plus
    `.colours` (`colour_on_ozon.ColourIndex`: the offers' colour segments per T-code, and the prefixes each
    T-code is live under); `ms_listing.on_ozon(card, tokens)` / `ozon_verdict(card, tokens)` answer per colour
    when the card has a `colour` and the tokens carry `.colours`, else at the T-code level (a plain set).
  - **Product list** (`site_products.ms_products` keeps each card's `colour`; `ms_candidates(products, all_ids,
    live_ids, repo, log)` sets `on_ozon` + `ozon_colour` (the reason) per product, saves the colour names, logs
    `M&S colours: N new colour(s) of products already on Ozon count as not on Ozon; K page(s) kept on Ozon
    without their colour found there (...)`; the list's `ozon.colour_check` = `colour_check(products)`:
    `{rule, M&S {products, on_ozon, new_colour, kept, no_colour, by_reason}, H&M {products, on_ozon,
    not_by_article}}`). `--recount` does the same on the saved list.
  - **Product database**: unchanged code; the sync takes the list's `on_ozon`, so a new colour becomes
    needs_details, the details reader reads it, the remap makes it ready / needs_mapping, the 00:10 job picks it.
    `product_db.ON_OZON_REASON` is the on_ozon status text; schema still version 4.
  - **Old site-read path** (`run_new_products.scan_listings` -> `ms_listing.candidates`): the same verdict; a
    new-colour candidate carries `colour` and `new_colour: true`, so `product_rules.load_candidates`' later
    re-check only drops it when its own colour or SKU went on Ozon.
  - **Build** (`upload_to_ozon.is_color_duplicate_risk` -> `colour_on_ozon.duplicate_risk`, used by
    `run_new_products.ms_items_for` and upload_to_ozon's own main): as before, plus: a live offer whose colour is
    a known M&S colour name other than the new one is another colour for certain. The same colour, a possible
    same-family Turkish token and an unreadable colour are still a risk ("possible colour duplicate of a live
    listing"). The build checks live offers only; the list also counts archived ones, so the list is the stricter.
- **Any brand**: `colour_on_ozon.BRAND_RULES` names each brand's "on Ozon" key; a test fails when a brand of
  `product_db.BRANDS` has none, and the health check fails when an H&M product is on Ozon by a key that is not
  its 10-digit article. A new brand must add its rule there.
- **Shown** (rule change = show it everywhere): the New Product Adding footnote ('How the list is used' icon),
  the Product DB tab's note under the progress bars (`product_db.ON_OZON_NOTE`), `run_new_products.bat`'s header,
  health check `on-ozon-colour`, this section.
- **Watch**: a new colour joins an 8292 page that may hold older offers without colour name 10097 / maker size
  9533; if Ozon reports a variant clash for them the 06:30 error fixer reports it. Pages kept by rules 3-6 are a
  NOTE in the health check with their counts (the remaining hidden colours; freeing them needs the owner's OK on
  the Turkish-token duplicate rule).
- Check `on-ozon-colour` (`python health_on_ozon_colour_check.py`). Tests: `tests/test_colour_on_ozon.py`;
  conftest points `colour_on_ozon.KNOWN_PATH` at a tmp file.

## Product details reader (`product_details_reader.py`, task #438)

Epic #435, phase 3. A separate slow job reads the product pages of the products that are not on Ozon yet and
stores everything the Ozon build needs in `product_db.sqlite`, so a later phase lets the nightly job pick ready
products without reading pages at night. **No job reads these details yet; nothing is written to Ozon, and the
reader never calls Ozon** (on_ozon comes from the database).
- **Queue** (`build_queue`): products with status needs_details (supported, not on Ozon, not gone; details never
  read or older than `product_db.DETAILS_MAX_AGE_DAYS` 14). Priority = the owner's `new_product_rules.json` level
  of `<brand>/<label>`: urgent, then medium; **never = skipped** (counted, printed, not read). Inside a level:
  never tried, then tried without a good read, then the oldest read. A product that keeps failing waits
  (`BACKOFF`: 3+ failures in a row 24 h, 6+ 7 days; a 404 page the list shows again `GONE_RETRY_DAYS` 3); a block
  does not count as a failure. 2026-12-20 (live list, default rules): M&S 902 waiting (930 in never categories),
  H&M 5,202 (4,169 never).
- **Table `product_details`** (`product_db.MIGRATIONS` version 2), one row per products row: `read_at` (the last
  GOOD read), `result` (ok / gone / unreadable / other_product / blocked), `attempts` (failed reads in a row),
  `last_attempt_at`, `last_error`, `source_url`, `name`, `article_code`, `colours_json` [{name, code}],
  `sizes_json` [{label, stock, ...}], `price`, `sale_price`, `currency`, `photos_json`, `description`,
  `facts_json`, `composition_json`, `care_json`, `attributes_json`, `raw_json`, `stock_source`. A failed read
  changes only result / attempts / last_attempt_at / last_error. Each product is committed right after its
  read, so a restart just continues. A good read sets `products.details_read_at` and the status through
  `product_db.compute_status`, with the product's map status worked out in the same commit (task #439,
  `mapping_of` -> `product_mapping.map_changes`: ready or needs_mapping with a reason); a 404 sets `gone_at` (status gone; a later list that
  still shows the product re-opens it).
- **M&S**: `crawler.extract_product(url)`. Identity (task #342): the page's article code must be the product's
  T-code (a product without a T-code: the page SKU); no identifier -> one re-read after 3 s (at most 100 a run)
  -> unreadable; another code -> other_product; neither is stored as this product. A page without product data
  is unreadable (not gone); HTTP 404 / 410 = gone. Stored: every `size_label` with `stock_count`, the colour
  (code = the colour page's SKU, M&S has no colour code), the page's price (the current selling price; M&S gives
  no separate sale price, `sale_price` null), photos, `content_facts.ms_facts_from_specs` (description, details,
  composition, care; the other specs as attributes), `raw_json` = `{"base", "variants"}` of the crawler rows with
  specs_json unchanged (`rows_from_raw()` gives the rows back). Pace: 1-2 s between pages, at most
  `MS_MAX_PAGES` 300 and `MS_MAX_MINUTES` 12 a run; 5 unreadable pages in a row or an HTTP 403 / 429 end the M&S
  part. **No M&S read when the run starts 00:05-07:00** (`MS_QUIET`: the product list, the 01:00 stock job, the
  new products M&S read and the 05:00 price refresh read M&S then).
- **H&M: slow, never faster to catch up.** One group a run: at most `HM_GROUP_PAGES` 15 product pages,
  `HM_PAGE_GAP_S` 20-30 s apart, in a new hidden Chrome and H&M session (`HMBrowser(hidden=True, fresh_start=True,
  renew=False, lock_wait_s=20)`: 15 pages never reach #372's renewal interval, and without the 403 retry a block
  costs ONE blocked request). **Never 00:05-05:00** (`HM_QUIET`, = the rolling job's quiet hours; a test keeps
  them equal). The task starts at :20 / :50 and a page only starts in minutes :20-:30 / :50-:00 (`HM_SLOT`), so
  the group is over before the rolling stock job's :35 / :05 start; a run started outside the slot reads no H&M.
  The H&M Chrome lock held (20 s wait) -> H&M skipped this run, M&S still reads. Block rules: a blocked home
  page, the first 403 / 429 or `product_pages_blocked` ends the H&M part at once; the next group waits
  `HM_BLOCK_REST_S` 30 min (in practice the next run is skipped); `HM_BLOCKED_GROUPS_STOP` 3 blocked groups in a
  row = no more H&M that day; a good group resets the count. No BlockGuard waits. State
  `product_details_state.json` `{version, hm {day, blocked_groups_in_row, rest_until, stopped_today,
  last_group_at, groups_today, blocked_groups_today}}`. Stored: the variation's size labels (stock 2 / 1 / 0 from
  the product list's saved listing pages `site_products_hm_pages.json`, `stock_source` "listing", else null: the
  product page carries no availability and no extra H&M request is made), colour (name + code), white / red
  price, photos, `content_facts.hm_facts_from_variation` (description, composition, care, attributes), `raw_json`
  = `{"details", "variation"}` as `hm_catalog`'s builders take them (details without `variations` and without
  values over 4,000 characters). `hm_product_facts.json` is not written. About 570 pages a day at most.
- **H&M challenge page** (task #449; 2026-12-21 10:50 the first group's 5 product pages all answered HTTP 200 without
  `__NEXT_DATA__`, each tried 3 times and counted as a product failure, while the rolling job read the same kind of
  articles fine; the rolling job reads category pages first). Now each group, after the home page, reads ONE
  category page (`HM_WARMUP_PATH` = `hm_rolling_stock.HM_STOCK_LISTING_PATHS[0]`, women's view-all; log `H&M:
  warm-up category page read (N product(s), P page(s))`; a 403 / 429 there is a block, anything else one line and
  the group goes on). The reader's browser has `retry_challenge=False` (`hm_site.HMBrowser`, default True for every
  other user): a 200 page without `__NEXT_DATA__` raises at once (status 0, 404, 403 / 429 unchanged), and
  `hm_site.JS_FETCH_NEXT` now also returns the page's `title` and `size`, so the error names them. The first such
  answer in a group: `HMBrowser.rewarm()` (home page, `HM_CHALLENGE_REWARM_WAIT_S` 30 s, a blocked home page gets one
  fresh session and is a block; never raises; never called by other users) and one retry of that product, after
  checking the slot again; the next challenge answer ends the group (`stopped` = `HM_CHALLENGE_STOP`). A challenge
  answer is stored `unreadable` with NO attempt counted (no back-off) and is not a block (no rest, not in
  `HM_BLOCKED_GROUPS_STOP`); the brand line adds "challenge pages N"; history key `hm.challenge` (additive). Other
  unreadable errors keep `HM_FAILS_STOP` and their counted attempts. A newly registered task fails
  `product-details` ("no run recorded") until its first run has ended: the history line is written at the end
  (registered 2026-12-21 10:35, first run 10:50, still running at the 11:00 check).
- **A run**: run lock `product_details.lock` (a run still going -> skipped), the H&M group first (its slot), then
  M&S. Log lines: one per brand, `Not read: N product(s) in categories set to never`, `Still waiting: M&S x (about
  N day(s) at ~P pages a day), H&M y (...)` (the rate from the last 3 days of history, else the nominal one), then
  the `Done.` line of the job table, or `Done. Product details YYYY-MM-DD HH:MM skipped (<reason>).` Exit 0 also
  when blocked or skipped, 1 on an error (`ERROR: product details run failed: ...`, no Done line). History
  `product_details_history.jsonl`: `date, at, finished_at, skipped, skip_reason, brands, ms {due, read, ok, gone,
  unreadable, other_product, blocked, skipped_reason, stopped}, hm {the same + group, blocked_groups_in_row,
  stopped_today, renewals, chrome_window, block}, waiting, never_skipped, error`.
- **CLI**: `--dry-run` (no site, no browser, no lock, nothing written: the products the next run would read, in
  order, and why a run starting now would skip a brand), `--brand M&S|H&M`, `--limit N` (pages per brand),
  `--ignore-quiet-hours` (manual: the quiet hours and the H&M slot, never the block rest), `--db PATH`.
- **Task** `OzonSales_ProductDetails`: daily from 00:20 repeating PT30M, hidden (pythonw `hidden_launch.pyw` ->
  `run_product_details.bat`), InteractiveToken, IgnoreNew, StartWhenAvailable, PT28M. **Registered automatically (owner 2026-12-21: "do it
  yourself")**: `run_hm_rolling_stock.bat` (every 30 min, hidden, as the owner) runs `ensure_scheduled_tasks.py`
  first, which registers OzonSales_ProductDetails through `install_product_details_task.py --repo <live folder>`
  (and, task #450, OzonSales_WeeklyProductCheck through `install_product_weekly_task.py`, see "Weekly product check")
  when `schtasks /query` can't find it (at most one try every 6 h after a failure, state in the gitignored
  `ensure_scheduled_tasks_state.json`; one log line in `hm_rolling_stock_<date>.log`: "Scheduled tasks: ... present"
  / "... was missing - registered by ..." / "... registration failed (exit N: ...)"; never raises, always exit 0,
  the rolling job's RC still comes from hm_rolling_stock.py). No owner step. (A coding agent may not write to Task
  Scheduler from its worktree, so the task can't be registered before the merge.) `--dry-run` of either script
  prints what it would do. **Kept on** (task #468): on 2026-12-22 (between about 11:52 and 12:20) the task was
  found disabled with no record of why, and the ensure step only checked that it existed, so it stayed off and
  `job-product-details` failed. Now `ensure_scheduled_tasks.py` also reads the task's XML (`schtasks /query /xml`,
  `task_enabled()`: `<Settings><Enabled>`) and runs `schtasks /change /tn <name> /enable` for a disabled ENSURE
  task: "Scheduled tasks: <name> was disabled - enabled again (...)" (`enabled_at` in the state file), or "...
  could not enable it (exit N: ...)", tried again at most every 6 h; `--dry-run` says "<name> disabled - would
  enable it". Task #469 (`product-details` 2026-12-23: last run 19 h ago, the task still disabled; #468 merged
  11:19 that day): when the XML can't be read, the status column of `schtasks /query /tn <name> /fo CSV /nh`
  decides (`task_enabled_csv()`: "Disabled" / Turkish "Devre dışı" = disabled, other text = enabled); an entry
  with `"keep_disabled": true | "<why>"` in `ensure_scheduled_tasks_state.json` is left off ("... disabled on
  purpose (keep_disabled in ensure_scheduled_tasks_state.json) - left off", outcome `kept_disabled`); and the
  health check's "stopped running" problem adds "- the scheduled task OzonSales_ProductDetails is disabled ..."
  when Task Scheduler shows it so (read-only query, `health_product_details_check.task_disabled`; conftest fakes
  it). Switch off on purpose: set `keep_disabled` for it (or remove the entry from
  `ensure_scheduled_tasks.ENSURE`), then `schtasks /change /tn OzonSales_ProductDetails /disable`; delete: remove
  the entry from ENSURE first, then `schtasks /delete /tn OzonSales_ProductDetails /f`; otherwise it is enabled or
  registered again within 30 min. Until the first
  run `job-product-details` / `product-details` fail
  with "not found" / "no run recorded": expected. The app's Daily tasks tab shows its card
  as "Product details (every 30 min)".
- **Watch after go-live**: `hm-rolling-stock` must stay green; if H&M blocks appear, lower `HM_GROUP_PAGES`.
  `product_details_reader.py` belongs in Dev Manager's merge guard list (`busy_check.scripts`, in the Dev
  Manager project).
- Checks `job-product-details`, `product-details`. Tests: `tests/test_product_details_reader.py`,
  `tests/test_install_product_details_task.py`, `tests/test_health_product_details_check.py`; conftest points the
  reader's history / state / lock / rules / listing-pages files at tmp and sets its pauses to 0.

## Weekly product check (`product_weekly_check.py`, task #442)

Epic #435, phase 7. Once a week (Sunday 12:00, `OzonSales_WeeklyProductCheck`, hidden: pythonw `hidden_launch.pyw` ->
`run_product_weekly.bat`, PT1H, IgnoreNew, start when available) the owner gets what changed on the sites, and stale
details are queued for re-reading. **No site read and no Ozon call**: only `product_db.sqlite` and one Telegram message.
- **Events** (`product_db.MIGRATIONS` version 4): table `product_events` (`id, at, date, brand, product_key, code,
  event, detail` JSON; index on (date, event)) and the column `products.reread_requested_at`. Written in the same
  transaction as the change, never back-filled: the sync (`_sync_brand`) writes `first_seen` (not for a brand's first
  import: those products are not new on the site), `gone` (`{was_status, was_ready, on_ozon, supported}`),
  `reopened` (`{reason "back_on_site", gone_at}`) and `became_ready` / `left_ready` (`status_event`); the remap
  (`product_mapping._remap_brand`) and the reader's `_set_status` write `became_ready` / `left_ready`; the reader's
  `store_ok` / `store_listing_stock` write `reopened` `{reason "back_in_stock"}` when the stored sizes went from no size
  in stock to some (`sizes_in_stock`, `stock_event`; unknown stock never counts). A failing event write is one
  `WARNING: <brand>: product events not recorded (...)` note (reader: one WARNING line); the sync / read goes on.
  A no-change re-sync writes nothing. `events_between(db, from, to)` reads them.
- **The week** (`--days 7`, `--date`, default today; the window is the 7 days ending with that date), per brand:
  `new` (a first_seen event in the week, or the row's first_seen date in it for weeks before the table; rows of the
  database's first import excluded with a note), `new_supported`, `top_new_categories` (top 10 by brand + label,
  supported flag), `reopened` (a reopened event, not gone now), `gone` (gone_at in the week, still gone),
  `gone_ready` (its gone event says was_ready; no event -> a note), `details_stale` (supported, not on Ozon, not
  gone, details read more than 14 days ago), `ready` / `needs_details` / `needs_mapping` now with `*_change` against
  the history line whose week_to is 5-9 days earlier (null = "no earlier week"), up to 5 examples each of new /
  reopened / gone.
- **Re-read queue** (`product_db.queue_for_reread`): every stale product and every reopened one not on Ozon whose
  details were never read or read before the reopening gets `reread_requested_at` = now and is worked out again
  (`compute_status`: `reread_pending` -> needs_details, `REREAD_REASON`), so a ready one leaves the nightly plan
  until it is read again. `queued_for_reread` = newly queued (a request still waiting is not queued twice: a
  second run queues 0). The reader's `build_queue` also takes these and reads them first inside their category level
  (urgent / medium; never stays skipped); its pace, quiet hours, H&M slot and block rules are unchanged. A good read
  (details_read_at after the request) ends it. Reopened products already on Ozon are left to the stock jobs (note).
- **Files** (gitignored): `product_weekly_report.json` (atomic: `{version 1, week_from, week_to, built_at, days, brands
  {M&S, H&M: {new, new_supported, reopened, gone, gone_ready, details_stale, queued_for_reread, ready, needs_details,
  needs_mapping, ready_change, needs_details_change, needs_mapping_change}}, totals, top_new_categories, examples,
  notes, events_in_week, previous_week_to, telegram_sent}`), `product_weekly_history.jsonl` (the same without
  examples, one line a run), log `product_weekly_YYYY-MM-DD.log`.
- **Telegram** (`telegram_text`): the week, per brand "new N (S supported) · reopened R · gone G (K were ready) ·
  queued for re-read Q · ready now X (+d)", the top 5 new categories. Not configured / failed -> one line, exit 0,
  `telegram_sent` false. `--no-telegram`; `--dry-run` computes and prints only (nothing queued, written or sent, last
  line `Done (dry run). ...`). A missing database: `Weekly product check not run: product_db.sqlite missing`, exit 1.
- **App**: the Product DB tab's 'Weekly check' card under the progress card (`weekly_report_card(doc, now)`, pure,
  never raises, in product_weekly_check and exposed by planner_ui with `load_weekly_report`; read on the tab's worker
  thread): the week and check time, per brand New / Reopened / Gone / Queued for re-read / Ready now ("312 (+56)"),
  the top new categories; "no weekly check yet" without a report; warning colour past 8 days. The Daily tasks tab
  names the task "Weekly product check".
- **Install**: no owner step (task #450, 2026-12-21: the task was never registered, so the report was missing and
  `product-weekly-check` failed). The H&M rolling job's `ensure_scheduled_tasks.py` (every 30 min) runs `python
  install_product_weekly_task.py --repo <live folder>` when the task is missing (`--dry-run` prints the XML; no admin;
  its only scheduler write is `schtasks /create`) and, while `product_weekly_report.json` is missing, starts the task
  once (`schtasks /run`, 08:00-22:00, at most once every 24 h), so the first report comes within about 30 min of the
  merge instead of the next Sunday. Undo: remove the entry from `ensure_scheduled_tasks.ENSURE` first, then
  `schtasks /delete /tn OzonSales_WeeklyProductCheck /f` (otherwise it re-registers within 30 min).
- 2026-12-21 read-only dry run on the live database (schema 3, no events yet): new 0 (the first import of 12-21 is
  not new: M&S 9,459, H&M 12,037 rows), nothing stale yet. The first real numbers come once a few nightly syncs have
  written events.
- Check `product-weekly-check` (`python product_weekly_check.py --check`). No scheduled-task check: the job check kind
  wants a run in the last 26 h, and the report's 8-day rule covers a stopped task. Tests:
  `tests/test_product_weekly_check.py`; conftest points the report / history at tmp and fakes the sender.

## Lookalike colour merge (`lookalike_merge.py`, task #407)

Owner 2026-12-15: every day, merge a single-colour Ozon product onto the page of a lookalike product (same
design in another colour, under a different source article), so the colours show as tiles on one page. Proven
by hand on 2026-12-15 (`merge_colour_pages_log.jsonl`, rollout "lookalike test": T41004007J black onto
mands-T43004007J, T07005251 navy onto mands-T07005250). Name matching alone is not enough (of 8 name-alike
pairs only those 2 were one design): `lookalike_fixtures.json` keeps the 8 pairs (2 yes, 6 no).
- **Candidates**: pages (`model_info.model_id`, else the 8292 key) whose offers all share one colour (10096),
  one 8292 key, one family / brand / category+type / source article (M&S T-code, H&M 7-digit product) /
  normalised name (lower case, digits and the colour words removed), with an offer for sale. Pairs: same brand,
  category, type and name, different article, different colour (else distinct 10097). Never: different
  offer_id families (MS-/SML-/MAR-/...), old (created < 2026-08-01) with new M&S listings, any offer with an
  ERROR-level error (SPU_ALREADY_EXISTS_IN_ANOTHER_ACCOUNT included), an aspect tuple that would not be unique
  on the merged page (`variant_conflicts_report.aspect_tuple`).
- **Photo check**: `judge()` sends the main image + 1 more of both pages (image URLs) to Claude
  (`LOOKALIKE_MODEL`, default `claude-sonnet-5-5`, the Anthropic key from the project's env file) and asks for
  JSON `{same_design, confidence, reason}`; only `same_design` true with confidence "high" is a yes. Every
  verdict is cached in gitignored `lookalike_verdicts.json` (pair "keyA | keyB" -> verdict, reason, model,
  date, pages): a pair is judged once; at most `MAX_JUDGE` (80) new verdicts a run.
- **Merge** (`--apply`): the smaller page's offers (fewer offers; tie -> larger key) get the bigger page's
  8292, nothing else: `fix_product_errors.build_item` + `fix_variant_conflicts.make_item` / `submit`
  (asserted: the item differs from the unchanged one only in 8292; `old_price` only when > price). At most
  `MAX_PAGES` (30) pages a day and `UPDATE_SHARE` (20%) of the remaining daily_update (in offers; the share
  is re-checked per batch). Each offer -> `lookalike_merge_log.jsonl` `{action "merged", offer_id, before,
  set, pair, target_offer_id, errors_before, task_id}` (undo = re-import `before`).
- **Next run** (`check_yesterday`): every earlier day's "merged" offer is read back; a new ERROR-level code
  (refused) or a split (8292 rewritten, or a model_id other than the target's) -> the pair's moved offers get
  their `before` 8292 back (`reverted` log lines, with --apply) and the verdict becomes "rejected" (never
  merged again); otherwise `verified`.
- **Output**: skipped pairs with the reason, each verdict, "Pages merged (open on ozon.ru):" with
  `https://www.ozon.ru/product/<sku>/` of the target page, then `Done. Lookalike merge <date>: ...` (dry run:
  `Done (dry run). ... would merge ...`). History `lookalike_merge_history.jsonl` (date, at, apply,
  candidates, allowed, judged, yes, no, merged_pages, merged_offers, refused, reverted).
- `--judge-fixtures` judges the 8 fixture pairs live (Ozon read + Claude, nothing pushed) and prints each
  verdict vs expected (`Done (fixtures). N of 8 verdict(s) as expected.`).
- **merge_colour_pages.py** (the colour-merge rollout, scratchpad): any future run must skip the offers in
  `lookalike_merge_log.jsonl` (`lookalike_merge.logged_offer_ids()`), or it re-keys them by article and undoes
  these merges.
- **Task** `OzonSales_DailyLookalikeMerge`, daily 05:45 (after the 03:00 new products, before the 06:30 error
  fixer), hidden (pythonw `hidden_launch.pyw` -> `run_lookalike_merge.bat`), registered by `python
  install_lookalike_task.py` (dry-run mode) / `--go-live` (apply); PT1H, IgnoreNew, start when available. Checks `job-lookalike-merge` / `log-lookalike-merge`.
- Tests: `tests/test_lookalike_merge.py` (Ozon and Claude faked).

## 5-star review offers kept at stock 0 (`keep_zero_stock.py`, owner 2026-12-17)

Owner: "dearchive m&s and HM ones w 5 rating dont open any stock but merge them any relevant or similar item with
zero sale. So they will have a better potential". Archived M&S / H&M offers with reviews, no negative review and no
Ozon error were unarchived and moved (only 8292 changed) onto a page that never sold (the same article, or a similar
product photo-checked by Claude), so that page shows their reviews. Ozon's review API needs Premium Plus (403), so
"5 rating" = no negative review in the owner's Lotmi export. The one-off rollout lives in the scratchpad; each offer's
before / set 8292 is in gitignored `review_merge_log.jsonl` (undo: re-import `before`, archive, drop from the list).
- **The list** `keep_zero_stock.json` (gitignored): `{version, note, offers: {offer_id: {added, reason, page,
  moved_from, how, reviews}}}`. `keep_zero_stock.offer_ids()` never raises (missing / broken file = nothing kept).
- **Stock 0**: `warehouse_routing.build_routed_stock_updates()` gives a listed offer 0 on its target warehouse
  (log line "N offer(s) on keep_zero_stock.json (owner 2026-12-17) kept at stock 0: ..."), so the M&S 01:00 job,
  the H&M rolling job, new products and manual pushes never open stock for it. The jobs' own decisions and examples
  can still show the source stock; what reaches Ozon is 0.
- **Never archived**: `fix_product_errors.plan()` gives a listed offer `skip` (`kept: true`, `KEEP_REASON`) before
  every rule, the 3-month age rule included; `hm_rolling_stock.py` and `refresh_hm_stock.py` leave it out of the
  "removed from H&M" archive.
- **Check** `keep-zero-stock` (`python keep_zero_stock.py --check`, read-only `/v3/product/info/list`): fails when
  a listed offer is archived again, missing, or has stock on Ozon; an Ozon error is a note; no list = OK.
- Tests: `tests/test_keep_zero_stock.py`, plus one in `tests/test_hm_rolling_stock.py`; conftest points
  `keep_zero_stock.FILE` at a tmp file.

## Size charts in Russian (`size_guides.py`, owner 2026-12-18)

Owner: "i want this size chart as jpeg for every category for ms and hm seperately. after we will add these to live
ozon products as product photo. so make it russian. first put them in UI w translations next to photo and i will give
go to add to products". **Live since 2026-12-22** (owner's go, see "Russian sizes"): the first page carries its chart;
the rest goes out page by page with `size_chart_push.py --apply --limit N`, and new listings get theirs at upload.
- **Run**: `python size_guides.py [--brand M&S|H&M] [--no-hm-read] [--force-hm]` (manual, no scheduled task). It
  reads Ozon (read-only: `/v3/product/list` ids, then `/v4/product/info/attributes` by product_id; with only a
  visibility filter that call answered 404), groups every live offer by brand (`daily_plan.brand_for_offer_id`),
  gender (attribute 9163) and Ozon type label (`daily_plan.CATEGORY_LABELS`, plus 970948371 = Shapewear; Bathrobe
  left out): 2026-12-18 26,490 offers in 74 groups -> 74 charts (M&S 41, H&M 33).
- **M&S**: https://www.marksandspencer.com.tr/size-chart (one page, 176 tables, cloudscraper). `MS_CHARTS` (15
  charts: w_tops, w_jackets, w_trousers, w_bottoms, w_dress, w_nightwear, w_knickers, w_socks, m_tops, m_shirts,
  m_trousers, m_bottoms, m_underwear, m_nightwear, m_socks) find their table by its heading (`find_table`: prefix,
  `exact`, `nth`, `first_cell` caption); `MS_CHART_FOR[gender][label]` picks the chart. M&S's own slips are left out
  (the jeans table's second "10", the "BASEN" label on pajama-top waist values).
- **H&M**: H&M's size guide service, the one the product page's "Beden kılavuzu" opens:
  `/pxa/v1/tr_tr/hm/sizeguide/<10-digit article>` (JSON: headline, `introComponentItems` steps, `sizeGuideOne..`
  tables with labels, `imgSrc` drawing), read by an in-page fetch in the hidden H&M Chrome (`hm_site.HMBrowser`,
  one browser, `renew_session` every 20 reads, 2.5 s apart, stop at a 403/429, the cache saved after every read;
  a first run that opened a new Chrome per 20 reads hung when the 4th Chrome never opened its port). 2-3 live
  articles per category (`hm_samples`); cached 30 days in `size_guides/hm_guides.json`; not read 00:05-05:00 (the
  new products job's slow H&M read) unless `--force-hm`. `hm_chart` keeps only the **Normal** table (maternity
  "Hamile", petite "Minyon" and long "Uzun" left out: we sell regular sizes), turns it so sizes go down the rows,
  drops "Bel:" prefixes and the maternity remark, makes untitled steps notes. `pick_guide`: letter sizes (they carry
  the EUR sizes) before numeric, the regular line before Divided ("slender..."), then the most shared. H&M socks use
  H&M's footwear guide. The drawings go to `size_guides/hm_drawings/`; a maternity drawing shows only its left
  (regular) figure (`drawing_crop` 0.5).
- **Russian**: `size_guide_ru.TRANSLATIONS`, written by hand (no machine translation, no Claude call). A text
  without one is listed (`untranslated: ...`) and its chart is not drawn. Values use the Russian decimal comma.
- **Russian sizes** (owner 2026-12-18: "add russian sizes for all size charts"; since 2026-12-19 by the approved
  size rules, see "Russian sizes" below): every size table gets a "Российский размер" column right after its first
  column. For a category sized by a body measure (tops, dresses, bottoms, underwear ...) the value is the size
  rules' `ru` for that brand size (`apply_ru_rules` -> `ru_size_rules.chart_ru_column`, kept on the block as
  `ru_values`; a size without a rule, H&M 3XS or M&S men's shirts 5XL, shows a dash), so the chart shows the Russian
  size the buyer picks on Ozon (attribute 4295) once the size edit has run. Everything else keeps the old table
  (`ru_size_value`): socks are "universal" on Ozon, so their charts show "Российский размер обуви" = EU - 1. A
  block's rule: M&S `MS_CHARTS` tables' `"ru": (rule, column)`, H&M `hm_ru_rule` (Beden letters / EUR / footwear).
  Kept as `ru_sizes` in the manifest and shown in the app; `ru_rules` (the rules' date) and `ru_rule_sizes`
  ([[brand size, Russian size]]) are what the `ru-size-rules` check compares with the rules. Rebuilt 2026-12-19
  with the rules: 79 charts (M&S 42, H&M 37; five categories went live since 12-18: M&S men Waistcoat, H&M men
  Shirt / Top / Trousers, H&M women Waistcoat); the 12-18 charts are kept in
  `size_guides/before_ru_rules_2026-12-19/`.
- **M&S drawings** (owner: "for m&s we can use same icons body shapes as HM for relevant categories"): `MS_DRAWINGS`
  maps each M&S chart to H&M's women upper / full / lower or men upper / lower drawing, and each M&S step to the
  drawing's marker number (`step_numbers`; a step without a marker, the man's neck, gets a dot). M&S socks get none
  (M&S gives no foot length). The H&M read fetches these drawings too (`wanted_drawings`); a chart whose drawing
  isn't on disk is still drawn, as a build problem.
- **Image** `size_guide_image.render` (a product photo, owner: "should look attractive, add HM and MS logos on top
  instead of text and under that write sth like Marks and spencer collection size chart"): JPEG 1200 x 1600 (3:4),
  a brand-coloured bar at the top and bottom edge, the logo (`size_guide_assets/hm_logo.png`, `ms_logo.png`, in git;
  rendered from Wikimedia Commons' H&M-Logo.svg / M&S_logo.svg), "Таблица размеров коллекции Marks & Spencer" /
  "... H&M" (`size_guide_ru.collection_line`, one line), a badge "Женщины · Брюки", a grey panel with the drawing on
  a white card at the left and "КАК ИЗМЕРИТЬ" plus the numbered step titles beside it (filled brand-coloured
  circles), the tables (brand-coloured header, rounded, striped, the Russian size column tinted and bold; a
  two-column table of at most 6 rows, the leg lengths, laid out sideways; a column is at least as wide as its
  header's longest word). Fonts Segoe UI, else Arial. Scale 1.15 down to 0.7 until it fits, then centred vertically.
- **No small text** (owner 2026-12-18: "these will be product photos no small text, either make em bigger or remove
  if not needed"): `photo_chart` keeps only the step titles (no descriptions) and no footnotes, so those texts need no
  translation either; "Мерки тела в сантиметрах" is gone (every cm column says ", см"); `merge_blocks` puts M&S
  tables of the same sizes side by side (pyjama top + bottom = one table) and `merge_rows` joins rows with the same
  size and Russian size (M&S shirts' collar halves: 14″ / 14,5″ -> "14–14,5″"). Text sizes at scale 1: steps 34,
  heading 30, tables 32 down to 24 by column count (header 3 less). `size_guide_image.photo_stats` gives the smallest
  text on the photo; the build stores it as `min_text_px` and reports a chart under `MIN_TEXT_PX` (21 px, =
  `size_guide_image.MIN_PX`) or not fitting. 2026-12-18: smallest 22 px (H&M skirts / trousers, 17 rows), median 27;
  before 34 of 74 charts had text under 21 px (smallest 15).
- **Files** (gitignored `size_guides/`): `<brand>_<gender>_<label>.jpg` and `size_guides.json` `{version, built_at,
  charts {key: {key, brand, gender, category, title_ru, headline_tr, source, live_offers, translations [[tr, ru]],
  status, built_at, file, articles, drawing}}, problems, notes, untranslated}`. Status `awaiting_go`; a later
  status (`approved`, `pushed`) and `approved_at` / `pushed_at` are kept on a rebuild.
- **App**: tab **Size Charts** (last, `SizeChartsTab`): the list (brand, gender, category, live offers, status),
  the selected chart's photo (double-click opens the JPEG) and next to it its Russian sizes ("XS → 42 · S → 44",
  `size_chart_ru_line`) and every Turkish -> Russian text, the line
  "Nothing has been sent to Ozon ...". View only: Reload reads the manifest on a worker thread.
- **Photo hosting** (owner 2026-12-19): Yandex Object Storage, `MEDIA_S3_*` in `.env` (names in `.env.example`;
  values never printed, logged or committed). `r2_storage.client()` uses path-style + SigV4 + retries for it; no
  ACL (the bucket makes objects public itself, listing restricted, service account storage.editor only; never
  list the bucket or change its settings). `media_storage.py`: `check_image` (Ozon's rules from docs.ozon.ru,
  read 2026-12-19: JPEG/PNG/HEIC/WEBP, <= 10 MB, 200x200..4320x7680, clothing >= 900x1200, 3:4 a note),
  `upload_photo(path, offer_id)` -> `products/<offer_id>/<sha16>.<ext>`, `upload_shared_photo(path, group)` ->
  `shared/<group>/<sha16>.<ext>` (one copy for many offers), HEAD before upload, Content-Type + Cache-Control
  1 year, then an unauthenticated HEAD/GET of the public URL (200 + right type) like Ozon's downloader. CLI
  `python media_storage.py --csv photos.csv [--dry-run]` (offer_id, file[, group]) prints offer_id, local_file,
  public_url, status. Live test: `MEDIA_LIVE_TEST=1 pytest tests/test_media_storage.py -k live`.
- **The size edit** `size_chart_push.py` (plan only without `--apply`; nothing scheduled): since 2026-12-19 one
  product edit carries the chart photo AND the listing's Russian size by the approved rules (see "Russian sizes").
  `python size_chart_push.py` prints the plan and writes `size_edit_plan.csv` (every edit, in push order) and
  `size_chart_offers.csv`; `--offer-id X` (the plan of X's whole Ozon page only); `--upload` (charts to the
  bucket only); `--apply --offer-id X` (the test: that page); `--apply --limit N [--share PCT]` (whole pages; PCT
  of the remaining daily_update, default 20, at most 90). **Every `--apply` refuses to start (exit 2, before any
  read) while `ru_size_rules.NEW_PRODUCTS_LIVE` is False**: that switch is the owner's go, the one-page test
  comes after it. The chart goes LAST, the offer's own photos and main photo stay; full record re-import with
  only `images` and attribute 4295 changed (`content_media.build_merged_import_item` + `push_one_and_verify`;
  verified = the chart is on the record and the size is the new one).
  - **Whole pages, safe order** (`combined_plan`, `push_units`): a page's listings whose size changes go first,
    per colour in `ru_size_rules.push_order` (no step makes two different brand sizes share a Russian size: the
    biggest first when sizes go up), then its chart-only listings. A colour of a page waits whole (no chart, no
    size) when one of its size changes can't be sent (an old-style offer id, a size Ozon does not list, no safe
    order) or the rules hold it. A failed size edit makes the rest of that colour's size changes wait for the
    next run. A listing that can't get a chart (15 photos, no chart for its category) still gets its size.
  - **Nothing is sent from an old read** (`refresh_page`, `push_units`): a run lasts hours (about 5 s a listing)
    and the import replaces the whole record, so just before a page is pushed its listings are read again and the
    page is planned again from that read, under the price-push lock (`price_push.lock`, task #432: from the
    page's price read to its last edit; the price job still pushing after 45 min ends the run, "no more size
    edits this run"). An edit carries the record, the price and the crossed-out price of that minute, so it never
    undoes what another job changed since the plan (a description, a price step, a page merge). A page with a
    listing gone or moved, or that can't be read, waits (`WAIT page of ...`). **Run it after 10:00**: 05:00-10:00
    the lookalike merge, the error fixer and the content job re-import listings from their own reads and can undo
    an edit made in between (the run prints a note then; such a listing shows in the next plan again).
  - **Log** `size_chart_push_log.jsonl` (+ `images_sent`, `page`, `ru_size`, `ru_before`, `ru_after`): an offer
    logged verified with the same chart URL is skipped (Ozon copies photos to ir.ozone.ru within minutes, so the
    record no longer shows our URL); one logged with ANOTHER chart URL (a rebuilt chart) gets the old copy
    replaced (`old_chart_index`: the photo right after the ones it had at that push; a listing that has exactly
    its photos from before that push again lost the chart since and gets the new one, `old_chart_gone`; photo
    list changed in any other way -> skipped and reported, never two charts). A log line with `removal_verified`
    (a chart taken off on purpose) cancels the listing's earlier pushes. A chart built before the size rules is
    not used.
  - Chart-only test 2026-12-19 11:25 (before the rules): MS-T57009282-BEIGE-44 (sku 5755810452), copied by Ozon,
    no error, approved; that old-design chart was taken off again at 17:22 (the log's `removed_old_design_chart`
    line), so **no listing carries a chart now**. Plan of 2026-12-19 17:52 (live data): 27,035 listings to edit
    on 5,165 pages (12,356 with a size change on 3,493 pages; 14,679 chart only); waiting: colours on 102 pages
    with old-style offer ids (383 size changes) and on 24 pages the rules hold (110 size changes, 337 charts); no
    chart: 752 old-style ids, 350 children's sizes, 7 with 15 photos.
  - **First live page 2026-12-22 15:04-15:06** (owner's go): M&S T50008453T bright green mini skirt, Ozon page
    model 7046849360 (sku 6697368616), 9 listings: 9 charts (`ms_women_skirt`, Ozon copy multimedia-1-b/22659168323),
    4 Russian sizes (UK 16-22: 50/52/54/56 -> 52/54/56/58) and 7 SEO fields (rulebook v3, `--extra-attrs`) in one
    edit each; all 9 verified, still for sale, no Ozon error, price unchanged.
  - **No adult chart on a children's product** (`kids_size`, skip reason `SKIP_KIDS`): a listing whose own size
    is an age in months or years (maker size "18-24 Ay", "7-8 Yaş", or the offer id's last part) gets no chart;
    the size rules leave it alone too (its size is not readable). 2026-12-19: 350 such live listings, M&S baby
    (article T78...) and kids' wear filed as women's / men's clothing with adult Russian sizes (40 / 46 / 52 for
    6-9 / 12-18 / 18-24 months); 27 of them were created by the 12-19 new products run. What to do with these
    listings (and the job's kids detection, which misses them) is the owner's decision; not changed here.
- Checks `size-charts`, `ru-size-rules`. Tests: `tests/test_size_guides.py`, `tests/test_media_storage.py`,
  `tests/test_size_edit_push.py`.

## Russian sizes (`ru_size_rules.py`, owner 2026-12-19)

Owner 2026-12-19, after the review page and list (`size_guides/ru_size_proposal.html` / `.xlsx`: Ozon's own size
chart plus four other Russian tables per gender): "we will do all these changes but we will edit other things with
the product same day to stay under edit limit. Record your suggestions and update size charts locally and be ready
and inform all files to make changes live in Ozon". **Live since 2026-12-22** (owner: "Turn the switch on now"):
`NEW_PRODUCTS_LIVE = True` (commit 969fc24), first page done (see "The size edit"); the other live listings follow
page by page (step 3 below). tests/conftest.py runs every test with the switch off.

- **Why**: one table set every Russian size (attribute 4295): letters XS 42, S 44, M 46, L 48 ..., M&S UK + 34, H&M
  EUR + 6, men too. It lists the big sizes too small: H&M XL (bust 107-119 cm) was 50, Ozon's own chart says 56;
  men's L was 48, Ozon's says 52.
- **Files**: `ru_size_approved.json` (in git, the decision record: the owner's words, the method, the 2026-12-18
  counts, the 10 reference tables with their links, the 115 approved rows brand x gender x measure x brand size x
  body range -> Russian size) -> `ru_size_build.py` -> `ru_size_rules.json` (in git, what the code reads: per size
  chart `ms_<gender>_<category>` / `hm_...` each brand size's `{ru, ok, body, basis, ozon?, no_data?}` plus
  `uncovered`) -> `ru_size_rules.py` (the rule, the plan, the push order, the charts' column, the new-listing
  switch, the check). Gitignored: `ru_size_plan.json` / `.csv` (what `python ru_size_rules.py` found).
- **Method** (`ru_size_build.py`): the brand's body range per size by the category's measure (bust = women's tops
  and dresses, hips = women's bottoms, chest = men's tops, waist = men's bottoms; `UPPER` / `LOWER`; socks, bras,
  tights have no rule). A reference table "accepts" a Russian size whose range overlaps the body by a third or
  more of the narrower of the two; a table the body's middle is off does not vote; `ok` = the sizes more than half
  of the voting tables accept. `ru` = the approved row's size (`basis` "approved"); for a brand size no listing had
  on 12-18 the old size when it is in `ok` ("kept"), else the size Ozon's chart accepts ("ozon"), always rising
  with the body. No rule (`uncovered`, a dash on the chart): a size we never list (H&M 3XS), a size under Russian
  38, a body Ozon's chart does not reach (M&S men's shirts 5XL). 2026-12-19: 88 charts, 1,488 rows (approved
  1,162, kept 75, ozon 251). Run it again when a chart is added or a brand changes its table (`--dry-run` prints
  the differences), then `python size_guides.py --no-hm-read` and the check. H&M's rows come from the guides in
  `size_guides/hm_guides.json` for the categories of the manifest, so run it on this PC.
- **The rule for a live listing** (`decide`): its size stays when it is one of `ok` or already `ru`, else it
  becomes `ru`; a row Ozon's chart does not cover (`no_data`: men's XS) and a size without a rule stay. A size its
  own chart does not list takes the row the brand's other charts of the same gender and measure agree on. Two
  brand sizes of one Ozon page and colour never share a Russian size: such a colour keeps all its sizes (`held`).
  The owner's "your call" rows: M&S women's UK 6 stays 40, UK 8 stays 42, XS 42 -> 40. A chart row and a NEW
  listing always get `ru`. `python ru_size_rules.py` = the plan from the live listings (read-only),
  `--records FILE` from a saved list.
- **Numbers**: the approved list (12-18 data): 11,797 of 25,378 listings change on 3,268 pages (10,182 up, 1,615
  down). The rules file gives the same for 25,371 of them; 11 more change (7 listings freed on H&M swim-shorts
  pages that an H&M 3XL without a rule had held, 4 H&M 3XL / 4XL bottoms through the other charts' row): 11,808.
  On 12-19's live data 12,739 (new listings since), of which 12,356 can be sent now.
- **Going live** (the owner's go; one product edit a listing, see "The size edit" above):
  1. `ru_size_rules.NEW_PRODUCTS_LIVE = True`, commit + push: from that night the 00:10 job gives new listings the
     rules' sizes (`run_new_products.pick_and_build` -> `apply_to_new_items`, before the variant clash check; a
     no-op until then; never raises; a product whose sizes would collide keeps the old ones; log line `Russian
     sizes by the rules of 2026-12-19: ...`, report `ru_sizes`). `size_chart_push.py --apply` (the one-page test
     too) refuses to start before this; if the test in step 2 looks wrong, set it back to False the same day.
  2. `python size_chart_push.py --upload` (the charts to the bucket), then the test on one page: `python
     size_chart_push.py --apply --offer-id MS-T57009282-BEIGE-44` (6 listings; look at the page on ozon.ru).
  3. A small first batch the same day (`--apply --limit 50`); the next morning these listings are still for
     sale and `price-verify` is green. Then every day until the plan is empty, after 10:00: `python
     size_chart_push.py --apply --limit N --share PCT` (about 5 s a listing; Ozon's daily_update is 5,000: at 20%
     about 28 days, at 80% about 7).
  4. `python ru_size_rules.py --check` and `python size_chart_push.py` (the plan shrinks to the waiting pages).
  Undo of a size: the same edit with the log's `ru_before`.
- **Other edits in the same product edit**: `size_chart_push.push_row` builds ONE import item per listing from the
  live record (`images`, `attr_overrides`); another approved change (a name, a description, an attribute) rides
  along by adding it there, so a listing still costs one daily_update. Since 2026-12-22: `--extra-attrs FILE` (JSON
  `{offer_id: {attr_id: [values]}}`, needs `--offer-id`): those attributes go in the same import, are verified on
  the re-read (`has_attr_values`) and logged with `extra_before` (the undo) / `extra_after`; identity and size
  attributes and the rulebook's review-only 10096 / 4655 are refused (`EXTRA_FORBIDDEN`). The name (4180) is not
  an attribute override and can't ride along this way.
- **Waiting / known limits**: listings with old-style offer ids (MARKS-, MARK-, MAR-, SML-, HM1-, 1-: 383 size
  changes, 752 charts) are outside `content_media`'s checked edit; the 24 pages the rules hold; children's
  products filed as adult (350 listings with a size in months / years: no chart, no size change; M&S men's
  collar-size shirts, "16 (UK 16)", about a dozen, keep their size too); the men's reference
  table was published next to a copy of Ozon's women's chart and is not confirmed on ozon.ru;
  `fix_size_attribute.py` (the 2026-08 one-off that writes UK + 34) refuses to run without `--old-table`;
  `generate_size_chart_table.py` (attribute 13164, pushed by no job) still builds its Russian row by the old table:
  change it before the content job's size-table action is ever turned on.
- **Where the rule is shown** (owner 2026-12-17: a rule change shows in the app and everywhere): the Size Charts
  tab's note (`SIZE_CHART_NOTE`) and every chart's Russian size column; the Daily tasks "New products upload" card
  gets `RU_SIZE_RULE_NOTE` from the moment `NEW_PRODUCTS_LIVE` is True (`planner_ui.ru_size_rule_note()`, nothing
  before); `run_new_products.bat`'s header; the `why` of `ru-size-rules` in `health_checks.json`; this section.
- Check `ru-size-rules`. Tests: `tests/test_ru_size_rules.py`, `tests/test_size_edit_push.py`.

## SEO dry-run pipeline (`seo_pipeline/`, owner 2026-12-19)

Owner: implement `Ozon_SEO_Kit/Ozon_Claude_Code_Prompt.md` (the kit, from Downloads), with "product accuracy, Russian
marketplace SEO visibility, natural Russian content and minimum AI operating cost", "deterministic code wherever
possible", Haiku only for wording; no Ozon writes and no paid benchmark until the owner has seen the offline results.
**A dry run only: nothing reads or writes Ozon, no job imports it, `improve_content.py` is unchanged.**
- **Data**: `seo_kit/` (git-ignored, self-ignoring `.gitignore`): `Ozon_SEO_Rules.json` v2.0 (never modified),
  `Ozon_Search_Queries_Normalized.csv` (9,969 rows; sha256 and count checked against the rulebook), `offers.jsonl`
  (the 20 test offers), `schema_snapshot.json`, `baseline.json` (scoring only: read by `benchmark.py`, never by
  generation or ranking; a test checks this). `SEO_KIT_DIR` overrides the folder.
- **Flow** (`pipeline.run_offer`): `facts.extract` (confirmed / unknown / disputed with evidence; shell, lining,
  gusset kept apart; holds for identity / article / colour / type conflicts and a pack count without a unit) ->
  `retrieval.search` (stem index over all rows; a query with any unsupported word is rejected with its reason;
  rank = intent, exact noun, audience, specificity capped at 2 concepts, popularity, conversion, csv_row; max 10
  candidates, 1 primary, up to 5 supporting; measured / suggested / lookup_incomplete) -> `shade.preview` (10097
  is never written: review until a colour group and approval exist) -> `fields.propose` (dictionary IDs only from
  the schema, never invented; a live value that differs goes to review) -> `copygen` (one Haiku request per offer
  not on hold: title and Russian text from verified facts only, JSON schema, at most one repair retry) ->
  `validate` (4191 300-480 code points after CRLF->LF and trim, claim check against the facts, Latin, brands,
  sizes, percentages) -> `decide` (hold -> changes [] always; review -> affected fields withheld; draft;
  no_change; every export goes through `decide.enforce`).
- **4191**: a change only on top of a person's approved base (`approve`); without one the text is a preview and
  the offer is review. **Status**: with the kit's rules every offer is review until colour groups (10097) and
  approved bases exist; the independent field changes are still in the change preview.
- **State** `seo_state/` (git-ignored; `SEO_STATE_DIR`): copy cache (key = request + model + rules / query /
  schema / pipeline / prompt versions: an identical rerun makes no call), approved bases, the observed live
  baseline (`observe` only; a dry run never advances it; a live change since then locks that field), run outputs
  `runs/<time>-<kind>/` (results.jsonl, summary.json, changes_preview.csv).
- **CLI** `python -m seo_pipeline`: `verify-data`; `replay [--xlsx F]` (offline, the fake copy client, $0);
  `estimate` (cost from the real prompts, nothing sent); `trial --paid --cap USD [--model claude-haiku-5-5]
  [--limit 20] [--escalate-model M --escalate-cap USD]` (both flags required; the cap is checked before every call;
  calls logged to `ai_usage.jsonl` as job "other"); `benchmark --results DIR`; `approve`; `observe`.
- **Costs** (offline estimate 2026-12-20, 20 kit offers): 18 get one Haiku request (~1,500 input tokens),
  expected about $0.011 for the set, worst case $0.032; about $0.54 per 1,000 products (worst $1.59).
- **Paid trial 2026-12-20** (owner OK, cap $0.10, spent $0.054 over 6 runs): Haiku 5.5 effort low with thinking on
  spent all 1,200 output tokens thinking (every answer cut off), so `AnthropicCopyClient` sends
  `thinking={"type": "disabled"}` (Haiku allows it at effort high or below) and stops on `stop_reason
  "max_tokens"` instead of retrying. Final settings (prompt `copy-2`): $0.0117 for the 18 offers (35 calls with
  retries), about $0.65 per 1,000. Titles passed the checks 16/18, descriptions 9/18 (length outside 300-480 is the
  main miss; Haiku also writes "аксессуары в комплект не входят" for M&S "aksesuarlar hariç"). The claim check
  checks that a detail exists, not where: offer 11 got "вырезы на спинке" (back cut-outs) from a neckline cut-out
  and passed; spelling is not checked. Re-check a run for free with `--cap 0.0001` (a cache miss is then refused,
  never paid).
- **Rulebook v3** (owner 2026-12-22, `Downloads\Ozon_SEO_Claude_Kit_v3.zip`: `Ozon_SEO_Rulebook_v3.md`, `policy_v3.json`,
  `reference/catalog.json` 210 type paths, `reference/paragraphs.json`; the 20 offers and the query CSV are the v2
  files unchanged). Differences that the pipeline does not follow yet: 4180 is preview-only while Ozon's naming
  mode is generated or unknown (the pipeline proposes titles; its title check wants the type first, v3's examples
  start with the audience); new fields 4495 / 4389 / 4300 / 11254 / 21837 and the specialist rules (never
  "Повседневный" by default, plus size only from Russian 52). First live page by v3, by hand + `validate.check_4191`,
  through the size edit: M&S T50008453T bright green skirt 2026-12-22 (see "The size edit").
- Tests: `tests/test_seo_pipeline.py` (synthetic, always run), `tests/test_seo_pipeline_kit.py` (real kit files,
  skipped without `seo_kit/`).

## Claude model and AI spend (owner 2026-12-16)

Owner: "translation w anthropic api is very expensive" -> test, then "switch both to haiku low effort and add a
log of daily/weekly spent in the ozon sales ui".
- **Model**: `auto_translate.MODEL` = `claude-haiku-5-5`, `auto_translate.EFFORT` = `"low"` (`output_config.effort`),
  used by the 03:00 new-products translations (`generate_translation`) and the 07:30 content job
  (`content_text.build_annotation` / `build_label`, `content_attributes.ask_model` import both). Test on the same
  30 real products (15 M&S, 15 H&M) through the job's own code: Opus 5 30/30 valid descriptions at $0.047 a
  product; Haiku 5.5 effort medium 30/30 at $0.0024 but content descriptions 3/8 (thinking used the whole
  1,200-token answer -> empty text); Haiku 5.5 effort **low** 30/30 (302-460 characters) at **$0.0015** a product,
  content 8/8 descriptions + 8/8 labels at $0.0009 a group. Before: about $17-24 a day ($14-21 new products,
  ~$1.50 content, ~$1 lookalike). Thinking counts against `max_tokens`: keep effort low, or answers get cut off.
  Owner 2026-12-18 "daily photo matching do it on Haiku. and for single time uses use haiku": **every** Claude
  call in this repo runs on `claude-haiku-5-5` effort low: `lookalike_merge.py` (`DEFAULT_MODEL`, `EFFORT`,
  max_tokens 1000; was Sonnet 5.5 = $2.75/day, 80 calls x ~16.7K photo tokens), `fix_hashtags.py`, and **any
  one-off / scratch script** (no Sonnet/Opus for single-time jobs: the 12-17 review-merge photo check ran 587
  Sonnet calls = $12.27 in one evening). One-off scripts also call `ai_usage.record(r, job)` and print the
  expected cost before a big run. Test 12-18: Haiku low vs the 12-17 Sonnet verdicts on 20 photo pairs, 17/20
  agree (2 Sonnet-yes -> Haiku-no, 1 Sonnet-no -> Haiku-yes), $0.0011 a pair (Sonnet ~$0.035).
- **Spend log** `ai_usage.py`: every call site runs `ai_usage.record(response, job)` right after
  `messages.create` (jobs `new_products`, `content`, `lookalike`, `hashtags`) -> gitignored `ai_usage.jsonl`
  `{at, date, job, model, in, out, cache_read, cache_write, cost_usd}` (list prices in `PRICES`, cache read 0.1x,
  write 1.25x, Haiku over 100K-token prompts $0.50/$2.50; an unknown model -> cost null, "unpriced"). `record()`
  never raises and skips a response without usage (test fakes); conftest points `LOG_FILE` at a tmp file.
  `spend_summary(lines, today)`: today, yesterday, last 7 / 30 days, the last 7 days by job, the last 4 Mon-Sun
  weeks. `python ai_usage.py` prints it.
- **App**: the "AI spend (Anthropic API)" card moves to the Overview (owner 2026-12-18; task #428 took it off the
  Daily tasks tab, whose `collect_daily_status` no longer reads the log). Builder `planner_ui.ai_spend_section`,
  data `collect_ai_spend` (local file only): Today / Yesterday / Last 7 days / Last
  30 days / This week (Mon-Sun) / Last week ($ and calls), a "last 7 days" table Day | New products | Content |
  Lookalike | Other | Total (`_render_table`), note "spend logged since <first day>". The log starts 2026-12-16
  (no history before). The Overview tab also shows it (task #427: "Last day" and "7-day average" only, `overview_ai_spend_card`). Check `ai-spend`. Tests `tests/test_ai_usage.py`.

- **jiter blocked by Windows** (task #470): since 2026-12-24 08:47 Windows Smart App Control (enforcing on this PC)
  blocks the unsigned `site-packages\jiter\jiter.cp314-win_amd64.pyd` ("DLL load failed while importing jiter: An
  Application Control policy has blocked this file"). The anthropic SDK imports jiter at import time, so every
  `import anthropic` failed: 8 test files did not collect and the 07:30 content job's 20 descriptions failed. jiter
  is only used to parse partial JSON while streaming, which this repo never does. `jiter_fallback.py` (stdlib only,
  never raises at import) tries the real jiter and, when it can't load, registers a pure-Python stand-in `jiter`
  (`from_json` via json.loads with a best-effort close of incomplete JSON for `partial_mode`, `cache_clear`,
  `cache_usage`, `LosslessFloat`) in sys.modules. **Every `import anthropic` is preceded by `import jiter_fallback`**
  (auto_translate, content_attributes, content_text, fix_hashtags, lookalike_merge, oysho_daily, run_new_products
  (also in PRELOAD), seo_pipeline/copygen, tests/conftest.py); a new file that imports anthropic must do the same.
  With a working jiter nothing changes. The owner can keep Smart App Control on. Other native packages
  (pydantic_core, greenlet, numpy) still load; if Windows blocks one of those, a shim can't help: the owner must
  allow it or turn Smart App Control off. `python jiter_fallback.py --check` prints `jiter: real` / `jiter: fallback
  (<reason>)` and `anthropic <version> imports OK` (exit 1 when anthropic still fails). Check `claude-client-import`.
  Tests: `tests/test_jiter_fallback.py`.

## Health checks

`health_checks.json` (in this folder) lists what must keep working. Dev Manager runs every check daily at
11:00 (`C:\Git\devmanager\health_check.py`, Task Scheduler `DevManager_DailyHealthCheck`): a failing check
opens a Dev Manager task (Backlog, high priority, so the agents fix it) and the owner gets one Telegram
summary. Checks marked `"pre_merge": true` also run before every Dev Manager merge: if one passes on the base
branch but fails on the task branch, the task goes back to the Coder. (Owner, 2026-12-02: "we develop
something but in the near future it gets broken".)

- A new or changed feature (page/tab, endpoint, scheduled job, report, integration) comes with its check in
  `health_checks.json`, in the same task. Give each check a `why`: what the owner loses if it breaks.
- Never weaken, delete or disable a check to make it pass: fix the cause. A feature retired on purpose gets
  `"enabled": false` plus a `"disabled_reason"`.
- Run one check: `python C:\Git\devmanager\health_check.py --project "Ozon Sales" --check <id> --dry-run`.
  Check kinds (command, http, scheduled_task, file_fresh, log, railway) and fields: the docstring of
  `C:\Git\devmanager\health_check.py`.

What the Ozon checks cover:
- `unit-tests` (pre_merge): `pytest tests`.
- `overview` (**disabled** 2026-12-11 by the owner: it opened a UAT task almost daily for H&M stock/price not
  pushed, which `job-hm-stock` / `log-hm-stock` already cover; re-enable only if the owner asks; `test_health_ms_identity_check.py` expects it disabled with
  its `disabled_reason`, so re-enabling it needs that test changed too): `health_overview_check.py` rebuilds the Overview data like the app's Refresh, then fails on a
  stale source (> 30 h), zero offers / for sale, a brand with zero stock- or price-up-to-date, a missing
  lowest-margin product, or an error in the Overview tab's own helpers (`catalog_margin_card` included, called
  as `fn(snap)` without `now`). (2026-12-02: the Overview silently showed week-old numbers and "price up to
  date 0" after the job that fed it was retired.) **Lowest-margin rule** (task #239), only when the snapshot's
  `sources.overview_metrics` status is ok (otherwise that source is already reported): no top-level
  `lowest_margin` dict → "lowest margin missing from the Overview data (overview_metrics.json has no
  lowest_margin)"; M&S `offers` > 0 but `lowest_margin.brands["M&S"]` has no `offer_id` → "lowest margin: no
  M&S offer with a cost and a live price" (the Lowest margin card's M&S row would be a dash);
  `campaigns.ratio_count` > 0 but `campaigns.lowest_margin["M&S"]` has no `offer_id` → "campaign lowest margin
  missing" (the Campaigns card's lowest-margin row). H&M gaps are not flagged: H&M cost capture belongs to the
  02:00 H&M job (`log-hm-stock`, and H&M price up to date above).
- Per daily job: `job-*` (scheduled task ran in the last 26 h with result 0) and `log-*` (today's log has the
  job's `Done.` summary and `Finished with exit code 0`, no traceback). The two stock .bat files always exit
  0, so only their logs tell the truth. An H&M stock run that H&M blocked (ABORT, exit code 2) and that the
  resume helper started again the same morning (task #375) appends to the same day's log, so
  `log-hm-stock` passes on the retry's own `Done.` and `Finished with exit code 0` lines. Since task #401
  `job-hm-stock` / `log-hm-stock` are disabled (the 02:00 job is retired at go-live), see `job-hm-rolling` /
  `hm-rolling-stock` below.
- `log-content` also fails when the content job stopped itself because yesterday's batch lowered the rating.
- `content-descriptions` (task #396, not pre_merge: it reads live logs): `health_content_check.py` (stdlib,
  read-only, no Ozon, M&S or H&M call; `--date`, `--log-dir`, `--days 7`). (a) Today's
  `content_daily_<date>.log`, per brand the last `Descriptions (M&S|H&M): candidates N offer(s), rewritten M
  offer(s)` line: N > 0 and M == 0 is a PROBLEM (short descriptions with page facts found, none rewritten); no
  log, a log from before the change ("run from before task #395 - not checked") or a `STOP:` line are notes.
  (b) `content_improvement_log.jsonl`: verified, non-dry-run offer entries of the last 7 days with an int
  `annotation_chars` over 500 or under 100 are a PROBLEM (first 5 offer_ids named); entries without the key are
  ignored. (c) (task #398) `new_products_history.jsonl`: the last line dated today or yesterday (its `date`)
  that has a `new_descriptions` dict: `max_chars` over 500 or `min_chars` under 300 is a PROBLEM ("new products
  <date>: descriptions of a-b characters, outside 300-500 ..."); no such line (no translation generated those
  days, or a run from before task #398), no min/max or no file are notes. Prints one line per part, the notes,
  the PROBLEM lines, then `Content descriptions OK` or `Content descriptions: N problem(s)`; exit 1 on a
  problem.
- `claude-client-import` (task #470, not pre_merge): `python jiter_fallback.py --check`, fails when the Claude client
  (anthropic) can't be imported even with the jiter stand-in (see "jiter blocked by Windows").
- `log-fix-errors` needs the fixer's `Done. N with Ozon errors` line and fails on a traceback.
- `ms-identity` (task #346, not pre_merge: it checks live data): `health_ms_identity_check.py` reads the
  last valid line of `stock_update_history.jsonl` and `price_refresh_history.jsonl` (no Ozon or M&S call,
  no writes). It fails when stock `wrong_url_set_to_zero` + `unverifiable_left_unchanged` > 50, stock
  `pages_failed` > 50, prices `urls_failed` + `urls_unverifiable` > 50 (a missing key counts 0, exactly 50
  passes), or a file has no valid line. (2026-12-02..07: ~1,800 M&S offers showed as sold out for 6 days
  while both jobs ended with "Done." and exit 0.)
- `new-products-day-filled` (owner 2026-12-16, not pre_merge: it reads live data): `health_new_products_fill_check.py`
  (stdlib, read-only; `--date`, `--history`) reads the day's last real line of `new_products_history.jsonl`. It fails
  when the run created under 85% (`MIN_SHARE`) of the day's number (plan left, or `plan.quota_left_at_upload` when
  lower), naming what the run recorded, or when `hm_blocked` is set (H&M blocked the slow read, or its Chrome would
  not start). No line for the day or `nothing_planned` passes. Prints one summary line (created of the number, M&S /
  H&M, slow-read pages and groups, the M&S top-up), the PROBLEM lines, then `New products day OK` or `New products
  day: N problem(s)`.
  - **Reasons**: H&M's shortfall first (task #413): when the "H&M/..." values of `plan.allocations` add up to S > 0
    and H&M created C < S, "H&M delivered C of its S" plus ", M&S top-up added T" (`ms_top_up.added` summed) or
    ", nothing made up for it". Then build / M&S time stop, over the quota, H&M skipped, and the top 3 build skips.
  - **A run from before the slow read** (`hm_blocked` but no `hm_slow`): "PROBLEM: H&M blocked the read: ... (N
    product page(s) requested, run from before the slow read)", N = `hm_reads.product_reads`. Lines with `hm_slow`
    keep "H&M stopped the slow read: ... (N product page(s) read before)".
  - 2026-12-16 (03:00 run, old code) gives "H&M delivered 272 of its 945, nothing made up for it" and "102 product
    page(s) requested".
  `job-product-list` is disabled (task removed); `log-product-list` now waits on `OzonSales_DailyNewProducts`.
- `new-products-hm-flood` (task #367, not pre_merge: it reads live logs): `health_hm_flood_check.py` (stdlib,
  read-only, no H&M or Ozon call) counts today's (local date; `--date YYYY-MM-DD`, `--log-dir PATH`)
  `new_products_daily_<date>.log` lines matching `! H&M .*unreadable.*\b(403|429)\b`, i.e. blocked H&M
  reads. It fails ("PROBLEM: the new-products run sent N H&M read(s) that H&M answered 403 on <date> (limit
  40): ...") above `MAX_BLOCKED_READS` (40 = two runs at the stop rule's most). Exactly 40 passes, and so
  does no log for that day ("log-new-products reports a missing run"). Normal days have 0-12;
  2026-12-09 had 1,817. It reads the log, not the history, so a run still going at 11:00 counts too.
  A test runs `hm_candidates` over the real `_next` and counts its log output, so a change to the log
  wording can't quietly make the check pass.
- `ms-stock-coverage` (task #471, not pre_merge: live data): `health_ms_stock_coverage_check.py` (stdlib, read-only;
  `--stock-history`) reads the last valid line of `stock_update_history.jsonl`: `pages_not_read_time_limit` above 20%
  of (`pages_checked` + it) is a PROBLEM, above 0 a note, a missing key 0, no line a PROBLEM; task #472: the last
  line dated before yesterday (`--date`) or the last two runs both stopped at the read limit is a PROBLEM. Ends `M&S
  stock coverage OK` or `M&S stock coverage: N problem(s)`.
- `stock-levels` (task #394, not pre_merge: it reads live data): `health_stock_levels_check.py` (stdlib,
  read-only, no Ozon, M&S or H&M call, no writes) reads the last valid line of `stock_update_history.jsonl`
  (M&S) and `hm_stock_update_history.jsonl` (H&M); `--ms-history PATH` / `--hm-history PATH` override them.
  Task #401 adds a third source, "H&M rolling": the last line of `hm_rolling_stock_history.jsonl` that pushed
  (apply true, not skipped, no error; `--hm-rolling-history PATH`), checked the same way; a missing file or no
  such line is a note ("H&M rolling stock: no run recorded in <file> - not checked"), never a failure.
  For a line with `stock_cap` it fails on `max_stock_pushed` > 2, a `stock_levels` key other than "0",
  "1", "2" with a count above 0, or an `examples[*].stock_after` above 2. A line without `stock_cap`
  (written before task #394) passes with the note "<brand> stock <date>: run from before the 0/1/2 rule -
  not checked", so the merge day raises no false alarm. A file with no valid line fails ("no line in
  <file>"). Output: one line per brand (date, stock_levels, max_stock_pushed), the notes, one `PROBLEM:`
  line per problem, then `Stock levels OK` or `Stock levels: N problem(s)`; exit 1 on a problem.
- `price-ladder` (owner 2026-12-14, not pre_merge: it reads live data): `health_price_ladder_check.py`
  (stdlib, read-only, no Ozon call, no writes; `--ladder PATH`) reads `price_ladder_state.json`. Per brand
  it takes the newest `checked_on`; an entry checked that day with `was_in_stock` true, `stage` < 3 and
  `in_stock_days` >= its step's days (7 at stage 0, 5 at stages 1 and 2, `STEP_DAYS_BY_STAGE`; 7 / 7 / 5 when the
  entry's `on_elastic` is true, `ELASTIC_STEP_DAYS_BY_STAGE`; owner 2026-12-17)
  is overdue (the run should have lowered it): one `PROBLEM:` line per brand with
  the first 5 offer_ids. No `checked_on` anywhere (before the calendar-day rule) passes with a note; a
  missing or unreadable file fails. Ends with `Price ladder OK` or `Price ladder: N problem(s)`; exit 1 on
  a problem. See "The 14 days are calendar days" under "Daily price job".
- `price-verify` (owner 2026-12-15: "i want to see results all good for every product, no mistake or forgotten
  product", not pre_merge: live data): `health_price_verify_check.py` (no Ozon call; `--history`, `--date`) reads
  the newest line of `price_verify_history.jsonl` for today: fails when there is none or its `problems` > 0
  (types named; the offers are in `price_verify_<date>.json`); the offers the job doesn't price are a note with
  their reasons, and so are `campaign_pending_new` (task #418: new products the follow-up handled whose range
  Ozon moved again; one still missing the next day is a problem). See "Elastic Boosting campaign price" under "Daily price job".
  Task #462: today's `price_update_history.jsonl` line (`--price-history`) with Oysho in `skipped_brands` is a
  problem (the reason named); Oysho neither pushed nor skipped (no live Oysho offer, `--exclude-oysho`) is a note.
- `price-management` (owner 2026-12-15, task #423, tab layout task #430, not pre_merge: live data): `health_price_management_check.py`
  (read-only, no Ozon call; `--file PATH`) fails when `price_management.json` is missing / unreadable, older than
  26 h, misses a row of `price_management.ROWS` (an older layout), a group row (ladder price, Elastic Boosting
  price, other campaigns' limit) isn't the sum of its parts for a brand, ladder + Elastic + not priced isn't a
  brand's live offers (M&S, H&M), the ladder and Elastic groups price 0 offers, or the tab's helpers
  (`price_mgmt_cells`, `price_mgmt_row_tag`, `price_mgmt_asof`, `price_mgmt_needs_refresh`, `price_mgmt_summary`,
  `price_mgmt_plan_note`, `price_mgmt_campaign_cells`, `price_mgmt_campaign_note`, and since task #430
  `not_in_campaign_rows`, `elastic_summary_rows`, `other_campaign_in_rows`, `price_mgmt_line`) raise. Campaign summary (owner
  2026-12-16): fails when the file has no `campaign_rows`, or (with an Elastic Boosting summary) a
  `CAMPAIGN_ROWS` row is missing, a group's parts don't add up to it, the boost group differs from "in", or in +
  not in differs from a brand's live offers; no Elastic Boosting campaign on Ozon is a note. Prints the tables,
  then `Price management OK` or `Price management: N problem(s)`.
- `windows-update-restart` (task #352, not pre_merge: it reads this PC's registry): `python
  windows_update_policy.py --check`, see "Windows Update restarts" below. It fails until the owner has run
  `apply_windows_update_policy.bat` as administrator once: that is expected, never weaken or disable it.

- `job-lookalike-merge` / `log-lookalike-merge` (task #407, not pre_merge): `OzonSales_DailyLookalikeMerge` ran
  in the last 26 h with result 0, and today's `lookalike_merge_{date}.log` has `^Done\. Lookalike merge <date>:
  candidates` and `Finished with exit code 0`, no traceback. Both fail until `python install_lookalike_task.py`
  has registered the task.
- `job-hm-rolling` / `hm-rolling-stock` (task #401, not pre_merge: live data). `job-hm-rolling`: the scheduled
  task `OzonSales_HMRollingStock` ran in the last 26 h with result 0. `hm-rolling-stock`:
  `health_hm_rolling_check.py` (stdlib + product_register, read-only, no Ozon / H&M / M&S call, no writes;
  `--history`, `--register`, `--price-history`, `--now`) fails when (a) the newest line of
  `hm_rolling_stock_history.jsonl` finished more than 2 h ago (a skipped run still counts: the job is alive) or
  there is none; (b) a live H&M row of `product_register.json` has its `checks.stock.last_good_at` (never
  checked: its `first_seen`) older than `cycle_hours` + 12 h (84 h; the first 5 named), or the list is missing
  / has no H&M row; (c) today's `price_update_history.jsonl` line (the newest dated today) has no pushed H&M
  (`by_brand["H&M"]`, the skip reason is named) or its H&M `fresh_share` is below 0.80, or there is no line
  today; (d) (task #422) the newest history line that is not skipped, has no error and has a `chrome_window`
  dict says the hidden H&M Chrome took the focus (`foreground_taken`) or still showed a window at the end
  (`visible_at_close` > 0): "H&M Chrome window took the focus / showed on screen in the <at> run". No such
  line (runs from before task #422) is a note in its line ("no run with window data yet ... - not checked"),
  never a failure. One line per part, `PROBLEM:` lines, then `H&M rolling stock OK` or `H&M rolling stock: N
  problem(s)`; exit 1 on a problem. Both fail until the owner registers the task (`python
  install_hm_rolling_task.py`) and, for (b) / (c), until go-live has run a day: expected, as with #351. They
  replace `job-hm-stock` / `log-hm-stock`, disabled (`"enabled": false`, `disabled_reason` "task #399:
  retired, H&M stock is checked every 30 min by OzonSales_HMRollingStock (checks job-hm-rolling,
  hm-rolling-stock)") from the merge on: from then until go-live a blocked 02:00 run is neither restarted
  nor reported (one day at most; prices still run on H&M costs up to 84 h old).
- `size-charts` (owner 2026-12-18, not pre_merge: it reads the built charts): `python size_guides.py --check`
  (read-only: the manifest, the JPEGs and the app's helpers; no Ozon / M&S / H&M call). Fails when
  `size_guides/size_guides.json` is missing or has no chart, a chart's JPEG is missing or not a 1200 x 1600 JPEG, a
  chart has no Russian title, a Turkish -> Russian pair's Russian is empty, has Turkish letters or no Cyrillic (sizes
  and numbers excepted), a chart has no Russian sizes (`ru_sizes`) or was drawn without its drawing
  (`drawing_drawn` false) or its smallest text (`min_text_px`) is under 21 px or not recorded (owner: no small text),
  an unknown status, the build's `problems` (a category without a chart) or `untranslated`
  are not empty, or the Size Charts tab's helpers fail (or show no Russian sizes). Ends `Size charts OK` or `Size
  charts: N problem(s)`.
- `ru-size-rules` (owner 2026-12-19, not pre_merge: it reads the built charts and the push log): `python
  ru_size_rules.py --check` (read-only, no Ozon call). Fails when `ru_size_rules.json` is missing or not a rules
  file, a row's Russian size is not an even number 38-80, a worked-out row ("kept") is not a size its tables
  accept, a chart's sizes do not rise with the body, a row of `ru_size_approved.json` is changed or gone from the
  rules, a size chart photo of a category with a body-size rule was built before the rules (`ru_rules` in the
  manifest) or shows another Russian size than its rule (`ru_rule_sizes`), or `size_chart_push_log.jsonl` has
  verified size changes while `ru_size_rules.NEW_PRODUCTS_LIVE` is False. No manifest is a note. Ends `Russian
  size rules OK` or `Russian size rules: N problem(s)`.
- `product-db` (task #436, not pre_merge: it reads live data): `health_product_db_check.py` (stdlib + product_db,
  a read-only connection, no site or Ozon call, no writes; `--db PATH`, `--now ISO`). Fails when
  `product_db.sqlite` is missing, not a readable product database, its last sync (`meta.last_sync_at`) is missing
  or older than 26 h (exactly 26 h passes), M&S or H&M has no rows, or a row has a status outside the six (count
  and first 5 keys named). Prints one line per brand ("M&S: 9,645 products - on_ozon a, ready b, ..."), the last
  sync, the last sync's notes, `PROBLEM:` lines, then `Product database OK` or `Product database: N problem(s)`.
  It fails until the database is first built (`python product_db.py`, or the next 00:10 job).
  Task #437, for a database it could read (`tab_check`): it runs the Product DB tab's helpers on it (`load_view`,
  `progress_summary`, `db_rows`, `progress_text`, `db_asof`, `filter_options`) and prints one `Product DB tab
  <M&S | H&M | Total>: codes found ..., details read ..., ...` line each plus `Product DB tab: database as of ...,
  N of N products`. Fails when a helper raises ("Product DB tab: a helper failed (...)"), a brand or the total has
  no progress entry, one of the six bars is missing or has no text, a percentage is outside 0-100, a filter has no
  choices, or the table shows fewer rows than a brand has.
  Task #439 (`mapping_check`): also fails when a product with fresh details (read in the last 14 days,
  supported, not on Ozon, not gone) has no category / size / colour map status after a remap has run, a map
  status is outside its allowed set (first 5 keys named), or the mapping worklist can't be built. Since the
  category status is set at every sync, it also fails when a product that is not on Ozon and not gone (with or
  without details) has no category map status after a remap has run. Notes, not failures: a database from
  before the map columns, no product with details yet, and products with details waiting for their size /
  colour status while the last remap had no dictionaries (meta `mapping.dictionaries` false:
  `ozon_dictionaries.json` is written by the 00:10 new products job; the note names the file and asks for no
  command); once a remap ran with dictionaries a missing status is a problem. Prints `category status: N
  product(s) not on Ozon have one`, `map status: N of M product(s) with fresh details mapped - category ok a,
  sizes ok b (partial c), colour ok d, ready e` and `mapping worklist: G group(s): ...`. The live check keeps
  failing with "product_db.sqlite missing" until the first 00:10 job after the merge has built the database
  (the same on main since task #436); verify a branch on a `--demo-db` database with `--db`.
- `new-products-db-plan` (task #440, not pre_merge: it reads live data): `health_db_plan_check.py` (stdlib +
  product_db / product_rules / daily_plan + planner_ui's pure text helpers; a read-only connection and the saved
  rules, no site or Ozon call, no writes; `--db PATH`, `--rules PATH`, `--now ISO`). Fails when the database is
  not usable for a plan (`product_db.usable_for_plan`: "the New Product Adding tab is planning from the site
  list: <reason>"), the plan helpers fail, tonight's plan is above the day's number or the H&M limit, a category's
  tonight + reserve is above its ready offers, the reserve is above its target, a never category is planned, a
  product is both planned and reserve (`product_rules.db_plan_problems`), or the tab's cell / summary helpers
  raise or give no text. Prints `DB plan (database as of ...): ready N product(s) / M offer(s); tonight a of b
  offer(s) from c product(s); reserve r of t; waiting for details x, for mapping y`, the categories running out,
  `PROBLEM:` lines, then `DB plan OK` or `DB plan: N problem(s)`. It fails until the database exists and has its
  first ready products (the 00:10 job after the merge, the details task registered, the dictionary cache
  written): expected, like `product-db`; verify a branch on a `--demo-db` database with `--db`.
- `job-product-details` / `product-details` (task #438, not pre_merge: live data). `job-product-details`: the
  scheduled task `OzonSales_ProductDetails` ran in the last 26 h with result 0. `product-details`:
  `health_product_details_check.py` (stdlib + product_db + the reader's queue rules, read-only, no site or Ozon
  call; `--history`, `--db`, `--state`, `--now`) fails when (a) the newest line of
  `product_details_history.jsonl` (a skipped run counts) is more than 3 h old or there is none, not applied
  00:05-07:30; (b) H&M was stopped for today after 3 blocked groups in a row (the state file or one of today's
  history lines); (c) M&S has products due now (urgent / medium categories) and no M&S product got a good read
  in the last 26 h, or the same for H&M with 48 h (nothing waiting passes), or the database is missing. One line
  per part, `PROBLEM:` lines, then `Product details OK` or `Product details: N problem(s)`. Both fail until the
  task is registered (automatically by the H&M rolling job's `ensure_scheduled_tasks.py`) and the first runs
  have read something: expected.
- `product-weekly-check` (task #442, not pre_merge: it reads the saved report): `python product_weekly_check.py --check`
  (read-only: no database write, no Telegram, no network; `--report PATH`, `--now ISO`). Fails when
  `product_weekly_report.json` is missing or unreadable, its `built_at` is older than 8 days (exactly 8 passes) or
  unreadable, M&S or H&M is missing or lacks an int new / reopened / gone / queued_for_reread / ready, or the
  Weekly check card helper fails / shows nothing for a valid report. Prints a summary line, `PROBLEM:` lines, then
  `Weekly product check OK` or `Weekly product check: N problem(s)`. It fails until the owner has registered the task
  and the first Sunday run has written the report: expected.
- `products-list` (task #400, not pre_merge: it reads live data): `health_products_check.py` (stdlib,
  read-only, no Ozon, M&S or H&M call, no writes; `--register PATH`, `--live-ids PATH`). Fails when
  `product_register.json` is missing or corrupt or its `built_at` is older than 26 h (or unreadable); when
  a brand with live offers in `catalog_live_offer_ids.json` has 0 rows; when a brand's row count is off its
  live products computed from that file (H&M: outside ±10% of the live 10-digit articles; M&S (task #467): the
  rows are product pages, one per colour since the 2026-12-22 colour check, so they must lie between the live
  T-codes -10% and the live colour groups (offer_id without its size token) +10%; 2026-12-23: 5,305 rows,
  4,216 T-codes, 5,699 colour groups; the M&S line prints both counts); or when the
  tab's helpers `products_summary` / `products_rows` raise or return nothing for a brand with rows. A
  missing live-ids file is a note (not compared); a brand without rows is a problem anyway. Prints one line
  per brand, notes, `PROBLEM:` lines, then `Products list OK` or `Products list: N problem(s)`; exit 1 on a
  problem. It is listed before `stock-levels` (the stock-levels tests keep that one last). It fails until
  the list is first built (`python product_register.py`, or the 01:00 M&S stock job).

## Windows Update restarts (owner decision 2026-12-09, task #352)

2026-12-09 at 03:59 Windows Update restarted the PC and killed the 03:00 new-products run (no new offers that
day). The owner chose: **never restart while I'm logged on**. The daily jobs are Interactive, so they only run
while the owner is logged on. Policy: five REG_DWORD values under ONE key,
`HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU`: `NoAutoUpdate` 0, `AUOptions` 4 (auto download,
scheduled install; `NoAutoRebootWithLoggedOnUsers` only works with it), `ScheduledInstallDay` 0 (every day),
`ScheduledInstallTime` 12 (noon; with AUOptions 4 the default is 03:00, in the night jobs),
`NoAutoRebootWithLoggedOnUsers` 1. Updates still download and install; only the restart waits for the owner
(Settings shows "Some settings are managed by your organization"). A logged-off PC or a compliance deadline
policy can still restart.
- `windows_update_policy.py` (stdlib `winreg`; reader/writer/admin check injectable for tests). `--check`
  (default) is read-only, no admin: exit 0 with "OK: Windows Update will not restart this PC while a user is
  logged on (policy set)", else exit 1 with one `PROBLEM:` line per missing or wrong POLICY value (or
  `AlwaysAutoRebootAtScheduledTime` 1) and "Windows may restart the PC during the 01:00-08:30 jobs (2026-12-09
  03:59). Fix: right-click apply_windows_update_policy.bat -> Run as administrator, once." `--apply` exits 2
  and writes nothing without admin (`shell32.IsUserAnAdmin`); with admin it writes ONLY the five values under
  that key, prints each before -> after, then runs the check. It never touches another key or a service.
- **Apply** (owner, once): right-click `apply_windows_update_policy.bat` → Run as administrator (started
  normally it re-launches itself elevated through UAC), then read the result and press a key. Agents never
  run `--apply` or the .bat.
- **Undo**: delete those five values (e.g. regedit, or `reg delete
  "HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU" /v NoAutoRebootWithLoggedOnUsers /f`, and the
  same for the other four) as administrator; the check then fails again.

## Daily pipeline (legacy `daily_run.py`, retired 2026-11-30)

1. **Category discovery** (`category_priority.py`) — walks
   `category_priority.csv` (priority-ordered) queuing not-yet-live product
   URLs into `product_urls.txt`, until either every category is checked or
   the day's **plan** is covered: `daily_plan.remaining_today()` (plan total,
   default 500 new offers, minus what's already in `new_items_submitted.json`
   today, capped by the remaining `daily_create` quota). The target is
   counted in estimated **offers** (in-stock size variants per product), not
   URLs, and aims `DISCOVERY_OVERSHOOT_FACTOR` (1.2×) over, because the
   upload's dedup checks drop some. Per-category allocations from
   `daily_plan.json` are respected: a full (or unallocated) category only
   gets more when `fill_remainder` is on and the total still has room.
   Per-category "found, not live" counts are merged into
   `category_inventory.json` under `discovery_found`. The upload is the hard
   cap; overflow goes to `deferred_items.json`. Business instruction,
   2026-11-24: aim for the daily plan, not the whole quota — this replaces
   the 2026-09-01 "walk until the whole quota is filled" rule.
2. **Crawl** (`crawler.py`) — fetches full detail for whatever's newly queued.
3. **Stockout re-check** (`recheck_stockouts.py`) — re-fetches pages behind
   previously zero-stock-skipped sizes so a restock gets uploaded. Has a
   3600s timeout in `daily_run.py`; frequently times out on it — not a real
   failure, just under-provisioned.
4. **Auto-translate** (`auto_translate.py`) — Claude-generated Russian listing
   content for anything not yet in `ozon_translations.py`. Timeout in
   `daily_run.py` is 3 hours (raised from 30min after the daily quota jumped
   250→2000 and translation volume grew to match).
5. **Upload** (`upload_to_ozon.py`) — pushes new/updated products to Ozon.
6. **Verify** (`check_upload_status.py`).
7. **Stock sync** — `update_stocks.py` (today's rows) then
   `refresh_live_stock.py` (every live M&S-sourced product regardless of
   whether it was touched today).
8. **Price refresh** (`refresh_prices.py`) — tracking-only, does not push to
   Ozon. Answers "do we have daily M&S price history" (business instruction,
   2026-09-02).
9. **Campaign enrollment** (`enroll_campaigns.py`) — sweeps in-stock, healthy-
   margin products into active Ozon campaigns. See Margin rule below.
10. **Campaign margin re-scan** (`rescan_campaign_margins.py`) — re-checks
    every *already-enrolled* product's live price (Elastic Boosting's
    `current_boost` drifts after enrollment) and removes/re-homes anything
    that's drifted past the margin threshold.
11. **Catalog margin report** (`catalog_margin_report.py`) — read-only, covers
    every live in-stock product, campaign or not.
12. **Content rating** (`content_rating.py`, 1800s timeout) — read-only
    snapshot of Ozon's per-SKU content rating. See Content rating below.
13. **Content improvement** (`improve_content.py`, 3600s timeout) — builds
    and pushes the missing content for the lowest-rated (article, color)
    groups. Neither content step fails the run; a failure/timeout shows as
    `content status unknown` in the summary line, otherwise e.g.
    `content: avg 63.2, 120 groups improved`.
14. **Auto-added campaign check** (`check_auto_added_campaign_products.py`) —
    detects (log-only) any campaign product Ozon added itself
    (`add_mode != "MANUAL"`) rather than through step 9. See note below.
15. **Account snapshot** (`account_snapshot.py`, 600s timeout) — read-only,
    offline: rebuilds `account_snapshot.json` (`"version": 2`, the Ozon
    Sales app's Overview data). Keys: `brands` (M&S, H&M, Oysho, Other) / `total` (per brand `offers`,
    `for_sale`, `live_ids_count`, `stock_up_to_date`, `price_up_to_date`),
    `up_to_date` (`hours: 24`, `runs`), `notes`, `warehouses` (per label
    `skus`, `by_brand`, `price_count`, `avg_price` / `min_price` /
    `max_price` in USD), `offers_by_warehouse`, and `campaigns` / `sales` /
    `lowest_margin` / `metrics_built_at` copied as they are from
    `overview_metrics.json`.
    Inputs: `catalog_status.json`, `catalog_live_offer_ids.json`,
    `catalog_live_prices.json` (each live SKU's Ozon `price.price`),
    `warehouse_assignments.json`, `overview_metrics.json`,
    `stock_update_history.jsonl`, `price_update_history.jsonl` and
    `hm_stock_last_run.json`. **24h up-to-date rule** (`UP_TO_DATE_HOURS`)
    for price; **stock uses 72h** (`STOCK_UP_TO_DATE_HOURS`, owner
    2026-12-18, `up_to_date.stock_hours`, card "Stock up to date (72h)"):
    M&S stock = the newest `stock_update_history.jsonl` run that finished in
    the last 72h → min(`products_pushed_ok`, M&S live); M&S price = the same
    with `price_update_history.jsonl`, using the line's
    `by_brand["M&S"]["pushed_ok"]` when it has `by_brand` (newer lines'
    top-level `pushed_ok` is the all-brand total) and the top-level
    `pushed_ok` for older M&S-only lines; H&M price = the same newest-run-
    in-24h rule with `by_brand["H&M"]["pushed_ok"]`, capped at H&M live
    (no longer always 0). A line without `by_brand["H&M"]`, or with
    `hm_pushed` false, has no H&M count; none in the window → 0 with the
    note `notes.price_up_to_date["H&M"]` = "prices not pushed in the last
    24h". `up_to_date.runs` has `price_ms` and `price_hm`. H&M stock = live
    H&M offer_ids with a numeric `stock` in `hm_stock_last_run.json` if its
    `date` is within 72h (capped at H&M offers), only when the run pushed
    (task #329): `refresh_hm_stock.py` writes the file before its ABORT /
    dry-run return with the additive keys `apply` and `pushed` false, and
    again with `pushed` true once the `--apply` push step has run
    (`date` / `decisions` / `read_failed_products` unchanged, also read by
    `catalog_status.py` and `task_status.py`). `pushed` false (abort or dry
    run) → 0 with the note `notes.stock_up_to_date["H&M"]` = "H&M stock not
    pushed in the latest run" (`HM_STOCK_NOT_PUSHED`), and the `overview`
    health check reports it; files without the key keep the old count;
    `up_to_date.runs.stock_hm` adds `pushed` (null when absent). So a manual
    `refresh_hm_stock.py` dry run makes the Overview show H&M stock 0 until
    the next 02:00 run. Task #401: the H&M rolling job merges its decisions
    into that file, each with its own `at`; when any decision carries `at`,
    only decisions whose `at` is within the 72h count, so H&M
    "stock up to date (72h)" is the products checked in one full rolling
    cycle (every product within 72 h). **Offers from the fresher
    list** (task #230): when `catalog_live_offer_ids.json`'s `built` is
    strictly newer than `catalog_status.json`'s (both must parse; the 10:00
    `catalog_status.py` is retired, the list is refreshed daily by
    `run_new_products.py` and the app), `offers` per brand and total =
    `live_ids_count`, so every up-to-date cap uses it too;
    `sources.catalog_status.used_for_offers` is false (true when
    catalog_status is used, null when missing/corrupt) and `notes.offers` =
    "offers from live list (catalog_status older)". `for_sale` always comes
    from `catalog_status.json`. Equal/older/unparseable stamps or a missing
    catalog_status keep the old behaviour. Other price and Other stock are 0 (no such run
    exists, note "no price run" / "no stock run"). **Oysho** (task #461): offer ids starting
    `OYSH-` / `OYS-` (`daily_plan.OYSHO_PREFIXES`) are their own brand on the Overview only:
    `daily_plan.overview_brand(oid)`, used by `catalog_status.brand()` (catalog_status.json
    `brands` adds "Oysho") and `account_snapshot`'s live-id / warehouse counts.
    `daily_plan.brand_for_offer_id` still returns "Other" for them, so the price, stock,
    price-management and new-products jobs are unchanged. Oysho price up to date = the H&M
    rule over `price_update_history.jsonl`'s `by_brand["Oysho"]["pushed_ok"]` (the price job
    prices Oysho since task #462; `oysho_pushed` false = no count), newest run within 24h,
    capped at Oysho live, else 0 with "prices not pushed in the last 24h" (task #463; `up_to_date.runs.price_oysho`); Oysho stock = the newest
    `oysho_history.jsonl` line (`oysho_daily.py --apply`, no error) that finished within 72h
    and pushed stock (`stock.decided` when `stock.pushed`, plus `new.stock_pushed`;
    `oysho_stock_pushed()`), capped at Oysho live, else 0 with "no stock run"; `up_to_date.runs`
    adds `stock_oysho`, `sources` adds `oysho_history` (a missing file is "ok": no run yet). An
    older catalog_status.json without "Oysho" gives Oysho offers null and the total sum leaves
    it out. Totals stay the sum of the brands. No run in the window →
    0; a missing/corrupt source → null.
    These are approximate (run summaries, not per-SKU stamps). It never
    fails the run: a failure or timeout is an attention line, and the Daily
    tasks tab shows it as a warning. `catalog_status.json` and the two
    `catalog_live_*.json` files are written by `catalog_status.py`, not by
    daily_run, so at 4am the snapshot is only as fresh as those files; the
    10am `MandsOzonDailyReport` launcher refreshes them and rebuilds the
    snapshot again (see below).
16. Log to `TASKS.md`, commit & push, post summary to GitHub issue #13.

Other scheduled tasks (Windows Task Scheduler): `MandsOzonQuotaTopup` (5am),
`MandsOzonTodaysStockCheck` (6am, runs `check_todays_stock.py` — a narrower,
faster stock push scoped to just today's new offer_ids, for products that
clear moderation between the 4am run and later in the day),
`MandsOzonDailyReport` (10am), `MandsOzonQuotaFill` (10:15am, runs
`fill_remaining_quota.py` — if the day's plan (default 500 new offers) isn't
met yet and quota remains, finds and uploads more; if the plan is already
met it logs "Daily plan (N) already met — nothing to fill" and stops before
crawling). The 5am top-up and 10:15 fill both run `upload_to_ozon.py`, so
they share the same daily plan cap as the 4am run. The daily TASKS.md /
GitHub summary line includes `plan N/500 created`.
`MandsOzonDailyReport` (`daily_report.py`) also sends a short Telegram
summary (4am run state from `daily_run_status.json`, failed steps, new offers
vs. plan, content, stock/campaigns/sales); it needs `TELEGRAM_BOT_TOKEN` /
`TELEGRAM_CHAT_ID` in `.env`, otherwise it logs "Telegram not sent: not
configured". Since task #90 it also writes `overview_metrics.json`
(gitignored, atomic, `"version": 1`: `built_at`, `campaigns` = live SKUs in
campaigns + avg/min/max M&S cost ÷ action price %, `sales` = the last 48 h
(task #427, `sales_window_48h()`: now - 48h → now; it was local midnight
yesterday → run time, "34h"; `sales_window_34h` / `get_sales_34h` stay as
aliases): revenue, orders, units, SKUs, avg M&S cost %, small/regular
warehouse %, brand %, top category, plus the additive keys `window_hours` (48),
`max_cost_pct` = `{pct, offer_id, brand}` (the HIGHEST cost ÷ sale price %
among the sold units with a cost: M&S cost from price_history, H&M from
hm_price_history, same USD/TRY rate; null when none has a cost) and
`campaign_units_pct` (% of counted units whose offer_id is enrolled in an
active campaign at refresh time, from `get_campaign_metrics()`'s
`.enrolled_offer_ids`, which is never written to the JSON; null when unknown;
an approximation, since Ozon's posting list doesn't say which sale came through
a campaign). A failure there
never stops the report; the GitHub/Telegram content is unchanged (24h).
**Lowest margin** (task #237): `lowest_margin` (top level) = per brand
(M&S, H&M; Other has no cost) the live offer with the HIGHEST cost ÷ sale
price % (`{offer_id, ratio_pct, cost_usd, price_usd}`, ties → smallest
offer_id), cost from `price_history.jsonl` / `hm_price_history.jsonl`, price
= Ozon `price.price` from the local `catalog_live_prices.json` (no new Ozon
call; missing/corrupt file → null), plus `live_prices_built` and
`ratio_count`; `campaigns.lowest_margin` = the same per-brand entry over
enrolled offers at their `action_price` (avg/min/max stay M&S-only).
After `daily_report.py`, `run_daily_report.bat` runs `catalog_status.py`
(read-only: live ids, stock, prices → `catalog_status.json`,
`catalog_live_offer_ids.json`, `catalog_live_prices.json`) and then
`account_snapshot.py`, all logged to the same `daily_report_YYYY-MM-DD.log`.
The bat's exit code stays `daily_report.py`'s; the two refresh steps'
failures are only logged. This uses the existing task, no new scheduled
task.

## Ozon Sales app & daily plan (`planner_ui.pyw`, `daily_plan.py`)

**Ozon Sales app** (`planner_ui.pyw`, Desktop shortcut "Ozon Sales" via
`install_desktop_shortcut.py`, see "Launching the app" below): a tabbed
tkinter window with seven tabs (the seventh, **Size Charts**, is described in "Size charts in Russian"; the sixth, **Price Management**, is described below; the fifth, **Product DB** (task #437), is described in "Product DB tab" under "Product database"; the fourth, **Products**, is described in "Product list
(`product_register.py`) and Products tab" below):

- **Overview**: account snapshot from `account_snapshot.json`. The 4am
  daily_run (step 15) and the 10:00 `MandsOzonDailyReport` job that used to
  build it and its inputs are **retired** (2026-11-30); since task #232 the
  Overview data comes from `overview_refresh.py` (see below), run by the
  Refresh button and automatically on open when the data is older than 26h.
  KPI cards
  (Total SKUs, For sale, Stock up to date (72h) / Price up to date (24h), each split
  M&S / H&M / Oysho / Other with its % of total SKUs; `OVERVIEW_BRANDS`, Oysho since task #461 in its
  `BRAND_COLORS` pink, an older snapshot without Oysho shows "—"), Brands (SKUs / for sale, one row per
  brand plus Total), Warehouses (live SKUs, avg/min/max
  live price in USD), a "Sales last 48 hours" card and an "AI spend
  (Anthropic API)" card (task #427; the Campaigns card was removed from the tab,
  `campaign_card()` stays for the disabled `overview` check). The sales card
  lines: Revenue, Orders, SKUs, Avg cost/sale, "Warehouse small / regular" and
  "Brand sale %" as whole numbers (`fmt_pct0`), "Max cost/sale (sold)" ("58%
  (MS-...)", from `sales.max_cost_pct`), "Sold from campaigns" (whole %, from
  `sales.campaign_units_pct`), Top sold category. The AI spend card
  (`overview_ai_spend_card(ai_usage.spend_summary())`, pure, read by
  `collect_ai_spend()` in `load_local()`, local file only) shows exactly "Last
  day" (yesterday's $ and calls) and "7-day average" (last 7 days ÷ 7, $ per
  day), or "nothing logged yet". The Brands table's For sale cells read
  "12,345 (85%)" (`for_sale_text`: for sale ÷ that brand's SKUs, whole number,
  "—" when SKUs are 0 or unknown; the Total row the same). The sales card is
  (from `overview_metrics.json`, copied in as
  `campaigns` / `sales` / `metrics_built_at`; caption "updated on Refresh ·
  <window>", warning colour past 26h, and "No sales/campaign data yet:
  click Refresh" until it has run), plus "data as of"
  and any source that isn't ok. **"data as of"** (task #238) is 12pt bold
  (`ASOF_FONT_SIZE`): green (`STATUS["good"]`) only when `built_at` is at
  most 24h old (`DATA_AS_OF_FRESH_HOURS`; exactly 24h is still green) and no
  input is old (`stale_inputs`), otherwise red (`STATUS["critical"]`), also
  when `built_at` is missing; the text adds " (older than 24h)" when it is
  older or missing. The 26h `SNAPSHOT_STALE_HOURS` still drives the
  auto-refresh, the metrics cards and old inputs. **Lowest margin** (task
  #238, data from task #237): a "Lowest margin (cost / live price)" card
  under Warehouses (`catalog_margin_card`, snapshot `lowest_margin`) with
  one row each for M&S and H&M. Data keys (written by `daily_report.py` into
  `overview_metrics.json`, copied unchanged into `account_snapshot.json`):
  top-level `lowest_margin` = `{live_prices_built, ratio_count {M&S, H&M},
  brands {M&S, H&M: entry | null}}` (cost ÷ live Ozon `price.price`) and
  `campaigns.lowest_margin` = `{M&S, H&M: entry | null}` (cost ÷
  `action_price`), entry = `{offer_id, ratio_pct, cost_usd, price_usd}`;
  either is null until a Refresh has run with the task #237 code, and the
  `overview` health check reports a missing one (see Health checks). Rows: Brand |
  Cost/price (%) | Offer ID | Cost / price ("$25.56 / $53.27"), caption
  "highest cost ÷ live Ozon price per brand · N M&S / N H&M SKUs with a
  cost", same 26h stale handling as the other metrics cards (like Sales, the
  age line only when stale), "No margin data
  in the last refresh: click Refresh" when it's missing. **Layout**: under
  the KPI cards two independent column stacks, left Brands, Warehouses,
  Lowest margin and right Sales, AI spend (the last card of each stretches),
  so the tab fits the default 1180x780 window, also with two warning lines.
  The body scrolls (Canvas, mouse wheel) when the window is shorter, e.g. at
  the 980x640 minimum, with a scrollbar only then. The (no longer drawn) Campaigns card
  adds "Lowest margin (cost / campaign price)" rows (`campaign_card`'s
  `lowest`, from `campaigns.lowest_margin`) under its three unchanged lines.
  One click on either card's Offer ID copies the full offer_id (the shared
  `_WidgetHelpers._copy_offer`, same as the Daily tasks examples: a
  hand-cursor Label, not a Button, so Refresh stays the Overview's only
  button; "copied <offer_id>" for 2 s). The pure helpers
  (`lowest_margin_rows`, `catalog_margin_card`) never raise. Each KPI card shows the
  snapshot's `notes` for it, e.g. "H&M: prices not pushed in the last 24h ·
  Other: no price run" (H&M price is counted from the H&M part of the price
  run, see step 15; H&M prices are pushed daily since 2026-12-03 (task #234), so a 0
  now means a real problem: an H&M skip (freshness, or a failed creation-date read on
  H&M's ladder start) or `--exclude-hm`). Products, articles,
  unparsed, sizes and catalog freshness are no longer shown (snapshot v2).
  **Refresh** (task #232) runs `overview_refresh.py` (task #231, read-only
  toward Ozon; app timeout 40 min, worker thread, status "Refreshing from
  Ozon (catalog, campaigns, sales) since HH:MM… (takes several minutes)",
  then "Refreshed HH:MM: overview_refresh.py ok", naming any step that
  failed), which rebuilds every input and then the snapshot:
  `catalog_status.py` (live ids, stock, prices → `catalog_status.json`,
  `catalog_live_offer_ids.json`, `catalog_live_prices.json`) →
  `daily_report.py --overview-metrics-only` (campaign + 48h sales reads →
  only `overview_metrics.json`: no GitHub post, Telegram or report
  history) → `account_snapshot.py` (offline), each step in its own
  subprocess (timeouts 15/15/5 min, a failed step doesn't stop the next).
  Exit 0 iff the snapshot step succeeded; one line per run in gitignored
  `overview_refresh_history.jsonl`. All of these outputs are gitignored
  state files. Footnote: "Refresh reads Ozon (read-only) and rebuilds the
  snapshot."
  **Auto-refresh on open** (task #232): the first check after the cached
  snapshot is drawn (100 ms) starts the same full refresh, once per app
  session, when the pure `needs_auto_refresh(state, snap, now)` is True:
  snapshot missing/corrupt, `built_at` older than 26h
  (`SNAPSHOT_STALE_HOURS`), or one of the inputs the refresh rebuilds
  (catalog_status, live_offer_ids, live_prices, overview_metrics) is old,
  so a fresh `built_at` can't hide old Ozon data (an old `hm_last_run`
  alone doesn't trigger it: only the 02:00 H&M job renews it).
  **Old inputs**: the pure `stale_inputs(snap, now)` lists every source
  with status ok whose own stamp (`built`; `date` for `hm_last_run`,
  date-only = end of that day) is over 26h old or missing/unparsable, e.g.
  "catalog_status (2026-11-26 11:51)"; the tab shows them as "Old inputs
  (over 26h): …" under "Sources not ok", and "data as of" turns red.
  **Offline rebuild** (task #229, unchanged): on open (when no full refresh
  starts) and every 15 min it calls the pure
  `snapshot_needs_rebuild(snapshot, SNAPSHOT_INPUT_FILES, now)` (True when
  missing/corrupt, `built_at` over 1h old, or any input file such as
  `price_update_history.jsonl` modified after `built_at`; never raises) and
  runs just `account_snapshot.py` on the same worker-thread path (never two
  runs at once), status "Auto-refreshed HH:MM: account_snapshot.py ok".
- **Daily tasks**: `task_status.py` → `schtasks /query /fo CSV /v` +
  `daily_run_status.json` + the run-history files. One scrollable card per
  scheduled task (display names: "MS stock update", "H&M stock update",
  "Price update"), each with next/last run, result and the counts from
  its latest run (three stock counts on the two stock cards, six on the
  others). No latest-daily-run panel, step table or stale banner.
  View-only (see Task status below).
- **New Product Adding** (the app opens on this tab; it was called
  "Prioritization", the class is still `PrioritizationTab`, alias
  `NewProductAddingTab`): the quota / today's plan / deferred / brand
  cards (live `/v4/product/info/limit` read, `catalog_status.json`), then
  a scrollable table from `new_product_plan.build_rows()` over
  `category_inventory.json` + `new_product_plan.json`: Brand | Sub category
  (Ozon type label) | Priority (Very high … Very low, default Medium;
  changing it re-sorts the rows) | Total URLs | Eligible URLs (not live:
  crawled + found by the walk) | URLs to add (int entry, warning colour
  above eligible, invalid input is reverted) | Add all (eligible) / Add half
  (eligible // 2). H&M is one read-only row ("—", no add pipeline yet /
  website check pending). **Save** writes gitignored `new_product_plan.json`
  (`new_product_plan.save_plan()`, atomic, `{"version": 1, "categories":
  {"M&S/Pajama": {"priority", "urls_to_add"}}, "updated_at"}`, no per-day
  overrides; disabled while `validate_plan()` reports errors). These
  targets are **saved only**: discovery and the upload still follow
  `daily_plan.json` (offers) until a backlog task wires them in. **Add a new
  website** opens a form (URL + description → Create epic) that calls
  `new_sources.create_request()` on the UI thread (small local writes; see
  New product sources below): a record in `new_source_requests.json` and an
  `EPIC:` block under `## Todo` in TASKS.md, which the 4am run commits. The
  URL is never fetched and no GitHub issue is created. Below that: the
  `daily_plan.json` editor (day, total, fill remainder, Save, Clear
  override) and a collapsed **Daily plan allocations (offers)** section
  with the old per-category offer-allocation table and Spread evenly / By
  pool size.
- **Price Management** (owner 2026-12-15, `PriceManagementTab`, last tab; redesigned for the rule of 2026-12-17,
  task #423; layout of task #430, owner 2026-12-18). **What the tab shows now** (task #430): no "Price rule" box
  and no "Prices today" table any more (`PRICE_RULE_NOTE` stays on the Daily tasks price card). First table
  **Products not in campaigns** (Reason | M&S | H&M | Oysho | Other; Oysho since task #462; `price_management.not_in_campaign_rows(doc)`, also
  `planner_ui.not_in_campaign_rows`): a bold "Not in Elastic Boosting (total)" row (`el_out`) with its six reasons
  (`EL_OUT_PARTS`), then one bold "<title>: offered, not in" row per other active campaign. Then a short **Elastic
  Boosting** table (`elastic_summary_rows(doc)`, 6 rows): In the campaign (`el_in`), at 2.4x / 2.3x / 2.2x step
  (the three `el_in_step_*`), at Ozon's 55% price (`el_in_deep`), other price (floor + own + kept), boost now
  "55% / 25-54% / under 25%" as "a / b / c" per brand (the row's `parts` holds the numbers), Not in the campaign
  (`el_out`); followed by one "<title>: in the campaign" row per other campaign (`other_campaign_in_rows`). Under
  them one line, `price_mgmt_line(doc)`: live offers per brand · plan date / quarantine
  (`price_mgmt_campaign_note`) · active campaigns. All built from the saved `campaign_rows`; pure, never raise, []
  on an old / empty / broken doc (the table then reads "No campaign summary yet: click Refresh."). The
  price-management check also calls them. The file still holds the "Prices today" data below (`ROWS`; the
  helpers `price_mgmt_cells` / `price_mgmt_row_tag` / `price_mgmt_summary` / `price_mgmt_plan_note` stay for the
  check and `--print`). The data, as before: **Prices today** (rule of 2026-12-17): Price | M&S | H&M | Other, offers live on Ozon (one per size), bold group
  rows with the sum of their indented parts (`price_management.ROWS`, (key, label, level), 17 rows; `ROW_GROUPS`):
  **Ladder price (not on Elastic Boosting)**: Step 1 4x (0-7 unsold days) / Step 2 3x (after 7) / Step 3 2.7x
  (after 12) / Step 4 2.5x (after 17, stays) = `stage_0..3`; **Elastic Boosting price**: A 2.4x (first 7 unsold
  days) / A 2.3x (after 7) / A 2.2x (after 14) (`el_step_24/23/22`), B Ozon's 55% price (`el_deep`), C 2.2x cost
  when Ozon's 55% price is lower (`el_floor`, entered or not), its ladder price (`el_own`); **Not priced by today's
  price job** (`not_priced`); **Other campaigns: limit price (cost / 0.48)**: at / above / below the limit
  (`campaign_at_limit` / `campaign_above_limit` / `campaign_below_limit`). Each live M&S / H&M offer is in exactly
  one of ladder / Elastic / not priced, by `price_plan.json` (what the 05:00 job pushed: kind step -> the step row
  by its stage, 2+ -> 2.2x; deep / floor / own; any other kind (not_eligible, an older plan's shallow / none) -> the
  ladder step of the plan row's stage, else the ladder entry's, else 0; not in the plan's offers -> not priced).
  Without a plan the ladder entry's `on_elastic` picks the Elastic step rows or the ladder rows (no entry: not
  priced). Other is never priced by the job: "-" in those three groups. The limit rows count every brand but only
  campaigns OTHER than Elastic Boosting (the rule: other campaigns sit at the limit): each offer once, by its
  LOWEST `action_price` there vs. its Ozon `min_price`, within $0.01 = at (`limit_class`); no min_price ->
  `campaign_no_limit` (summary only); below-limit counts red, above-limit counts amber. The day numbers and
  multiples in the labels follow `daily_price_update` / `elastic_campaign` (a test checks them). The 2.7x campaign
  band of 2026-12-15 is gone. Summary line: live offers per brand · priced by the ladder · on an Elastic Boosting
  price · not priced · in another campaign (+ "N with no limit on Ozon"); a line names the price plan's date
  (`plan_date`, warning when not today). File keys: `built_at, rows, live, on_ladder` (M&S / H&M offers in the
  ladder or Elastic groups), `in_campaign` (any active campaign, Elastic included), `in_other_campaign`,
  `campaign_no_limit, plan_date`, plus `campaigns`, `campaign_rows`, `elastic`. The whole body scrolls (the
  Overview's canvas pattern, scrollbar only when needed), so both tables show every row down to 980x640.
  An older-layout `price_management.json` still draws and is refreshed once on open
  (`price_mgmt_needs_refresh`: missing, older than 26 h, or row keys other than `ROWS`). Data from
  `price_management.py` (read-only: `/v5/product/info/prices`, GET `/v1/actions`, `/v1/actions/products`; an Ozon
  failure is one line `Price management not refreshed: ...`, exit 1, no traceback), run by the tab's Refresh
  (worker thread, `COMMANDS["price_management"]`, 15 min timeout), once on open as above, and as step 5 of
  `run_price_update.bat` after the 05:00 push (its result never changes the job's exit code).
  `python price_management.py --print` prints the saved tables. Check `price-management`.
  **Campaigns** data (`campaign_rows`; shown in the app only through the two task #430 tables) (owner 2026-12-16: "put a summary to pricemanagement tab for elastic search and
  other campaigns"; `campaign_rows` in the file, `price_management.CAMPAIGN_ROWS`, bold group rows with their
  total, parts indented, scrolls when the window is short): **Elastic Boosting: in the campaign** split by how
  the last price job priced the offer (`price_plan.json` kind and stage, rule of 2026-12-17: at 2.4x / 2.3x / 2.2x
  cost (kind step, by stage), at Ozon's 55% price (deep), at 2.2x above Ozon's 55% price (floor), at its ladder
  price (own), else "kept an earlier price": Ozon refused the push, not in the plan, a plan from before the rule),
  then **boost Ozon gives now** (55% / 25-54% / under 25%);
  **not in the campaign**, one reason per offer, the first that applies: not priced by the price job (its
  `not_priced`, or live but not in the plan), kept at 2.2x above Ozon's range (kind floor; kind none of an older
  plan too), price above Ozon's range
  (price > `price_min_elastic`, the max campaign price: Ozon moved it after the job read it, the next run
  reprices), price in the range but not entered, out of stock (`/v4/product/info/stocks` for these offers only:
  Ozon offers the campaign only in stock), in stock but not offered by Ozon (new offers). Then per other active
  campaign "<title>: in the campaign" / "offered, not in" (`/v1/actions/products`, `/v1/actions/candidates`).
  A note line names the plan's date (flagged when not today) and the products under Ozon's price review
  (`is_quarantined`). Elastic Boosting is read with `elastic_campaign.read_campaign` (v2), which also gives its
  action prices for the price-step rows (no v1 read of it); a refresh takes about 3-4 min.
- **Products** (task #400, `ProductsTab`, after New Product Adding): every live
  M&S and H&M product with its last stock check; see "Product list
  (`product_register.py`) and Products tab".

**Look** (task #431, owner "more colour and stronger headings"; styling only, Tk/ttk): the palette next to
`BG` / `CARD` / `FG` / `STATUS` in `planner_ui.pyw` adds `OZON_BLUE` (#005bff, backgrounds with white
`ON_ACCENT` text: Treeview headings, the selected notebook tab, accent buttons), `ACCENT` (#4c8bf5, text on the
dark background), `ACCENT_SOFT` (card title strips) and `BRAND_COLORS` (M&S green, H&M red, Other purple: brand
names in the Overview Brands / lowest-margin rows, the Products tab rows and summary, the stock cards' title bars).
Tab titles go through `_WidgetHelpers.tab_title` (16pt bold accent + a 2 px underline bar), card / section titles
through `_WidgetHelpers.card_title` (bold on an `ACCENT_SOFT` strip with a 3 px left bar; the label stays the
card's first child). KPI values: `kpi_value_color` (accent for totals, STATUS for up-to-date shares >= 90% / 70%).
Tests: `tests/test_app_palette.py` (contrast >= 4.5:1).

The app is read-only toward Ozon: only `/v4/product/info/limit`, plus the
read-only `catalog_status.py` / `category_inventory.py` snapshots and
`overview_refresh.py` (Overview Refresh), and the upload only runs as
`--dry-run`. **"Available" up to date** (task #202): the
New Product Adding tab's Available leaves out what is on Ozon now, from
`catalog_live_offer_ids.json` + today's `new_items_submitted.json`. Since
the 10:00 `catalog_status.py` job is retired, that file is saved by the 03:00
`run_new_products.py` (`live_offer_ids_now()`, a failed save is only logged)
and by the app's data load (`product_rules.refresh_live_snapshot()`, worker
thread only) when it is missing, corrupt or older than 6h
(`LIVE_SNAPSHOT_MAX_AGE_HOURS`): read-only `/v3/product/list` paging via
`catalog_status.live_offer_ids()`. A failed read keeps the old file. The
data label shows "on Ozon: N offers (list YYYY-MM-DD HH:MM)", in the
warning colour past 26h. It only *queries* Task Scheduler; it never
creates, changes, runs or ends tasks. Keep it that way, including in new
tabs; uploads belong to the scheduled runs. New tabs plug in through
`planner_ui.register_tab(name, builder)` (`builder(app, parent_frame)`; tabs
must hand UI updates back through `app.post`, never touch Tk from a thread).

The daily plan rules:

Business instruction, 2026-11-24 (task #32): create at most **500 new offers
per day** (the unit is new Ozon offer_ids, one per color/size variant, the
same unit as `daily_create`), not the whole 2000/day quota.

- **`daily_plan.json`** (gitignored, written only by `daily_plan.save_plan()`,
  which validates it and writes it atomically). Schema:
  `{"version": 1, "default": {"total": 500, "allocations": {"M&S":
  {"Pajama": 120, ...}}, "fill_remainder": true}, "overrides":
  {"YYYY-MM-DD": <same shape as default>}, "updated_at": ...}`. `total` is an
  int from 0 to 2000 (`MAX_TOTAL`), and allocations must not add up to more
  than `total`. If the file is missing, corrupt or invalid, `load_plan()`
  falls back to the built-in default (`DEFAULT_TOTAL = 500`, no allocations,
  fill_remainder on) and never raises.
- **Dates are UTC** (`daily_plan.utc_today()`), the same date stamp as
  `new_items_submitted.json`. The cap covers all of that UTC day's runs
  together (4am, 5am top-up, 10:15 fill). `plan_for_date()` returns the
  date's override if there is one, otherwise `default`. Unused plan doesn't
  carry over to the next day.
- **The upload is the hard cap.** `upload_to_ozon.cap_new_items_by_plan()`
  limits new creates to min(Ozon `daily_create` left, plan left), minus what
  `created_today()` already counts in `new_items_submitted.json`. Pass 1 fills
  the per-category allocations. Pass 2 fills the rest in priority order, only
  when `fill_remainder` is on. Anything over the cap goes to
  `deferred_items.json` and goes first on the next run. If the quota read
  fails (`None`), the plan cap still applies. Updates to existing offers
  aren't capped. Discovery (`category_priority.py`) and
  `fill_remaining_quota.py` only *aim* at the plan (discovery aims 1.2× over
  because dedup drops some). Never treat their numbers as the limit.
- **"Category" = the Ozon product type label** from
  `daily_plan.CATEGORY_LABELS`, keyed by the `type_id` that
  `ozon_mapping.resolve_category_and_type()` already picks (Underwear,
  Underwear Set, Tank Top, Pajama, T-Shirt, Socks, Sweater, Trousers, Blouse,
  Skirt, Jacket, Dress, Top). We use these instead of the ~428 M&S site
  categories in `category_priority.csv` because the site categories overlap
  (e.g. "Külot" / "Yeni Gelen Külotlar"), so you can't allocate against
  them. Site sections are drill-down info only. A new product type needs a
  `CATEGORY_LABELS` entry, or it can only enter through `fill_remainder`.
  Offers whose category can't be resolved (e.g. `products.csv` is locked by
  Excel) count toward the total only.
- **H&M can't be added yet.** Brand comes from the offer_id prefix
  (`brand_for_offer_id()`: M&S / H&M / Other). H&M shows on the planner with
  its live/for-sale numbers, but its row is read-only ("no add pipeline
  yet"). The only H&M code is a stock refresh: there's no H&M crawl or
  upload. Building that is a separate task.
- **Pool numbers** come from `category_inventory.py` (a read-only snapshot
  per brand × category: live / crawled-not-uploaded / found-not-live, saved
  to `category_inventory.json`; H&M live/for-sale is copied from
  `catalog_status.json`). `--walk` fetches
  every product page of every supported category, so it's slow and puts
  load on the M&S site. It only runs when the owner clicks it in the UI,
  never automatically.
- **Launching the app:** double-click "Ozon Sales" on the Desktop, or
  run `pythonw planner_ui.pyw` from the repo root. To create or reinstall
  the shortcut, run `python install_desktop_shortcut.py` (add
  `--repo PATH` if the app is in another checkout). It's idempotent and
  rewrites `%USERPROFILE%\Desktop\Ozon Sales.lnk`, using the
  `pythonw.exe` next to the interpreter that runs it, so run it with the
  Python that should open the app. Once the new shortcut exists, the
  installer removes the old `Ozon Daily Planner.lnk` from the Desktop (if
  creating the new one fails, the old one is left alone). The window, its taskbar button and the shortcut use Ozon's own favicon, committed as `assets/ozon.ico` (multi-size) / `assets/ozon.png` and never fetched at runtime; a missing file just leaves the default icon, and re-running `install_desktop_shortcut.py` applies it to an existing shortcut. The app runs all network calls and
  subprocesses off the Tk main thread, so the window doesn't freeze.

## New product sources (`new_sources.py`)

Tk-free, offline (never fetches the URL; a test forbids network imports).
`create_request(url, description)` validates (http(s) URL with a host;
description 1-1000 chars), refuses a duplicate URL (host case / trailing
slash ignored), appends the record to gitignored `new_source_requests.json`
(atomic; a corrupt file is kept as `.bak`) and inserts an `EPIC:` bullet
block under `## Todo` in TASKS.md (rest of the file unchanged).

## New brands: example listings (`new_brand_examples.py`, owner 2026-12-22)

Owner 2026-12-22: "we will move on to new brands for Ozon ... first create 1 example product for each live at
ozon". One product per brand, built by hand-collected facts files (one `<slug>.json` per brand: url, gender,
title_tr, article, color_tr, price_try, sizes, images, description_tr, composition_tr, care_tr, attributes) and
`python new_brand_examples.py --dir <folder> [--only slugs] [--apply | --stock]` (dry run by default). The
listing follows the H&M rules (`hm_catalog`): type from the Turkish title, the nightly job's Russian size table,
`hm_color`, Haiku-low Russian text with the brand words swapped, shop price x `TRY_TO_USD_RATE`, stock 2 per
in-stock size. `BRANDS` holds each brand's Ozon brand id (attribute 31, read 2026-12-22) and offer_id prefix
(`<PREFIX>-<article>-<size>`; the old hand-added prefixes where they existed: INTIMIS, TOMMY, LEVIS, CAL, GAP,
BER, MAN, MASS, OYSH, PULL; new: VS, BOSS, DIESEL, RL, LAC, TNF, COL, UA, LIU).

- **Nothing refreshes these offers.** The stock and price jobs only know M&S and H&M: an example keeps the
  stock and price of the day it was made until a brand pipeline exists or it is archived.
- Photos: Inditex photo servers (`REHOST_HOSTS`) answered Ozon's downloader "forbidden" although a plain test
  request passed, so their photos are always copied to our media host; `--apply --reimport` sends existing
  offers again (used for Bershka and Pull&Bear).
- Result 2026-12-22: 71 offers of 15 brands created and approved; Liu Jo and Under Armour show "Убран из
  продажи" (taken off sale by Ozon, no error code in the API: the reason is in the seller cabinet).
- `--stock` pushes stock again for created offers still at 0 (right after an import Ozon refuses part of the
  first push with "Product is not moderated").
- State (gitignored): `new_brand_examples_translations.json` (Russian texts per offer group, hand-corrected
  where Haiku's wording was off), `new_brand_examples_log.jsonl`, `new_brand_examples_photos/`.
- Sources 2026-12-22: Ozon has no brand entry "Hugo Boss" (it has "Boss" and "HUGO") or "Levi Strauss & Co."
  (only "Levi's"). Hugo Boss' Turkish site is a catalogue without prices (it sends buyers to Trendyol); Diesel has
  no Turkish shop; ralphlauren (Akamai) and shop.mango.com product pages answer 403 to automated reading and
  were left alone. Liu Jo's Turkish shop is liujo.tr (Shopify).

## Oysho: the third brand (`oysho_daily.py`, owner 2026-12-22)

Owner 2026-12-22: "we continue with Oysho. Create tasks to start Oysho as our new brand. daily product add, stock
update, price management, campaigns all same ... make the system start loading new products tonight. Panties,
pajamas, slippers are urgent categories others are medium bras are never."
- **Task** `OzonSales_Oysho`, daily 00:30, PT7H, hidden (pythonw `hidden_launch.pyw` -> `run_oysho.bat [dryrun|apply]`),
  `python install_oysho_task.py [--go-live | --dry-run]`. Log `oysho_YYYY-MM-DD.log`, last line `Done. Oysho <date>:
  catalogue N colour(s) (complete yes|no); stock L live offer(s), C changed; new: created K offer(s), not imported M`.
  Checks `job-oysho`, `log-oysho`. History `oysho_history.jsonl` (one line a run: catalogue, stock, new).
- **Shop read** (`oysho_site.py`): Oysho (Inditex) answers a plain request with a JavaScript shell, so a headless
  system Chrome (Playwright, `executable_path` = installed Chrome, its own throwaway context, never the H&M Chrome)
  opens the home page and calls the shop's JSON API (`itxrest`, store 64009621) with a same-origin fetch: the category
  tree, each "view all" category's product ids, `productsArray` in batches of 30. One request every 2-3.5 s, about 140
  requests, ~8 min; a 403 / 429 raises `OyshoBlocked` at once (no retry, the run stops reading). Size in stock =
  `visibilityValue` SHOW (`isBuyable` is true for sold-out sizes too). Prices in kuruş. 2026-12-22: 2,831 products,
  2,441 colours, no block. The catalogue is saved to `oysho_catalog.json`.
- **Mapping** (`oysho_catalog.py`, pure): one Ozon page per Oysho colour; offer_id `OYSH-<10-digit article>-<size>`
  (article = display reference "7593/896" + colour id "800"), 8292 `OYSH-<display reference digits>`. Category from
  the shop's family first: Külot Paketi = panty set (970617577), Parmak Arası Terlik = flip-flops (91277, shoes
  15621048), a "terlik" in Ayakkabı = house slippers (96766), Sutyen = Bra (never), bikini parts / Mayo = Swimwear;
  bags, hair accessories, hats, boots, sport shoes, other shoes, scarves, gloves, glasses, towels, cosmetics are not
  added (`SKIP_FAMILIES`); everything else through `hm_catalog.classify` on the Turkish name. Sizes: letters / trouser
  numbers by the H&M table, socks universal; shoes: the EU number is the Russian size (4298, `SHOE_SIZE_IDS`, as the old
  hand-added Oysho slippers did) and a pair size "36/37" gives two offers. Shoe items carry only the shoe types'
  attributes (`SHOE_ATTR_IDS`). Colours: Oysho's upper-case Turkish names (Turkish I/İ folded) through `OYSHO_COLORS`,
  then hm_catalog's table, then the base colour word; 30 of 2,441 unmapped -> skipped. Price TRY x 0.083, the price
  limits of `new_product_rules.json`.
- **On Ozon** (`colour_on_ozon.BRAND_RULES["Oysho"]`): a colour is on Ozon when its 10-digit article is in an offer
  (live or archived); the old hand-added offers (`OYSH-2013/598/990-XL`, `OYS-1048/180-VIZON-V3`) carry the display
  reference with slashes: 10 digits = that article, 7 digits = the whole style counts as on Ozon (colour unknown).
- **Stock**: created, not archived `OYSH-<article>-` offers: 2 when Oysho shows the size, 0 when not; an article
  missing from the shop -> 0 only after a complete catalogue read, and none zeroed when that would be over 30% of the
  live offers. `update_stocks.push_stock_updates_for` (0/1/2, $60 routing). Cost rows `oysho_price_history.jsonl`
  `{date, at, offer_id, cost_try, brand "Oysho"}`.
- **New products**: priorities and the daily number in `oysho_rules.json` (tracked): `daily_offers` 500,
  `Oysho/Underwear`, `Underwear Set`, `Pajama`, `Slippers`, `Flip-flops` urgent, `Oysho/Bra` never, any other label
  medium. Urgent labels take turns first, then medium ones, until the day's number of offers is built (nothing built
  after 06:00). Russian texts by Haiku (`auto_translate.generate_translation`, the brand words swapped as in
  `new_brand_examples.system_prompt`, the category from Oysho's family; cached per article in
  `oysho_translations.json`); photos (up to 8) copied to our media host, because Ozon's downloader is refused by
  static.oysho.net. Then it waits for the Ozon day (03:05 local), reads the daily_create quota (whole products that
  don't fit are dropped), uploads, waits for the import and the prices, pushes stock 2, and 15 min later pushes again
  what Ozon still shows at 0 ("not moderated"). The Oysho upload comes before the 06:30 M&S / H&M upload, so their job
  trims to what is left of the quota (`trim_to_quota`): Oysho's 500 come out of the day's 2,000.
- 2026-12-22 dry run: 1,715 colours addable (urgent: panty sets 77, panties 23, flip-flops 20, house slippers 4;
  Oysho Turkey sells **no pyjamas**), 127 already on Ozon, 66 bras left out (never).
- **New Product Adding tab** (task #459, done): `oysho_rules.py` (pure, Tk-free, never raises; no shop or Ozon call)
  owns the rules file: `load` (= `oysho_daily.load_rules`, which now calls it, as do `oysho_daily.level_of`,
  `colour_records` and `candidates`: moved there, behaviour unchanged), `save` (validated: daily_offers a whole
  number 0-2,000, keys `Oysho/<label>`, levels urgent / medium / never; atomic .tmp + `os.replace`; keeps `_doc` and
  any other key; writes every set priority, defaults included). `category_rows(catalogue, rules, on_ozon_ids,
  price_rules)` = one row per label of the last `oysho_catalog.json` (`oysho_catalog.classify`) with products, offers
  (all mapped sizes), offers in stock, on Ozon (products, `is_on_ozon` over `catalog_live_offer_ids.json`) and the
  run's candidates (`candidates` with every label medium: offers per addable product, in the run's order), plus a row
  for every label with a set priority (Pajama shows with 0) and one grey locked "not added: <reason>" row per skip
  reason (bag, hat, ...); Ozon dictionaries only from the local cache (`offline_dictionaries`). `plan(rows, rules)` =
  urgent labels take turns, then medium, never 0, capped like `build_new` (`cap_order`: a product that would go over
  the number is skipped unless nothing is built yet). In the tab (`NewProductRulesTab`): the Oysho rows come after
  the H&M rows in the one `cat_tree` (brand "Oysho", Brand filter "Oysho"; Priority editable by click / right-click
  / U M N, several rows at once; a locked row says "not added" and can't be changed; Tonight = the Oysho plan; the
  database columns "—"), loaded on the worker thread (`oysho_rules.tab_data`, posted after the main data). The
  field **Oysho max per day** (hint `RULES_FIELD_HINTS["oysho_daily_offers"]`) and the Oysho priorities are saved
  700 ms after a change to `oysho_rules.json` (`_save_oysho` -> `oysho_rules.save`; a bad number: "Not saved: Oysho
  max per day ..." in `self.msg`); M&S / H&M changes still go to `new_product_rules.json` and an Oysho edit never
  touches it (`_current_rules` leaves `Oysho/` keys out). Summary line "Oysho: planned N offers for the 00:30 run
  (max M)" in `BRAND_COLORS["Oysho"]` (#f0a6c8). The numbers are a preview from the last catalogue; the run re-reads
  the shop at 00:30. `python oysho_rules.py` prints the rows; check `oysho-rules` (`python oysho_rules.py --check`:
  fails on an unreadable file or an invalid level / daily_offers, or rows / plan raising or empty while the
  catalogue exists; a missing catalogue is a note).
- **Done since**: the 05:00 price job and Price Management (task #462), the Daily tasks card (task #460), the
  Overview (tasks #461 / #463: Oysho is its own brand in the KPI splits, the Brands table and the warehouses'
  `by_brand`; `daily_plan.brand_for_offer_id` still says "Other" on purpose, so the sales card's "Brand sale %"
  stays M&S / H&M / Other). **Not done yet**: `oysho_daily.py` in Dev Manager's merge guard.
- Tests: `tests/test_oysho.py`, `tests/test_oysho_rules.py` (and the Oysho tests in `tests/test_planner_ui.py`).

## Task status (`task_status.py`)

Read-only status reader for the Ozon Sales app's "Daily tasks" tab.
`collect_status(now=None)` never raises; errors go into `errors` /
`tasks_error`. Scheduled tasks are found by name marker (`TASK_NAME_MARKERS`:
`MandsOzon`, `OzonSales_`; the price/stock/H&M stock tasks behind `run_*.bat`
are `OzonSales_Daily*`), not a hard-coded list. The only scheduler call is
`schtasks /query /fo CSV /v`: never create, change, run or end a task from
here. Headers are matched by name (English plus Turkish aliases), then by
English column position. Also reads `daily_run_status.json` (local date,
`stale` if not today) and the optional `hm_stock_last_run.json` /
`catalog_status.json['runs']`. Run it off the Tk main thread, because schtasks
can be slow.
The app's Daily tasks tab (`planner_ui.DailyTasksTab`) is view-only: its
only button is Refresh, it re-collects every 60s on a worker thread (never
two collects at once). Layout (task #193): header (title, collected time,
Refresh), the scrollable task cards, the red collect-error lines (only when
there are errors) and a footnote. It no longer shows the latest
`daily_run.py` run (no "Latest daily run" card, attention text or per-step
table) or a yellow stale banner; step failures/timeouts reach the owner
through the daily report, Telegram and TASKS.md. The pure helpers
(`stale_banner`, `build_run_summary`, `build_step_rows`, `step_level`, ...)
still exist but the tab doesn't use them.

**Task #428 (owner 2026-12-18)**: no AI spend card (it moves to the Overview). The cards of
`OzonSales_DailyLookalikeMerge`, `OzonSales_DailyContent` and `OzonSales_DailyFixProductErrors` are hidden
"for now", whatever their state (`planner_ui.HIDDEN_TASKS`, lower-case names, checked in `_hidden_row` next to
`HIDDEN_WHEN_DISABLED`; remove a name from the tuple to show its card again). The jobs and their health checks
are unchanged. The "MS stock update" and "H&M stock (every 30 min)" cards sit side by side in one row:
`build_task_sections` gives each section a `row_group` (`ROW_GROUPS`: `ms_stock` / `hm_rolling` -> "stock",
else None; section order unchanged), and `_render_sections` grids a group of 2+ cards in one row of equal
columns (`uniform`), at the first card's place, with each card's examples panel under its metrics
(`_render_card(..., stacked=True)`); a group with one card shown, and every other card, is full width as before.

**Per-task sections** (task #99). `collect_status()` also returns
`task_metrics` (`load_task_metrics()`, from the last valid line of each
run-history file). `planner_ui.build_task_sections()` (pure, Tk-free, never
raises) turns these into one card per scheduled task, in the same order as
`build_task_rows`. Cards show metrics in this fixed order: URLs
checked, Prices checked, SKU prices updated, Campaign limit prices updated,
SKU stock checked, SKU stock updated. The MS / H&M stock cards
(`TASK_SECTION_FIELDS`, decided by the task, even with missing data) show
only URLs checked, SKU stock checked and SKU stock updated; every other card
shows all six (the new-products card, `planner_ui.new_products_metrics`, and the
"Fix product errors" card, see below, show their own six). The "Price update" card's note is the
price rule (`PRICE_RULE_NOTE`, owner 2026-12-17: "put new logic in the daily tasks"), under the
"counts from ..." warning when the counts are old; `tests/test_price_rule_note.py` keeps its numbers
equal to `daily_price_update` / `elastic_campaign` and checks the bat header. Sources
(`TASK_METRIC_KEYS`):
- `OzonSales_DailyStockUpdate`: `stock_update_history.jsonl` (written by
  `refresh_live_stock.py`): `pages_checked`, `products_checked`,
  `comparison.increased + decreased`. The 4am `daily_run.py` also runs this
  script, so the card shows the latest M&S stock run, whichever task ran it.
- `OzonSales_DailyHMStockUpdate`: `hm_stock_update_history.jsonl`:
  `products_read`, `offers_live`, `stock_changed`.
- `OzonSales_DailyPriceUpdate`: `price_refresh_history.jsonl` (gitignored,
  one line per `refresh_prices.py` run: `urls_checked`, `urls_failed`,
  `prices_checked`, `prices_changed`; since task #345 also `urls_unverifiable`,
  pages with an offer the page had no article code / SKU to check (re-fetched
  once, at most 100 per run; no price recorded), counted there and not in
  `urls_failed`) plus `price_update_history.jsonl`
  (`daily_price_update.py`). The "updated" counts come from the record's
  newer `price_changed_ok` / `limit_changed_ok` keys: offers Ozon accepted
  whose price / `min_price` really changed. They are not `pushed_ok`,
  because every SKU is re-pushed daily. Since task #155 each line also has
  `by_brand` (`{"M&S"|"H&M": {pushed_ok, price_changed_ok,
  limit_changed_ok, fresh_share, ...}}`, only the brands that were pushed),
  `skipped_brands` (`{brand: reason}`) and `hm_pushed`; the top-level
  counters are totals over the pushed brands (`fresh_share` stays the M&S
  share), and the card's counts are those totals. An external dashboard
  reads `price_update_history.jsonl`, so only add keys there; never rename
  or remove them.
- `OzonSales_HMRollingStock` (task #401): key `hm_rolling`, TODAY's lines of
  `hm_rolling_stock_history.jsonl` (local date, the file's last 2 MB) summed: URLs checked =
  `listing_pages_read` + `product_pages_read`, SKU stock checked = the offers decided (`decisions`
  counts), SKU stock updated = `stock_changed`; plus `runs`, `runs_skipped`, `apply`, and `examples`
  from the newest line that has them. No line today -> no entry (dashes). Display name "H&M stock
  (every 30 min)"; the card has the three stock metrics (`TASK_METRIC_APPLIES` /
  `TASK_SECTION_FIELDS`), the examples panel (`STOCK_EXAMPLE_KEYS`) and the note "today: N run(s), K
  skipped" (`hm_rolling_note()`; " · dry run (nothing pushed to Ozon)" as a warning while it runs dry).
  A disabled task's result reads "... (disabled)". Owner 2026-12-16: the retired 02:00 "H&M stock update"
  card is hidden while its task is disabled (`HIDDEN_WHEN_DISABLED`; re-enabling it shows the card again),
  and the 30 min card adds five stock-age steps counted in H&M OFFERS (one per size) that Ozon shows on sale
  or ready to sell ("Продаётся" / "Готов к продаже", = `fix_product_errors.FOR_SALE`; owner "change it to
  offers, include all that are ready to sale"): "Up to date (last 24 h)", "Updated in 24-48 hours", "Updated
  in 48-72 hours", "Updated in 72-96 hours", "Older than 96 h or never read" (the last two, past the 72 h
  cycle, in the warning colour when above 0). An offer's age = its colour article row's
  `checks.stock.last_good_at` in `product_register.json`; an offer on sale with no row = never read. The
  sale status comes from `hm_sale_status.py` (read-only Ozon: `/v3/product/list` H&M + `/v3/product/info/list`
  statuses -> gitignored `hm_sale_status.json` `{version, built_at, offers {offer_id: status_name}}`), re-read
  by the Daily tasks worker (`collect_daily_status` -> `hm_sale_status.refresh_if_old`) at most once an hour
  (~20 s; a failed read keeps the old file and adds an error line). Without the file every H&M offer is
  counted and the card's note says so (warning). The note adds "stock age: N H&M offers on sale or ready to
  sell (Ozon status HH:MM)". Data: `task_status.hm_stock_age(register, now, for_sale)` ->
  `task_metrics["hm_stock_age"]`, card text `planner_ui.hm_stock_age_metrics()` / `hm_stock_age_note()`.
  Check `hm-stock-age` (`python hm_sale_status.py --check`). conftest stubs `hm_sale_status.refresh_if_old`
  (tests call `_refresh_if_old` with a fake `call`). Tests: `tests/test_hm_stock_age.py`.
- `OzonSales_DailyFixProductErrors` (task #241): key `fix_errors`, from the last
  valid line of `product_error_fixes_history.jsonl` (`fix_product_errors.py`;
  `task_status._fix_errors_metrics`): `date` (the line's `date`, else `at` as
  an aware ISO time converted to the local date), `finished_at` (`at`), `apply`,
  `not_for_sale`, `with_errors`, `old_errors`, `archived`, `archived_old`,
  `archive_fbo_pending`, `archive_failed`, `imported`, `import_failed`,
  `reported`. Lines from before task #240 have no `with_errors` / `reported`:
  they come from `counts` (`with_errors` = the int counts whose part after
  `:` isn't `stuck_no_error`, `reported` = the `report:*` counts; the
  2026-12-02 line gives 143 and 59); `archived_old` stays None. A missing file
  gives no entry and no error. `fix_errors` is NOT in `TASK_METRIC_APPLIES`:
  its card is built by the pure `planner_ui.fix_errors_metrics(entry, today)`
  with its own six metrics, in this order: Products with errors
  (`with_errors`), Not for sale, Archived: older than 3 months
  (`archived_old`), Archived: other rules (`archived − archived_old`; just
  `archived` when `archived_old` is None, i.e. an older line; `—` when
  unknown or negative), Fixed (re-imported) (`imported`), Left for the owner
  (`reported`); no entry → six `—`. Note, the first that applies: the usual
  "counts from YYYY-MM-DD (latest run not recorded)", then "latest run was a
  dry run (nothing changed on Ozon)" when `apply` is False (a manual dry run
  also writes a history line), then "archive failed N, import failed M" when
  either is above 0; all warnings. No examples panel and no Ozon read: the
  card only reads the history file.

- `OzonSales_Oysho` (task #460, the nightly 00:30 Oysho run, `oysho_daily.py`): key `oysho`, from the
  last valid line of `oysho_history.jsonl` (the 64 KB tail, the whole file only when the tail has no valid
  line; `task_status._oysho_metrics`): `date` (the line's `date`, else the local date of `finished_at` /
  `at`), `finished_at`, `apply`, `error`, `catalogue_colours` / `catalogue_products` / `catalogue_complete` /
  `catalogue_error` (hist `catalogue`), `stock_live` / `stock_decided` / `stock_changed` / `stock_pushed` /
  `stock_note` (`run_stock`'s live / decided / changed / pushed / note), `new_candidates` / `new_sent` /
  `new_created` (`imported`) / `new_not_imported` / `new_stock_pushed` (hist `new`). A part the run did not
  reach stays None (a dash, never 0). No file or no valid line: no entry and no error. Not in
  `TASK_METRIC_APPLIES`: the card "Oysho (nightly)" is built by the pure `planner_ui.oysho_metrics(entry,
  today)` with six metrics: Catalogue colours, Stock: live offers, Stock changed, New offers created, Not
  imported (warning above 0), Candidates; note parts joined with " · ": "counts from <date> (latest run not
  recorded)", "error: ..." (critical), "catalogue read incomplete (...)", the stock note, "dry run (nothing
  pushed to Ozon)". Title bar in `BRAND_COLORS["Oysho"]` (`TASK_BRANDS`). No new health check: `job-oysho` /
  `log-oysho` cover the job.

A metric that doesn't apply to a task, or one that has no value (e.g. an
older record), shows `—`. MandsOzon* tasks and unmapped tasks get all `—`.
If a record isn't from today, the card keeps its counts and adds a warning
note: "counts from YYYY-MM-DD (latest run not recorded)". For the price
task, the date is the older of the refresh and update dates. The friendly
names come from `planner_ui.TASK_DISPLAY_NAMES` / `task_display_name()`
(case-insensitive; unknown names pass through). They change the display
only. The Task Scheduler tasks themselves are NOT renamed, and the raw name
stays in each row's `task_name`.

**Stock examples panel** (tasks #199-#201, #226). Each stock run also writes an
additive `examples` key to its history line (`stock_update_history.jsonl` /
`hm_stock_update_history.jsonl`): up to 3 random offers whose stock changed,
`{offer_id, sku, url, stock_before, stock_after, size}`. `size` (task #226,
reporting only, max 40 chars, else None): M&S = the M&S page `size_label` that
matched the offer (e.g. "42 (UK 14REG)", `refresh_live_stock.SIZE_BY_OFFER_ID`),
H&M = the offer_id size token (`parse_offer`, e.g. "XS/S"). `_ms_stock_metrics` /
`_hm_stock_metrics` copy a cleaned list into the metrics entry's `examples`
(max 3; `url` only when it starts with http(s)://, else None; stock values
through `_num`; `size` a non-empty str or None; anything that isn't a list of
dicts, or an older line without the key, gives []). `build_task_sections` adds
`examples` (`planner_ui.build_stock_examples()`: pure, never raises, rows
`{offer_text, offer_copy, size_text, url, url_text, last_text, current_text}`:
offer_id, `offer_copy` = the same offer_id or None when there is none, size else
the offer_id's last hyphen segment for older lines without `size` (only with 2+
hyphens), URL shortened to the path tail, `—` for missing values) and
`examples_title` ("3 random stock updates (date)") to the MS / H&M stock
cards only; other cards get [] / "". The card shows them on the right of the
three counts as Offer ID | Size | URL | Last stock in Ozon | Current stock in
Ozon. The Ozon SKU column was removed from the display in task #233; the
history lines and task_status metrics still carry `sku`. One click on an
Offer ID (task #233) copies the full offer_id to the clipboard: a hand-cursor
Label with a `<Button-1>` binding, not a Button (the tab keeps one button,
Refresh), through the pure `planner_ui.copy_to_clipboard(widget, text)` (True
when copied; False for empty / `—` / non-str text or a clipboard error). The
hint under the rows ("click an Offer ID to copy it") reads "copied <offer_id>"
for `COPY_FEEDBACK_MS` (2 s); a row without an offer_id isn't clickable. The
URL is a link that opens the product page in the browser
(`webbrowser.open`), and with no examples it reads "no stock changes
recorded in the latest run". "Last" is Ozon's stock read just before the
push and "Current" the value pushed in that run: the app never reads Ozon
for this.

## Product list (`product_register.py`) and Products tab

Owner 2026-12-14 (task #400): one product list for both brands, the base for the app's **Products** tab and
for later daily jobs, which add their own checks to the same rows instead of keeping a second list. Built
from local files only: `product_register.py` (stdlib only, Tk-free, no playwright / pandas at import; public
helpers never raise) never calls Ozon, M&S or H&M, and neither does the tab.

- **File** `product_register.json` (gitignored), written atomically (`.tmp`, then `os.replace`) while
  holding `product_register.lock` (`hm_chrome_lock.acquire(name, wait_s=60, path=<repo>/product_register.lock)`;
  a lock whose pid is gone, that is over 3 h old (`STALE_S`) or was taken before the last boot is taken
  over; a lock still held after 60 s -> the refresh reports "product_register.lock is held by another job").
  Schema `{version: 1, built_at, live_sources: {brand: {source, built}}, products: {key: row}}`.
- **Row key**: `H&M:<10-digit article>` (the owner's "H&M 10-digit article"; each colour has its own H&M
  page), `M&S:<source URL>` (the page the 01:00 job reads) or `M&S:offer:<offer_id without its size token>`
  for an M&S offer with no known URL. M&S URLs come from the 01:00 job's pages (`ms_stock_last_run.json`),
  then `legacy_product_urls.csv` + `found_product_urls.csv` on top, then `products.csv` (T-code ->
  `ms_article_code`, a 9+ digit token -> `parent_sku`), then the old list (same order as the job).
- **Row fields**: `brand`; `code` (H&M: the article; M&S: the most common T-code `T\d{5,9}[A-Z]{0,2}` in its
  offer_ids, else the offer_id stem); `group` (H&M: the 7-digit product = one H&M product page; M&S: the
  code); `name` (M&S: `products.csv` by URL, csv module, a locked or missing file keeps the old names; H&M:
  `hm_inventory.json` titles, ~70% of live articles); `category` (the H&M walk's label, else
  `daily_plan.category_label_for_name(name)`, imported lazily, only for new or renamed rows); `url`;
  `offers` (sorted live offer_ids); `first_seen`; `cost` `{try, date}` (the newest row among its offers in
  the last 8 MB of `price_history.jsonl` (55 MB) / `hm_price_history.jsonl`; kept when none is found);
  `checks` `{job: {...}}`.
- **`checks["stock"]`** = `{last_at, result, via, job, last_good_at, pushed, ozon_stock, next_due, detail}`:
  result `in_stock | few_left | sold_out | gone | size_not_matched | not_readable`, via `category_page |
  product_page` (both nightly jobs: product_page), job `ms_nightly` / `hm_nightly`, `ozon_stock` =
  `{offer_id: the last stock we pushed}` (an offer whose push failed keeps its earlier value),
  `last_good_at` = the last check that read the source (not `not_readable`).
- **Live offers** per brand (`refresh_from_local()`): the freshest live list, `catalog_live_offer_ids.json`
  (`built`) or a job's own list, recorded in `live_sources` (today: the M&S 01:00 job's created offers on
  the pages it read, stamped with `started_at`). New offers join (`first_seen`), rows with no live offer
  leave; joined / left counts are returned. No list for a brand: its rows stay as they are.
  `catalog_live_offer_ids.json` can't tell sku-0 offers apart, so a never-created offer can show there.
- **M&S checks** from `ms_stock_last_run.json` (written by `refresh_live_stock.py` after its history line,
  and on the "Nothing to push" path; gitignored, atomic: `{version 1, date, started_at, finished_at, pushed,
  pages: {url: {offers, warning, read_failed}}, stock: {offer_id: the capped stock sent to the push},
  failed_push, routing_skipped, unverifiable, wrong_url, unmatched}`): a page fetch error or no data ->
  `not_readable`; only unverifiable offers -> `not_readable` (stock unchanged); otherwise from the pushed
  stocks: any 2 -> `in_stock`, any 1 -> `few_left`, else `sold_out`; a failed or unrouted push -> `pushed`
  false. `last_at` = the run's `finished_at`. Then the job calls `product_register.refresh_from_local()`
  and prints `Products list: M&S N products (+a, -b), H&M M products (+c, -d); saved product_register.json`.
  Both steps are wrapped: any error is one `WARNING: products list not updated: ...` line; the Done line,
  the exit code and the history line are unchanged.
- **H&M checks** from `hm_stock_last_run.json`, only when its `pushed` isn't false: per article from its
  offers' decisions (any in_stock -> `in_stock`, any few_left -> `few_left`, all product/colour gone ->
  `gone`, else `sold_out`); no decision and its product failed -> `not_readable`; requested (the article in
  `hm_stock_reads_today.json`'s `arts`) but no decision -> `size_not_matched`; not read in that run ->
  nothing. `last_at` = the product's `read_at` in `hm_stock_reads_today.json` when that file is for the same
  day, else the file's `date`. **A check is imported only when it is newer than the row's
  `checks.stock.last_at`**, so a later H&M job's check is never overwritten (re-importing a run is a no-op).
- **next_due**: nightly mode = the next `nightly_at` after `last_at`; any other mode (`rolling`, for a later
  job) = `last_at + cycle_hours`. A row never checked is due one cycle after `first_seen`.
- **Who rebuilds it** (the 01:00 rebuild runs before the 02:00 H&M job writes its files; without a later
  rebuild the H&M rows kept the day before's check and were all overdue from 08:00): the 01:00 M&S job
  (above); `run_hm_stock_update.bat` after `refresh_hm_stock.py` (`set RC=%errorlevel%`, `%PY% -u
  product_register.py >> %LOG% 2>&1`, then `Finished with exit code %RC%`, so `log-hm-stock` and the resume
  helper's exit-2 ABORT detection see the H&M job's own code; the products-list lines land between the
  job's output and the end line); the app's Products tab (Refresh, and on open / every 15 min, see below);
  the CLI. `needs_rebuild(reg, repo)` (pure apart from `os.stat`, never raises) = the list is missing /
  corrupt / has no readable `built_at`, or a file in `REBUILD_INPUT_FILES` (`ms_stock_last_run.json`,
  `hm_stock_last_run.json`, `hm_stock_reads_today.json`, `catalog_live_offer_ids.json`, the two cost
  files, `products.csv`, `hm_inventory.json`, the two legacy URL csv files; missing ones ignored) was
  modified after `built_at`.
- **Settings**: `DEFAULT_SETTINGS` deep-merged with the optional gitignored `product_register_settings.json`
  (unreadable / not an object / an invalid value -> the defaults). M&S `stock = {mode "nightly",
  cycle_hours 24, overdue_grace_hours 6, nightly_at "01:00"}`; H&M (task #401) `{mode "rolling",
  cycle_hours 72, overdue_grace_hours 2, nightly_at "02:00" (for a switch back), run_interval_minutes 30,
  listing_pass_hours 24, max_product_pages_per_run 20, run_max_minutes 20, chrome_window "hidden"}`
  (`CHROME_WINDOWS` = hidden / minimized / offscreen, task #422; the rolling keys are validated when present). Helpers `settings()`, `stock_setting(brand, name)`,
  `cycle_hours(brand)`, `is_overdue(row, brand_settings, now)` = now > due + grace. The tab's H&M summary
  then reads "... within the cycle (72 h) N · overdue N · rolling, every 72 h".
- **The H&M rolling job** (task #401, see "H&M stock around the clock"): `sync_hm_offers(reg, offers, now)`
  sets the H&M rows from its own live read (joined / left; `live_sources["H&M"]` = `hm_rolling_stock.py`),
  and `build()` keeps a job's own list (`JOB_LIVE_SOURCES`) while it is newer than every file, so an older
  `catalog_live_offer_ids.json` never brings archived offers back; `update(fn)` = load (a missing list is
  built first), fn(register), atomic write, all under the lock (-> (result, error), never raises). Its
  `hm_stock_last_run.json` (`"job": "hm_rolling"`, `is_rolling_detail()`) is imported per decision `at`
  (`import_hm_rolling_checks`: only newer than the row's check, never not_readable / size_not_matched; only
  the job's own decisions, those with a `via`: the 02:00 decisions it carries over with the old file's date as
  `at` are skipped, so a rebuild never replaces the run windows it planned).
- **The checks extension**: `record_check(reg, key, job, /, **fields)` adds or merges `checks[job]` of one
  row without touching the other checks (`job` is positional-only, so a check may carry its own `job`
  field); `due_rows(reg, job, now)` = the keys whose `job` check is missing or due (never checked first).
  Later price / content / error jobs add `checks["price"]` and so on to the same rows, under the same lock
  (`save(reg)` / `refresh_from_local`).
- **CLI**: `python product_register.py` rebuilds and saves, printing one line per brand (rows, groups,
  offers, live list, checks imported), notes, and `Products list: M&S N products (+a, -b), H&M M products
  (+c, -d); saved product_register.json`; `--dry-run` prints only (`...; dry run, nothing saved`), takes no
  lock and writes nothing; `--repo PATH`. 2026-12-14 dry run on the live folder: M&S 2,419 products (2,299
  articles, 12,958 offers), H&M 1,792 colour articles (1,105 products, 7,158 offers), 1,738 H&M checks.
- **Products tab** (`planner_ui.ProductsTab`, `TAB_NAMES` = Overview, Daily tasks, New Product Adding,
  Products, Product DB, Price Management, Size Charts; `DEFAULT_TAB` unchanged): header (title, "list as of <built_at>" in the warning colour past
  26 h or when missing, one **Refresh** button: `refresh_from_local` + reload on a worker thread through
  `app.post`, never two at once; on open (100 ms) and every 15 min (`PRODUCTS_AUTO_*_MS`) `_auto_check`
  runs `products_load(repo, auto=True)` on the same worker-thread path: it reloads the list and first
  rebuilds it with `refresh_from_local` when `needs_rebuild` says so, drawing the list on disk while that
  runs; "Rebuilt automatically HH:MM (a job file changed since the last build): ..." under the table, a
  failure there is a warning that "tries again in 15 min"; a background reload keeps the scroll position and
  selection; skipped while a load / Refresh runs), one summary line per brand
  (`summary_text(products_summary(...))`, e.g.
  "H&M: 1,792 products (1,105 H&M products) · checked in the last 24 h N · within the cycle (24 h) N ·
  overdue 0 · nightly 02:00"), filters (Brand All / M&S / H&M, Search over code / name / offer_id, Overdue
  only, Sort Next due / Last check / Code), a Treeview Brand | Code | Name | Category | Sizes | Stock on
  Ozon ("3 of 5 sizes in stock") | Last check | Result | Read via | Next due | Cost ("₺1,299.95
  (2026-12-14)"), overdue rows highlighted, double-click opens the source URL, footnote "View only. The
  stock jobs update this list; the app never calls Ozon for it." The pure helpers (`products_summary`,
  `products_rows`, `summary_text`) live in `product_register.py` so the `products-list` health check uses
  the same code; `planner_ui` exposes them under the same names, plus `products_list_asof` /
  `products_sort_key` / `products_count_text`.

## Category/type mapping (`ozon_mapping.py`)

`resolve_category_and_type(name, is_set_hint)` is the single source of truth
for M&S product name → Ozon `(description_category_id, type_id)`. It's a
**keyword cascade, order matters**: underwear → tank top → pajama → t-shirt →
socks → sweater → trousers → blouse → skirt → jacket → dress → generic top →
`(None, None)` (unmapped, caller must skip rather than guess).

`category_priority.py`'s `is_supported_category()` MUST delegate to
`ozon_mapping.is_known_product_type()` rather than keeping its own keyword
list — an earlier drift where it had a separately-maintained, stale list
silently caused category discovery to skip categories the mapper could
actually handle. If you add a new keyword group, it must flow into
`is_known_product_type()` (usually via `KNOWN_PRODUCT_TYPE_KEYWORDS_NO_DRESS`)
or discovery won't ever queue it.

**When adding a new product type**, the established recipe (repeated ~8 times
now for Underwear/TankTop/Pajama/TShirt/Socks/Sweater/Dress/Trousers/Blouse/
Skirt/Jacket):
1. Find the Turkish keyword(s) M&S uses in the product name.
2. Look up Ozon's real `type_id` — check `category_tree_clothing.txt` (cached
   `/v1/description-category/tree` dump) or query live.
3. Verify required attributes via `/v1/description-category/attribute` with
   `description_category_id=200000933` (Clothing) — every type added so far
   needs the exact same set: `9163` (gender), `10096` (color), `31` (brand),
   `4295` (RU size), `8292` ("Merge on One PDP" — NOT material, despite the
   confusing name), `8229` (type). If a new type needs a different set,
   that's a real complication worth surfacing, not silently working around.
4. **Check for keyword collisions before wiring in** — a plain substring
   match is dangerous. Real examples caught: "üst" (top) also matches inside
   "üstü" (needs word-boundary regex, see `is_top_word()`); "elbise" (dress)
   also matches inside "takım elbise" (men's suit — needs explicit exclusion,
   see `is_dress_word()`); "pantolon" (trousers) also matches inside
   "Pantolon Çorabı" (tights/pantyhose — resolved by ordering Socks before
   Trousers in the cascade, since Socks already has a dedicated keyword).
   Also check Turkish possessive/case suffixing doesn't silently miss real
   products — "çorap"→"çorabı" (p→b softening) was found missing 16 already-
   crawled products; `SOCKS_KEYWORDS` now includes both stem forms.
5. Add a few-shot example to `auto_translate.py`'s prompt if the material is
   meaningfully different from existing examples (see Material below).

## Material dictionary (`auto_translate.py`'s `KNOWN_MATERIAL_IDS`)

Ozon attribute `4496` ("Material", NOT `8292`) is a real dictionary attribute,
but it's optional, and the model is instructed to only set it when the source
material clearly matches a whitelisted name — **never invent a numeric id**.
Confirmed live, 2026-09-07: without an explicit whitelist the model
occasionally guesses plausible-looking ids that don't exist in Ozon's
dictionary at all. If a new product type surfaces a material with no
whitelist entry, query the real dictionary
(`/v1/description-category/attribute/values`, `attribute_id=4496`,
`type_id=<the type>`, paginate with `last_value_id`) rather than guessing, and
add both the whitelist entry and a prompt example.

## Margin / campaign rule (business instruction, confirmed inclusive ≤46%)

A product is campaign-eligible when `M&S cost (converted USD/TRY) ÷ Ozon
enrollment price ≤ 0.46`. Inclusive, not strict — exact-46.0% cases are
eligible (a real bug once wrongly excluded them). Shared logic lives in
`margin_pricing.py` (`fetch_usd_try_rate()`, `load_ms_prices()`,
`get_real_stock()`, `compute_ratio_pct()`, `qualifies()`) — every
margin-aware script should import from there, not reimplement the ratio math.

**`get_real_stock()` must be used for stock, never
`/v1/actions/candidates`'s own `stock` field** — that field is confirmed
broken/unreliable (reads 0 for real RFBS inventory) and was the root cause of
a long-standing, silent eligibility bug. The only reliable stock source is
`/v4/product/info/stocks`.

**`/v3/product/info/list`'s response is flat** (`items` at the top level),
**not nested under `"result"`** — this exact bug has been independently found
and fixed at least twice (`enroll_campaigns.py`, then
`check_auto_added_campaign_products.py`). Check this first if a script using
that endpoint is silently returning null offer_id/name.

**Auto-added campaign products** (`add_mode` from Ozon itself, not our own
enrollment): confirmed live 2026-09-08 that the non-`"MANUAL"` value is
`"AUTO"`. `check_auto_added_campaign_products.py` currently only detects and
logs this (to `auto_added_campaign_products.jsonl`) — the actual removal call
(`POST /v1/actions/products/deactivate`) is intentionally NOT wired up yet
pending a business decision on whether removal should be unconditional or
gated by the same margin check as everything else. Don't add it without
re-confirming which behavior is wanted.

## Content rating (`content_rating.py`, `improve_content.py`)

- **Rating endpoint**: `POST /v1/product/rating-by-sku` (≤100 SKUs per call;
  SKUs resolved via `/v3/product/info/list`, flat response). Each group
  (media / important_attributes / other_attributes / text) carries its
  unmet `conditions` and `improve_attributes`. `content_rating.py` is
  read-only: `content_rating_snapshot.json` (overwritten) +
  `content_rating_history.jsonl` (one line per run).
- **Single-item push + re-read**: `improve_content.py` sends ONE merged
  `/v3/product/import` item per offer_id (photos, video 21841/21837, rich
  content 11254, size table 13164, attributes together), one item at a time,
  and verifies by re-reading the product. A group stops on its first failed
  push and is retried another day. Actions are always derived from the live
  record, so re-runs are safe. MS- offer_ids only.
- **daily_update share**: the job uses at most `CONTENT_UPDATE_SHARE` (50%)
  of the *remaining* `daily_update` quota from `/v4/product/info/limit`,
  re-checked before each group, so `upload_to_ozon.py` (4am, 5am top-up,
  10:15 fill) keeps its headroom. Also capped by `--limit-groups` (150) and
  `--max-minutes` (50), with a 7-day per-group cooldown.
- **No fabrication in attributes** (`content_attributes.py`): dictionary
  attributes only take ids from Ozon's real dictionary (cached); protected /
  managed-elsewhere attributes are never touched; country of origin,
  certifications, warranty, measurements and codes are never filled; free
  text with percentages, measurements, links or Latin text is rejected. If
  unsure, leave it unset. Media is derived from real M&S photos only (zoom
  crops, slideshow video) — no AI-generated product images.
- **How Ozon scores the text group** (measured 2026-12-02 on 12,376 offers; group capped at 100):
  description of 100-500 characters (`text_annotation_100_chars`) = **100 on its own**; over 500
  (`text_annotation_500_chars`) = only 50; rich content = 50. So a LONGER description scores LESS.
  `content_text.build_annotation` writes 300-480 characters and the job only rewrites where the 100-500
  condition is unmet or the live description is outside 100-500. (2026-12-01/02 the job wrote 600-1500
  characters and cut 151 offers' rating by ~12.5 points; repaired the same day with `--only-offers`.)
  The rating levers that matter are media (weight 45: 8+ photos 60, video 40) and other attributes (30).
- **Descriptions from the full M&S page** (owner 2026-12-14, task #396). Pick rule (`select_actions(...,
  facts_ok=)`): as above, plus a live description under `ANNOTATION_REWRITE_BELOW` (300) characters when the
  product's M&S page has real facts; a 300-500 one (e.g. 464) is never picked by this rule.
  - **Page facts** (`content_facts.py`, pure): `crawler.extract_page_facts()` reads the page's "Ürün Açıklaması"
    paragraph (else `div.product-info__description`) and the "Ürün Detayı" lines: detail bullets, the
    composition (%-lines, e.g. '%64 polyester, %30 viskon ve %6 elastan ... Astarlama - %100 polyester') and
    the care lines; the "<name> - <sku>" line is skipped. `extract_product()` adds them to `specs_json` under
    `Ürün Açıklaması` / `Ürün Detayı` / `Kumaş İçeriği` / `Bakım Talimatları` (wrapped: any parse problem
    leaves specs as before; it also runs in the 01:00 / 05:00 jobs; other columns unchanged).
    `ms_facts_from_specs()` normalizes them (detail lines with a cm/mm measurement dropped); only a paragraph
    or detail lines count as facts (`has_source_facts`), the JSON-LD properties alone don't.
  - **Read on demand**: only for a group with an offer under 300 characters and annotation allowed by `--only`:
    the products.csv `specs_json` if it already carries the page texts (rows crawled after task #396), else
    `fetch_page_facts(url, article)` reads the group's M&S page (read-only, the page's article code must be
    the group's: 'ok' / 'missing' / 'other_product' / 'unreadable', cached per run, 1-2 s apart, at most
    `MAX_PAGE_FETCHES` (300) per run). The dry run prints "source facts: description, 5 detail line(s),
    composition, 4 care line(s) (page ok)" per group. tests/conftest.py stubs it (no network in tests).
  - **Text**: one per article+colour group, `build_annotation(name, translation, facts, colour=)` (colour =
    group colour + the record's 10096/10097 values; the translation may be missing; when the page gives
    composition / care, our translation's (often house-default, e.g. 30°C) material / care are not sent).
    `validate(text, source_text)` also rejects any percentage not in what the model was sent, measurements
    (см/мм), "рост ... 176" and "размер ... 42"; temperatures are written in words ('°C' has a Latin C).
    The model aims for ~400 characters; a too-long answer is told how much to cut, and if both tries are only
    too long the text is cut back to whole leading sentences (300-480, every check passed again; nothing added;
    the 2026-12-14 preview had a 494-character answer twice). The text is validated again right before the
    push; nothing over 500 is ever put in 4191.
  - **Состав (4604) / Уход (4655)** in the same push: `build_label()` (one JSON call per group, one retry):
    composition only with exactly the label's percentages (house style "Состав: полиэстер 64%, вискоза 30%,
    эластан 6%; подкладка: полиэстер 100%"), care only with numbers from the label's care lines ('°C'
    allowed), no extra sentences. Overridden only where `composition_differs` / `care_differs` say the live
    value differs; a part that fails both tries leaves the live value. Only with a description rewrite.
  - **Log**: offer entries add `annotation_chars`, `composition_changed`, `care_changed` and `before` /
    `after` of the changed 4191/4604/4655 (undo); group entries add `"rule": 2` (`CONTENT_RULE`) and
    `"source_facts"` (the page state, null when not needed). A group whose description could not be built (and
    nothing else pushed) is `text_failed`: no cooldown, counted as attempted; after `MAX_TEXT_FAILURES` (10)
    no more description attempts that run.
  - **Cooldown**: `cooldown_groups(..., min_rule=CONTENT_RULE)`: a `nothing_to_do` only counts when tagged
    rule >= 2 and its page wasn't 'unreadable' (the old untagged entries, every group on 2026-12-14, don't
    block the first run); `verified` always counts. Without `min_rule` the behaviour is unchanged.
  - **Test groups**: every group holding an offer_id from `description_test_push_log.jsonl` (the owner's
    2026-12-14 test pushes: jacket T59003241J grey, jumper T38007089 aubergine and 2 H&M articles) is skipped
    and counted ("N group(s) with offers from description_test_push_log.jsonl ... skipped").
  - **Summary**: before the unchanged Done line, `Descriptions (M&S): candidates N offer(s), rewritten M
    offer(s), composition corrected C, care corrected R, groups without page facts G.` (`Descriptions (M&S,
    dry run): ...` in a dry run). `--preview-texts N` (dry run only) prints the real text and label of the
    first N groups with their length and check result (model calls, nothing pushed or logged).
- **H&M descriptions from the H&M page facts** (task #397, `improve_content_hm.py`, run by `run_content.bat`
  after the M&S part: `--only annotation --limit-offers 50 --max-minutes 50`; M&S 100 + H&M 50 = 150 offers a
  day). The same rule, one text per 10-digit H&M article (= product + colour), from `hm_product_facts.json`
  (`content_facts.load_hm_facts`, written by the 02:00 H&M stock job, see the H&M bullet). With `--only
  annotation` the job never imports `hm_site` / opens `HMBrowser` and sends no H&M request; other `--only`
  modes (photos, rich, attrs: manual use only) keep the H&M browser path and take the facts from the page.
  - **Pick**: `plan_offer(..., facts_ok)` → `ic.select_actions(facts_ok=)`: under 300 characters with H&M facts
    (`has_source_facts`: a description or attributes), or the old rule (outside 100-500 / condition unmet).
    An article without an entry is `source_facts` "not_read_yet" (no log line, no cooldown); an entry without
    usable facts is "missing" (`nothing_to_do`, cooldown).
  - **Text and label**: `HMText` (an `improve_content.GroupMedia` with the H&M translation, the name without
    "H&M " and the colour = H&M colour + 10096/10097) → `content_text.build_annotation` with the facts
    (`annotation_material` adds "source attributes"), checked again by `improve_content.add_annotation`
    (nothing over 500 is sent); Состав / Уход from `build_label` (H&M's composition list is joined with "; "),
    only where they differ. Dry run: the `'Проверка ' * 40` placeholder (was 630 characters), no model call
    unless `--preview-texts N`.
  - Same log keys (`annotation_chars`, `before` / `after`, `"rule": 2`, `source_facts`, `text_failed`), the
    same cooldown (`min_rule=CONTENT_RULE`), `--limit-offers`, the test-group skip (HM-1351001001-*,
    HM-1350704002-*), `MAX_TEXT_FAILURES`.
  - **Brake**: `ic.yesterday_batch_change(log, H&M snapshot)` over `BATCH_DROP_STOP` and not a dry run →
    `STOP: yesterday's H&M batch got WORSE ...` plus the Descriptions and Done lines, `main()` returns 2.
  - **Summary**: `Descriptions (H&M): candidates N offer(s), rewritten M offer(s), composition corrected C, care
    corrected R, articles without H&M facts G.` before the unchanged Done line (`content-descriptions` reads
    it; no new health check). Until the first 02:00 run with this code there is no `hm_product_facts.json`
    and the H&M part picks nothing.
- **Crossed-out price kept (task #432)**: a `/v3/product/import` item without `old_price` makes Ozon set the
  crossed-out price to 0 (min_price stays). 2026-12-19 the 05:00 price job ran late (push 07:24-07:41) and the
  07:30 content job's imports (07:34-07:41) left 45 M&S offers at old price 0 (`price-verify` failed); on earlier
  days ~100 offers a day lost it unnoticed after the check, until the next 05:00 push. Rule for every job that
  re-imports a live product: send the live crossed-out price again. `content_media.fetch_prices()` adds
  `"old_price"` (string) only when Ozon's `price.old_price` is above `price.price` (`live_old_price()`; 0, equal,
  lower, missing or bad -> no key); `build_merged_import_item()` (M&S / H&M content), `fix_product_errors.build_item()`
  (error fixer, `fix_variant_conflicts.make_item`, lookalike merge) and `push_hashtag_fixes.build_corrected_item()`
  copy it when the price info has one, never invent one. Lookalike's only-8292 assertion still holds. Plus the
  price-push lock (see "Daily price job"): a content group holds `price_push.lock` from its price read to its last
  push (not in a dry run), waiting at most `CONTENT_PRICE_LOCK_WAIT_S` (45 min, a line "  waiting for the price
  job's push (lock since HH:MM)" every 5 min); still held -> "Price job still pushing after 45 min - no more
  content pushes this run", the group returns `price_locked`, the run stops pushing and ends normally
  (Descriptions and Done lines, exit code unchanged). Tests: `tests/test_keep_crossed_out_price.py` and the
  task #432 tests in `tests/test_improve_content.py`, `tests/test_improve_content_hm.py`,
  `tests/test_daily_price_update_hm.py`.
- **Safety brake**: if yesterday's verified batch lost more than `BATCH_DROP_STOP` (2.0) rating points on
  average, the run pushes nothing and exits 2 (the health check reports it). `--only-offers FILE` (a
  deliberate, listed repair) is exempt and ignores the cooldown. The H&M part has its own brake over its own
  offers (above); `run_content.bat` still runs the other part and exits with the first non-zero code.
- **R2 cleanup**: once every offer_id of a group is verified, the group's
  generated files are deleted locally AND on R2 (business instruction
  2026-08-27). A group with a failed offer keeps its files for the retry.

## Daily price job: H&M coverage (`daily_price_update.py`)

The 05:00 price job (`run_price_update.bat`, `OzonSales_DailyPriceUpdate`)
plans M&S and H&M on the same markdown ladder (tasks #154/#155). The H&M
cost (TRY, the article's lowest current price, the sale price if any) is
captured by the H&M stock job from the pages it already reads (since task #401
`hm_rolling_stock.py` every 30 min, category and product pages; before that the
02:00 `refresh_hm_stock.py` run), and appended to
`hm_price_history.jsonl` (same row shape as `price_history.jsonl`; no second
crawl). Freshness is checked **per brand**: a brand with too few of today's
costs is skipped (logged, `skipped_brands`) and the other brand still runs;
M&S skipped → exit 3, an H&M-only skip → exit 0. **H&M follows every M&S
price rule, including the start** (owner 2026-12-02, task #234: cost incl.
sale price at the live rate, 4× once, the 7 / 5 / 5 in-stock-day ladder (owner 2026-12-17), cost / 0.48
limit, old_price, daily push, 80% freshness, $60 warehouse rule). On H&M's
ladder start (no H&M offer in `price_ladder_state.json` yet) each H&M offer
entering the ladder gets the start M&S got on 2026-11-23, by how long it has
been on Ozon (`created_at` from `/v3/product/info/list`, flat response,
read-only, ≤100 offer_ids per call, only that day and only for those offers;
`hm_start_entry`): live 14+ days → exactly the M&S seeding entry
(`stage_since` = today − 14, `in_stock_days` 13, `backdated` true), so in
stock and unsold it drops to 3× on the next run; live 1-13 days →
`stage_since` = its creation date, `in_stock_days` = days since creation
(`backdated` true); created today or unknown → fresh clock. The plan prints
"H&M start: N backdated 14 days (live 14+ days), M counted from their upload
day, K fresh" and the history line adds `by_brand["H&M"]["ladder_start"]`
that day. A failed creation-date read skips H&M that day (`skipped_brands`,
exit 0), so the start is retried. Once H&M entries exist, new H&M offers
start a fresh clock, exactly like new M&S uploads; M&S is unchanged. H&M
is planned and printed in every run, and since the owner's approval on
2026-12-02 (task #234) `--apply` pushes it **by default**, so the scheduled
job (`run_price_update.bat`, no flag) pushes M&S and H&M from the 05:00 run
of 2026-12-03. `--exclude-hm` is the off switch (H&M still planned and
printed, not pushed, `hm_pushed` false); `--include-hm` is still accepted
(redundant) so older command lines keep working; passing both is an
argparse error. The first H&M apply moves ~5,000 offers from ~1× to 4× cost
in one day, which also moves many of them to the regular warehouse under
the $60 rule: the 02:00 H&M stock job re-routes them on its next run.
`run_price_update.bat` is untracked on the live PC; `python
update_price_bat_comments.py` rewrites only its REM header to describe this
(the commands must stay identical, or it writes nothing).

**M&S prices from the stock job's reads** (task #466, health check `job-price` 2026-12-23: the task ended 0x41306).
`refresh_prices.py` (step 1) re-read every M&S page at 1.2 s pacing: 5,164 pages 05:00-08:46 on 12-23 (3,143 on
12-18; more since the page-per-colour change of 12-22), so the run took 3h07 -> 4h21 and Task Scheduler stopped it at
its PT4H limit (09:00). The 01:00 M&S stock job reads the same pages with the same `crawler.extract_product`
(`load_pipeline_url_map`, same URLs). Now `refresh_live_stock.build_stock_updates_for_url` keeps each page's FINAL
rows' first-row fields (`remember_page_price`: read_at, article_code, parent_sku, code_source, price, currency) and
`main()` saves them to gitignored `ms_page_prices_today.json` (`PAGE_PRICES_FILE`; `{version 1, date (local),
started_at, updated_at, pages {url: entry}}`; atomic .tmp + `os.replace`; every `PAGE_PRICES_SAVE_EVERY` (200) pages
and at the end; a same-day file is merged, another day's replaced; never by `--compare`; a failure is one `WARNING:
could not write ms_page_prices_today.json: ...` line, the stock run is unchanged). `refresh_prices.main()` loads it
(`load_todays_page_prices`: file date and entry read_at today, at most `PAGE_PRICES_MAX_AGE_HOURS` (12) old, a price
that converts to float; anything else ignored) and prices a reused page with the same `_classify_offers` rules
(`prices_from_reused_page`: verified -> the price, wrong URL -> nothing); an offer the stored read can't verify (no
article code / SKU) makes the page go through the live `fetch_prices_for_url` (#345 re-fetch rules). Pages not
stored, failed or without a price are fetched live as before; the 1.2 s pause is only after a real fetch. Log
`N page(s) already read today by the M&S stock job (ms_page_prices_today.json, read HH:MM-HH:MM) - fetching the other
M.` (or `No page read today ...`), each reused page's line ends ` (stock job read HH:MM)`, and `N page(s) priced from
the M&S stock job's read today, M fetched.` before the unchanged Done line. `price_refresh_history.jsonl` adds
`urls_reused` / `urls_fetched` (urls_checked = both; additive). So M&S prices are read about 01:00-05:10, a price
changed after the stock job's read waits a day, and the push starts at about 05:10 again. Tests:
`tests/test_refresh_prices_reuse.py`; conftest points both modules' `PAGE_PRICES_FILE` at tmp.

**H&M costs up to 84 h old, per offer** (task #401). With H&M stock read around the clock
(`hm_rolling_stock.py`, every product at least once every 72 h) an H&M cost is no longer
captured for every offer each morning, so the "captured today" rule would skip H&M. Now
`margin_pricing.hm_cost_times(path)` gives each offer_id's newest `hm_price_history.jsonl` row
time (`at` when present, else 00:00 local of `date`), and `daily_price_update.hm_cost_max_age_hours()`
= `product_register.cycle_hours("H&M")` + `HM_COST_EXTRA_HOURS` (12) = 84 h. An offer's H&M cost
is fresh when its newest row is no older than that, or it has a row dated today
(`todays_hm_cost_offer_ids()`, so the older tests keep their meaning); `fresh_hm_costs()` is pure.
Per offer, an older cost is left out of the H&M plan (not pushed, ladder unchanged) and counted in
the new `LADDER_COUNTERS` key `skipped_old_cost` (top-level total and `by_brand`, additive);
`print_plan` shows "skipped: N no H&M cost, K H&M cost older than 84 h, M non-USD" for H&M.
`fresh_share["H&M"]` = the share of live H&M offers with any H&M cost whose cost is fresh (same
denominator as before); the brand is skipped only below `MIN_FRESH_SHARE` (0.80), reason "only X%
of H&M costs no older than 84 h (need >= 80%)". The log says "N offer_id(s) with a known H&M cost;
M no older than 84 h." and "Products with an H&M cost no older than 84 h: X% (need >= 80%)";
`by_brand["H&M"]` adds `cost_max_age_hours`. `--skip-freshness-check` (manual dry runs) also keeps
old costs in the plan. M&S is unchanged ("captured today"). tests/conftest.py stubs
`margin_pricing.hm_cost_times` (the real one stays as `_real_hm_cost_times`), so tests never read the
live file. Health check `hm-rolling-stock` part (c) guards it.

**Oysho priced like H&M** (task #462, owner "all same"). `daily_price_update.BRANDS` = ("M&S", "H&M", "Oysho"):
`brand_of()` gives "Oysho" for `OYSH-` / `OYS-` offer ids (`OYSHO_RE` `^OYSH?-`, checked after M&S and H&M), cost
(TRY) from `oysho_price_history.jsonl` (`margin_pricing.load_oysho_costs()`: rows `{date, at, offer_id, cost_try,
brand "Oysho"}` written by `oysho_daily.py` at 00:30 with `--apply`, `cost_try` else `price`, the latest row wins;
`todays_oysho_cost_offer_ids()`; both never raise, conftest stubs them to {} / set(), the real ones stay as
`margin_pricing._real_*`). Freshness is the M&S rule: a row dated today, `MIN_FRESH_SHARE` 0.80 of the live Oysho
offers with a cost; below it Oysho goes to `skipped_brands` ("only X% of Oysho costs captured today", or "...
oysho_daily.py (00:30) has not captured Oysho costs yet" without a file) and the other brands still run; the exit
code is unchanged (3 only when M&S is skipped). Everything else is H&M's: the ladder (4x, 7 / 5 / 5, on Elastic
7 / 7 / 5), the Elastic Boosting rule, campaign entry and follow-up, price_plan.json and price_verify.py (both
brand-agnostic). New Oysho ladder entries always start a fresh clock (`brand` "Oysho", no backdated start, no
created_at read: almost every Oysho offer is new). Old hand-added Oysho offers (`OYSH-2013-...`, `OYS-...`) have no
cost row: "no Oysho cost" in not_priced, never pushed. Pushed by default; `--exclude-oysho` plans and prints Oysho
("== Oysho ==" with the first `--show` rows) but doesn't push it (not_priced "Oysho not pushed (--exclude-oysho)").
Log line "N offer_id(s) with a known Oysho cost; M captured today.". History (additive): `by_brand["Oysho"]` (same
shape as H&M's without `cost_max_age_hours` / `ladder_start`) and top-level `oysho_pushed`; `skipped_not_created`
gets an "Oysho" key only when an Oysho offer is live; top-level `fresh_share` stays M&S's. The first Oysho apply
moves Oysho prices from about 1x cost to 4x (and many offers to the regular warehouse under the $60 rule). While
`OzonSales_Oysho` runs in dry-run mode no cost rows are written, so Oysho is skipped every day and `price-verify`
reports it. Price Management: `price_management.BRANDS` / `LADDER_BRANDS` and the app's `PRICE_MGMT_BRANDS` have an
Oysho column; an older `price_management.json` without an Oysho live count is refreshed on open. Tests:
`tests/test_daily_price_update_oysho.py`.

**Elastic Boosting campaign price** (owner 2026-12-15, `elastic_campaign.py`). Ozon's unified price logic
(October 2026): one price per product; the v1 `/v1/actions/products/activate` answers 400 "blocked due to
unified price logic". In the Elastic Boosting campaign a product takes part while its price is at or below the
shallow price (`price_min_elastic`, 15% boost), up to 55% at the deep price (`price_max_elastic`); Ozon works
them out from its own reference, not our price. **Rule per offer since 2026-12-17** (owner: "if elastic
available: A: if 55% boost price > 2.4x price = 2.4; if not sold in 7 days and 55% price > 2.3 price = 2.3; if not
sold 7 days more and 55% price > 2.2 price = 2.2; B: if 55 boost price between 2.2 and 2.4 then price = 55 boost
price; C: [below] 2.2 price = 2.2"; cost = today's cost in USD, limit = cost / 0.48; `elastic_campaign.rule` /
`final_price`): the step price = 2.4 / 2.3 / 2.2 x cost at ladder stage 0 / 1 / 2+ (`ELASTIC_STEPS`); deep above
it -> the step price (kind step); deep between 2.2x and the step -> deep (kind deep); deep under 2.2x -> 2.2x
(kind floor, `ELASTIC_FLOOR`); an Elastic price at or above the ladder price -> the ladder price (kind own, only
when cost rose since the first price); not in the lists or no deep -> the ladder price (not_eligible). Entered
when the price is at or under Ozon's shallow price (`planned.campaign`), else priced but not entered (2026-12-17
dry run: 93 floor products, 2.2x a little above Ozon's 15% price). Ozon's shallow price no longer chooses a
price. The 2026-12-15 rule (deep > 2.3 x cost -> deep, else shallow > limit -> shallow, else not entered) is
gone; its history keys `shallow` / `none` stay at 0 (`ec.OLD_KINDS`). The job pushes that price via
`/v1/product/import/prices` (old_price = first price, min_price = limit as before), then enters every product
whose price is in Ozon's range with `/v1/actions/products/update`
(`action_price {amount, currency "USD"}`, no stock, 100 a call; "Product update has no changes" = already
there). Reads: `/v2/actions/products` and `/v2/actions/candidates` (limit <= 100, `last_id` paging, 0.25 s
between calls: Ozon answers 429 per second); a list shorter than its `total` twice, or any read error, raises
and nothing is pushed. The campaign = the ELASTIC_BOOSTING one with the most products (1977747). Dry run
prints the counts and 8 examples per brand. Outputs (additive): `by_brand[b]["elastic"]` = `{deep, shallow,
own, none, not_eligible, lowered, sent, active, deactivated, no_change, rejected, deactivated_ids}` (lists as
counts; since 2026-12-17 also `step`, `floor`), top-level `elastic_campaign`; gitignored `price_plan.json` =
`{date, built_at, campaign, offers:
{offer_id: {price, old_price, min_price, kind, product_id, campaign, campaign_rejected?, campaign_removed?}},
not_priced: {offer_id: reason}}` (every live offer is in one of the two: not an M&S/H&M offer, sku 0, no cost,
cost too old, non-USD, brand skipped, price push refused). 2026-12-15 dry run: M&S deep 5,575, shallow 780,
own 5,517, none 6, not in the lists 2,047; H&M deep 4,124, shallow 317, own 3,007, none 67, not in the lists
241; no price goes up, 2 H&M sizes drop 53% (the rest <= 50%). First live run 2026-12-16 (prices pushed
06:57): campaign 10,657 -> 20,568 products, 17,962 at 55% boost. The price push itself enters a candidate
whose price is in Ozon's range: `/v1/actions/products/update` then answered "no changes" for every product.
For most products Ozon's deep / shallow prices did not follow our lower prices (median change 0% where our price
fell > 20%). For about 1,000 recently added offers they do (deep = 0.70 x, shallow = 0.88 x our price, e.g. our
145.76 -> deep 102.39, shallow 128.72). Watch it in the Price Management tab's campaign table.
**Campaign follow-up** (task #414, `campaign_followup()`). On 12-16, 59 of 20,479 offers planned in the campaign
were not in it at the price check (`price-verify` failed), though Ozon had answered "no changes" for each.
Read-only check that morning: all 59 were candidates, in stock, none under price review. 49 had been created
at 04:31 that night: Ozon had worked their range out again from the price we pushed (deep 0.702 x, shallow
0.883 x), so our price was above it, while other sizes of the same articles with the same price and range
stayed in at 15% boost. 9 (created 12-15) were still in range (0.5% above a deep that had moved to their sibling
sizes' price) but not entered, and 1 was an old M&S size (46.76, shallow now 45.06). The job read the range
only once, before the push. Now, `CAMPAIGN_RECHECK_WAIT_S` (180 s) after the last campaign entry, the job reads
the campaign again (`read_campaign_after_push`, the same v2 read, ~2-3 min). Each planned-in offer (`price_plan.json`
row with campaign true, not rejected) whose product is not enrolled gets the rule once more on the range Ozon
shows now (`ec.final_price` with the run's ladder price / cost / limit, `camp_inputs` from `plan_brand`):
- the same campaign price -> entered again (`re_entered`);
- another campaign price (range moved) -> that price pushed with the same min_price (never below the limit;
  old_price through `crossed_out()`) and entered (`repriced`);
- the rule gives no campaign price now -> the ladder price pushed, row campaign null (`no_campaign_price`);
- in neither list any more -> the same (`not_offered`);
- a refused follow-up price push -> the row keeps what was first sent (`refused` + Ozon's message).

It runs once per run, never a second round. More than max(`FOLLOWUP_MIN` 50, `FOLLOWUP_MAX_SHARE` 5%) of the
planned-in products out = a bad read or a slow Ozon: nothing is re-pushed ("Campaign follow-up skipped: ...").
A re-read error is one line ("Campaign follow-up: could not re-read the campaign (...)"), with nothing re-pushed
and the exit code unchanged. Each handled row of `price_plan.json` holds what was finally sent (price,
old_price, kind, campaign) plus `campaign_followup` = `{result, price_before, deep, shallow}` (+ `error`).
Log: "Campaign follow-up (campaign re-read after the push): N planned product(s) not in the campaign -
re-entered a, repriced to Ozon's new range b, rule gives no campaign price now c, no longer offered d, refused
e." and up to 10 examples, or "... all N planned product(s) are in the campaign.". History (additive):
`by_brand[b]["elastic"]["followup"]` = `{checked, not_in, re_entered, repriced, no_campaign_price, not_offered,
refused, skipped_reason}` and top-level `elastic_followup` (totals; null when it did not run). `pushed_ok` and
the other counts stay the first push's. The ladder state is not touched. Limits:
- a product Ozon drops later than the re-read is still reported by `price_verify.py`;
- a product created that night, whose range follows every price change, can drop out again after the
  follow-up price; its detail then shows the follow-up result. Task #418: on 2026-12-17 the follow-up repriced 196
  products to Ozon's shallow price, and 43 of them (all created that night) were above Ozon's range again at the
  07:43 check (Ozon worked it out again from the new price, 0.888 x). 12-16's 59 were all in the campaign on 12-17:
  the next run, on the settled range, fixes them. A second round would only cut the price ~12% per round towards
  the limit, so the follow-up stays one round. Instead, `campaign_followup(..., created_reader=)` (main passes
  `fetch_created_dates`, read-only `/v3/product/info/list`) adds `created_at` (Ozon's raw string, or None) to each
  handled row's `campaign_followup` note; a failed read is one line ("Campaign follow-up: could not read creation
  dates (...)"), every note then has created_at None. Without a reader the notes are as before.

The next runs apply the rule to whatever range Ozon shows. **Crossed-out price** (`crossed_out()`, 2026-12-16): Ozon
refuses the whole price update when old_price is above the price by too little (148 offers on 12-16 whose
campaign price was just under the first price: "скидка должна быть больше 5%" / "больше 4.90"): price up to
3.90 USD -> more than 0.20, up to 97.00 -> more than 5% (of old_price, the stricter reading), over 97.00 ->
more than 4.90, plus a cent; otherwise old_price = price (no crossed-out price, which Ozon accepts), counted
as `no_crossed_out` (a ladder counter: dry run line "no crossed-out price (...)", history key, additive).
**`price_verify.py`** (step 3b of the .bat, read-only, never a traceback): compares `price_plan.json` with
`/v5/product/info/prices` and `/v2/actions/products`: price, old_price (0 accepted when it isn't above the
price), min_price (all within $0.01), planned-in-campaign products in it, and no live offer missing from the
plan; differing offers re-read up to 3 times 120 s apart (Ozon applies prices within minutes). A
`campaign_missing` detail adds the price job's follow-up result when the row has one (`followup_text()`, e.g.
"...; after the push: repriced 104.89 -> 92.62, Ozon range deep 73.68 / shallow 92.62"). **New products waiting
for Ozon's range** (task #418): a planned-in product not in the campaign is not a problem but
`info["pending_new"]` when (a) its follow-up result is `repriced` or `re_entered`, (b) its note's `created_at`
(aware ISO) is 0-36 h (`NEW_PRODUCT_HOURS`) before the check and (c) it is neither in `problems.campaign_missing`
nor in `campaign_pending_new` of yesterday's `price_verify_<date>.json`; every other missing product is
`campaign_missing` with the same detail as before (no follow-up, follow-up skipped / refused / no campaign price,
older products, no created_at, missing two checks in a row). `PROBLEMS` is unchanged. Waiting products are
re-read like the others (one enrolled at a re-read counts as in the campaign); the log prints "Waiting for Ozon
(not a problem today): N new product(s) ..." with up to 10 examples (detail + "; created <local time> - Ozon
still works its range out ..."), the detail file adds top-level `campaign_pending_new` {offer_id: detail}, the
history line adds `campaign_pending_new` (count, not in `problems`), and the OK line adds ", N new product(s)
waiting for Ozon's range (next run)" (exit 0 when only they remain). Prints the
counts, the not-priced reasons, up to 10 offers per problem, last line `Price check OK: ...` / `Price check: N
problem(s) ...` (exit 0 / 1; 2 = no plan for today or a read error). `price_verify_<date>.json` (every offer
per problem, not-priced offers per reason), `price_verify_history.jsonl` (`date, at, priced, checked, gone,
campaign_planned, campaign_in, kinds, not_priced, not_priced_reasons, problem_<type>, problems`). Check
`price-verify`. Tests: `tests/test_elastic_campaign.py`.

**Products Ozon does not take into the campaign** (task #447, health check `price-verify` 2026-12-21: "4 offer(s):
campaign missing"). Diagnosis (read-only Ozon reads at 11:00 the same day): MS-T53004439U-ECRU-48, HM-0983240082-L,
HM-1347893002-S and HM-1185566017-3638 (product ids 7404708658 / 7404712869 / 7404713559 / 7404714261) were created
on 12-18 02:00 UTC (about 3 days old, so not task #418's "new" products), for sale, rfbs stock 1-2, not under price
review (`is_quarantined` false), kind floor (2.2x cost, e.g. 192.64) just under Ozon's shallow price at the re-read
(196.47; 71.89 vs 70.59; 190.51 vs 184.04; 42.85 vs 42.81). The follow-up re-entered them at the same price and Ozon
answered "Product update has no changes", which `elastic_campaign.push` counted as "already at that price", so
the plan kept `campaign` true with no remark. By 11:00 they were still candidates, not enrolled, and Ozon had worked
their range out again from our price: shallow 180.09 / 65.90 / 174.64 / 39.28 (0.92-0.95 x our price), now even
under our min_price (Ozon's `min_seller_price`). So Ozon still moves a 3-day-old product's range after a price
change (the #418 effect, past 36 h), and under the unified price logic "no changes" is Ozon's answer both for an
enrolled product and for one it simply does not take. Nothing the job could do within the owner's rule (2.2x is
the floor); the next run prices them on the moved range (above shallow -> priced, not entered). Changes:
- `elastic_campaign.push` also returns `no_change_ids` (the products answered "no changes"; the count
  `no_change` unchanged; the history's elastic dict gets the additive count key `no_change_ids`).
- `campaign_followup`: a product re-entered at the SAME price (re_entered) that Ozon answers "no changes" for, while
  the re-read had it out and it was not rejected, is result **`not_taken`** (`FOLLOWUP_RESULTS`; additive
  history key `by_brand[b].elastic.followup.not_taken` and in `elastic_followup`). Its plan row keeps its price and
  gets `campaign_not_taken` = `{reason (NOT_TAKEN_TEXT, + "; Ozon has it under price review (is_quarantined)" when
  the re-read says so), at, quarantined}`. A repriced product keeps `repriced` (its price push changed the price,
  so its entry's "no changes" means nothing). Log: the follow-up line adds ", not taken by Ozon N" only when N > 0,
  then "Ozon did not take N product(s) into the campaign (answered no changes while not in it) - ..." with up to 10
  examples.
- `price_verify.py`: a planned-in product missing from the campaign whose row has `campaign_not_taken` is a note,
  `info["not_taken"]` (detail key `campaign_not_taken` {offer_id: detail}, history count `campaign_not_taken`, log
  "Ozon did not take into the campaign (not a problem today): ...", the OK line adds ", N product(s) Ozon did not
  take into the campaign (note)"), unless it is in yesterday's `campaign_missing`, `campaign_pending_new` or
  `campaign_not_taken` (`earlier_missing_ids` reads all three): then it is `campaign_missing`. So nothing stays
  out two checks in a row without a problem. Re-read like the others. Every other missing product is unchanged.
  `health_price_verify_check.py` shows the count as a note. The Price Management tab counts these products as
  before (out of the campaign: price above / in Ozon's range); its rows are unchanged.
- The 12-21 check itself stays red (that run predates the fix); on 12-22 the four are priced above Ozon's moved
  shallow price, so they are not planned in.

**Price-push lock** (task #432, `price_push_lock.py`, gitignored `price_push.lock`, hm_chrome_lock's file format
and stale rules: dead pid, taken before the last boot, older than 3 h -> taken over, "Price push lock: taking over a
stale lock ..."). `daily_price_update.py --apply` takes it just before the first brand's push
(`take_price_push_lock()`) and holds it through the campaign entries and the follow-up until `price_plan.json` is
written (released in a `finally`, also when a push raises). It waits at most `PRICE_JOB_LOCK_WAIT_S` (10 min) for
a content group in flight; still held -> "Price push lock held by <name> (pid N, since HH:MM) for 10 min - pushing
anyway" and the push goes ahead (prices never wait longer). A dry run never takes it. The content jobs hold it per
group (see "Crossed-out price kept" under Content rating), so no content import is built from a price read taken
just before the price job changes the price. The size edit (`size_chart_push.py --apply`, owner 2026-12-19) holds
it per Ozon page, from the page's price read to its last edit, with the content jobs' wait (`take_price_lock`).
The error fixer and the lookalike merge don't take it (they run before the push and re-send the live
old_price). A lock file that can't be used at all is one line and the job goes
on without it.

**Days per step: 7 / 5 / 5, last step 2.5x** (owner 2026-12-17: "first price 4x; if elastic not available: 7 days
not sold 3x, 7+5 days 2.7x, 7+5+5 days 2.5x stays there"; `STEP_DAYS_BY_STAGE`, `step_days(stage, on_elastic)`,
`LADDER` = 1 / 0.75 / 0.675 / 0.625 of the first price; before: 14 / 7 / 7 and 2.43x, from 2026-12-15; 14 at
every step before that). On Elastic Boosting the same step counter runs 7 / 7 / 5 (`ELASTIC_STEP_DAYS_BY_STAGE`:
2.4x for 7, 2.3x for 7, then 2.2x; the third step only moves the ladder price 2.7x -> 2.5x for when the product
leaves the campaign). `step()` records `on_elastic` on each entry (Ozon lists the product with a deep price that
day), which the `price-ladder` check reads. A product that joins or leaves the campaign keeps its step and days.
History: the last step counts in the new ladder key `drop_to_2_5x`; `drop_to_2_43x` stays (0). `STEP_DAYS` (14)
still drives the M&S seeding and the H&M start. 2026-12-17 dry run of the change: the first run drops 7,021
offers a step (M&S 4,936, H&M 2,085; 7+ unsold in-stock days at step 1) and lowers about 23,600 of 24,800 prices
(median M&S -20%, H&M -24%), mostly products already at the 55% boost moving from Ozon's 55% price to 2.4x /
2.3x / 2.2x cost. Tests: `tests/test_daily_price_calendar_days.py` (`test_step_days_are_7_5_5_and_7_7_5_on_elastic`),
`tests/test_elastic_campaign.py`.

**The 14 days are calendar days** (owner 2026-12-14: "of course calendar days,
don't be late reducing prices, it is important"). Until then the ladder counted
runs, so a day the job didn't price a brand was lost (H&M skipped 12-05, 12-08,
12-10, 12-11; M&S's 2.7× step came on 12-14 instead of 12-10). Now every run
writes `checked_on` (the run's day) and `was_in_stock` on each entry it looks at,
and `in_stock_days_to_add()` adds: the days between the previous run and today
when the offer was in stock at that run (taken to have stayed in stock until a
run sees it sold out), plus today when it's in stock today. An entry no run has
looked at yet (new upload, H&M start) counts from its `counted_on` day as in
stock. Out-of-stock stretches a run saw still don't count. A step still drops
one stage per run and restarts the clock at 0. One-time catch-up on 2026-12-14
(by hand, `price_ladder_catchup.jsonl`, backup
`price_ladder_state.before_calendar_catchup_2026-12-14.json`): offers in stock at
every run since their last step got the missed days back (H&M 4,213, M&S 518),
every entry got `checked_on` 2026-12-14, and a re-run of
`daily_price_update.py --apply` at 13:00 the same day pushed the 2,567 overdue
drops (H&M 2,322 to 3×, M&S 57 to 3× and 188 to 2.7×). Health check
`price-ladder` guards it.

## Warehouse routing (`warehouse_routing.py`)

Price-only rule (business instruction, 2026-11-24, task #47 — replaces the
old "under 500g AND under $80" rule): an item whose final sale price that day
(Ozon `price.price`, USD) is below $60 routes to the small-items warehouse
(`SMALL_WAREHOUSE_ID`) with 0 in the regular one; $60.00 or more routes to the
regular warehouse (`REGULAR_WAREHOUSE_ID`) with 0 in the small one. Weight is
not consulted; it applies to all brands (M&S and H&M alike). No valid price →
skipped, left where it is. Re-evaluated every stock-sync run, not just once at
upload (a price change can move eligibility). The target warehouse gets
`stock_urgency.urgency_stock(stock)` (task #394: only 0, 1 or 2) and the other
one 0, so no stock push sends more than 2. `warehouse_assignments.json` is
self-tracked state (Ozon doesn't reliably report back which warehouse holds
stock) — **`save_warehouse_assignments()` must merge into the existing file,
never overwrite** (different daily scripts call it with different-sized
subsets of the catalog; overwriting caused an earlier data-loss bug).

## Variant clashes (task #197, owner choice B + D)

Offers with the same 8292 ("Merge on One PDP") share one product page and must differ in at least
one aspect attribute (colour 10096, RU size 4295, colour name 10097, maker size 9533). When they
don't, Ozon warns `double_without_merger_offer`, keeps the later offer for sale on its own page and
rewrites its 8292 to `<group>_<offer_id>`. `variant_conflicts_report.py` (#197) is the read-only
report. The owner chose **D** (new uploads always carry 10097/9533, task #223, see "Current daily
jobs") and **B**: `fix_variant_conflicts.py` (task #224, not scheduled, no `.bat`) backfills the
existing clashes.
- Per merge group (split values mapped back to `<group>`): colour clash → 10097 on every offer of
  the group from the source colour text; size clash (socks "universal") → 9533 from the source size
  label. Generic groups (SET1...) and mixed groups are skipped and reported. An existing non-empty
  10097/9533 is never overwritten (reported if it differs). Only filled where Ozon marks the
  attribute `is_aspect` and free text (`dictionary_id == 0`) for that type.
- Re-check: an offer whose variant tuple is still not unique is `needs_owner` (no change, no 8292
  restore); a split offer whose tuple is unique gets 8292 = `<group>` back.
- Sources only (missing → reported): H&M `hm_inventory.json` candidates (`color_name`, the size
  `name` matching the offer_id token; letter tokens as is); M&S `products.csv` rows with
  `upload_to_ozon.build_sku(article, color, EU token) == offer_id` (`color`, `size_label`). A locked
  products.csv stops only the M&S part. Text goes through `variant_aspects`, same as uploads.
- Dry run by default → `variant_fix_report.json` / `.txt` (per-brand counts + the HM-1346497 group
  before/after). `--apply` re-imports each changed offer once via `/v3/product/import`
  (`fix_product_errors.build_item(live record, live price)` + only 10097/9533/8292), batches of 100,
  ≤50% of the remaining `daily_update` re-checked per batch (the rest waits), logged with before
  values and task_id to `variant_fix_log.jsonl` (undo = re-import the before values). `--only
  OFFER_ID` (expands to its merge group) and `--limit-groups N` for pilots. Idempotent. It uses no
  other write endpoint (a test checks this).

## Color-based duplicate prevention (`color_dedup.py`)

Business rule: if a product's color is clearly different from what's already
listed under a similar name, create it as a new product; if the color match
is ambiguous, don't — skip rather than risk a wrong duplicate. Implemented via
`TURKISH_COLOR_FAMILY`/`ENGLISH_COLOR_FAMILY_KEYWORDS` many-to-many family
sets and `is_clearly_different_color()` (true only when family sets are fully
disjoint). Wired into `upload_to_ozon.py` alongside the existing prefix-based
duplicate check.

## Size handling

- **Since 2026-12-19 the Russian size follows the approved size rules** (`ru_size_rules.py`, see "Russian
  sizes"). `map_size_to_ozon()` / `hm_catalog.ru_size` below are the old table: a new listing is still built with
  it, and `ru_size_rules.apply_to_new_items` replaces that size once `NEW_PRODUCTS_LIVE` is True.
- `map_size_to_eu()` builds the offer_id's size token; `map_size_to_ozon()`
  builds the RU size *attribute* shown to buyers. These are deliberately
  separate — don't conflate them.
- **Letter-only size labels** (M&S shows no numeric size anywhere, e.g. label
  exactly `"M (UK M)"`) use the letter verbatim in the offer_id (`-M`, not a
  fabricated EU number) — business-confirmed 2026-09-03. This is the general
  behavior for every clothing type, not something to special-case per
  category.
- **Socks** are the one exception with genuinely different sizing: M&S gives
  shoe-size *ranges* ("35.5-38"), so the RU size attribute resolves to
  "universal" (dictionary id `35646`) rather than picking an arbitrary number
  from the range. `is_socks(name)` tells callers which path to use.
- **Fit sizes: petite and leg lengths** (task #439). M&S sells one size in several fits on the same colour page
  ("36 (UK 8REG)", "36 (UK 8SHT) - Short", "34 (UK 6LNG) - Long", "20 (UK 20PET)", "M (UK MSHT)", " (UK MLNG)";
  706 colour pages on 2026-12-20). Only REG was read before, so about 600 M&S products a night were skipped ("no
  size could be mapped").
  - `ozon_mapping.split_fit(label)` -> (regular size, fit code); `FIT_CODES` = PET (petite), SHT, XSH (extra
    short), MID, LNG, TAL (tall), XL (extra long). REG is the regular size: no fit, exactly as before.
  - A fit size gets the **same Russian size** as its regular size (`extract_uk_size` / `extract_letter_size`
    strip the fit, so `map_size_to_ozon` is unchanged), its **own offer_id token** = the regular EU token + the
    fit (`map_size_to_eu`: "36SHT", "48PET", "MLNG"; never the label's leading number, which on petite labels is
    the UK number), the **maker size 9533** = the label as written (as always), and the **fit word in the name**
    of that offer only (`upload_to_ozon.FIT_NAME_RU`, `name_with_fit`: "..., укороченная длина"; one dict to
    change the wording). Never in the Russian size. So regular / short / long of one article and colour differ in
    offer_id and 9533 (`variant_key`) and don't clash.
  - **Skip rather than guess**: a UK number outside the chart ("36 (UK 819) - 19 in", " (UK 36XL)"), text before
    the bracket that is not the size's EU number, UK number or letter, a letter + XL, "6XL (UK 6XL)", "XL (UK
    XLNG)", XXXL forms, "STD", kids' "9-10 Yaş (UK 9-10YLNG)" and men's waist+leg "30 (UK 3029)" map to nothing.
  - **No mapped label changed**: `tests/fixtures/ms_size_labels_before_439.json` holds the 775 real labels of
    products.csv (2026-12-20) with their results before the task; a test checks every label mapped then maps the
    same now (133 labels) and that the 167 newly mapped ones are all fit sizes. products.csv, pages with stock:
    mappable in-stock offers 22,732 -> 25,501 of 32,125; pages with every in-stock size mapped 4,555 -> 5,070;
    pages with none mapped 643 -> 550 (inch lengths, kids' ages, men's waist+leg, XXXL remain).
  - **Stock matching** (`refresh_live_stock.build_stock_updates_for_url`): a fit row is matched by its own token
    ("-36SHT"); it fills the plain "36" / letter key only when the page has no regular row for it. Before, the
    last row of a number won, so a regular "-36" offer could get the short or long row's stock: the first 01:00
    run after the merge can change the stock of some regular offers on those pages. `update_stocks` and the other
    `map_size_to_eu` callers follow by themselves.
  - **Russian size rules** (`ru_size_rules`): `size_key` reads a fit size as its regular size ("36 (UK 8SHT)" ->
    'UK 8', token "36SHT" too; `fit_base`, `fit_of`), and `new_item_sizes` compares sizes within one fit only
    (regular + short share a Russian size on purpose, so the product is not held).
  - Known quirk left alone (the regression rule): kids' range labels such as "12-18 Ay (UK 12-18)" still read as
    UK 12; kids are kept out by their department, not by the size mapper. H&M shows no fit labels: `hm_catalog`
    is unchanged. Tests: `tests/test_product_mapping.py`.
- Size labels with a trailing "REG" fit qualifier (e.g. `"42 (UK 14REG)"`) —
  `extract_uk_size()`/`extract_letter_size()` strip it; a plain regex without
  this silently failed to parse 158 real articles.

## Known Ozon API quirks

- Daily `daily_create` quota usage in `/v4/product/info/limit` **lags actual
  submissions** — don't treat a low usage number as proof items were lost.
- `/v1/product/update/offer-id`'s real batch limit is **25**, not 250 (a
  community-doc number that's wrong — found via a live 400).
- `/v1/actions` and `/v1/actions/candidates` are GET-shaped read endpoints;
  `/v1/actions/candidates`'s `stock` field specifically is unreliable (see
  Margin section above).
- `/v1/description-category/attribute/values` needs `last_value_id`-based
  pagination (`limit` max 200) — a big `limit` value alone 404s with a
  confusing "dictionary not found" error.
- Ozon sometimes **resets connections** (`ConnectionResetError` / WinError
  10054, "Connection aborted.") for about 30-45 s, seen around 05:00 on 5 of
  10 price-job days (2026-11-25..12-03). So `ozon_client.call` retries
  network errors and HTTP 429/5xx 7 times over about 2 minutes
  (`RETRY_DELAYS_S` = 2/5/10/20/30/60 s, no wait after the last attempt) and
  notes each retry on stderr (`! Ozon <path> attempt N/7 failed (...),
  retrying in Ns`, never the credentials); other 4xx still raise at once, and
  the final error is still `Failed after N attempts calling <path>: <error>`.
  An explicit `retries=N` means N attempts. Before task #245 it had 3 attempts
  about 6 s apart, so `refresh_prices.py` crashed with a traceback, M&S prices
  were skipped (exit 3) and the `log-price` check failed. Tests patch
  `ozon_client._sleep`, never sleep for real.

## Environment

Requires `.env` with `OZON_CLIENT_ID`, `OZON_API_KEY`, and an Anthropic API
key for `auto_translate.py` (loaded via `anthropic.Anthropic()`'s default env
var). `gh` CLI must be reachable (installed at
`C:\Program Files\GitHub CLI\gh.exe`, not necessarily on PATH) with the
`Tugberk-AI` account authenticated for daily report posting.
Optional `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` for the 10am
Telegram summary (`telegram_notify.py`; the token is never printed).

## Working conventions

- Never guess a size/color/category mapping — return `None`/skip and log it.
  Every mapping function in this repo follows "skip rather than guess" as a
  hard rule; a wrong guess becomes a wrong live listing.
- Scratch/diagnostic one-off scripts belong in `_temp_*.py` (gitignored) and
  should be deleted after use, not left in the repo.
- Never fabricate specific facts in translated content (fiber percentages,
  certifications, warranty terms) — state only what the source page actually
  says.
- When a script's output looks empty right after backgrounding it on
  Windows, it's very likely stdout buffering, not a real failure — check the
  process is still running before concluding a step produced nothing.
