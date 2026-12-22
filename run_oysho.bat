@echo off
REM Oysho nightly job (owner 2026-12-22, Task Scheduler: OzonSales_Oysho, daily 00:30, hidden).
REM oysho_daily.py: Oysho Turkey catalogue (headless Chrome, the shop's own API), stock 2/0 for the OYSH- offers,
REM new products (urgent: panties, panty sets, pajamas, slippers, flip-flops; never: bras; others medium;
REM oysho_rules.json daily_offers, default 500), upload after the Ozon day starts (03:05).
REM Started hidden: pythonw.exe hidden_launch.pyw run_oysho.bat [dryrun|apply]. Registered by install_oysho_task.py.
REM Log: oysho_YYYY-MM-DD.log, last line "Done. Oysho <date>: ...". Checks: job-oysho, log-oysho.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=oysho_%D%.log
set ARGS=
if /i "%~1"=="apply" set ARGS=--apply

echo [%date% %time%] Starting Oysho nightly job >> %LOG%
%PY% -u oysho_daily.py %ARGS% >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
