@echo off
REM One-time owner action (task #352, owner decision 2026-12-09): Windows Update never restarts this PC
REM while a user is logged on (the daily OzonSales_* jobs only run while logged on). On 2026-12-09 at
REM 03:59 a Windows Update restart killed the 03:00 new-products run.
REM Runs windows_update_policy.py --apply: writes 5 REG_DWORD values under
REM HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU (NoAutoUpdate 0, AUOptions 4,
REM ScheduledInstallDay 0, ScheduledInstallTime 12, NoAutoRebootWithLoggedOnUsers 1), then checks them.
REM Needs administrator: started normally it asks Windows (UAC) to start itself again as administrator.
REM Undo: delete those five values (CLAUDE.md "Windows Update restarts"). Agents never run this file.
setlocal
if /i "%~1"=="elevated" goto :run
fltmc >nul 2>&1
if not errorlevel 1 goto :run
echo Asking Windows for administrator rights (UAC)...
powershell -NoProfile -Command Start-Process -FilePath '%~f0' -ArgumentList 'elevated' -Verb RunAs
if errorlevel 1 (
    echo Not started as administrator: nothing changed.
    pause
    exit /b 2
)
exit /b 0

:run
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
if not exist %PY% set PY=python
%PY% windows_update_policy.py --apply
set RC=%errorlevel%
echo.
echo Finished with exit code %RC%
pause
exit /b %RC%
