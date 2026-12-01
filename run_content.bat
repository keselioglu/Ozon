@echo off
REM Daily 07:30 content development (Task Scheduler: OzonSales_DailyContent, owner decision 2026-12-01,
REM Dev Manager #195). Goal: every product's Ozon content rating >= 80.
REM Phase 1 (owner, 2026-12-01): longer descriptions only (annotation 4191, 600-1500 chars, facts from
REM our data only), at most 150 offers a day. Photos/video/rich content wait for the Yandex media host.
REM To widen it later: change --only / --limit-offers below.
REM Log: content_daily_YYYY-MM-DD.log (UTF-8). Per-offer results: content_improvement_log.jsonl.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=content_daily_%D%.log

echo [%date% %time%] Content development: longer descriptions, max 150 offers >> %LOG%
%PY% -u improve_content.py --only annotation --limit-offers 150 --max-minutes 150 >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
