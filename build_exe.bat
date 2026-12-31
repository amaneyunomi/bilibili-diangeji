@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean BiliOrderSong-OneFile.spec
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)
echo Build succeeded (single file): dist\BiliOrderSong-Portable.exe
echo Building folder version...
python -m PyInstaller --noconfirm --clean BiliOrderSong.spec
if errorlevel 1 (
    echo Folder build failed.
    pause
    exit /b 1
)
echo Build succeeded (folder): dist\BiliOrderSong\BiliOrderSong.exe
pause
