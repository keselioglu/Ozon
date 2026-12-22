@echo off
REM Daily new products to Ozon, M&S + H&M (Task Scheduler: OzonSales_DailyNewProducts, 00:10, at most 7h50m;
REM owner 2026-12-16, registered by install_new_products_task.py). run_new_products.py --product-list:
REM   1. builds the local product list (site_products.py -> product_list_YYYY-MM-DD.log), about 25 min
REM   2. reads the planned H&M products slowly (15 product pages a group, a group every 20 min) until 04:30
REM   3. reads the planned M&S products; M&S also makes up what H&M did not deliver
REM   4. translates, builds, and uploads after 03:00 (Ozon's day and its 2,000-offer limit start then),
REM      waits for Ozon's import result, then sets stock for the new offers only.
REM      Reserve 100% (owner 2026-12-18): a 2,000 day prepares 2,000 + 2,000 spare offers; spares only
REM      complete the 2,000 (short categories, offers Ozon did not import), never more.
REM      On Ozon per colour (owner 2026-12-22, colour_on_ozon.py): a product page counts as on Ozon only when
REM      its own colour has an offer there (live or archived); a new colour of a listed product is added like a
REM      new product; a colour that can't be told apart from a listed one stays on Ozon (no duplicates).
REM      Russian sizes (owner 2026-12-19): once ru_size_rules.NEW_PRODUCTS_LIVE is True every new offer gets the
REM      Russian size of the approved size rules (ru_size_rules.json: by body measurement on Ozon's own size
REM      chart, per brand and category); until then the old table (XS 42, S 44, M 46 ..., UK + 34, EUR + 6).
REM Product database (task #441, epic #435): when product_db.sqlite is usable (synced < 30 h ago, ready products), step 2+3 are
REM   replaced: ready products are picked by the saved priorities, only the picked products' price and stock are
REM   refreshed (M&S product page, H&M saved listing hits), then build and upload as above. Not usable -> steps 2-3 as before.
REM Numbers and priorities: new_product_rules.json (Ozon Sales app, New Product Adding). Plan 0 -> does nothing.
REM Writes new_products_daily_YYYY-MM-DD.log, new_products_status.json, new_products_history.jsonl.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=new_products_daily_%D%.log

echo [%date% %time%] Starting new products run >> %LOG%
%PY% -u run_new_products.py --product-list >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
