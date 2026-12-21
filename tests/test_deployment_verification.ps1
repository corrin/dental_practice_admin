$ErrorActionPreference = 'Stop'
$installer = Get-Content "$PSScriptRoot\..\scripts\install_server.ps1" -Raw
$null = [scriptblock]::Create($installer)
$null = [scriptblock]::Create((Get-Content "$PSScriptRoot\..\scripts\verify.ps1" -Raw))
$ast = [scriptblock]::Create($installer).Ast
foreach ($name in 'Run','Confirm-Installation') {
    $node = $ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name}, $true)
    . ([scriptblock]::Create($node.Extent.Text))
}
if ($installer.LastIndexOf('Confirm-Installation $root') -le $installer.LastIndexOf('Enable-ScheduledTask')) {
    throw 'Verify after launcher enablement'
}
$root = Join-Path $env:TEMP ("host check " + [guid]::NewGuid())
$targetCommit = 'fixture'
$file = "$root\scripts\verify.ps1"
try {
    New-Item -Type Directory "$root\scripts" -Force | Out-Null
    $audit = "$root\launcher.jsonl"
    function Start-Sleep($Seconds) {
        if ($script:waited) { throw 'Missed fresh audit' }
        $script:waited = $true
        Set-Content $audit (@{at=[DateTimeOffset]::UtcNow.AddSeconds(1).ToString('o')} | ConvertTo-Json -Compress)
    }
    foreach ($result in 0,0,1) {
        $script:waited = $false
        Set-Content $audit '{"at":"2000-01-01T00:00:00Z"}'
        Set-Content $file "exit $result"
        try {
            Confirm-Installation $root $targetCommit $audit
            if ($result) { throw 'Failure ignored' }
        } catch { if (!$result -or $_ -notmatch 'failed \(exit 1\)') { throw } }
        if (!$script:waited) { throw 'Stale audit accepted' }
    }
} finally {
    Remove-Item -LiteralPath $audit
    Remove-Item -LiteralPath $file
    Remove-Item -LiteralPath "$root\scripts"
    Remove-Item -LiteralPath $root
}
