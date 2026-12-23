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

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$($MyInvocation.MyCommand.Path)`""
    exit
}
$ErrorActionPreference = "Continue"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "  iPad 1 Stream Deck + OpenDeck - Installateur Windows" -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan

# 0. Installer les programmes de base via winget (si disponible)
if (Get-Command winget -ErrorAction SilentlyContinue) {
    Write-Host "[0/7] Installation des programmes de base via winget..." -ForegroundColor Yellow
    foreach ($id in @("Python.Python.3.12","Git.Git","Apple.AppleMobileDeviceSupport","nekename.OpenDeck","LibreHardwareMonitor.LibreHardwareMonitor")) {
        winget install --id $id -e --silent --accept-package-agreements --accept-source-agreements
    }
    $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")
} else {
    Write-Host "[0/7] winget absent : installe Python, Git, OpenDeck a la main." -ForegroundColor Red
}

# 0b. Pilote USB Apple : service "Apple Mobile Device Service"
$svc = Get-Service "Apple Mobile Device Service" -ErrorAction SilentlyContinue
if (-not $svc -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Host "    Pilote Apple absent -> installation d'iTunes (winget)..." -ForegroundColor Yellow
    winget install --id Apple.iTunes -e --silent --accept-package-agreements --accept-source-agreements
    $svc = Get-Service "Apple Mobile Device Service" -ErrorAction SilentlyContinue
}
if ($svc) {
    Set-Service "Apple Mobile Device Service" -StartupType Automatic
    if ($svc.Status -ne "Running") { Start-Service "Apple Mobile Device Service" }
    Write-Host "    Service Apple Mobile Device : actif" -ForegroundColor Green
} else {
    Write-Host "    [!] Service Apple absent : USB indisponible (Wi-Fi seulement). Installe iTunes bureau a la main." -ForegroundColor Red
}

# 1. Verifier Python 3
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) {
    $py = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $py) {
    Write-Host "[ERREUR] Python 3 introuvable ! Installe Python 3 depuis https://www.python.org/downloads/ (coche 'Add Python to PATH')." -ForegroundColor Red
    exit 1
}
Write-Host "[1/7] Python detecte : $($py.Source)" -ForegroundColor Green

# 2. Installer les dependances Windows
Write-Host "[2/7] Installation des dependances Python Windows..." -ForegroundColor Yellow
& $py.Source -m pip install --upgrade pip | Out-Null
& $py.Source -m pip install -r (Join-Path $RepoDir "requirements-windows.txt")

# 2b. Installer OpenDeck si absent (winget)
if (-not (Test-Path (Join-Path $env:APPDATA "opendeck")) -and -not (Get-Command opendeck -ErrorAction SilentlyContinue)) {
    Write-Host "[2/7] Installation d'OpenDeck via winget..." -ForegroundColor Yellow
    try { winget install --id nekename.OpenDeck -e --accept-package-agreements --accept-source-agreements } catch { Write-Host "    winget a echoue : installe OpenDeck a la main (https://github.com/nekename/OpenDeck/releases)" -ForegroundColor Red }
}

# 3. Installer le plugin OpenDeck
Write-Host "[3/7] Installation du plugin OpenDeck..." -ForegroundColor Yellow
$odPlugins = Join-Path $env:APPDATA "opendeck\plugins"
$srcPlugin = Join-Path $RepoDir "opendeck_plugin\com.ipad.streamdeck.sdPlugin"
$dstPlugin = Join-Path $odPlugins "com.ipad.streamdeck.sdPlugin"
New-Item -ItemType Directory -Force -Path $odPlugins | Out-Null
if (Test-Path $dstPlugin) {
    Remove-Item -Recurse -Force $dstPlugin
}
New-Item -ItemType Directory -Force -Path $dstPlugin | Out-Null
Copy-Item -Recurse -Force (Join-Path $srcPlugin "*") $dstPlugin
Write-Host "    -> Plugin installe dans $dstPlugin" -ForegroundColor Green

# 4. Configurer l' si USB via iTunes / Apple Devices)
$cfgDir = Join-Path $env:USERPROFILE ".config\ipad-streamdeck"
$ipFile = Join-Path $cfgDir "wifi_ip"
New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
# (IP Wi-Fi : detectee automatiquement a l'etape iPad, saisie manuelle seulement si rien trouve)

# 5. Cle SSH + deploiement de l'app sur l'iPad
$key = Join-Path $env:USERPROFILE ".ssh\id_ipad_deck"
if (-not (Test-Path $key)) {
    New-Item -ItemType Directory -Force -Path (Split-Path $key) | Out-Null
    ssh-keygen -t rsa -b 2048 -N '""' -f $key -C ipad-streamdeck | Out-Null
}
$ans = Read-Host "[5/7] Installer l'app sur l'iPad maintenant ? (iPad en USB ou Wi-Fi, OpenSSH installe) [O/n]"
if ($ans -eq "" -or $ans -match "^[OoYy]") {
    $tw = Read-Host "[6/7] Installer aussi le tweak veille/reveil auto ? [O/n]"
    if ($tw -eq "") { $tw = "O" }
    & $py.Source (Join-Path $RepoDir "deploy_ipad.py") $RepoDir (Join-Path $RepoDir "dist\iPadStreamDeck.ipa") (Join-Path $RepoDir "dist\iPadDeckPower.dylib") (Join-Path $RepoDir "ios_app\iPadDeckPower.plist") (Join-Path $RepoDir "dist\deckpower") $key $ipFile $tw
}

# 7. Demarrage automatique silencieux au login Windows
Write-Host "[7/7] Configuration du demarrage automatique Windows..." -ForegroundColor Yellow
$startupDir = [Environment]::GetFolderPath("Startup")
$vbsPath = Join-Path $startupDir "iPad-StreamDeck.vbs"
$serverPy = Join-Path $RepoDir "ipad_streamdeck.py"
$powerPy = Join-Path $RepoDir "ipad_power.py"
$pythonw = (Get-Command pythonw -ErrorAction SilentlyContinue)
$exe = if ($pythonw) { $pythonw.Source } else { $py.Source }
$vbsContent = @"
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "$RepoDir"
WshShell.Run """$exe"" ""$powerPy"" wake", 0, True
WshShell.Run """$exe"" ""$serverPy""", 0, False
"@
Set-Content -Path $vbsPath -Value $vbsContent -Encoding ASCII
Write-Host "    -> Demarrage auto ajoute : $vbsPath" -ForegroundColor Green

# Ouvrir le pare-feu Windows pour le serveur (port 8765) si admin
try {
    New-NetFirewallRule -DisplayName "iPad Stream Deck" -Direction Inbound -Protocol TCP -LocalPort 8765 -Action Allow -ErrorAction SilentlyContinue | Out-Null
} catch {}


# 8. Bonus : autostart OpenDeck, LibreHardwareMonitor (admin), iPad en veille a l'arret du PC
$startupDir2 = [Environment]::GetFolderPath("CommonStartup")
$od = Get-ChildItem "$env:LOCALAPPDATA\\OpenDeck","$env:ProgramFiles\\OpenDeck","${env:ProgramFiles(x86)}\\OpenDeck" -Filter "*.exe" -ErrorAction SilentlyContinue | Where-Object { $_.Name -match "^(opendeck|OpenDeck)\.exe$" } | Select-Object -First 1
if ($od) {
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut((Join-Path $startupDir2 "OpenDeck.lnk"))
    $lnk.TargetPath = $od.FullName; $lnk.Save()
    Write-Host "    -> OpenDeck en autostart" -ForegroundColor Green
}
$lhm = Get-ChildItem "$env:LOCALAPPDATA\\Microsoft\\WinGet\\Packages","$env:ProgramFiles" -Recurse -Filter "LibreHardwareMonitor.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($lhm) {
    $a = New-ScheduledTaskAction -Execute $lhm.FullName
    $t = New-ScheduledTaskTrigger -AtLogOn
    $pr = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest
    Register-ScheduledTask -TaskName "LibreHardwareMonitor" -Action $a -Trigger $t -Principal $pr -Force | Out-Null
    # Active serveur web (port 8085), demarrage minimise, lancement avec Windows
    $cfg = Join-Path $lhm.DirectoryName "LibreHardwareMonitor.config"
    @'
<?xml version="1.0" encoding="utf-8"?>
<configuration><appSettings>
<add key="runWebServerMenuItem" value="true" />
<add key="listenerPort" value="8085" />
<add key="startMinMenuItem" value="true" />
<add key="minTrayMenuItem" value="true" />
<add key="minCloseMenuItem" value="true" />
</appSettings></configuration>
'@ | Set-Content -Path $cfg -Encoding UTF8
    Get-Process LibreHardwareMonitor -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Process $lhm.FullName -Verb RunAs
    Write-Host "    -> LibreHardwareMonitor en autostart (admin)" -ForegroundColor Green
}
# iPad en veille quand le PC s'eteint / redemarre (evenement 1074)
$xml = '<QueryList><Query Id="0" Path="System"><Select Path="System">*[System[Provider[@Name=''User32''] and EventID=1074]]</Select></Query></QueryList>'
$cls = Get-CimClass -ClassName MSFT_TaskEventTrigger -Namespace Root/Microsoft/Windows/TaskScheduler
$trg = New-CimInstance -CimClass $cls -ClientOnly -Property @{ Enabled = $true; Subscription = $xml }
$sa = New-ScheduledTaskAction -Execute $exe -Argument "`"$powerPy`" sleep" -WorkingDirectory $RepoDir
Register-ScheduledTask -TaskName "iPadStreamDeck-Sleep" -Action $sa -Trigger $trg -User $env:USERNAME -Force | Out-Null
Write-Host "    -> iPad mis en veille a l'extinction du PC" -ForegroundColor Green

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
Read-Host "Termine - appuie sur Entree pour fermer"
