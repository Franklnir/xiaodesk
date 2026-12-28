@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "XIAODESK_HOME=%~dp0"

set "PYTHON_BIN="
if exist "%XIAODESK_HOME%.venv\Scripts\python.exe" (
    set "PYTHON_BIN=%XIAODESK_HOME%.venv\Scripts\python.exe"
) else (
    set "PYTHON_BIN=python"
)

"%PYTHON_BIN%" "%XIAODESK_HOME%main.py" %*
exit /b %errorlevel%
