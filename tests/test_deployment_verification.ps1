$ErrorActionPreference = 'Stop'
$installer = Get-Content "$PSScriptRoot\..\scripts\install_server.ps1" -Raw
$null = [scriptblock]::Create($installer)
$null = [scriptblock]::Create((Get-Content "$PSScriptRoot\..\scripts\verify.ps1" -Raw))
. ([scriptblock]::Create(($installer -split '\r?\n' -match '^function Run ')[0]))
$start = $installer.IndexOf('$installedAt =')
if ($start -le $installer.LastIndexOf('Enable-ScheduledTask')) { throw 'Verify after launcher enablement' }
$gate = [scriptblock]::Create($installer.Substring($start, $installer.LastIndexOf('} finally {') - $start))
$root = Join-Path $env:TEMP ("host check " + [guid]::NewGuid())
$targetCommit = 'fixture'
$file = "$root\scripts\verify.ps1"
try {
    New-Item -Type Directory "$root\scripts" -Force | Out-Null
    Set-Content $file 'param([switch]$AfterInstall) if (!$AfterInstall) {exit 2} exit 0'
    & $gate
    & $gate
    Set-Content $file 'if ($args.Count) {exit 2} exit 0'
    & $gate
    Set-Content $file 'param([switch]$AfterInstall) exit 1'
    try { & $gate; throw 'Failure ignored' } catch { if ($_ -notmatch 'failed \(exit 1\)') { throw } }
} finally {
    Remove-Item -LiteralPath $file
    Remove-Item -LiteralPath "$root\scripts"
    Remove-Item -LiteralPath $root
}
