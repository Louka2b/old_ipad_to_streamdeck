#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Installe une tache planifiee Windows (SYSTEM) qui remet automatiquement rEFInd (ou Fedora)
    en #1 dans le BootOrder UEFI a chaque demarrage de Windows.
    Ainsi, "Redemarrer sur Windows" depuis Fedora agit comme un vrai one-shot BootNext :
    le demarrage suivant revient automatiquement sur rEFInd / Fedora !
#>

$taskScript = @'
$out = bcdedit /enum firmware 2>$null
$curId = $null
$targetId = $null
foreach ($line in $out) {
    $s = $line.Trim()
    if ($s -match '^identifier\s+(.+)$') {
        $curId = $matches[1].Trim()
    } elseif ($s -match '^description\s+(.+)$' -and $curId) {
        $desc = $matches[1].Trim()
        if ($desc -match 'Fedora') { $targetId = $curId; break }
        if (-not $targetId -and $desc -match 'rEFInd') { $targetId = $curId }
    }
}
if ($targetId) {
    bcdedit /set "{fwbootmgr}" displayorder $targetId /addfirst | Out-Null
}
'@

$scriptPath = Join-Path $env:ProgramData "iPadStreamDeck-RestoreBoot.ps1"
Set-Content -Path $scriptPath -Value $taskScript -Encoding UTF8

# Executer immediatement une fois
powershell -NoProfile -ExecutionPolicy Bypass -File $scriptPath

# Creer la tache planifiee au demarrage (compte SYSTEM, silencieux, zero UAC)
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName "iPadStreamDeck-RestoreBootOrder" -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null

Write-Host "[OK] Tache 'iPadStreamDeck-RestoreBootOrder' installee : rEFInd/Fedora sera automatiquement remis en #1 apres chaque boot Windows !" -ForegroundColor Green
