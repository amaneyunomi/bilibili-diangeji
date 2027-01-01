@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build_dotnet.ps1"
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)
echo.
echo Build succeeded:
echo   完整版: dist\BiliOrderSong-win64.zip
echo   便携版: dist\BiliOrderSong-Portable.exe
pause
