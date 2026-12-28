@echo off
setlocal
title XiaoDesk Installer
cd /d "%~dp0"
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Membuat virtual environment .venv...
    where py >nul 2>nul
    if %errorlevel%==0 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 (
        echo [ERROR] Gagal membuat .venv. Pastikan Python 3.10+ terinstal.
        pause
        exit /b 1
    )
) else (
    echo [1/4] Virtual environment .venv sudah ada.
)

echo [2/4] Menginstal dependensi inti (ringan, tanpa audio/Qt6/avatar)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\pip.exe" install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Gagal menginstal dependensi inti.
    pause
    exit /b 1
)

if not exist "config.json" (
    if exist "config.example.json" (
        echo [3/4] Membuat config.json dari config.example.json...
        copy /Y "config.example.json" "config.json" >nul
    )
) else (
    echo [3/4] config.json sudah ada, dilewati.
)

set "BIN_DIR=%LOCALAPPDATA%\XiaoDesk\bin"
if not exist "%BIN_DIR%" mkdir "%BIN_DIR%"
echo [4/4] Memasang perintah global 'xiaodesk' di "%BIN_DIR%"...
(
    echo @echo off
    echo setlocal
    echo set "PYTHONUTF8=1"
    echo set "PYTHONIOENCODING=utf-8"
    echo set "XIAODESK_HOME=%APP_DIR%"
    echo "%%XIAODESK_HOME%%\.venv\Scripts\python.exe" "%%XIAODESK_HOME%%\main.py" %%*
    echo exit /b %%errorlevel%%
) > "%BIN_DIR%\xiaodesk.cmd"

powershell -NoProfile -Command "$d='%BIN_DIR%'; $p=[Environment]::GetEnvironmentVariable('Path','User'); if (-not $p) { $p='' }; $parts=@($p -split ';' | Where-Object { $_ -ne '' -and ($_.TrimEnd('\') -ine $d.TrimEnd('\')) }); $parts += $d; [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')"

echo.
echo [SELESAI] Buka terminal baru lalu jalankan:
echo   xiaodesk start   (buka GUI saat pertama kali, terminal setelah MCP tersimpan)
echo   xiaodesk web     (buka dashboard lokal: File Buatan, Riwayat, & Log)
echo   xiaodesk open    (buka folder Documents\XiaoDesk)
pause
endlocal
