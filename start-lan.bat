@echo off
setlocal
cd /d "%~dp0"
py -3 -X utf8 server.py --lan --host 127.0.0.1 --port 8765
pause
