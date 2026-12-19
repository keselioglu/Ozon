@echo off
REM Daily 07:30 content development (Task Scheduler: OzonSales_DailyContent, owner decision 2026-12-01,
REM Dev Manager #195). Goal: every product's Ozon content rating >= 80.
REM Phase 1 (owner, 2026-12-01): descriptions only (annotation 4191), at most 150 offers a day:
REM M&S at most 100 offers in 100 min (improve_content.py), then H&M at most 50 offers in 50 min
REM (improve_content_hm.py, task #397). The task's time limit is 3 h (PT3H). Both parts always run.
REM Photo/video upload to Ozon is solved: Yandex media host live since 2026-12-19 (media_storage.py).
REM This job still pushes descriptions only (--only annotation) until the owner turns photos/video on.
REM Descriptions are 300-480 characters (Ozon scores 100-500 fully, over 500 only half). Rule (task #396):
REM a description under 300 characters whose source page has real facts, or one outside 100-500 characters,
REM is rewritten from the page facts (fabric mix, fit, length, sleeve, care, colour). The same push sets
REM composition (4604) and care (4655) to the source label where they differ.
REM M&S facts: the M&S page (description paragraph or detail lines), read read-only on demand.
REM H&M facts (task #397): hm_product_facts.json, written by the 02:00 H&M stock job from the pages it
REM already reads; the H&M part never opens H&M.
REM The owner's 2026-12-14 test offers are never touched.
REM Summary lines before each part's Done line: "Descriptions (M&S): ..." and "Descriptions (H&M): ..."
REM (health check content-descriptions). Each part pushes nothing and exits 2 ("STOP: ...") when yesterday's
REM batch of its brand lowered the rating.
REM Exit code: the first non-zero of the two parts (M&S first), else 0; one "Finished with exit code N" line.
REM To widen it later: change --only / --limit-offers / --max-minutes below.
REM Log: content_daily_YYYY-MM-DD.log (UTF-8). Per-offer results: content_improvement_log.jsonl.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=content_daily_%D%.log

echo [%date% %time%] Content development: descriptions, M^&S max 100 offers >> %LOG%
%PY% -u improve_content.py --only annotation --limit-offers 100 --max-minutes 100 >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Content development: descriptions, H^&M max 50 offers - M^&S part exit code %RC% >> %LOG%
%PY% -u improve_content_hm.py --only annotation --limit-offers 50 --max-minutes 50 >> %LOG% 2>&1
set RC_HM=%errorlevel%
if "%RC%"=="0" set RC=%RC_HM%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
