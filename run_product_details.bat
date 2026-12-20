@echo off
REM Product details reader (task #438, epic #435; Task Scheduler: OzonSales_ProductDetails, every 30 min at
REM :20 / :50). Started hidden: pythonw.exe hidden_launch.pyw run_product_details.bat (no window; the H&M
REM Chrome is hidden). Registered by install_product_details_task.py.
REM product_details_reader.py: reads the product pages of products NOT on Ozon yet into product_db.sqlite
REM (sizes + stock, colours, price, photos, description facts, composition, care, attributes), urgent
REM categories first, categories set to never skipped. M&S: up to 300 pages / 12 min a run, not 00:05-07:00.
REM H&M: slow, one group of at most 15 pages a run, 20-30 s apart, not 00:05-05:00, only in minutes
REM :20-:30 / :50-:00 (the rolling stock job reads H&M at :05 / :35); a 403 ends the group, the next waits
REM 30 min, 3 blocked groups in a row = no more H&M that day. No Ozon call.
REM Log: product_details_YYYY-MM-DD.log. Checks: job-product-details, product-details.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=product_details_%D%.log

echo [%date% %time%] Starting product details read >> %LOG%
%PY% -u product_details_reader.py >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
