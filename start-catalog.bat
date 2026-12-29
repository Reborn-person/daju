@echo off
setlocal
cd /d "%~dp0"
if not exist "review\catalog-review.sqlite3" (
  echo Catalog review database not found. No new database created.
  pause
  exit /b 1
)
py -3 -B -X utf8 server.py --host 127.0.0.1 --port 8874 --db "review\catalog-review.sqlite3"
if errorlevel 1 pause
