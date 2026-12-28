@echo off
setlocal
title XiaoDesk MCP Control
cd /d "%~dp0"

set "PYTHON_BIN="
if exist ".venv\Scripts\python.exe" (
    set "PYTHON_BIN=.venv\Scripts\python.exe"
) else (
    set "PYTHON_BIN=python"
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if "%~1"=="" (
    "%PYTHON_BIN%" main.py start
) else (
    "%PYTHON_BIN%" main.py %*
)
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [XiaoDesk] Berhenti dengan kode error %EXIT_CODE%.
    pause
)
endlocal
