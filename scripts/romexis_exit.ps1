# Run from 64-bit Windows PowerShell as the account that opens Romexis.
[CmdletBinding()]
param([switch]$Install, [switch]$Run, [string]$At, [string]$PingUrl)
$ErrorActionPreference = 'Stop'
$taskName = 'Romexis desktop exit'
$folder = Join-Path $env:LOCALAPPDATA 'RomexisDesktopExit'
$library = Join-Path $env:ProgramFiles 'Planmeca\Romexis\pmbridge\Program\PmBridge_64.dll'

function Test-BridgeInstallation {
    if (![Environment]::Is64BitProcess -or (Get-Item -LiteralPath $library).VersionInfo.FileVersion -ne '6.5.3.448') {
        throw 'Verify PMBridge version and exit behaviour on this installation.'
    }
    $ini = Get-Content -LiteralPath (Join-Path (Split-Path $library) 'PmBridge.ini')
    if (!($ini -match '^\s*DEFAULT_PORT\s*=\s*1501\s*$') -or !($ini -match '^\s*UNIQUE_PORTS\s*=\s*0\s*$')) {
        throw 'Unverified PMBridge port configuration.'
    }
}

function Get-DesktopClient($Processes, $Session) {
    $found = @(foreach ($p in $Processes) {
        if ($p.SessionId -ne $Session) { continue }
        if (!$p.CommandLine) { throw 'Cannot identify desktop Java process.' }
        if ($p.CommandLine -match '(?:^|\s)-jar\s+"?(?:[^"]*[\\/])?Romexis\.jar"?(?:\s|$)') { $p }
    })
    if ($found.Count -gt 1) { throw 'Multiple Romexis clients. Check manually.' }
    $found
}

function Close-DesktopClient($ScheduledTime) {
    $session = (Get-Process -Id $PID).SessionId
    if (!$session) { throw 'Interactive session required.' }
    $client = Get-DesktopClient (Get-CimInstance Win32_Process -Filter "Name='javaw.exe' OR Name='java.exe'") $session
    if (!$client) { return }
    $late = ((Get-Date) - $ScheduledTime).TotalMinutes
    if ($late -lt 0 -or $late -ge 5) { throw 'Outside scheduled exit window.' }
    Test-BridgeInstallation
    $process = Get-Process -Id $client.ProcessId
    $owners = @(Get-NetTCPConnection -State Listen -LocalPort 1501 | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($owners.Count -ne 1 -or $owners[0] -ne $process.Id -or $process.SessionId -ne $session) {
        throw 'Cannot verify PMBridge listener ownership.'
    }
    [Environment]::CurrentDirectory = Split-Path $library
    Add-Type -Namespace Planmeca -Name Desktop -MemberDefinition @"
[DllImport(@"$library", ExactSpelling=true)] public static extern short DxExit();
"@
    if ($process.HasExited) { throw 'Client changed during check.' }
    [void][Planmeca.Desktop]::DxExit()
    if (!$process.WaitForExit(30000)) { throw 'Romexis still open. Check for pending work.' }
}

function Install-DesktopExit {
    Test-BridgeInstallation
    $policy = Get-ExecutionPolicy -List | Where-Object { $_.Scope -ne 'Process' -and $_.ExecutionPolicy -ne 'Undefined' } |
        Select-Object -First 1 -ExpandProperty ExecutionPolicy
    if (!$policy) { $policy = if ((Get-CimInstance Win32_OperatingSystem).ProductType -eq 1) { 'Restricted' } else { 'RemoteSigned' } }
    if ($policy -in 'Restricted','AllSigned') { throw 'Local policy prevents an unsigned task. Ask IT for an approved deployment.' }
    $time = [datetime]::ParseExact($At, 'HH:mm', [cultureinfo]::InvariantCulture)
    if ($PingUrl -cnotmatch '^https://hc-ping\.com/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$') {
        throw 'Provide a dedicated Healthchecks check URL for this PC.'
    }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $old = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
    if ($old -and $old.Description -ne "Romexis desktop exit for $sid") { throw 'Task name already in use.' }
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $file = Join-Path $folder 'romexis_exit.ps1'
    if ($PSCommandPath -ne $file) { Copy-Item -LiteralPath $PSCommandPath -Destination $file -Force }
    ConvertTo-SecureString $PingUrl -AsPlainText -Force | ConvertFrom-SecureString |
        Set-Content -LiteralPath (Join-Path $folder 'check.dpapi')
    $action = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -File ""$file"" -Run -At $At"
    $trigger = New-ScheduledTaskTrigger -Daily -At $time
    # A UTC offset pins the trigger to summer or winter time across a clock change.
    $trigger.StartBoundary = $time.ToString("yyyy-MM-dd'T'HH:mm:ss", [cultureinfo]::InvariantCulture)
    $principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $taskName -Description "Romexis desktop exit for $sid" -Principal $principal -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Get-ScheduledTaskInfo -TaskName $taskName -TaskPath '\' | Select-Object TaskName,NextRunTime
}

if ($MyInvocation.InvocationName -eq '.') { return }
if ($Install -and !$Run) { Install-DesktopExit; return }
if (!$Run -or $Install) { throw 'Specify -Install or -Run.' }
$secret = Get-Content -LiteralPath (Join-Path $folder 'check.dpapi') | ConvertTo-SecureString
$url = [Net.NetworkCredential]::new('', $secret).Password
try {
    $time = [datetime]::ParseExact($At, 'HH:mm', [cultureinfo]::InvariantCulture)
    Close-DesktopClient $time
} catch {
    Invoke-RestMethod "$url/fail" -Method Post -TimeoutSec 10 -MaximumRedirection 0 | Out-Null
    throw
}
Invoke-RestMethod $url -Method Post -TimeoutSec 10 -MaximumRedirection 0 | Out-Null
