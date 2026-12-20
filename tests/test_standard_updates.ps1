# Windows PowerShell 5.1. No network, service, registry or package changes.
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\..\scripts\standard_updates.ps1"
$dir = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
New-Item $dir -ItemType Directory | Out-Null
$exe = "$dir\caddy.exe"
$backup = "$dir\previous.exe"
$policy = @{ ScheduledInstallTime=1; NoAutoRebootWithLoggedOnUsers=1 }
$fake = @{ joined=$true; writes=0; stops=0; running=$true; now=[datetime]::Today.AddHours(19);
    search=[datetime]::UtcNow; mode=''; tools=0; version='1.2.3' }

function Get-CimInstance { @{PartOfDomain=$fake.joined} }
function Get-ItemProperty { $policy }
function New-ItemProperty { param($Name,$Value) $policy[$Name]=$Value; $fake.writes++ }
function New-Object { @{Results=@{LastSearchSuccessDate=$fake.search}} }
function Get-Date { $fake.now }
function Stop-Service { $fake.running=$false; $fake.stops++ }
function Start-Service { $fake.running=$true }
function Test-CaddyService($Path, $After) {
    $fake.running -and !($After -and $fake.mode -eq 'unhealthy')
}
function Test-CaddyConfig { $fake.mode -ne 'invalid' }
function Get-CaddyVersion($Path) { [version](Get-Content $Path) }
function choco {
    $global:LASTEXITCODE=0
    if ($args[0] -eq 'search') {
        if ($fake.mode -eq 'offline') { $global:LASTEXITCODE=1 }
        return 'caddy|2.3.4'
    }
    if ($args[0] -eq 'list') { return "$($args[1])|$($fake.version)" }
    if ($args[1] -eq 'caddy') {
        if (!$fake.running -or $args -notcontains '--version=2.3.4' -or $args -notcontains '--force') {
            throw 'Caddy unavailable during download or wrong package'
        }
        if ($fake.mode -eq 'broken') { $global:LASTEXITCODE=1; return }
        Set-Content $exe '2.3.4'
        return
    }
    $fake.tools++
    if ($fake.mode -eq 'failed' -and $args[1] -eq 'uv') { $global:LASTEXITCODE=1 }
    $fake.version='1.2.4'
}

try {
    function Test-Path { $true }
    Install-StandardUpdates
    if ($fake.writes) { throw 'Domain settings changed' }
    $fake.joined=$false
    Install-StandardUpdates
    Install-StandardUpdates
    if ($fake.writes -ne 4 -or $policy.ScheduledInstallTime -ne 1 -or $policy.AUOptions -ne 4 -or
        $policy.NoAutoRebootWithLoggedOnUsers -ne 0) { throw 'Incorrect automatic update policy' }
    Remove-Item Function:\Test-Path

    $result=@{status='current'}
    foreach ($mode in 'offline','invalid','broken','unhealthy') {
        $fake.mode=$mode
        Set-Content $exe '1.2.3'
        $failed=$false
        try { Update-CaddyPackage $exe $backup $result } catch { $failed=$true }
        if (!$failed -or !$fake.running -or (Get-Content $exe) -ne '1.2.3' -or (Test-Path $backup)) {
            throw "Missing rollback or failure for $mode"
        }
    }
    $fake.mode=''
    Move-Item $exe $backup
    Update-CaddyPackage $exe $backup $result
    if ($result.status -ne 'updated' -or $result.version -ne '2.3.4' -or !$fake.running) { throw 'Recovery failed' }
    $before=$fake.stops
    Update-CaddyPackage $exe $backup $result
    Set-Content $exe '3.0.0'
    Update-CaddyPackage $exe $backup $result
    if ($fake.stops -ne $before) { throw 'Unexpected restart or downgrade' }

    function Update-CaddyPackage { throw 'Package unavailable' }
    $fake.mode='failed'
    $reports = @(Invoke-StandardUpdates $dir)
    if ($reports.Count -ne 5 -or $reports[0].status -ne 'current' -or $reports[1].status -ne 'error' -or
        $reports[2].status -ne 'updated' -or $reports[3].status -ne 'error' -or $reports[4].status -ne 'current') {
        throw 'Missing component reports'
    }
    $fake.search=[datetime]::UtcNow.AddDays(-8)
    $fake.now=[datetime]::Today.AddHours(9)
    $reports = @(Invoke-StandardUpdates $dir)
    if ($reports[0].status -ne 'error' -or $fake.tools -ne 3 -or $reports[2].component -ne 'uv') {
        throw 'Stale scans, outstanding failures or daytime tool upgrade missed'
    }
    $fake.now=[datetime]::Today.AddHours(18)
    $fake.mode=''
    $reports = @(Invoke-StandardUpdates $dir)
    if ($fake.tools -ne 4 -or $reports[2].status -ne 'current') { throw 'Failed tool retry' }
    if (@(Invoke-StandardUpdates $dir).Count -ne 2 -or $fake.tools -ne 4) { throw 'Duplicate tools run' }
    $fake.now=$fake.now.AddDays(7)
    $null=Invoke-StandardUpdates $dir
    if ($fake.tools -ne 7) { throw 'Missing weekly tools run' }
    'Standard update checks passed'
} finally {
    foreach ($file in 'caddy.exe','previous.exe','git.checked','uv.checked','nodejs-lts.checked') {
        Remove-Item -LiteralPath "$dir\$file" -Force -ErrorAction SilentlyContinue
    }
    [IO.Directory]::Delete($dir)
}
