<#
.SYNOPSIS
  Read-only production verification. Run on the practice host after installation or a reboot.
#>
[CmdletBinding()]
param(
    [string]$InstallRoot = 'C:\Program Files\DentalPracticeAdmin',
    [string]$DataRoot = 'C:\ProgramData\DentalPracticeAdmin',
    [string]$HealthUrl = 'http://127.0.0.1:8080/health',
    [switch]$AfterInstall
)
$ErrorActionPreference = 'Stop'
$script:Failures = @()
$checkPython = Join-Path $InstallRoot '.venv\Scripts\python.exe'
if (Test-Path (Join-Path $InstallRoot '.baseline-venv')) {
    $checkPython = Join-Path $InstallRoot '.baseline-venv\Scripts\python.exe'
}
function Check {
    param([string]$Name, [scriptblock]$Test)
    try {
        $detail = & $Test
        Write-Host "PASS: $Name - $detail" -ForegroundColor Green
    } catch {
        Write-Host "FAIL: $Name - $_" -ForegroundColor Red
        $script:Failures += $Name
    }
}

Check 'Configuration is complete' {
    # Startup refuses a missing setting; this names it, instead of only a stopped service.
    & "$PSScriptRoot\check_settings.ps1" -ReleaseRoot $InstallRoot
    if ($LASTEXITCODE -ne 0) { throw 'a required setting is missing; the error above names it' }
    'every setting present'
}
Check 'Application service is running as a designated account' {
    $service = Get-CimInstance Win32_Service -Filter "Name='dental-practice-admin'"
    if (-not $service -or $service.State -ne 'Running') { throw 'service is not running' }
    if (-not $service.StartName -or $service.StartName -in @('LocalSystem', 'NT AUTHORITY\SYSTEM')) {
        throw 'service needs a designated account'
    }
    $service.StartName
}
Check 'Runtime data is outside the release directory' {
    $data = (Resolve-Path -LiteralPath $DataRoot).Path.TrimEnd('\') + '\'
    $install = (Resolve-Path -LiteralPath $InstallRoot).Path.TrimEnd('\') + '\'
    if ($data.StartsWith($install, 'OrdinalIgnoreCase')) { throw 'data sits inside the release' }
    $data
}
Check 'Service opens its database and reports production' {
    $health = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 15
    if ($health.status -ne 'ok' -or $health.principle -ne 'production') {
        throw 'service does not report healthy production configuration'
    }
    'production readiness confirmed under the running service identity'
}
Check 'Application schedule launcher is configured for unattended execution' {
    $task = Get-ScheduledTask -TaskPath '\Dental Practice Admin\' -TaskName 'Task runner'
    if ($task.State -eq 'Disabled') { throw 'task is disabled' }
    if ($task.Principal.LogonType -ne 'Password') { throw 'task needs an unattended Password logon' }
    if ($task.Principal.UserId -notmatch '(^|\\)practice-app$') { throw "task runs as $($task.Principal.UserId), not practice-app" }
    # The settings ADR 0009 rests on, as the installed deploy\task-runner.xml defines them.
    [xml]$defined = Get-Content -LiteralPath (Join-Path $InstallRoot 'deploy\task-runner.xml') -Raw
    $settings = $defined.Task.Settings
    if ($task.Settings.MultipleInstances -ne $settings.MultipleInstancesPolicy -or
        $task.Settings.ExecutionTimeLimit -ne $settings.ExecutionTimeLimit) {
        throw "task has an earlier definition (runs $($task.Settings.MultipleInstances), limit $($task.Settings.ExecutionTimeLimit)); run install_server.ps1 in an interactive PowerShell with the practice-app password"
    }
    if ($task.Actions.Count -ne 1) { throw 'expected one launcher action' }
    $action = $task.Actions[0]
    $expected = Join-Path $InstallRoot '.venv\Scripts\python.exe'
    if ($action.Execute -ne $expected -or -not (Test-Path -LiteralPath $expected)) {
        throw 'task does not use the installed interpreter'
    }
    if ($action.WorkingDirectory -ne $InstallRoot -or
        $action.Arguments -ne '-m dental_practice_admin.schedules') {
        throw 'task does not invoke the installed due-task runner'
    }
    $pollSeconds = & $checkPython -c 'from dental_practice_admin.schedules import POLL_SECONDS; print(POLL_SECONDS)'
    if ($LASTEXITCODE -ne 0) { throw 'cannot read installed polling interval' }
    if ($task.Triggers.Count -ne 1 -or [System.Xml.XmlConvert]::ToTimeSpan($task.Triggers[0].Repetition.Interval).TotalSeconds -ne [int]$pollSeconds) {
        throw 'launcher repetition does not match the application polling interval'
    }
    if ($AfterInstall) { return 'registration verified, awaiting post-install run' }
    $info = $task | Get-ScheduledTaskInfo
    # 267009 is SCHED_S_TASK_RUNNING (0x41301): a run is in progress, not a failure.
    if ($info.LastTaskResult -notin 0, 267009) { throw "last task result is $($info.LastTaskResult)" }
    if ($info.LastRunTime -lt (Get-Date).AddSeconds(-2 * [int]$pollSeconds)) { throw 'launcher has missed two polling intervals' }
    'registered action and last scheduler outcome verified'
}
if (!$AfterInstall) {
    Check 'Application has checked its schedules recently' {
        $audit = Join-Path $DataRoot 'production\audits\launcher.jsonl'
        & $checkPython "$PSScriptRoot\check_runner.py" $audit
        if ($LASTEXITCODE -ne 0) { throw 'no recent successful scheduler check' }
    }
}
if ($script:Failures.Count) { exit 1 }
Write-Host 'Host checks passed. See deploy/ACCEPTANCE.md for practice verification.'
exit 0
