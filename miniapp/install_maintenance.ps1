# Run on the VPS as administrator, AFTER deploying and checking V2.4.
# Does not change the Bot, Mini App start scripts, old monitor, or Telegram menu.
param(
    [string]$Https = "",
    [switch]$EnableRecovery,
    [switch]$EnableNotify
)
$ErrorActionPreference = "Stop"
$root = "C:\apps\tg-index-bot"
$python = Join-Path $root ".venv\Scripts\python.exe"
$script = Join-Path $root "miniapp\maintenance.py"
$directory = "C:\ProgramData\SOUSOU\maintenance-v24"
$monitor = "TG-SOUSOU-V24-Monitor"
$backup = "TG-SOUSOU-V24-Backup"
if (!(Test-Path $python -PathType Leaf) -or !(Test-Path $script -PathType Leaf)) {
    throw "V2.4 maintenance files are missing."
}
if ($Https -and $Https -notmatch '^https://[a-z0-9-]+\.trycloudflare\.com/?$') {
    throw "Use the actual current Quick Tunnel HTTPS origin."
}
foreach ($name in @($monitor,$backup)) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        throw "V2.4 task already exists. Inspect it; do not overwrite it."
    }
}
$health = Invoke-RestMethod "http://127.0.0.1:8766/health" -TimeoutSec 10
if ($health.status -ne "ok" -or $health.version -ne "2.4" -or $health.access_mode -ne "beta" -or $health.demo) {
    throw "Expected V2.4 beta health; no changes made."
}
if (Test-Path $directory) {
    throw "Maintenance directory already exists. Inspect it before retrying; no overwrite."
}
New-Item -Path $directory -ItemType Directory | Out-Null
# Set a protected, explicit ACL: only Administrators and SYSTEM.
$acl = New-Object System.Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true,$false)
foreach ($sid in @("S-1-5-18","S-1-5-32-544")) {
    $identity = [System.Security.Principal.SecurityIdentifier]::new($sid)
    $rule = [System.Security.AccessControl.FileSystemAccessRule]::new($identity,"FullControl","ContainerInherit,ObjectInherit","None","Allow")
    $acl.AddAccessRule($rule)
}
Set-Acl -Path $directory -AclObject $acl
# Verify the ACL before allowing secrets/data into the folder.
$actual = Get-Acl $directory
$rules = @($actual.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]))
if (!$actual.AreAccessRulesProtected -or $rules.Count -ne 2 -or @($rules | Where-Object { $_.IdentityReference.Value -notin @("S-1-5-18","S-1-5-32-544") }).Count) {
    throw "Maintenance ACL verification failed."
}
Set-Location $root
$common = @("--directory",$directory)
$monitorArgs = @($script,"monitor") + $common
if ($Https) {$monitorArgs += @("--https",$Https.TrimEnd("/"))}
# No recovery and no notification for the first manual preflight.
& $python @monitorArgs
if ($LASTEXITCODE -ne 0) { throw "Monitor preflight failed. Inspect the log before installing tasks." }
& $python $script backup @common
if ($LASTEXITCODE -ne 0) { throw "Backup preflight failed. Inspect the log before installing tasks." }
if ($EnableRecovery) {$monitorArgs += "--recover"}
if ($EnableNotify) {$monitorArgs += "--notify"}
$backupArgs = @($script,"backup") + $common
if ($EnableNotify) {$backupArgs += "--notify"}
function New-MaintenanceAction([string[]]$Arguments) {
    # All inputs are fixed paths/validated HTTPS/known flags; quote each token.
    $line = ($Arguments | ForEach-Object { '"' + $_ + '"' }) -join " "
    New-ScheduledTaskAction -Execute $python -Argument $line -WorkingDirectory $root
}
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
# Use a 365-day repeating trigger; renew before expiration.
$monitorTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 365)
$backupTrigger = New-ScheduledTaskTrigger -Daily -At 3am
$monitorSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 3)
$backupSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$created = @()
try {
    Register-ScheduledTask -TaskName $monitor -Action (New-MaintenanceAction $monitorArgs) -Trigger $monitorTrigger -Principal $principal -Settings $monitorSettings -Description "SOUSOU V2.4 monitor" | Out-Null
    $created += $monitor
    Register-ScheduledTask -TaskName $backup -Action (New-MaintenanceAction $backupArgs) -Trigger $backupTrigger -Principal $principal -Settings $backupSettings -Description "SOUSOU V2.4 verified daily backup" | Out-Null
    $created += $backup
} catch {
    foreach ($name in $created) { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
    throw
}
Write-Host "V2.4 maintenance tasks installed. Existing monitor untouched." -ForegroundColor Green
Get-ScheduledTask -TaskName $monitor,$backup | Select-Object TaskName,State
