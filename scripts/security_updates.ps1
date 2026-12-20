# The scheduled task and installer share an exclusive lock in an administrator-only directory.
[CmdletBinding()]
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$state = Join-Path $env:ProgramFiles 'DentalPracticeUpdates'
$bridge = Join-Path $env:ProgramFiles 'SMS_Bridge_Security\security_update.ps1'
. "$PSScriptRoot\standard_updates.ps1"

function Write-UpdateEvent($Component, $Status, $Version, $Release, $Verified) {
    $event = [ordered]@{utc=[datetime]::UtcNow.ToString('o'); component=$Component;
        status=$Status; version=$Version; releaseUtc=$Release; verifiedUtc=$Verified}
    $line = $event | ConvertTo-Json -Compress
    Write-Host $line
    if ($Apply) {
        Add-Content (Join-Path $state "updates-$([datetime]::UtcNow.ToString('yyyy-MM')).jsonl") $line -Encoding UTF8
    }
}

function Send-UpdateSignal([bool]$Healthy) {
    if (!$Apply) { return }
    $ping = (Get-Content -LiteralPath (Join-Path $state 'ping.url') -Raw).Trim()
    if ($ping -notmatch '^https://hc-ping\.com/[a-zA-Z0-9_-]+/security-updates$') {
        throw 'Invalid update check address'
    }
    if (!$Healthy) { $ping += '/fail' }
    try { Invoke-WebRequest -UseBasicParsing -Uri $ping -Method Post -TimeoutSec 10 -MaximumRedirection 0 | Out-Null }
    catch { throw 'Update heartbeat unavailable' }
}

function Invoke-Component($Name, $Path) {
    $options = @()
    if ($Apply) { $options += '-Apply' }
    $output = & "$PSHOME\powershell.exe" -NonInteractive -NoProfile -File $Path @options
    $code = $LASTEXITCODE
    $report = $output -join '' | ConvertFrom-Json
    if (!$report.status) { throw 'Missing result' }
    # The bridge timestamps swaps only. Its current result checks service state and installed assemblies.
    if ($Name -eq 'bridge' -and !$code -and $report.status -eq 'current') {
        if (!$report.version -or $report.installedVersion -ne $report.version) { throw 'Bridge version mismatch' }
        if (!$report.verifiedUtc) { $report.verifiedUtc = [datetime]::UtcNow.ToString('o') }
    }
    Write-UpdateEvent $Name $report.status $report.version $report.releaseUtc $report.verifiedUtc
    if (!$Apply -and $report.status -in 'pending','available' -and $code -in 0,2) { return }
    if ($code -or $report.status -notin 'current','verified','updated','installed' -or !$report.verifiedUtc) {
        throw 'Component verification failed'
    }
    if ($report.status -ne 'current') {
        Assert-Deadline $report.releaseUtc $report.verifiedUtc
    }
}

function Assert-Deadline($Release, $Verified) {
    if (!$Release -or !$Verified -or ([datetimeoffset]$Verified - [datetimeoffset]$Release).TotalMinutes -gt 60) {
        throw 'Update outside verification deadline'
    }
}

function Invoke-UpdateCycle {
    $failed = $false
    $components = @{admin="$PSScriptRoot\admin_update.ps1"}
    if (Get-Service SMS_Bridge -ErrorAction SilentlyContinue) { $components.bridge = $bridge }
    foreach ($name in $components.Keys) {
        try { Invoke-Component $name $components[$name] }
        catch {
            $failed = $true
            Write-UpdateEvent $name failed $null $null $null
        }
    }
    if ($Apply) {
        foreach ($item in (Invoke-StandardUpdates $state)) {
            if ($item.status -eq 'error') { $failed = $true }
            Write-UpdateEvent $item.component $item.status $item.version $null ([datetime]::UtcNow.ToString('o'))
        }
        Send-UpdateSignal (!$failed)
    }
    if ($failed) { throw 'One or more updates failed' }
}

if ($MyInvocation.InvocationName -ne '.') {
    $lock = [IO.File]::Open((Join-Path $state 'update.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { Invoke-UpdateCycle } finally { $lock.Dispose() }
}
