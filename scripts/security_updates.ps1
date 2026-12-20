# The scheduled task and installer share an exclusive lock in an administrator-only directory.
[CmdletBinding()]
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$state = Join-Path $env:ProgramFiles 'DentalPracticeUpdates'
$bridge = Join-Path $env:ProgramFiles 'SMS_Bridge_Security\security_update.ps1'
$restartRecord = Join-Path $state 'restart.json'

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
    $key = @{admin='ADMIN_ACTIONS_TOKEN'; bridge='SMS_BRIDGE_ACTIONS_TOKEN'}[$Name]
    try {
        if ($key -and $Apply) {
            if (Test-Path "$state\github-app.json") {
                . "$PSScriptRoot\github_installation_token.ps1"
                $secret = New-InstallationToken $state
            } else {
                $secret = (Get-Content -LiteralPath (Join-Path $state 'actions.token') -Raw).Trim()
            }
            [Environment]::SetEnvironmentVariable($key, $secret, 'Process')
        }
        $output = & "$PSHOME\powershell.exe" -NonInteractive -NoProfile -File $Path @options
        $code = $LASTEXITCODE
    } finally {
        if ($key -and $Apply) { [Environment]::SetEnvironmentVariable($key, $null, 'Process') }
    }
    $report = $output -join '' | ConvertFrom-Json
    if (!$report.status) { throw 'Missing result' }
    # The bridge timestamps swaps only. Its current result checks service state and installed assemblies.
    if ($Name -eq 'bridge' -and !$code -and $report.status -eq 'current') {
        if (!$report.version -or $report.installedVersion -ne $report.version) { throw 'Bridge version mismatch' }
        if (!$report.verifiedUtc) { $report.verifiedUtc = [datetime]::UtcNow.ToString('o') }
    }
    Write-UpdateEvent $Name $report.status $report.version $report.releaseUtc $report.verifiedUtc
    if ($Apply -and $Name -eq 'windows' -and $code -eq 3010 -and $report.status -eq 'reboot_required') {
        if (Test-Path $restartRecord) {
            $previous = Get-Content $restartRecord -Raw | ConvertFrom-Json
            $report.releaseUtc = $previous.releaseUtc
            $report.version = "$($previous.version),$($report.version)"
        }
        $report | ConvertTo-Json | Set-Content -LiteralPath $restartRecord
        Restart-Computer -ErrorAction Stop
        return
    }
    if ($Name -eq 'admin' -and !$code -and $report.status -eq 'building') { return }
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

function Confirm-GuestRestart {
    $pending = Get-Content -LiteralPath $restartRecord -Raw | ConvertFrom-Json
    $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
    if ($boot -le (Get-Item $restartRecord).LastWriteTimeUtc) {
        throw 'Pending guest restart'
    }
    $services = @('Caddy','dental-practice-admin')
    if (Get-Service SMS_Bridge -ErrorAction SilentlyContinue) { $services += 'SMS_Bridge' }
    foreach ($service in $services) {
        if ((Get-Service $service).Status -ne 'Running') { throw 'Service unavailable after restart' }
    }
    $health = Invoke-RestMethod http://127.0.0.1:8080/health -TimeoutSec 10
    if ($health.status -ne 'ok' -or $health.principle -ne 'production') { throw 'Guest not ready' }
    $verified = [datetime]::UtcNow.ToString('o')
    Write-UpdateEvent windows verified $pending.version $pending.releaseUtc $verified
    Remove-Item -LiteralPath $restartRecord
    Assert-Deadline $pending.releaseUtc $verified
}

function Invoke-UpdateCycle {
    $failed = $false
    $components = [ordered]@{caddy="$PSScriptRoot\caddy_update.ps1"; admin="$PSScriptRoot\admin_update.ps1"}
    if (Get-Service SMS_Bridge -ErrorAction SilentlyContinue) { $components.bridge = $bridge }
    $components.windows = "$PSScriptRoot\windows_updates.ps1"
    foreach ($component in $components.Keys) {
        try {
            $pending = $Apply -and (Test-Path $restartRecord)
            if ($component -eq 'windows' -and $pending) {
                if ((Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime() -le
                    (Get-Item $restartRecord).LastWriteTimeUtc) { throw 'Pending guest restart' }
            }
            Invoke-Component $component $components[$component]
            if ($component -eq 'windows' -and $pending -and
                (Get-Item $restartRecord).LastWriteTimeUtc -lt (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()) {
                Confirm-GuestRestart
            }
        } catch {
            $failed = $true
            Write-UpdateEvent $component failed $null $null $null
            try { Send-UpdateSignal $false } catch { Write-Warning 'Update alert unavailable' }
        }
    }
    if ($failed) { throw 'One or more updates failed' }
    if (!(Test-Path $restartRecord)) { Send-UpdateSignal $true }
}

if ($MyInvocation.InvocationName -ne '.') {
    $lock = [IO.File]::Open((Join-Path $state 'update.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { Invoke-UpdateCycle } finally { $lock.Dispose() }
}
