@echo off
REM 2026-12-16: no longer scheduled -- the 00:10 new products job builds the list itself as its first step
REM (run_new_products.py --product-list). This file stays for a manual run of the list.
REM Was: local product list of the M&S and H&M sites (owner 2026-12-15, Task Scheduler: OzonSales_ProductList, daily
REM 00:15, hidden via pythonw.exe hidden_launch.pyw run_product_list.bat). site_products.py reads the listing pages
REM only and saves site_products.json, site_products_hm_pages.json and new_products_listing.json, so the 03:00
REM new products job doesn't read the sites to find products. Log: product_list_YYYY-MM-DD.log.
REM Checks: job-product-list, log-product-list, new-products-all-products.
cd /d "%~dp0"
set PYTHONUTF8=1
set PY="C:\Users\Tugberk\AppData\Local\Programs\Python\Python314\python.exe"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set D=%%d
set LOG=product_list_%D%.log

echo [%date% %time%] Starting product list >> %LOG%
%PY% -u site_products.py >> %LOG% 2>&1
set RC=%errorlevel%
echo [%date% %time%] Finished with exit code %RC% >> %LOG%
exit /b %RC%
