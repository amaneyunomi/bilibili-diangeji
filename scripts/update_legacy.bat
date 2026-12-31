@echo off
chcp 65001 >nul
title BiliOrderSong Legacy Updater
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update_legacy.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
    echo Update failed with exit code %RC%. Please check the log path above.
) else (
    echo Done. You can close this window now.
)
if "%~1"=="" pause
exit /b %RC%
