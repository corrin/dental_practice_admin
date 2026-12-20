# WUA reports the last publication to its configured update source in UTC.
# A 3010 result requires a coordinated reboot and another verification pass.
[CmdletBinding()]
param([switch]$Apply)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Find-SecurityUpdate($Session) {
    $searcher = $Session.CreateUpdateSearcher()
    $searcher.Online = $true
    $result = $searcher.Search("IsInstalled=0 and Type='Software' and DeploymentAction='Installation'")
    # OperationResultCode 2 is success. Success with errors (3) is incomplete.
    if ($result.ResultCode -ne 2) { throw "Incomplete Windows Update search: $($result.ResultCode)" }
    foreach ($update in $result.Updates) {
        # WSUS classification IDs are language independent. Rollups can also be non-security.
        $ids = @($update.Categories | ForEach-Object { $_.CategoryID })
        $security = $ids -contains '0fa1201d-4330-4fa8-8ae9-b877473b6441'
        $rollup = $ids -contains '28bc880e-0592-4cbf-8f95-c79b17911d5f' -and $update.MsrcSeverity
        if (($security -or $rollup) -and $update.Title -notmatch '\bPreview\b') {
            $update
        }
    }
}

$session = New-Object -ComObject Microsoft.Update.Session
$pending = @(Find-SecurityUpdate $session)
foreach ($update in $pending) {
    [ordered]@{
        id = $update.Identity.UpdateID
        revision = $update.Identity.RevisionNumber
        publishedUtc = [datetime]::SpecifyKind($update.LastDeploymentChangeTime, 'Utc').ToString('o')
        kb = @($update.KBArticleIDs)
    } | ConvertTo-Json -Compress
}
if (!$Apply -or !$pending.Count) { exit 0 }

$batch = New-Object -ComObject Microsoft.Update.UpdateColl
foreach ($update in $pending) {
    if ($update.IsHidden -or !$update.EulaAccepted -or $update.InstallationBehavior.CanRequestUserInput) {
        throw "Windows update requires review: $($update.Identity.UpdateID)"
    }
    [void]$batch.Add($update)
}
$downloader = $session.CreateUpdateDownloader()
$downloader.Updates = $batch
$result = $downloader.Download()
if ($result.ResultCode -ne 2) { throw "Incomplete Windows Update download: $($result.ResultCode)" }

$installer = $session.CreateUpdateInstaller()
$installer.AllowSourcePrompts = $false
$installer.ForceQuiet = $true
$installer.Updates = $batch
$result = $installer.Install()
if ($result.ResultCode -ne 2) { throw "Incomplete Windows Update installation: $($result.ResultCode)" }
if ($result.RebootRequired) { exit 3010 }
if (@(Find-SecurityUpdate $session).Count) { throw 'Security updates still pending after installation' }
exit 0
