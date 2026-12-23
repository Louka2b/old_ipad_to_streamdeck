#Requires -Version 5.1
<#
.SYNOPSIS
    Installe et configure iPad 1 Stream Deck + OpenDeck sur Windows 10/11.
.DESCRIPTION
    - Installe les dependances Python Windows (psutil, pycaw, comtypes, monitorcontrol,
      screen-brightness-control, pywinpty, pyaudiowpatch, pillow, pyautogui)
    - Installe le plugin OpenDeck dans %APPDATA%\opendeck\plugins\com.ipad.streamdeck.sdPlugin
    - Enregistre l'IP Wi-Fi de l'iPad dans %USERPROFILE%\.config\ipad-streamdeck\wifi_ip
    - Cree un lanceur silencieux au demarrage de Windows (Startup)
    - Demarre le serveur immediatement
#>

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "  iPad 1 Stream Deck + OpenDeck - Installateur Windows" -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan

# 1. Verifier Python 3
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) {
    $py = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $py) {
    Write-Host "[ERREUR] Python 3 introuvable ! Installe Python 3 depuis https://www.python.org/downloads/ (coche 'Add Python to PATH')." -ForegroundColor Red
    exit 1
}
Write-Host "[1/5] Python detecte : $($py.Source)" -ForegroundColor Green

# 2. Installer les dependances Windows
Write-Host "[2/5] Installation des dependances Python Windows..." -ForegroundColor Yellow
& $py.Source -m pip install --upgrade pip | Out-Null
& $py.Source -m pip install -r (Join-Path $RepoDir "requirements-windows.txt")

# 3. Installer le plugin OpenDeck
Write-Host "[3/5] Installation du plugin OpenDeck..." -ForegroundColor Yellow
$odPlugins = Join-Path $env:APPDATA "opendeck\plugins"
$srcPlugin = Join-Path $RepoDir "opendeck_plugin\com.ipad.streamdeck.sdPlugin"
$dstPlugin = Join-Path $odPlugins "com.ipad.streamdeck.sdPlugin"
New-Item -ItemType Directory -Force -Path $odPlugins | Out-Null
if (Test-Path $dstPlugin) {
    Remove-Item -Recurse -Force $dstPlugin
}
Copy-Item -Recurse -Force $srcPlugin $dstPlugin
Write-Host "    -> Plugin installe dans $dstPlugin" -ForegroundColor Green

# 4. Configurer l'IP Wi-Fi de l'iPad (optionnel si USB via iTunes / Apple Devices)
$cfgDir = Join-Path $env:USERPROFILE ".config\ipad-streamdeck"
$ipFile = Join-Path $cfgDir "wifi_ip"
New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
$existingIp = if (Test-Path $ipFile) { (Get-Content $ipFile -Raw).Trim() } else { "" }
$prompt = if ($existingIp) { "IP Wi-Fi de l'iPad (Entree pour garder $existingIp)" } else { "IP Wi-Fi de l'iPad (ex: 192.168.1.77, ou vide pour USB uniquement)" }
$newIp = Read-Host "[4/5] $prompt"
if ($newIp.Trim()) {
    Set-Content -Path $ipFile -Value $newIp.Trim() -Encoding ASCII
}

# 5. Demarrage automatique silencieux au login Windows
Write-Host "[5/5] Configuration du demarrage automatique Windows..." -ForegroundColor Yellow
$startupDir = [Environment]::GetFolderPath("Startup")
$vbsPath = Join-Path $startupDir "iPad-StreamDeck.vbs"
$serverPy = Join-Path $RepoDir "ipad_streamdeck.py"
$pythonw = (Get-Command pythonw -ErrorAction SilentlyContinue)
$exe = if ($pythonw) { $pythonw.Source } else { $py.Source }
$vbsContent = @"
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "$RepoDir"
WshShell.Run """$exe"" ""$serverPy""", 0, False
"@
Set-Content -Path $vbsPath -Value $vbsContent -Encoding ASCII
Write-Host "    -> Demarrage auto ajoute : $vbsPath" -ForegroundColor Green

# Ouvrir le pare-feu Windows pour le serveur (port 8765) si admin
try {
    New-NetFirewallRule -DisplayName "iPad Stream Deck" -Direction Inbound -Protocol TCP -LocalPort 8765 -Action Allow -ErrorAction SilentlyContinue | Out-Null
} catch {}

Write-Host ""
Write-Host "=====================================================" -ForegroundColor Green
Write-Host "  INSTALLATION TERMINEE !" -ForegroundColor Green
Write-Host "  - USB 2.0 : installe iTunes ou Apple Devices si pas deja fait." -ForegroundColor White
Write-Host "  - Temps CPU/GPU : lance LibreHardwareMonitor (optionnel) pour les °C/W." -ForegroundColor White
Write-Host "  - Redemarre OpenDeck pour voir l'iPad apparaitre." -ForegroundColor White
Write-Host "=====================================================" -ForegroundColor Green

# Lancer le serveur maintenant en arriere-plan
Start-Process -FilePath $exe -ArgumentList "`"$serverPy`"" -WorkingDirectory $RepoDir -WindowStyle Hidden
Write-Host "Serveur iPad Stream Deck demarre ! (Studio: http://127.0.0.1:8765/studio)" -ForegroundColor Cyan
