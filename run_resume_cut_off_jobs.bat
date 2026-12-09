@echo off
REM At sign-in: start a daily OzonSales job again when a restart or sign-out cut it off (task #347/#353).
REM Scheduled as OzonSales_ResumeCutOffJobs by install_resume_task.py (task #348/#351): at sign-in and
REM every 30 min 01:15-22:15; resumes only start 01:00-21:59. Check: job-/log-resume-cut-off.
REM 2026-12-09: Windows Update restarted the PC at 03:59 and killed the 03:00 new products job (last
REM result 0x40010004, no "Finished with exit code" line in its log); "start when available" only covers
REM missed starts, so nothing started it again and nothing was uploaded that day.
REM resume_cut_off_jobs.py reads today's log of each OzonSales_Daily* job. A log whose last line is not
REM the .bat's "Finished with exit code N" / "SKIPPED:" line = cut off -> the task is started again with
REM schtasks /run, in schedule order, one at a time. Skipped: running, disabled, ended by hand or by its
REM time limit (0x41306), or already resumed twice today. History: resume_cut_off_jobs_history.jsonl.
REM Log: resume_cut_off_jobs_YYYY-MM-DD.log (UTF-8).
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=resume_cut_off_jobs_%D%.log

echo [%date% %time%] Checking for daily jobs cut off by a restart or sign-out >> %LOG%
%PY% -u resume_cut_off_jobs.py >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
