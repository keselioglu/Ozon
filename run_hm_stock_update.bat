@echo off
REM MANUAL full H&M stock read (task #401). Until task #401 this was the daily 02:00 job (Task Scheduler:
REM OzonSales_DailyHMStockUpdate); `python install_hm_rolling_task.py --go-live` disables that task: H&M stock
REM is now checked every 30 min by OzonSales_HMRollingStock (hm_rolling_stock.py, run_hm_rolling_stock.bat).
REM Run this by hand only for a one-off full read of every live H&M product.
REM refresh_hm_stock.py opens a normal Chrome window (own profile), reads H&M TR stock,
REM pushes 2 / 1 / 0 to Ozon (stock is only 0, 1 or 2, task #394). Aborts without pushing if >20% of products
REM can't be read. It also records each live H&M offer's TR cost (lowest current price, sale price if any)
REM in hm_price_history.jsonl, read by the 05:00 daily_price_update.py run (H&M ladder).
REM A short H&M block: it re-warms on the H&M home page, then re-reads failed products once before the 20% abort.
REM A blocked home page (403 Access Denied): fresh session (cookies cleared), waits up to 60 min, then stops reading.
REM Product pages answering 403 (task #339): new session before each re-warm, 15-min cool-downs (same 60 min), then it stops early.
REM The resume helper no longer starts a blocked run again (task #401: OzonSales_DailyHMStockUpdate left its JOBS).
REM Then the products list (product_register.json, the app's Products tab) is rebuilt from the job's files (task #400,
REM local files only); the end line keeps refresh_hm_stock.py's exit code.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=hm_stock_daily_%D%.log

echo [%date% %time%] Starting H^&M stock refresh >> %LOG%
%PY% -u refresh_hm_stock.py --apply >> %LOG% 2>&1
set RC=%errorlevel%
%PY% -u product_register.py >> %LOG% 2>&1
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
