@echo off
REM Daily lookalike colour merge on Ozon, photo-checked (task #407, Task Scheduler: OzonSales_DailyLookalikeMerge,
REM 05:45, after the 03:00 new products and before the 06:30 error fixer). Started hidden:
REM pythonw.exe hidden_launch.pyw run_lookalike_merge.bat [dryrun|apply]. Registered by install_lookalike_task.py.
REM Argument apply -> --apply; anything else -> a dry run. Log: lookalike_merge_YYYY-MM-DD.log.
REM Checks: job-lookalike-merge, log-lookalike-merge.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=lookalike_merge_%D%.log
set ARGS=
if /i "%~1"=="apply" set ARGS=--apply

echo [%date% %time%] Starting lookalike merge >> %LOG%
%PY% -u lookalike_merge.py %ARGS% >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
