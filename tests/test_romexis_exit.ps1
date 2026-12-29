$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\..\scripts\romexis_exit.ps1"
function Expect-Rejection([scriptblock]$Check, [string]$Reason) {
    try { & $Check } catch { if ($_.Exception.Message -like $Reason) { return }; throw }
    throw "Expected rejection: $Reason"
}
$desktop = [pscustomobject]@{ SessionId=7; ProcessId=101; CommandLine='javaw.exe -jar "C:\Program Files\Planmeca\Romexis\client\Romexis.jar"' }
$other = [pscustomobject]@{ SessionId=7; CommandLine='java -jar OtherRomexis.jar' }
$service = [pscustomobject]@{ SessionId=0; CommandLine='java -jar Romexis.jar' }
if (Get-DesktopClient @($service,$other) 7) { throw 'Wrong process selected.' }
if ((Get-DesktopClient @($service,$other,$desktop) 7).ProcessId -ne 101) { throw 'Missing client.' }
Expect-Rejection { Get-DesktopClient @($desktop,$desktop) 7 } 'Multiple*'
Expect-Rejection { Get-DesktopClient @([pscustomobject]@{SessionId=7}) 7 } 'Cannot identify*'
function Test-BridgeInstallation {}
function Get-Process { [pscustomobject]@{ SessionId=7; Id=101; HasExited=$false } }
function Get-CimInstance { $script:running }
function Get-NetTCPConnection { [pscustomobject]@{ OwningProcess=102 } }
$script:running = @()
Close-DesktopClient (Get-Date)
Close-DesktopClient (Get-Date)
$script:running = @($desktop)
Expect-Rejection { Close-DesktopClient (Get-Date).AddHours(-1) } 'Outside*'
Expect-Rejection { Close-DesktopClient (Get-Date).AddMinutes(1) } 'Outside*'
Expect-Rejection { Close-DesktopClient (Get-Date).AddMinutes(-5) } 'Outside*'
Expect-Rejection { Close-DesktopClient (Get-Date) } 'Cannot verify*'
'PASS selection, rejection, no-op, safe repeat, time window and listener ownership'
Expect-Rejection { & "$PSScriptRoot\..\scripts\install_server.ps1" -At '01:00' } 'Use -RomexisDesktopOnly*'
Expect-Rejection { & "$PSScriptRoot\..\scripts\install_server.ps1" -RomexisDesktopOnly -Ref 'fixture' } 'Install desktop*'
function Get-ExecutionPolicy { [pscustomobject]@{Scope='MachinePolicy'; ExecutionPolicy='Restricted'} }
Expect-Rejection { Install-DesktopExit } 'Local policy*'
'PASS installer isolation and restricted policy'
function Get-ExecutionPolicy {
    [pscustomobject]@{Scope='Process'; ExecutionPolicy='Bypass'}
    [pscustomobject]@{Scope='LocalMachine'; ExecutionPolicy='AllSigned'}
}
Expect-Rejection { Install-DesktopExit } 'Local policy*'
function Get-ExecutionPolicy { [pscustomobject]@{Scope='Process'; ExecutionPolicy='Bypass'} }
function Get-CimInstance { [pscustomobject]@{ProductType=1} }
Expect-Rejection { Install-DesktopExit } 'Local policy*'
function Get-CimInstance { [pscustomobject]@{ProductType=3} }
$At = '20:45'
$PingUrl = 'not-a-check'
Expect-Rejection { Install-DesktopExit } 'Provide a dedicated*'
'PASS policy defaults, temporary overrides and invalid monitor'
# Capture registration without changing the host scheduler or writing credentials.
function Get-ExecutionPolicy { [pscustomobject]@{Scope='LocalMachine'; ExecutionPolicy='RemoteSigned'} }
function Get-ScheduledTask { return }
function New-Item {}
function Copy-Item {}
function ConvertFrom-SecureString { process { 'fixture' } }
function Set-Content { process {} }
function Register-ScheduledTask {
    param($TaskName,$Description,$Principal,$Action,$Trigger,$Settings,[switch]$Force)
    if ($Trigger.StartBoundary -notmatch 'T20:45:00$' -or $Trigger.DaysInterval -ne 1) { throw 'Trigger must follow local time.' }
    if ($Settings.StartWhenAvailable -or $Settings.WakeToRun) { throw 'Missed task must stay skipped.' }
    if ($Principal.LogonType -ne 'Interactive' -or $Principal.RunLevel -ne 'Limited') { throw 'Unexpected privilege.' }
    if ($Action.Arguments -notmatch ' -Run -At 20:45$' -or $Action.Arguments.Contains($PingUrl)) { throw 'Action mismatch.' }
    $script:registered++
}
function Get-ScheduledTaskInfo {}
$script:registered=0
$PingUrl='https://hc-ping.com/'+[guid]::NewGuid().ToString()
Install-DesktopExit
Install-DesktopExit
if ($script:registered -ne 2) { throw 'Registration was not exercised twice.' }
'PASS local time, limited execution, no catch-up and repeated registration'
