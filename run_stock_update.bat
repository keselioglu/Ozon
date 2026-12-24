@echo off
REM Daily 01:00 stock refresh (Task Scheduler: OzonSales_DailyStockUpdate).
REM 1) stock_preflight.py  - read-only safety gate (Ozon API + M&S reachable)
REM 2) refresh_live_stock.py - re-reads live M&S stock, pushes it to Ozon (0, 1 or 2)
REM    Colour check (owner 2026-12-22, refresh_live_stock.COLOUR_CHECK): each offer is read on its OWN colour's
REM    page; a size M&S shows only in another colour counts as 0; a page whose colour data can't be read pushes
REM    nothing for its offers (they keep their Ozon stock).
REM    Read budget (task #471): stops reading after 255 min, pushes what it read; pages not read keep their
REM    Ozon stock and are read first the next night (ms_stock_unread_pages.json).
REM Both write to refresh_live_stock_daily_YYYY-MM-DD.log (UTF-8).
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=refresh_live_stock_daily_%D%.log

echo [%date% %time%] Preflight >> %LOG%
%PY% -u stock_preflight.py >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] SKIPPED: preflight failed, no stock pushed. >> %LOG%
  exit /b 1
)
echo [%date% %time%] Starting stock refresh >> %LOG%
%PY% -u refresh_live_stock.py >> %LOG% 2>&1
echo [%date% %time%] Finished with exit code %errorlevel% >> %LOG%
