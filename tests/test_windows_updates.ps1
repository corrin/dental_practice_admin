# Fake WUA objects exercise the Windows PowerShell 5.1 script without any update service.
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot '..\scripts\windows_updates.ps1'
$security = '0fa1201d-4330-4fa8-8ae9-b877473b6441'
$rollup = '28bc880e-0592-4cbf-8f95-c79b17911d5f'

function Update($kb, $category, $title, $rating = '') {
    [pscustomobject]@{
        KBArticleIDs = @("$kb")
        Identity = @{ UpdateID = "id$kb"; RevisionNumber = 1 }
        LastDeploymentChangeTime = [datetime]'2026-01-01'
        Categories = @(@{ CategoryID = $category })
        MsrcSeverity = $rating
        Title = $title
        EulaAccepted = $true
        IsHidden = $false
        InstallationBehavior = @{ CanRequestUserInput = $false }
    }
}

$fake = [pscustomobject]@{
    Online = $false
    Updates = $null
    ForceQuiet = $false
    AllowSourcePrompts = $true
    Pending = @()
    Stage = ''
    Installs = 0
}
foreach ($method in 'CreateUpdateSearcher', 'CreateUpdateInstaller', 'CreateUpdateDownloader') {
    $fake | Add-Member ScriptMethod $method { return $this }
}
$fake | Add-Member ScriptMethod Search {
    param($criteria)
    if (!$this.Online -or $criteria -notlike "*Type='Software'*") { throw 'Expected online software only' }
    return @{ ResultCode = $(if ($this.Stage -eq 'search') { 3 } else { 2 }); Updates = $this.Pending }
}
$fake | Add-Member ScriptMethod Download {
    return @{ ResultCode = $(if ($this.Stage -eq 'download') { 4 } else { 2 }) }
}
$fake | Add-Member ScriptMethod Install {
    if (!$this.ForceQuiet -or $this.AllowSourcePrompts) { throw 'Interactive install' }
    $this.Installs++
    if ($this.Stage -ne 'incomplete') { $this.Pending = @() }
    return @{
        ResultCode = $(if ($this.Stage -eq 'install') { 3 } else { 2 })
        RebootRequired = $this.Stage -eq 'restart'
    }
}
function New-Object($ComObject) {
    if ($ComObject -eq 'Microsoft.Update.Session') { return $fake }
    if ($ComObject -eq 'Microsoft.Update.UpdateColl') { return ,([Collections.ArrayList]::new()) }
    throw 'Unexpected COM object'
}

function Check-Result($status, $code, [switch]$Discover) {
    $output = & $target -Apply:(!$Discover)
    $result = $output | ConvertFrom-Json
    if ($LASTEXITCODE -ne $code -or $result.status -ne $status) { throw "$status expected: $output" }
    return $result
}

$fake.Pending = @(
    Update 1 $security 'Cumulative security update'
    Update 2 $rollup 'Security rollup' 'Important'
    Update 3 $rollup 'Non-security rollup'
    Update 4 $security 'Preview update'
    Update 5 'other' 'Feature upgrade'
)
$fake.Pending[1].LastDeploymentChangeTime = [datetime]'2025-12-10'
$pending = Check-Result pending 0 -Discover
if ($pending.releaseUtc -ne '2025-12-10T00:00:00.0000000Z') { throw 'Wrong release UTC' }
if ($fake.Installs -or ($pending.kb -join ',') -ne '1,2') { throw 'Wrong discovery selection' }
$installed = Check-Result installed 0
if (!$installed.verifiedUtc -or ($fake.Updates.KBArticleIDs -join ',') -ne '1,2') { throw 'Wrong install' }
$null = Check-Result current 0
if ($fake.Installs -ne 1) { throw 'Duplicate installation' }

foreach ($stage in 'search', 'download', 'install', 'incomplete', 'hidden', 'license', 'interactive', 'restart') {
    $fake.Stage = $stage
    $fake.Installs = 0
    $update = Update 6 $security 'Security update'
    $update.IsHidden = $stage -eq 'hidden'
    $update.EulaAccepted = $stage -ne 'license'
    $update.InstallationBehavior.CanRequestUserInput = $stage -eq 'interactive'
    $fake.Pending = @($update)
    if ($stage -eq 'restart') { $result = Check-Result reboot_required 3010 }
    else { $result = Check-Result failed 1 }
    if ($result.verifiedUtc) { throw "Premature success at $stage" }
    if ($stage -notin 'install', 'incomplete', 'restart' -and $fake.Installs) { throw "Unsafe install at $stage" }
}
'11 Windows Update scenarios passed'
