# Installs or upgrades the admin app on the server, in an elevated PowerShell:
#   Invoke-WebRequest https://raw.githubusercontent.com/corrin/dental_practice_admin/main/scripts/install_server.ps1 -OutFile $env:TEMP\install_server.ps1; Set-ExecutionPolicy Bypass -Scope Process -Force; & $env:TEMP\install_server.ps1
# Third-party libraries install only when they changed. Safe to re-run, including after a failure;
# it stops at the first error and says what it needs. -Ref <commit> installs that commit instead
# of main, for example to roll back.
# -RomexisDesktopOnly runs the companion desktop installer for this Windows account.
param([string]$Ref = 'origin/main', [string]$ContactsKey, [switch]$RomexisDesktopOnly, [string]$At, [string]$PingUrl)
$ErrorActionPreference = 'Stop'
if (!$RomexisDesktopOnly -and ($At -or $PingUrl)) { throw 'Use -RomexisDesktopOnly for the desktop task.' }
if ($RomexisDesktopOnly) {
    if ($ContactsKey -or $PSBoundParameters.ContainsKey('Ref')) { throw 'Install desktop and server separately.' }
    & "$PSScriptRoot\romexis_exit.ps1" -Install -At $At -PingUrl $PingUrl
    return
}
if ($ContactsKey) { $ContactsKey = (Resolve-Path -LiteralPath $ContactsKey).Path }
# The exit code decides: Windows PowerShell 5.1 turns a tool's stderr notice into an error when
# output is redirected.
function Run { $ErrorActionPreference = 'Continue'; & $args[0] @($args | Select-Object -Skip 1); if ($LASTEXITCODE) { throw "failed (exit $LASTEXITCODE): $args" } }
function Confirm-Installation($root, $commit, $audit) {
    $installedAt = [DateTimeOffset]::UtcNow
    Write-Host "Installed $commit at $($installedAt.ToString('o')). Waiting up to ten minutes for the launcher."
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        if (Test-Path -LiteralPath $audit) {
            $line = Get-Content -LiteralPath $audit -Tail 1
            if ($line) {
                $entry = $line | ConvertFrom-Json
                if ([DateTimeOffset]$entry.at -ge $installedAt) { break }
            }
        }
        if ($timer.Elapsed.TotalMinutes -ge 10) { throw 'No post-install launcher audit. Check Task runner.' }
        Start-Sleep -Seconds 5
    }
    Run powershell.exe -NoProfile -NonInteractive -File "$root\scripts\verify.ps1"
    Write-Host 'Practice sign-off pending. Follow deploy/ACCEPTANCE.md and the private practice checklist.'
}
function Install-BridgeUpdater {
    if (!(Get-Service SMS_Bridge -ErrorAction SilentlyContinue)) { return }
    $revision = '0676c416343343e6bdf2546349bff7c93ddd9786'
    $expected = 'E757F1B1D14FF481CC0285EA2B16B8309680D744EC99A7D4E140E79758CA96E0'
    $directory = Join-Path $env:ProgramFiles 'SMS_Bridge_Security'
    $file = Join-Path $directory 'security_update.ps1'
    New-Item -ItemType Directory -Force $directory | Out-Null
    if ((Get-Item $directory).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Bridge updater directory must be local.'
    }
    Run icacls $directory /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
    $allowed = 'S-1-5-18', 'S-1-5-32-544'
    if ((Get-Acl $directory).GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.IdentityReference.Value -notin $allowed }) { throw 'Unexpected bridge updater directory permissions.' }
    if (Test-Path -LiteralPath $file) {
        if ((Get-Item $file).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected bridge updater link.' }
        Run icacls $file /reset
        if ((Get-FileHash -LiteralPath $file).Hash -eq $expected) { return }
    }
    $stage = Join-Path $directory ([guid]::NewGuid().ToString())
    try {
        Invoke-WebRequest -UseBasicParsing -TimeoutSec 45 -OutFile $stage -Uri "https://raw.githubusercontent.com/corrin/SMS_Bridge/$revision/Scripts/security_update.ps1"
        if ((Get-FileHash -LiteralPath $stage).Hash -ne $expected) { throw 'Unexpected bridge updater digest.' }
        if (Test-Path -LiteralPath $file) { [IO.File]::Replace($stage, $file, "$stage.bak") }
        else { [IO.File]::Move($stage, $file) }
    } finally {
        Remove-Item -LiteralPath $stage, "$stage.bak" -ErrorAction SilentlyContinue
    }
}
$root = 'C:\Program Files\DentalPracticeAdmin'
$updates = Join-Path $env:ProgramFiles 'DentalPracticeUpdates'
New-Item -ItemType Directory -Force $updates | Out-Null
Run icacls $updates /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
$updateLock = [IO.File]::Open("$updates\update.lock",'OpenOrCreate','ReadWrite','None')
try {
if (Test-Path "$updates\admin\swap.json") { throw 'Recover the interrupted dependency swap before installing.' }
$account = 'practice-app'
# Only a run that creates the account, sets up the service or registers the launcher needs the
# password: Windows keeps it for both. Read-Host gets nothing in a second powershell inside a remote
# session, hence & above.
$password = $null
$service = Get-CimInstance Win32_Service -Filter "Name='dental-practice-admin'"
if (-not (Get-LocalUser $account -ErrorAction SilentlyContinue) -or -not $service -or $service.StartName -ne ".\$account") {
    $password = Read-Host "Password for the $account account (a new one creates it; otherwise its existing password)"
    if (-not $password) { throw 'No password entered.' }
}
# The app's own account, not an administrator; ARCHITECTURE.md says what that does and doesn't protect.
if (-not (Get-LocalUser $account -ErrorAction SilentlyContinue)) {
    New-LocalUser $account -Password (ConvertTo-SecureString $password -AsPlainText -Force) -PasswordNeverExpires -AccountNeverExpires | Out-Null
}

# Tools, each at its latest version. 1641 and 3010: installed, restart needed.
function Package($name) { choco upgrade $name -y --no-progress; if ($LASTEXITCODE -notin 0, 1641, 3010) { throw "choco $name failed (exit $LASTEXITCODE)" } }
if (-not (Get-Command choco -ErrorAction SilentlyContinue)) { Invoke-RestMethod https://community.chocolatey.org/install.ps1 | Invoke-Expression }
Package git
Package gh
Package uv
Package nodejs-lts
# The verified binary can be newer than the Chocolatey package.
if (!(Test-Path 'C:\ProgramData\chocolatey\lib\caddy\tools\caddy.exe')) { Package caddy }
Invoke-WebRequest https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW-x64.exe -OutFile $env:TEMP\winsw.exe
# uv's own Python, readable by the app's account, and packages copied rather than linked to this
# administrator's cache.
[Environment]::SetEnvironmentVariable('UV_PYTHON_PREFERENCE', 'only-managed', 'Machine')
[Environment]::SetEnvironmentVariable('UV_PYTHON_INSTALL_DIR', 'C:\ProgramData\uv\python', 'Machine')
[Environment]::SetEnvironmentVariable('UV_LINK_MODE', 'copy', 'Machine')
foreach ($name in 'Path', 'UV_PYTHON_PREFERENCE', 'UV_PYTHON_INSTALL_DIR', 'UV_LINK_MODE') { Set-Item "env:$name" ([Environment]::GetEnvironmentVariable($name, 'Machine')) }

# Account rights and data folders
$sid = (Get-LocalUser $account).SID.Value
Run secedit /export /cfg $env:TEMP\rights.inf /areas USER_RIGHTS
(Get-Content $env:TEMP\rights.inf) | ForEach-Object { if ($_ -match '^Se(Service|Batch)LogonRight =' -and $_ -notmatch $sid) { "$_,*$sid" } else { $_ } } | Set-Content $env:TEMP\rights.inf -Encoding Unicode
Run secedit /configure /db $env:TEMP\rights.sdb /cfg $env:TEMP\rights.inf /areas USER_RIGHTS
Remove-Item $env:TEMP\rights.*
New-Item -ItemType Directory -Force C:\ProgramData\DentalPracticeAdmin, C:\ProgramData\Caddy\logs, C:\ProgramData\uv | Out-Null
Run icacls C:\ProgramData\DentalPracticeAdmin /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' "$($account):(OI)(CI)M"
Run icacls C:\ProgramData\uv /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' "$($account):(OI)(CI)RX"

# The code, and its settings
if (-not (Test-Path "$root\.git")) { Run git clone --quiet https://github.com/corrin/dental_practice_admin.git $root }
Set-Location $root
if (-not (Test-Path .env)) {
    Copy-Item deploy\production.env.example .env
    throw "Fill in every '...' in $root\.env (its comments say what each is), then run this again."
}
# SMS_Bridge keeps its address and key where only administrators can read them, so each install
# copies them into .env. Before SMS_Bridge is installed they stay empty and the text check refuses.
$bridgeSettings = 'C:\ProgramData\SMS_Bridge\install-settings.json'
if (Test-Path $bridgeSettings) {
    $settings = Get-Content $bridgeSettings -Raw | ConvertFrom-Json
    # The first of the addresses it listens on, which is this machine's own.
    $bridge = @{ ADMIN_SMS_BRIDGE_URL = "$($settings.Hosting.ListenUrl)".Split(';')[0]; ADMIN_SMS_BRIDGE_API_KEY = $settings.BRIDGE_API_KEY }
    if ($settings.PSObject.Properties['SMS_REVIEW_KEY']) {
        $bridge.ADMIN_SMS_REVIEW_KEY = $settings.SMS_REVIEW_KEY
    }
    if ($bridge.ADMIN_SMS_BRIDGE_URL -match '//(\*|\+|0\.0\.0\.0|\[::\])([:/]|$)') { throw "$bridgeSettings listens first on $($bridge.ADMIN_SMS_BRIDGE_URL), which nothing can connect to: list an address such as http://localhost:5170 first in Hosting.ListenUrl." }
    if (-not $bridge.ADMIN_SMS_BRIDGE_URL -or -not $bridge.ADMIN_SMS_BRIDGE_API_KEY) { throw "$bridgeSettings lacks Hosting.ListenUrl or BRIDGE_API_KEY: reinstall SMS_Bridge, then run this again." }
    # Read as UTF-8, as it is written back: Get-Content would read it in the ANSI codepage and mangle any non-ASCII value.
    $lines = @([IO.File]::ReadAllLines("$root\.env") | Where-Object { $_ -notmatch '^ADMIN_SMS_(BRIDGE_(URL|API_KEY)|REVIEW_KEY)=' }) + @($bridge.Keys | Sort-Object | ForEach-Object { "$_=$($bridge[$_])" })
    # Without a byte-order mark, which would become part of the first setting's name.
    [IO.File]::WriteAllLines("$root\.env", [string[]]$lines)
} else {
    Write-Warning "SMS_Bridge is not installed yet, so the text check can't run. Install it, then run this again."
}
if (Select-String -Path .env -Pattern '^[A-Z_]+=.*\.\.\.' -Quiet) { throw "$root\.env still has a '...' value: fill it in, then run this again." }
$adminHost = (Get-Content .env | Where-Object { $_ -match '^ADMIN_HOST=' }) -replace '^ADMIN_HOST=' -replace '"'
if (-not $adminHost) { throw "Add ADMIN_HOST=<the public hostname> to $root\.env (deploy\production.env.example says more), then run this again." }
# Checked before upgrading: the launcher refuses automatic runs without it.
if (-not (Select-String -Path .env -Pattern '^ADMIN_HEALTHCHECKS_PING_URL="?https://' -Quiet)) { throw "Add ADMIN_HEALTHCHECKS_PING_URL=https://hc-ping.com/<ping key> to $root\.env (deploy\production.env.example says more), then run this again." }
Run icacls .env /inheritance:r /grant:r 'SYSTEM:F' 'Administrators:F' "$($account):R"

if ($ContactsKey -or (Select-String -Path .env -Pattern '^ADMIN_GOOGLE_CONTACTS_USER="?[^"\s]' -Quiet)) {
    $dataRoot = ((Get-Content .env | Where-Object { $_ -match '^ADMIN_DATA_ROOT=' }) -replace '^ADMIN_DATA_ROOT=', '').Trim('"')
    if (![IO.Path]::IsPathRooted($dataRoot)) { throw 'Set ADMIN_DATA_ROOT to an absolute path.' }
    $secrets = Join-Path $dataRoot 'secrets'
    $target = Join-Path $secrets 'google-contacts.json'
    if ($ContactsKey -and !(Test-Path -LiteralPath $target)) {
        try { $key = Get-Content -LiteralPath $ContactsKey -Raw | ConvertFrom-Json }
        catch { throw 'Cannot read ContactsKey as JSON.' }
        if ($key.type -ne 'service_account' -or !$key.private_key -or !$key.client_email) {
            throw 'ContactsKey must be a Google service account JSON key.'
        }
        New-Item -ItemType Directory -Force $secrets | Out-Null
        Run icacls $secrets /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' "$($account):(OI)(CI)RX"
        [IO.File]::Copy($ContactsKey, $target, $false)
    } elseif ($ContactsKey -and (Get-FileHash -LiteralPath $ContactsKey).Hash -ne (Get-FileHash -LiteralPath $target).Hash) {
        throw 'A different Contacts key already exists. Review it before rotation.'
    }
    if (!(Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Supply -ContactsKey <path to service account JSON> for caller ID.' }
}

Run git fetch --quiet origin
$targetCommit = Run git rev-parse --verify "$Ref^{commit}"
$enableUpdates = Run git ls-tree --name-only $targetCommit -- scripts/security_updates.ps1
if ($enableUpdates) {
    $ping = ((Get-Content .env | Where-Object { $_ -match '^ADMIN_HEALTHCHECKS_PING_URL=' }) -replace '^ADMIN_HEALTHCHECKS_PING_URL=', '').Trim('"').TrimEnd('/')
    if ($ping -notmatch '^https://hc-ping\.com/[a-zA-Z0-9_-]+$') { throw 'Configure the Healthchecks project ping URL.' }
    Install-BridgeUpdater
}
$preserve = Test-Path "$updates\admin\installed.json"
if ($preserve) {
    # Validate with the target release's lockfile rules before stopping either service.
    $check = Run git show "${targetCommit}:scripts/admin_update.py"
    $python = Run uv python find --system 3.14
    Push-Location scripts
    try {
        $check | & $python -I -S - --install $targetCommit
        if ($LASTEXITCODE) { throw 'Cannot preserve installed dependencies.' }
    } finally { Pop-Location }
}
# Stopping the app ends any run mid-write: pause the launcher, and refuse while a run is in progress.
$launcher = Get-ScheduledTask -TaskPath '\Dental Practice Admin\' -TaskName 'Task runner' -ErrorAction SilentlyContinue
if ($launcher) { $launcher | Disable-ScheduledTask | Out-Null; while ((Get-ScheduledTask -TaskPath '\Dental Practice Admin\' -TaskName 'Task runner').State -eq 'Running') { Start-Sleep 5 } }
try {
    $running = 0
    if ((Test-Path scripts\admin_update.ps1) -and $service) {
        Run powershell.exe -NoProfile -File scripts\admin_update.ps1 -CheckIdle
    } elseif ((Get-Service dental-practice-admin -ErrorAction SilentlyContinue) -and (Test-Path .venv\Scripts\python.exe)) {
        $running = Run .venv\Scripts\python.exe -c "from dental_practice_admin.config import Settings; from dental_practice_admin.storage import Storage; print(Storage(Settings().database_path).db.execute('SELECT count(*) FROM task_runs WHERE outcome = ?', ('running',)).fetchone()[0])"
    }
    if ([int]$running) { throw "$running run(s) in progress (Results page); nothing changed; run this again when they finish" }
} catch {
    if ($launcher) { $launcher | Enable-ScheduledTask | Out-Null }
    throw
}
# A failure from here leaves the launcher paused, so no task starts against a half-installed app.
try {
    if (Get-Service dental-practice-admin -ErrorAction SilentlyContinue) { Stop-Service dental-practice-admin }
    Run git checkout --quiet --detach $targetCommit
    # Each third-party layer installs only what changed: uv sync only changed packages (all
    # prebuilt); npm ci, which replaces every Node package, only when the lock changed; the browser
    # only when Playwright's version changed. Nothing for development is installed.
    if (!$preserve) {
        Run uv sync --locked --no-dev
        $lock = (Get-FileHash package-lock.json).Hash
        if (-not (Test-Path node_modules\.installed-lock) -or (Get-Content node_modules\.installed-lock) -ne $lock) {
            Run npm.cmd ci --omit=dev
            Set-Content node_modules\.installed-lock $lock
        }
        # browser.py runs the browser in ms-playwright beside the app.
        $env:PLAYWRIGHT_BROWSERS_PATH = "$root\ms-playwright"
        Run node node_modules/playwright-core/cli.js install --no-shell chromium
    }
    # Everything on this server is backed up by the byte: no second copy of each download.
    Run uv cache clean
    Run npm.cmd cache clean --force
    Run powershell -NoProfile -File scripts\check_settings.ps1 -ReleaseRoot $root
    # WinSW reads the definition at each start; its start and failure settings only at install.
    Copy-Item deploy\dental-practice-admin.xml .
    if (-not (Get-Service dental-practice-admin -ErrorAction SilentlyContinue)) {
        Copy-Item $env:TEMP\winsw.exe dental-practice-admin.exe
        Run .\dental-practice-admin.exe install
    }
    if ($password) { Run sc.exe config dental-practice-admin obj= ".\$account" password= $password }
    Start-Service dental-practice-admin
    $health = $null; $deadline = (Get-Date).AddMinutes(2)
    while (-not $health -and (Get-Date) -lt $deadline) { Start-Sleep 5; try { $health = Invoke-RestMethod http://127.0.0.1:8080/health } catch { } }
    if (-not $health -or $health.status -ne 'ok' -or $health.principle -ne 'production') { throw "unhealthy: $($health | ConvertTo-Json -Compress); see C:\ProgramData\DentalPracticeAdmin\logs" }
} catch {
    Write-Host 'The scheduled launcher stays paused until this script succeeds.' -ForegroundColor Red
    throw
}

# Caddy, firewall, launcher. The Caddyfile reads ADMIN_HOST from caddy.env; other services on this
# server add their own sites to C:\ProgramData\Caddy\sites.
$caddyConfig = { (Get-Content C:\ProgramData\Caddy\Caddyfile, C:\ProgramData\Caddy\caddy.env -Raw -ErrorAction SilentlyContinue) -join '' }
$before = & $caddyConfig
New-Item -ItemType Directory -Force C:\ProgramData\Caddy\sites | Out-Null
Copy-Item deploy\Caddyfile C:\ProgramData\Caddy\Caddyfile
Set-Content C:\ProgramData\Caddy\caddy.env "ADMIN_HOST=$adminHost"
$caddyfileChanged = (& $caddyConfig) -ne $before
Run caddy validate --config C:\ProgramData\Caddy\Caddyfile --adapter caddyfile --envfile C:\ProgramData\Caddy\caddy.env
New-Item -ItemType Directory -Force 'C:\Program Files\Caddy' | Out-Null
Copy-Item deploy\caddy-service.xml 'C:\Program Files\Caddy'
if (-not (Get-Service caddy -ErrorAction SilentlyContinue)) {
    Copy-Item $env:TEMP\winsw.exe 'C:\Program Files\Caddy\caddy-service.exe'
    Run 'C:\Program Files\Caddy\caddy-service.exe' install
    Run sc.exe config caddy obj= 'NT SERVICE\caddy'
}
Run icacls C:\ProgramData\Caddy /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' 'NT SERVICE\caddy:(OI)(CI)M'
if ($caddyfileChanged -and (Get-Service caddy).Status -eq 'Running') { Restart-Service caddy }
Start-Service caddy
if (-not (Get-NetFirewallRule -DisplayName 'Caddy HTTP and HTTPS' -ErrorAction SilentlyContinue)) { New-NetFirewallRule -DisplayName 'Caddy HTTP and HTTPS' -Direction Inbound -Protocol TCP -LocalPort 80, 443 -Action Allow -Profile Any | Out-Null }
# The launcher keeps the password Windows stored for it, so it is registered again only when it is
# missing, or was registered from anything but this deploy\task-runner.xml (with no record of what
# it was registered from, it counts as different); otherwise it is switched back on. S4U, which
# stores no password, is refused here: Access is denied, even to an administrator.
$registered = 'C:\ProgramData\DentalPracticeAdmin\task-runner.registered'
$definition = (Get-FileHash deploy\task-runner.xml).Hash
if (-not $launcher -or $launcher.Principal.LogonType -ne 'Password' -or -not (Test-Path $registered) -or (Get-Content $registered) -ne $definition) {
    # Read-Host throws RemoteException in a remote session, which is not interactive.
    if (-not $password) { try { $password = Read-Host "Password for the $account account (its existing password)" } catch [System.Management.Automation.RemoteException] {} }
    if ($password) {
        Register-ScheduledTask -TaskPath '\Dental Practice Admin\' -TaskName 'Task runner' -Xml (Get-Content deploy\task-runner.xml -Raw) -User $account -Password $password -Force | Out-Null
        Set-Content $registered $definition
    } elseif ($launcher) {
        # Schedules keep running on the launcher as it was; verify.ps1 fails until it is registered.
        $launcher | Enable-ScheduledTask | Out-Null
        Write-Warning "The launcher keeps its previous definition. Run this again in an interactive PowerShell, with the $account password, to update it."
    } else {
        throw "No password entered, so there is no scheduled launcher; run this again in an interactive PowerShell."
    }
} else {
    $launcher | Enable-ScheduledTask | Out-Null
}
Remove-Item $env:TEMP\winsw.exe
Remove-Item -Recurse -Force $env:TEMP\chocolatey -ErrorAction SilentlyContinue
if ($enableUpdates) {
    . "$root\scripts\standard_updates.ps1"
    Install-StandardUpdates
    [IO.File]::WriteAllText("$updates\ping.url", "$ping/security-updates")
    $action = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument "-NoProfile -NonInteractive -File ""$root\scripts\security_updates.ps1"" -Apply" -WorkingDirectory $root
    $timer = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([timespan]::Zero)
    Register-ScheduledTask -TaskPath '\Dental Practice Admin\' -TaskName 'Security updates' -Action $action -Trigger @($timer,(New-ScheduledTaskTrigger -AtStartup)) -Settings $settings -User SYSTEM -RunLevel Highest -Force | Out-Null
}
Confirm-Installation $root $targetCommit 'C:\ProgramData\DentalPracticeAdmin\production\audits\launcher.jsonl'
} finally { $updateLock.Dispose() }
