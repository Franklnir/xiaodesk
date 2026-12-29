@echo off
setlocal
title XiaoDesk Desktop
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py app %*
) else (
    python main.py app %*
)
endlocal
