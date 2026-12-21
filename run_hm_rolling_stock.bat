@echo off
REM H&M stock around the clock (task #401, Task Scheduler: OzonSales_HMRollingStock, every 30 min for 24 h).
REM Started hidden: pythonw.exe hidden_launch.pyw run_hm_rolling_stock.bat [dryrun|apply] (no window; Chrome
REM runs minimized without focus). Registered by install_hm_rolling_task.py (--go-live: apply + the 02:00
REM OzonSales_DailyHMStockUpdate disabled). hm_rolling_stock.py: this run's share of the H&M category pages
REM (all of them every 24 h), product pages only for products unseen at their 72 h deadline (max 20 a run,
REM 20 min), pushes 2/1/0 for what it read (no 20% abort), H&M cost rows, the products list's checks.
REM Argument apply -> --apply; anything else -> a dry run with --cross-check 3 (category page vs product page).
REM Log: hm_rolling_stock_YYYY-MM-DD.log. Checks: job-hm-rolling, hm-rolling-stock.
REM Task #438/#450: ensure_scheduled_tasks.py first registers OzonSales_ProductDetails and OzonSales_WeeklyProductCheck
REM when missing, and starts the weekly check once while product_weekly_report.json is missing (never changes RC).
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=hm_rolling_stock_%D%.log
set ARGS=--cross-check 3
if /i "%~1"=="apply" set ARGS=--apply
%PY% -u ensure_scheduled_tasks.py >> %LOG% 2>&1

echo [%date% %time%] Starting H^&M rolling stock check >> %LOG%
%PY% -u hm_rolling_stock.py %ARGS% >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
