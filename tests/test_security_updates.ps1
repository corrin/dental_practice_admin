# Run with Windows PowerShell 5.1. All child scripts and state live under a fresh test directory.
$ErrorActionPreference = 'Stop'
$sandbox = Join-Path $env:TEMP ("update-test-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $sandbox | Out-Null
Copy-Item "$PSScriptRoot\..\scripts\security_updates.ps1" $sandbox
$fake = @{signals=@()}
function Get-Service { @{Status='Running'} }
'function Invoke-StandardUpdates { @{component="windows";status="current"} }' | Set-Content "$sandbox\standard_updates.ps1"
function Invoke-WebRequest { param($Uri) $fake.signals += $Uri }

function Test-Cycle([string]$Scenario, [switch]$Fails) {
    $fake.signals = @()
    Set-Content "$sandbox\scenario" $Scenario
    Set-Content "$sandbox\calls" -Value $null
    $errorSeen = $false
    try { Invoke-UpdateCycle }
    catch { $errorSeen = $true }
    if ($errorSeen -ne [bool]$Fails) { throw "Unexpected cycle outcome for $Scenario" }
    if ($Fails -and ($fake.signals.Count -ne 1 -or $fake.signals[0] -notlike '*/fail')) {
        throw "Expected one failure alert for $Scenario"
    }
}

try {
    . "$sandbox\security_updates.ps1"
    $state = $sandbox
    $bridge = "$sandbox\bridge.ps1"
    Set-Content "$sandbox\ping.url" 'https://hc-ping.com/fake/security-updates'
    foreach ($name in 'admin_update','bridge') {
        @'
param([switch]$Apply)
$name = [IO.Path]::GetFileNameWithoutExtension($PSCommandPath)
Add-Content "$PSScriptRoot\calls" "$name/$Apply"
$scenario = Get-Content "$PSScriptRoot\scenario"
$result = @{status='current'; version='1'; verifiedUtc=[datetime]::UtcNow.ToString('o')}
if ($name -eq 'bridge') { $result.installedVersion = '1' }
$code = 0
if (!$Apply) { $result.status = 'available'; $code = 2 }
elseif ($name -eq 'bridge' -and $scenario -in 'mismatch','unverified') {
    $result.installedVersion = if ($scenario -eq 'mismatch') {'0'} else {'1'}
    if ($scenario -eq 'unverified') { $result.verifiedUtc = $null }
}
elseif ($name -eq 'admin_update' -and $scenario -eq 'offline') {
    $result.status = 'failed'; $code = 1
} elseif ($name -eq 'bridge' -and $scenario -eq 'late') {
    $result.status = 'verified'; $result.releaseUtc = [datetime]::UtcNow.AddMinutes(-61).ToString('o')
}
$result | ConvertTo-Json -Compress
exit $code
'@ | Set-Content "$sandbox\$name.ps1"
    }
    Test-Cycle dry
    if ($fake.signals.Count -or (Get-Content "$sandbox\calls" | Where-Object {$_ -like '*/True'}) -or
        (Test-Path "$sandbox\updates-*.jsonl")) { throw 'Dry run applied changes' }
    $Apply = $true
    $adminLogs = New-Item -ItemType Directory -Path "$sandbox\DentalPracticeAdmin\logs" -Force
    $smsLogs = New-Item -ItemType Directory -Path "$sandbox\SMS_Bridge\od_logs" -Force
    $now = [datetimeoffset]::UtcNow.ToString('o')
    $old = [datetimeoffset]::UtcNow.AddMinutes(-31).ToString('o')
    $refusal = 'security {"reason":"account_not_allowed","utc":"' + $now + '"}'
    $failure = '{"EventType":"PrincipleWebhookFailed","Timestamp":"' + $now + '"}'
    $adminFile = "$adminLogs\dental-practice-admin.err.log"
    $smsFile = "$smsLogs\SMS_Log_today.log"
    @($refusal) * 4 | Set-Content $adminFile
    Add-Content $adminFile @($refusal.Replace($now,$old),$refusal.Replace('account_not_allowed','sign_in_required'))
    Set-Content $smsFile @($failure.Replace($now,$old),$failure.Replace('PrincipleWebhookFailed','SmsGateWebhookRejected'))
    Send-AuditSignals $sandbox $true
    Set-Content "$adminLogs\dental-practice-admin.0.err.log" $refusal
    Set-Content "$smsLogs\SMS_Log_yesterday.log" $failure
    Send-AuditSignals $sandbox $true
    Set-Content "$smsLogs\SMS_Log_yesterday.log" $failure.Replace('Principle','SmsGate')
    Clear-Content $adminFile
    Send-AuditSignals $sandbox $true
    Clear-Content "$smsLogs\SMS_Log_yesterday.log"
    Send-AuditSignals $sandbox $true
    $expected = 'google-refusals sms-handoff google-refusals/fail sms-handoff/fail google-refusals sms-handoff/fail google-refusals sms-handoff'
    if (($fake.signals -replace '^https://hc-ping.com/fake/' -join ' ') -ne $expected) { throw 'Wrong audit signals' }
    function Send-AuditSignals {}
    Test-Cycle current
    $reported = Get-Content "$sandbox\updates-*.jsonl" | ConvertFrom-Json | Where-Object component -eq 'bridge'
    if (!$reported.verifiedUtc) { throw 'Missing bridge observation time' }
    Test-Cycle mismatch -Fails
    Test-Cycle unverified -Fails
    Test-Cycle offline -Fails
    $calls = @(Get-Content "$sandbox\calls")
    if ($calls.Count -ne 2 -or $calls -notcontains 'bridge/True') { throw 'Failure skipped components' }
    Assert-Deadline '2026-01-01T00:00:00Z' '2026-01-01T01:00:00Z'
    Test-Cycle late -Fails
    Test-Cycle repeat
    if ($fake.signals.Count -ne 1 -or $fake.signals[0] -notlike '*/security-updates') {
        throw 'Recovery or repeat failed'
    }
    'Coordinator scenarios passed'
} finally {
    foreach ($folder in 'DentalPracticeAdmin','SMS_Bridge') {
        $path = Join-Path $sandbox $folder
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
    }
    Get-ChildItem -LiteralPath $sandbox -File | Remove-Item
    Remove-Item -LiteralPath $sandbox
}
