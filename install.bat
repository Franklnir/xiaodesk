@echo off
setlocal
title XiaoDesk One-Click Installer
cd /d "%~dp0"
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "NO_LAUNCH=0"
if /I "%~1"=="--no-launch" set "NO_LAUNCH=1"

if not exist ".venv\Scripts\python.exe" (
    echo [1/7] Membuat virtual environment .venv...
    where py >nul 2>nul
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
    if errorlevel 1 (
        echo [ERROR] Gagal membuat .venv. Pastikan Python 3.10+ terinstal: https://www.python.org/downloads/
        pause
        exit /b 1
    )
) else (
    echo [1/7] Virtual environment .venv sudah ada.
)

echo [2/7] Menginstal dependensi inti ^& Desktop Studio...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
".venv\Scripts\pip.exe" install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Gagal menginstal dependensi inti.
    pause
    exit /b 1
)
if exist "requirements-desktop.txt" (
    ".venv\Scripts\pip.exe" install -r requirements-desktop.txt
    if errorlevel 1 (
        echo [WARN] Sebagian dependensi Desktop gagal dipasang. Anda tetap bisa memakai mode CLI/Web.
    )
)

where node >nul 2>nul
if not errorlevel 1 (
    if exist "src\desktop_app\wa_bridge\package.json" (
        echo [3/7] Menyiapkan bridge WhatsApp lokal ^(Node.js^)...
        pushd "src\desktop_app\wa_bridge"
        call npm install --no-audit --no-fund --omit=dev
        popd
    )
) else (
    echo [3/7] Node.js tidak ditemukan — bridge WhatsApp dilewati.
    echo       Tips: pasang Node.js LTS agar WhatsApp Output aktif: winget install OpenJS.NodeJS.LTS
)

where officecli >nul 2>nul
if errorlevel 1 (
    where winget >nul 2>nul
    if not errorlevel 1 (
        echo [4/7] Memasang OfficeCLI untuk format Word/Excel/PowerPoint rapi...
        winget install --id iOfficeAI.OfficeCLI -e --accept-package-agreements --accept-source-agreements >nul 2>nul
    )
) else (
    echo [4/7] OfficeCLI sudah terpasang.
)

if not exist "config.json" (
    if exist "config.example.json" (
        echo [5/7] Membuat config.json dari config.example.json...
        copy /Y "config.example.json" "config.json" >nul
    )
) else (
    echo [5/7] config.json sudah ada, dilewati.
)

set "BIN_DIR=%LOCALAPPDATA%\XiaoDesk\bin"
if not exist "%BIN_DIR%" mkdir "%BIN_DIR%"
echo [6/7] Memasang perintah global 'xiaodesk' ^& shortcut Desktop...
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
if exist "install_desktop_shortcut.bat" call "install_desktop_shortcut.bat"

echo [7/7] Memeriksa Browser Ego Lite ^& kesiapan impor profil browser...
set "EGO_FOUND=0"
where ego-browser >nul 2>nul && set "EGO_FOUND=1"
if exist "%LOCALAPPDATA%\Citro Labs\ego lite\Application\ego.exe" set "EGO_FOUND=1"
if exist "%ProgramFiles%\Citro Labs\ego lite\Application\ego.exe" set "EGO_FOUND=1"
if exist "%ProgramFiles(x86)%\Citro Labs\ego lite\Application\ego.exe" set "EGO_FOUND=1"

if "%EGO_FOUND%"=="1" (
    echo       [OK] Browser Ego Lite terdeteksi. Impor akun Chrome/Edge siap dijalankan dari Wizard XiaoDesk.
) else (
    echo       [INFO] Browser Ego Lite belum terpasang.
    echo       Membuka halaman unduhan resmi Ego Lite ^(https://lite.ego.app/download^)...
    if "%NO_LAUNCH%"=="0" (
        start "" "https://lite.ego.app/download" >nul 2>nul
    )
    echo       Setelah Ego Lite selesai dipasang, klik 'Impor Akun Browser' pada Wizard Penyiapan Pertama di XiaoDesk.
)

echo.
echo [SELESAI] XiaoDesk siap digunakan!
echo   - Klik ganda ikon 'XiaoDesk Desktop' di Desktop / Start Menu (langsung aktif Worker + MCP + WA)
echo   - Perintah terminal (buka terminal baru): xiaodesk app ^| xiaodesk start ^| xiaodesk web ^| xiaodesk doctor
echo.
if "%NO_LAUNCH%"=="0" (
    if exist "start_desktop.vbs" (
        echo Membuka XiaoDesk Desktop sekarang...
        start "" wscript.exe "%APP_DIR%\start_desktop.vbs"
    )
)
endlocal
