$fixture = @{}
$ErrorActionPreference = 'Stop'
$runner = "$PSScriptRoot\..\scripts\romexis_workstation.ps1"
$fixture.target = 'https://hc-ping.com/' + [guid]::NewGuid().ToString()
function Get-Content { $fixture.target }
function Get-ScheduledTaskInfo { [pscustomobject]@{LastRunTime=$fixture.last; LastTaskResult=$fixture.result} }
function Get-CimInstance { if ($fixture.open) { [pscustomobject]@{CommandLine='javaw.exe -jar "C:\test\Romexis.jar"'} } }
function Invoke-RestMethod { param($Uri) $fixture.posted=$Uri }
function Test-Report($Minutes,$Code,$Running,$Success) {
    $fixture.last = [datetime]::Today.AddHours(20).AddMinutes($Minutes)
    $fixture.result = $Code
    $fixture.open = $Running
    $fixture.posted = ''
    $passed = $true
    try { & $runner -At '20:00' -Report } catch {
        if ($_.Exception.Message -notlike 'Check the desktop*') { throw }
        $passed = $false
    }
    $expected = $fixture.target
    if (!$Success) { $expected += '/fail' }
    if ($Success -ne $passed -or $fixture.posted -ne $expected) { throw 'Incorrect reporting decision.' }
}
Test-Report 0 0 $false $true
Test-Report 0 0 $false $true
Test-Report -1 0 $false $false
Test-Report 5 0 $false $false
Test-Report 0 1 $false $false
Test-Report 0 0 $true $false
'PASS repeat, missed run, late run, failed run and remaining desktop'
