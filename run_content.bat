@echo off
REM Daily 07:30 content development (Task Scheduler: OzonSales_DailyContent, owner decision 2026-12-01,
REM Dev Manager #195). Goal: every product's Ozon content rating >= 80.
REM Phase 1 (owner, 2026-12-01): descriptions only (annotation 4191), at most 150 offers a day.
REM Photos/video/rich content wait for the Yandex media host.
REM Descriptions are 300-480 characters (Ozon scores 100-500 fully, over 500 only half). Rule (task #396):
REM a description under 300 characters whose M&S page has real facts (description paragraph or detail
REM lines, read read-only on demand), or one outside 100-500 characters, is rewritten from the page facts
REM (fabric mix, fit, length, sleeve, care, colour). The same push sets composition (4604) and care (4655)
REM to the M&S label where they differ. The owner's 2026-12-14 test offers are never touched.
REM Summary line before Done: "Descriptions (M&S): candidates N offer(s), rewritten M offer(s), ..."
REM (health check content-descriptions).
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
