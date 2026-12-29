@echo off
setlocal
cd /d "%~dp0"
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$vbs = '%APP_DIR%\start_desktop.vbs'; " ^
  "$ico = '%APP_DIR%\src\desktop_app\static\xiaodesk.ico,0'; " ^
  "$desktop = [Environment]::GetFolderPath('Desktop'); " ^
  "$programs = [Environment]::GetFolderPath('Programs'); " ^
  "foreach ($dir in @($desktop, $programs)) { " ^
  "  if (Test-Path $dir) { " ^
  "    $lnk = $ws.CreateShortcut((Join-Path $dir 'XiaoDesk Desktop.lnk')); " ^
  "    $lnk.TargetPath = 'wscript.exe'; " ^
  "    $lnk.Arguments = '\"' + $vbs + '\"'; " ^
  "    $lnk.WorkingDirectory = '%APP_DIR%'; " ^
  "    $lnk.Description = 'XiaoDesk Desktop Studio'; " ^
  "    if (Test-Path '%APP_DIR%\src\desktop_app\static\xiaodesk.ico') { $lnk.IconLocation = $ico }; " ^
  "    $lnk.Save(); " ^
  "    Write-Host ('[OK] Shortcut dibuat: ' + (Join-Path $dir 'XiaoDesk Desktop.lnk')); " ^
  "  } " ^
  "}"
exit /b %errorlevel%
