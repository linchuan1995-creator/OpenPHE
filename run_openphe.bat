@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m openphe.main
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m openphe.main
) else (
    "%USERPROFILE%\.local\bin\uv.exe" run python -m openphe.main
)
