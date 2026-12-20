# Windows PowerShell 5.1 pipes native stdout as text. Preserve the binary RSA signature.
function New-InstallationToken($Directory) {
    $ErrorActionPreference = 'Stop'
    function ConvertTo-Base64Url([byte[]]$Bytes) {
        [Convert]::ToBase64String($Bytes).TrimEnd('=').Replace('+','-').Replace('/','_')
    }
    $config = Get-Content -LiteralPath (Join-Path $Directory 'github-app.json') -Raw | ConvertFrom-Json
    $key = (Get-Item -LiteralPath (Join-Path $Directory 'github-app.pem')).FullName
    if ("$($config.appId)" -notmatch '^[1-9][0-9]*$' -or "$($config.installationId)" -notmatch '^[1-9][0-9]*$') {
        throw 'Invalid GitHub App configuration'
    }
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $header = ConvertTo-Base64Url ([Text.Encoding]::ASCII.GetBytes('{"alg":"RS256","typ":"JWT"}'))
    $claims = @{iat=$now-60; exp=$now+540; iss=[string]$config.appId} | ConvertTo-Json -Compress
    $unsigned = $header + '.' + (ConvertTo-Base64Url ([Text.Encoding]::ASCII.GetBytes($claims)))
    $process = [Diagnostics.Process]::new()
    $signature = [IO.MemoryStream]::new()
    try {
        $process.StartInfo.FileName = Join-Path $env:ProgramFiles 'Git\usr\bin\openssl.exe'
        $process.StartInfo.Arguments = "dgst -sha256 -sign ""$key"" -passin pass:"
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.CreateNoWindow = $true
        $process.StartInfo.RedirectStandardInput = $true
        $process.StartInfo.RedirectStandardOutput = $true
        $process.StartInfo.RedirectStandardError = $true
        [void]$process.Start()
        $null = $process.StandardError.ReadToEndAsync()
        $bytes = [Text.Encoding]::ASCII.GetBytes($unsigned)
        $process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
        $process.StandardInput.Close()
        $process.StandardOutput.BaseStream.CopyTo($signature)
        $process.WaitForExit()
        if ($process.ExitCode -or !$signature.Length) { throw 'Signing failed' }
        $jwt = $unsigned + '.' + (ConvertTo-Base64Url $signature.ToArray())
    } catch { throw 'GitHub App signing failed' }
    finally { $process.Dispose(); $signature.Dispose() }

    $url = "https://api.github.com/app/installations/$($config.installationId)/access_tokens"
    $headers = @{Authorization="Bearer $jwt"; Accept='application/vnd.github+json'; 'X-GitHub-Api-Version'='2026-03-10'}
    $body = @{repositories=@('dental_practice_admin','SMS_Bridge'); permissions=@{actions='write';contents='read'}}
    try {
        $result = Invoke-RestMethod -Method Post -Uri $url -Headers $headers -Body ($body | ConvertTo-Json -Compress) -ContentType 'application/json' -TimeoutSec 30 -MaximumRedirection 0
        if (!$result.token -or [datetimeoffset]$result.expires_at -le [datetimeoffset]::UtcNow.AddMinutes(5)) {
            throw 'No usable installation token'
        }
        return [string]$result.token
    } catch { throw 'GitHub App token request failed' }
}
