[CmdletBinding(DefaultParameterSetName='Discover')]
param(
    [Parameter(ParameterSetName='Apply')][switch]$Apply,
    [Parameter(ParameterSetName='Idle')][switch]$CheckIdle,
    [Parameter(ParameterSetName='Install',Mandatory)][switch]$CheckInstall,
    [Parameter(ParameterSetName='Install',Mandatory)][string]$Ref
)
$ErrorActionPreference = 'Stop'
$token = $env:ADMIN_ACTIONS_TOKEN
$env:ADMIN_ACTIONS_TOKEN = $null
$python = uv python find --system 3.14
if ($LASTEXITCODE) { throw 'Managed Python unavailable' }
$options = @()
if ($CheckIdle) { $options += '--idle' }
if ($CheckInstall) { $options += @('--install', $Ref) }
if ($Apply) { $options += '--apply' }
# Never load site packages from the service environment in this privileged process.
try {
    $env:ADMIN_ACTIONS_TOKEN = $token
    & $python -I -S "$PSScriptRoot\admin_update.py" @options
    exit $LASTEXITCODE
} finally { $env:ADMIN_ACTIONS_TOKEN = $null }
