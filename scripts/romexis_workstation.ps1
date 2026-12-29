# The interactive task and its independent status check use separate Windows tokens.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$At, [switch]$Report)
$ErrorActionPreference = 'Stop'
$time = [datetime]::ParseExact($At, 'HH:mm', [cultureinfo]::InvariantCulture)
$name = 'Romexis desktop exit'
if ($Report) {
    $url = (Get-Content -LiteralPath "$PSScriptRoot\monitor\url" -Raw).Trim()
    if ($url -cnotmatch '^https://hc-ping\.com/[a-f0-9-]{36}$') { throw 'Invalid monitor URL.' }
    $info = Get-ScheduledTaskInfo -TaskPath '\' -TaskName $name
    $ok = $info.LastTaskResult -eq 0 -and $info.LastRunTime -ge $time -and $info.LastRunTime -lt $time.AddMinutes(5)
    $remaining = Get-CimInstance Win32_Process -Filter "Name='javaw.exe' OR Name='java.exe'" |
        Where-Object { !$_.CommandLine -or $_.CommandLine -match '(?:^|[\\/ ])Romexis\.jar"?(?:\s|$)' }
    if (!$ok -or $remaining) { $url += '/fail' }
    try { Invoke-RestMethod $url -Method Post -TimeoutSec 10 -MaximumRedirection 0 | Out-Null }
    catch { throw 'Monitor unavailable.' }
    if (!$ok -or $remaining) { throw 'Check the desktop session and exit task.' }
    return
}
if ((Get-Process -Id $PID).SessionId -eq 0) { throw 'Interactive session required.' }
. "$PSScriptRoot\romexis_exit.ps1" -At $At
Test-BridgeInstallation
$copy = Join-Path $PSScriptRoot 'PmBridge_64.dll'
foreach ($file in 'PmBridge_64.dll','PmBridge.ini') {
    $source = Join-Path (Split-Path $library) $file
    if ((Get-FileHash -LiteralPath $source).Hash -ne (Get-FileHash -LiteralPath "$PSScriptRoot\$file").Hash) {
        throw 'PMBridge changed. Review the installed version and configuration.'
    }
}
$library = $copy
Close-DesktopClient $time
