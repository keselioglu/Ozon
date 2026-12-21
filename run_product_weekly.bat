@echo off
REM Weekly product check (task #442, epic #435 phase 7; Task Scheduler: OzonSales_WeeklyProductCheck, Sunday 12:00).
REM Started hidden: pythonw.exe hidden_launch.pyw run_product_weekly.bat. Registered by install_product_weekly_task.py.
REM product_weekly_check.py: the week's new, reopened and gone products per brand from product_db.sqlite (no site
REM or Ozon request); products not on Ozon with details older than 14 days and reopened ones are queued for the slow
REM detail reader (it reads them at its own pace); product_weekly_report.json, product_weekly_history.jsonl and one
REM Telegram message. Log: product_weekly_YYYY-MM-DD.log. Check: product-weekly-check.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=product_weekly_%D%.log

echo [%date% %time%] Starting weekly product check >> %LOG%
%PY% -u product_weekly_check.py >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
