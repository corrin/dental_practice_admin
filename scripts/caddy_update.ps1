# Called by the VM patch coordinator, which serializes updates and checks both downstream apps.
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
    $global:LASTEXITCODE = -1

function Get-CaddyVersion($Exe) {
    $output = & $Exe version
    if ($LASTEXITCODE -or $output -cnotmatch '^v(\d+\.\d+\.\d+)(\s|$)') { throw 'Unknown Caddy version' }
    [version]$Matches[1]
}

function Get-CaddyArtifact($Url, $Path, $Digest) {
    & "$env:SystemRoot\System32\curl.exe" --disable --proto '=https' --proto-redir '=https' --fail --silent --location --max-time 180 --output $Path $Url
    if ($LASTEXITCODE) { throw 'Caddy release download failed' }
    if ((Get-FileHash -LiteralPath $Path).Hash -ne $Digest) { throw 'Caddy update checksum mismatch' }
}

function Get-CaddyCandidate($Release, $Version, $Directory) {
    $name = "caddy_${Version}_windows_amd64"
    $base = "https://github.com/caddyserver/caddy/releases/download/v$Version"
    $cosign = Join-Path $Directory 'cosign.exe'
    Get-CaddyArtifact 'https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-windows-amd64.exe' $cosign 'be12bfd0f59136ea1c044edbca976a15b448a931239c58e020edc90dd6721695'
    foreach ($suffix in 'zip', 'zip.sig', 'pem') {
        $asset = @($Release.assets | Where-Object name -ceq "$name.$suffix")
        if ($asset.Count -ne 1 -or $asset[0].digest -cnotmatch '^sha256:([0-9a-f]{64})$') {
            throw "Missing $suffix release digest"
        }
        Get-CaddyArtifact "$base/$name.$suffix" "$Directory\caddy.$suffix" $Matches[1]
    }
    $archive = "$Directory\caddy.zip"
    $identity = "https://github.com/caddyserver/caddy/.github/workflows/release.yml@refs/tags/v$Version"
    # PowerShell 5.1 treats native stderr notices as errors when redirected.
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = -1
    & $cosign verify-blob --new-bundle-format=false --certificate "$Directory\caddy.pem" --signature "$archive.sig" --certificate-identity $identity --certificate-oidc-issuer https://token.actions.githubusercontent.com $archive *> $null
    if ($LASTEXITCODE) { throw 'Caddy signature verification failed' }
    $ErrorActionPreference = 'Stop'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($archive)
    $candidate = "$Directory\caddy.exe"
    try { [IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry('caddy.exe'), $candidate) }
    finally { $zip.Dispose() }
    if ((Get-CaddyVersion $candidate) -ne $Version) { throw 'Unexpected Caddy binary version' }
    $candidate
}

function Test-CaddyService($Exe) {
    $domain = (Get-Content C:\ProgramData\Caddy\caddy.env -Raw).Trim() -replace '^ADMIN_HOST=', ''
    if ([uri]::CheckHostName($domain) -ne 'Dns') { return $false }
    $deadline = [datetime]::UtcNow.AddSeconds(30)
    do {
        $listeners = Get-NetTCPConnection -State Listen -LocalPort 443 -ErrorAction SilentlyContinue
        foreach ($listener in $listeners) {
            if ((Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue).Path -eq $Exe) {
                $health = & "$env:SystemRoot\System32\curl.exe" --disable --noproxy '*' --resolve "$($domain):443:127.0.0.1" --max-time 5 --fail --silent "https://$domain/health"
                if (!$LASTEXITCODE -and ($health | ConvertFrom-Json).status -eq 'ok') {
                    return (Get-Service caddy).Status -eq 'Running'
                }
            }
        }
        Start-Sleep -Seconds 1
    } while ([datetime]::UtcNow -lt $deadline)
    return $false
}

function Test-CaddyConfig($Candidate) {
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = -1
    & $Candidate validate --config C:\ProgramData\Caddy\Caddyfile --adapter caddyfile --envfile C:\ProgramData\Caddy\caddy.env *> $null
    return $LASTEXITCODE -eq 0
}

function Set-CaddyBinary($Exe, $Candidate, $Backup) {
    if (!(Test-CaddyConfig $Candidate)) { throw 'Candidate rejects the installed configuration' }
    if (!(Test-CaddyService $Exe)) { throw 'Caddy unhealthy before update' }
    Stop-Service caddy
    try {
        # ReplaceFile preserves the destination DACL. Keep all three files on the same volume.
        [IO.File]::Replace($Candidate, $Exe, $Backup)
        Start-Service caddy
        if (!(Test-CaddyService $Exe)) { throw 'Caddy startup failed' }
    } catch {
        if (Test-Path -LiteralPath $Backup) {
            Stop-Service caddy
            [IO.File]::Replace($Backup, $Exe, $Candidate)
        }
        Start-Service caddy
        if (!(Test-CaddyService $Exe)) { throw 'Caddy rollback failed' }
        throw 'Caddy update failed, previous version running'
    }
}

function Invoke-CaddyUpdate($Exe, $Result) {
    $installed = Get-CaddyVersion $Exe
    $Result.installedVersion = "$installed"
    $release = Invoke-RestMethod 'https://api.github.com/repos/caddyserver/caddy/releases/latest' -TimeoutSec 30
    if ($release.prerelease -or $release.draft -or $release.tag_name -cnotmatch '^v(\d+\.\d+\.\d+)$') {
        throw 'Unexpected Caddy release'
    }
    $version = [version]$Matches[1]
    $Result.version = "$version"
    $Result.releaseUtc = ([datetimeoffset]$release.published_at).UtcDateTime.ToString('o')
    if ($installed -ge $version) {
        if ($Apply -and !(Test-CaddyService $Exe)) { throw 'Installed Caddy unhealthy' }
        $Result.status = 'current'
        return
    }
    $Result.status = 'available'
    if (!$Apply) { return }
    $stage = Join-Path (Split-Path $Exe) ([guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Path $stage | Out-Null
    try {
        $candidate = Get-CaddyCandidate $release $version $stage
        Set-CaddyBinary $Exe $candidate "$stage\previous.exe"
        $Result.installedVersion = "$version"
        $Result.status = 'updated'
    } finally {
        if ($Result.status -eq 'updated' -or !(Test-Path "$stage\previous.exe")) {
            foreach ($file in 'previous.exe', 'caddy.exe', 'caddy.zip', 'caddy.zip.sig', 'caddy.pem', 'cosign.exe') {
                $path = Join-Path $stage $file
                if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
            }
            [IO.Directory]::Delete($stage)
        }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    $result = [ordered]@{status='error'; version=$null; installedVersion=$null; releaseUtc=$null; verifiedUtc=$null}
    try {
        Invoke-CaddyUpdate 'C:\ProgramData\chocolatey\lib\caddy\tools\caddy.exe' $result
        if ($result.status -ne 'available') { $result.verifiedUtc = [datetime]::UtcNow.ToString('o') }
    } catch {
        $result.status = 'error'
        $result.error = $_.Exception.Message
    }
    $result | ConvertTo-Json -Compress
    if ($result.status -eq 'error') { exit 1 }
}
