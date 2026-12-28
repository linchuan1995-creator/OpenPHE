@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在使用 PyInstaller 构建 OpenPHE 独立 Windows 发行包...
".venv\Scripts\pyinstaller.exe" --clean --noconfirm OpenPHE.spec
if errorlevel 1 (
    echo 构建失败，请检查上方日志。
    pause
    exit /b 1
)
if not exist "dist\OpenPHE\data" mkdir "dist\OpenPHE\data"
if exist "data\plate_library.json" copy /Y "data\plate_library.json" "dist\OpenPHE\data\plate_library.json" >nul
echo.
echo 构建完成！可执行程序位于: dist\OpenPHE\OpenPHE.exe
pause
