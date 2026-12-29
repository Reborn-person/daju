@echo off
setlocal
cd /d "%~dp0"
py -3 -X utf8 server.py --demo --host 127.0.0.1 --port 8765
