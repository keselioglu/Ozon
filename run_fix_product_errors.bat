@echo off
REM Daily 06:30 check-and-fix of offers Ozon shows as not for sale because of card errors
REM (Task Scheduler: OzonSales_DailyFixProductErrors, owner decision 2026-12-01, Dev Manager #190).
REM fix_product_errors.py --apply: weight error -> per-type package (realistic weight x 0.7);
REM SPU duplicate of a live offer of ours -> archive; hashtags in description -> removed;
REM hashtag symbol/brand errors -> hashtags removed; attribute out of range -> archive;
REM stuck with no error -> small description change, still stuck 3 days later -> archive.
REM First rule (task #236): any Ozon error on a card created over 90 days ago -> archive, except taken off sale / fixed in the last 2 days.
REM Log: fix_product_errors_daily_YYYY-MM-DD.log (UTF-8). Report: product_errors_report.json.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=fix_product_errors_daily_%D%.log

echo [%date% %time%] Checking and fixing offers with Ozon card errors >> %LOG%
%PY% -u fix_product_errors.py --apply >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
