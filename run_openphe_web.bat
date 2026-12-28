@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
echo Starting OpenPHE Web Studio on http://127.0.0.1:8765 ...
".venv\Scripts\python.exe" -m openphe.web --host 127.0.0.1 --port 8765
pause
