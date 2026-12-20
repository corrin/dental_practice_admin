$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\..\scripts\github_installation_token.ps1"
$directory = Join-Path $env:TEMP ('fake app ' + [guid]::NewGuid())
$ssl = Join-Path $env:ProgramFiles 'Git\usr\bin\openssl.exe'
New-Item -ItemType Directory -Path $directory | Out-Null
$keyFile = Join-Path $directory 'github-app.pem'
$settings = Join-Path $directory 'github-app.json'
$test = @{calls=0; mode='ok'}

function Decode([string]$Encoded) {
    $b64 = $Encoded.Replace('-','+').Replace('_','/')
    return ,([Convert]::FromBase64String($b64.PadRight([int]([math]::Ceiling($b64.Length / 4)*4), '=')))
}

function Invoke-RestMethod($Method, $Uri, $Headers, $Body, $MaximumRedirection) {
    $test.calls++
    if ($Uri -ne 'https://api.github.com/app/installations/45/access_tokens' -or
        $Method -ne 'Post' -or $MaximumRedirection -ne 0) { throw 'Unexpected request' }
    $request = $Body | ConvertFrom-Json
    if ($request.permissions.actions -ne 'write' -or $request.permissions.contents -ne 'read' -or
        ($request.repositories -join ',') -ne 'dental_practice_admin,SMS_Bridge') { throw 'Wrong scope' }
    if (!$Headers.Authorization.StartsWith('Bearer ')) { throw 'Expected bearer' }
    $parts = $Headers.Authorization.Substring(7).Split('.')
    $head = [Text.Encoding]::ASCII.GetString((Decode $parts[0])) | ConvertFrom-Json
    $claims = [Text.Encoding]::ASCII.GetString((Decode $parts[1])) | ConvertFrom-Json
    $time = [datetimeoffset]::UtcNow.ToUnixTimeSeconds()
    if ($head.alg -ne 'RS256' -or $claims.iss -ne '123' -or $claims.iat -ge $time -or
        $claims.exp -le $time -or $claims.exp -gt $time+600) { throw 'Wrong claims' }
    [IO.File]::WriteAllBytes("$directory\sig", (Decode $parts[2]))
    [IO.File]::WriteAllText("$directory\payload", ($parts[0..1] -join '.'))
    & $ssl dgst -sha256 -verify "$directory\pub" -signature "$directory\sig" "$directory\payload" | Out-Null
    if ($LASTEXITCODE) { throw 'JWT signature did not verify' }
    if ($test.mode -eq 'error') { throw 'synthetic credential in upstream error' }
    $minutes = if ($test.mode -eq 'expired') { -1 } else { 60 }
    return @{token='synthetic'; expires_at=[datetimeoffset]::UtcNow.AddMinutes($minutes).ToString('o')}
}

try {
    & $ssl genrsa -out $keyFile 2048
    if ($LASTEXITCODE) { throw 'Test key generation failed' }
    & $ssl pkey -in $keyFile -pubout -out "$directory\pub"
    if ($LASTEXITCODE) { throw 'Test public key export failed' }
    Set-Content $settings '{"appId":123,"installationId":45}'
    foreach ($attempt in 1,2) {
        $result = @(New-InstallationToken $directory)
        if ($result.Count -ne 1 -or $result[0] -ne 'synthetic') { throw 'Unexpected helper output' }
    }
    foreach ($mode in 'expired','error') {
        $test.mode = $mode
        try { New-InstallationToken $directory; throw 'Accepted invalid token' }
        catch { if ($_.Exception.Message -ne 'GitHub App token request failed') { throw } }
    }
    Set-Content $keyFile 'fake'
    try { New-InstallationToken $directory; throw 'Invalid key accepted' }
    catch { if ($_.Exception.Message -ne 'GitHub App signing failed') { throw } }
    if ($test.calls -ne 4) { throw 'Unexpected exchange count' }
    '5 GitHub App scenarios passed'
} finally {
    Get-ChildItem -LiteralPath $directory -File | Remove-Item
    Remove-Item -LiteralPath $directory
}
