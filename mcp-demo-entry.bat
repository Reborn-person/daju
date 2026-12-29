@echo off
setlocal
cd /d "%~dp0"
py -3 -X utf8 mcp_entry.py --db "%~dp0data\demo.sqlite3" --mode read
