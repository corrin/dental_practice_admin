# Extract just the function so the server installer never runs during this test.
$ErrorActionPreference = 'Stop'
$source = Get-Content "$PSScriptRoot\..\scripts\install_server.ps1" -Raw
$script = [scriptblock]::Create($source)
$installer = $script.Ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -eq 'Install-BridgeUpdater'}, $true).Extent.Text
$temp = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$oldRoot = $env:ProgramFiles
$fake = @{present=$false; calls=0; valid=$true; protected=$false}
function Get-Service { if ($fake.present) { 'SMS_Bridge' } }
function Run {
    if ($args[0] -ne 'icacls') { throw 'Unexpected external command' }
    if ($args -contains '/inheritance:r' -and $args -contains '*S-1-5-18:(OI)(CI)F' -and
        $args -contains '*S-1-5-32-544:(OI)(CI)F') { $fake.protected = $true }
}
function Get-Acl {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    return $acl
}
function Invoke-WebRequest($Uri, $OutFile) {
    if (!$fake.protected -or $Uri -notmatch '^https://raw\.githubusercontent\.com/corrin/SMS_Bridge/[a-f0-9]{40}/Scripts/security_update\.ps1$') {
        throw 'Unexpected download'
    }
    $fake.calls++
    [IO.File]::WriteAllText($OutFile, $(if ($fake.valid) {'candidate'} else {'bad'}))
}
try {
    $env:ProgramFiles = $temp
    $digest = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes('candidate'))
    $installer = $installer -replace '[A-F0-9]{64}', ([BitConverter]::ToString($digest).Replace('-',''))
    . ([scriptblock]::Create($installer))
    Install-BridgeUpdater
    if (Test-Path $temp) {
        Remove-Item -LiteralPath "$temp\.env","$temp\synthetic.json" -ErrorAction SilentlyContinue throw 'Bridge absent' }
    $fake.present = $true
    Install-BridgeUpdater
    $file = Join-Path $temp 'SMS_Bridge_Security\security_update.ps1'
    if ([IO.File]::ReadAllText($file) -ne 'candidate') { throw 'Install failed' }
    Install-BridgeUpdater
    if ($fake.calls -ne 1) { throw 'Repeated download' }
    [IO.File]::WriteAllText($file, 'previous')
    $fake.valid = $false
    try { Install-BridgeUpdater; throw 'Accepted incorrect digest' }
    catch { if ($_.Exception.Message -ne 'Unexpected bridge updater digest.') { throw } }
    if ([IO.File]::ReadAllText($file) -ne 'previous') { throw 'Lost previous version' }
    $fake.valid = $true
    Install-BridgeUpdater
    if ([IO.File]::ReadAllText($file) -ne 'candidate') { throw 'Upgrade failed' }
    '5 bridge updater installation scenarios passed'

    $copy = $script.Ast.Find({param($node)
        $node -is [Management.Automation.Language.IfStatementAst] -and
        $node.Extent.Text.StartsWith('if (Test-Path $bridgeSettings)')
    }, $true)
    $root = $temp
    $bridgeSettings = Join-Path $temp 'synthetic.json'
    $config = @{Hosting=@{ListenUrl='http://localhost:5170'}; BRIDGE_API_KEY='general'}
    Set-Content "$root\.env" 'OTHER=keep'
    foreach ($key in 'first','first','replacement',$null) {
        if ($key) { $config.SMS_REVIEW_KEY = $key } else { $config.Remove('SMS_REVIEW_KEY') }
        $config | ConvertTo-Json | Set-Content $bridgeSettings
        & ([scriptblock]::Create($copy.Extent.Text))
        $envLines = [IO.File]::ReadAllLines("$root\.env")
        $keys = @($envLines -match '^ADMIN_SMS_REVIEW_KEY=')
        if ($envLines -notcontains 'OTHER=keep' -or $keys.Count -ne [int][bool]$key -or
            ($key -and $keys[0] -ne "ADMIN_SMS_REVIEW_KEY=$key")) { throw 'Review key copy failed' }
    }
    'Review key initial copy, repeat, rotation and removal passed'
} finally {
    $env:ProgramFiles = $oldRoot
    if (Test-Path $temp) {
        Remove-Item -LiteralPath "$temp\.env","$temp\synthetic.json" -ErrorAction SilentlyContinue
        Get-ChildItem "$temp\SMS_Bridge_Security" -File | Remove-Item
        Remove-Item -LiteralPath "$temp\SMS_Bridge_Security"
        Remove-Item -LiteralPath $temp
    }
}
