@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 180
pause
