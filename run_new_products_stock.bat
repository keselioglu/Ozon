@echo off
REM Daily 08:30 follow-up stock push for the day's new M&S offers (owner 2026-12-18, Task Scheduler:
REM OzonSales_NewProductsStock). The 00:10 new products job pushes stock 30 s after the import, while Ozon is still
REM moderating, and hundreds of rows fail ("Product is not moderated"): those offers sat at stock 0 until 01:00.
REM Started hidden: pythonw.exe hidden_launch.pyw run_new_products_stock.bat [dryrun|apply].
REM Registered by install_new_products_stock_task.py. Argument apply -> push; anything else -> --dry-run.
REM Log: new_products_stock_YYYY-MM-DD.log. Checks: job-new-products-stock, log-new-products-stock.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=new_products_stock_%D%.log
set ARGS=--dry-run
if /i "%~1"=="apply" set ARGS=

echo [%date% %time%] Starting new products stock push >> %LOG%
%PY% -u push_new_products_stock.py %ARGS% >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
