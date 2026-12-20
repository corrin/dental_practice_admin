# Windows owns update installation and restart timing. Domain policy takes precedence.
function Install-StandardUpdates {
    if ((Get-CimInstance Win32_ComputerSystem).PartOfDomain) { return }
    $key = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
    if (!(Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
    $existing = Get-ItemProperty $key
    $settings = @{
        NoAutoUpdate = 0
        AUOptions = 4
        NoAutoRebootWithLoggedOnUsers = 0
        ScheduledInstallDay = 0
        ScheduledInstallTime = 3
    }
    foreach ($name in $settings.Keys) {
        if ($name -like 'Scheduled*' -and $null -ne $existing.$name) { continue }
        if ($existing.$name -ne $settings[$name]) {
            New-ItemProperty $key -Name $name -Value $settings[$name] -PropertyType DWord -Force | Out-Null
        }
    }
}

function Get-CaddyVersion($Exe) {
    $output = & $Exe version
    if ($LASTEXITCODE -or $output -cnotmatch '^v(\d+\.\d+\.\d+)(\s|$)') { throw 'Unknown Caddy version' }
    [version]$Matches[1]
}

function Test-CaddyService($Exe, $StartedAfter = [datetime]::MinValue) {
    $domain = (Get-Content C:\ProgramData\Caddy\caddy.env -Raw).Trim() -replace '^ADMIN_HOST=', ''
    if ([uri]::CheckHostName($domain) -ne 'Dns') { return $false }
    $deadline = [datetime]::UtcNow.AddSeconds(30)
    do {
        $listeners = Get-NetTCPConnection -State Listen -LocalPort 443 -ErrorAction SilentlyContinue
        foreach ($listener in $listeners) {
            $owner = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
            if ($owner.Path -eq $Exe -and $owner.StartTime.ToUniversalTime() -ge $StartedAfter) {
                $health = & "$env:SystemRoot\System32\curl.exe" --disable --noproxy '*' --resolve "$($domain):443:127.0.0.1" --max-time 5 --fail --silent "https://$domain/health"
                if (!$LASTEXITCODE -and ($health | ConvertFrom-Json).status -eq 'ok') {
                    return (Get-Service caddy).Status -eq 'Running'
                }
            }
        }
        Start-Sleep -Seconds 1
    } while ([datetime]::UtcNow -lt $deadline)
    return $false
}

function Test-CaddyConfig($Candidate) {
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = -1
    & $Candidate validate --config C:\ProgramData\Caddy\Caddyfile --adapter caddyfile --envfile C:\ProgramData\Caddy\caddy.env *> $null
    return $LASTEXITCODE -eq 0
}

function Restore-CaddyPackage($Exe, $Backup) {
    Stop-Service caddy
    New-Item -Path (Split-Path $Exe) -ItemType Directory -Force | Out-Null
    Move-Item -LiteralPath $Backup -Destination $Exe -Force
    Start-Service caddy
    if (!(Test-CaddyService $Exe)) { throw 'Caddy recovery failed' }
}

function Update-CaddyPackage($Exe, $Backup, $Report) {
    # Interrupted upgrades keep the known working executable outside Chocolatey's package tree.
    if (Test-Path -LiteralPath $Backup) { Restore-CaddyPackage $Exe $Backup }
    $installed = Get-CaddyVersion $Exe
    $Report.version = "$installed"
    if (!(Test-CaddyService $Exe)) { throw 'Caddy unhealthy' }
    $package = choco search caddy --exact --limit-output
    if ($LASTEXITCODE -or @($package).Count -ne 1 -or $package -notmatch '^caddy\|(\d+\.\d+\.\d+)(?:\.\d+)?$') {
        throw 'Cannot determine latest Caddy package'
    }
    $target = [version]$Matches[1]
    if ($installed -ge $target) { return }

    # Keep serving while Chocolatey downloads and unpacks the new binary.
    [IO.File]::Move($Exe, $Backup)
    try {
        $version = $package.Split('|')[1]
        # A rejected upgrade leaves package metadata ahead of the running binary.
        choco upgrade caddy "--version=$version" --force -y --no-progress | Out-Null
        if ($LASTEXITCODE -or (Get-CaddyVersion $Exe) -ne $target -or !(Test-CaddyConfig $Exe)) {
            throw 'Caddy package or configuration failed verification'
        }
        Stop-Service caddy
        $startedAfter = [datetime]::UtcNow
        Start-Service caddy
        if (!(Test-CaddyService $Exe $startedAfter)) { throw 'Caddy failed after upgrade' }
        Remove-Item -LiteralPath $Backup
        $Report.version = "$target"
        $Report.status = 'updated'
    } catch {
        Restore-CaddyPackage $Exe $Backup
        throw
    }
}

function Get-ToolVersion($Name) {
    $line = choco list $Name --exact --limit-output
    if ($LASTEXITCODE -or @($line).Count -ne 1 -or $line -notmatch "^$Name\|([0-9.]+)$") {
        throw "Missing $Name"
    }
    $Matches[1]
}

function Invoke-StandardUpdates($StateDir) {
    $ErrorActionPreference = 'Stop'
    $au = [pscustomobject]@{ component='windows'; status='current'; version=$null }
    try {
        $policy = Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
        $search = (New-Object -ComObject Microsoft.Update.AutoUpdate).Results.LastSearchSuccessDate
        $au.version = $search.ToString('o')
        if ($policy.NoAutoUpdate -or $policy.AUOptions -ne 4 -or $policy.NoAutoRebootWithLoggedOnUsers -or
            $search -lt [datetime]::UtcNow.AddDays(-7)) { $au.status = 'error' }
    } catch { $au.status = 'error' }
    $au

    $proxy = [pscustomobject]@{ component='caddy'; status='current'; version=$null }
    try {
        Update-CaddyPackage 'C:\ProgramData\chocolatey\lib\caddy\tools\caddy.exe' "$StateDir\previous-caddy.exe" $proxy
    } catch { $proxy.status = 'error' }
    $proxy

    $now = Get-Date
    foreach ($tool in 'git','uv','nodejs-lts') {
        $stamp = "$StateDir\$tool.checked"
        $last = Get-Item -LiteralPath $stamp -ErrorAction SilentlyContinue
        if ($last -and $last.Length -and $last.LastWriteTime.Date -gt $now.Date.AddDays(-7)) { continue }
        $report = [pscustomobject]@{ component=$tool; status='error'; version=$null }
        if ($now.Hour -lt 18) {
            if ($last -and (!$last.Length -or $last.LastWriteTime.Date -lt $now.Date.AddDays(-7))) { $report }
            continue
        }
        try {
            New-Item -Path $stamp -ItemType File -Force | Out-Null
            $before = Get-ToolVersion $tool
            choco upgrade $tool -y --no-progress | Out-Null
            if ($LASTEXITCODE -notin 0,1641,3010) { throw 'Tool upgrade failed' }
            $report.version = Get-ToolVersion $tool
            Set-Content -LiteralPath $stamp -Value $report.version
            $report.status = if ($report.version -eq $before) { 'current' } else { 'updated' }
        } catch { $report.status = 'error' }
        $report
    }
}
