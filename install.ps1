$ErrorActionPreference = "Stop"
Write-Host "=== XiaoDesk One-Line Installer (Windows) ===" -ForegroundColor Magenta

$targetDir = if (Test-Path (Join-Path (Get-Location) "install.bat")) {
    (Get-Location).Path
} else {
    Join-Path $env:USERPROFILE "xiaodesk"
}

if (-not (Test-Path (Join-Path $targetDir "install.bat"))) {
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($gitCmd) {
        if (Test-Path (Join-Path $targetDir ".git")) {
            Write-Host "Memperbarui repo di $targetDir..."
            Push-Location $targetDir
            git pull --ff-only
            Pop-Location
        } else {
            Write-Host "Mengkloning XiaoDesk ke $targetDir..."
            git clone https://github.com/Franklnir/xiaodesk.git $targetDir
        }
    } else {
        Write-Host "Mengunduh arsip XiaoDesk dari GitHub..."
        $zipPath = Join-Path $env:TEMP "xiaodesk-main.zip"
        $extractDir = Join-Path $env:TEMP "xiaodesk-extract"
        Invoke-WebRequest -Uri "https://github.com/Franklnir/xiaodesk/archive/refs/heads/main.zip" -OutFile $zipPath
        if (Test-Path $extractDir) { Remove-Item $extractDir -Recurse -Force }
        Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
        $inner = Get-ChildItem $extractDir | Select-Object -First 1
        if (-not (Test-Path $targetDir)) { New-Item -ItemType Directory -Path $targetDir | Out-Null }
        Copy-Item -Path (Join-Path $inner.FullName "*") -Destination $targetDir -Recurse -Force
        Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
        Remove-Item $extractDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Push-Location $targetDir
try {
    & cmd.exe /c "install.bat"
} finally {
    Pop-Location
}
