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
