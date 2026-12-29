# Run on the management PC against an authenticated administrator session.
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [System.Management.Automation.Runspaces.PSSession]$Session,
    [Parameter(Mandatory)] [string]$User,
    [Parameter(Mandatory)] [string]$At,
    [Parameter(Mandatory)] [string]$PingUrl,
    [Parameter(Mandatory)] [string]$Signer,
    [Parameter(Mandatory)] [string]$LibraryHash
)
$ErrorActionPreference = 'Stop'
$cert = Get-Item -LiteralPath "Cert:\CurrentUser\My\$Signer"
if (!$cert.HasPrivateKey -or $cert.NotAfter -lt (Get-Date)) { throw 'Signing key unavailable.' }
$files = @{}
$temp = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
try {
    foreach ($file in 'romexis_exit.ps1','romexis_workstation.ps1') {
        $path = Join-Path $temp.FullName $file
        Copy-Item -LiteralPath "$PSScriptRoot\$file" -Destination $path
        $signature = Set-AuthenticodeSignature -LiteralPath $path -Certificate $cert -HashAlgorithm SHA256 -IncludeChain Signer
        if ($signature.SignerCertificate.Thumbprint -ne $Signer) { throw 'Cannot sign task.' }
        $files[$file] = [IO.File]::ReadAllBytes($path)
    }
} finally {
    Remove-Item -LiteralPath $temp.FullName -Force -Recurse
}
$public = [Convert]::ToBase64String($cert.RawData)
Invoke-Command -Session $Session -ArgumentList $User,$At,$PingUrl,$public,$Signer,$files,$LibraryHash -ScriptBlock {
    param($User,$At,$PingUrl,$Public,$Signer,$Files,$LibraryHash)
    $ErrorActionPreference = 'Stop'
    $time = [datetime]::ParseExact($At,'HH:mm',[cultureinfo]::InvariantCulture)
    if ($time.Hour -eq 23 -and $time.Minute -ge 55) { throw 'Report must run on the same day.' }
    if ($PingUrl -cnotmatch '^https://hc-ping\.com/[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$') { throw 'Invalid check URL.' }
    $account = Get-LocalUser -Name $User
    if (!$account.Enabled -or $account.SID.Value -in (Get-LocalGroupMember -SID S-1-5-32-544).SID.Value) { throw 'Expected a standard desktop account.' }
    $source = "$env:ProgramFiles\Planmeca\Romexis\pmbridge\Program"
    $dir = "$env:ProgramFiles\RomexisDesktopExit"
    $dll = 'PmBridge_64.dll'
    if ((Get-FileHash "$source\$dll").Hash -ne $LibraryHash -or
        (Get-Item "$source\$dll").VersionInfo.FileVersion -ne '6.5.3.448') { throw 'Unverified library.' }
    $ini = Get-Content "$source\PmBridge.ini"
    if (!($ini -match '^\s*DEFAULT_PORT\s*=\s*1501\s*$') -or !($ini -match '^\s*UNIQUE_PORTS\s*=\s*0\s*$')) { throw 'Unverified port.' }
    $name = 'Romexis desktop exit'
    $description = "Managed Romexis desktop exit for $($account.SID.Value)"
    foreach ($task in $name,"$name report") {
        $old = Get-ScheduledTask -TaskName $task -TaskPath '\' -ErrorAction SilentlyContinue
        if ($old -and $old.Description -ne $description) { throw 'Unexpected existing task.' }
    }
    foreach ($path in $dir,"$dir\monitor") {
        if (!(Test-Path -LiteralPath $path)) { New-Item -ItemType Directory -Path $path | Out-Null }
        $acl = Get-Acl -LiteralPath $path
        if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint -or
            $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin 'S-1-5-32-544','S-1-5-18',([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)) { throw 'Unexpected installation directory.' }
        $sddl = 'D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'
        if ($path -eq $dir) { $sddl += '(A;OICI;0x1200a9;;;BU)' }
        $acl.SetSecurityDescriptorSddlForm($sddl,[Security.AccessControl.AccessControlSections]::Access)
        Set-Acl -LiteralPath $path -AclObject $acl
    }
    $certificate = [Security.Cryptography.X509Certificates.X509Certificate2]::new([Convert]::FromBase64String($Public))
    if ($certificate.Thumbprint -ne $Signer -or $certificate.HasPrivateKey -or
        $certificate.EnhancedKeyUsageList.ObjectId -notcontains '1.3.6.1.5.5.7.3.3') { throw 'Invalid signing certificate.' }
    foreach ($storeName in 'Root','TrustedPublisher') {
        $store = [Security.Cryptography.X509Certificates.X509Store]::new($storeName,'LocalMachine')
        $store.Open('ReadWrite')
        try { $store.Add($certificate) } finally { $store.Close() }
    }
    foreach ($file in 'romexis_exit.ps1','romexis_workstation.ps1') {
        [IO.File]::WriteAllBytes("$dir\$file",$Files[$file])
        $sig = Get-AuthenticodeSignature -LiteralPath "$dir\$file"
        if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Thumbprint -ne $Signer) { throw 'Invalid task signature.' }
    }
    foreach ($file in $dll,'PmBridge.ini') { [IO.File]::WriteAllBytes("$dir\$file",[IO.File]::ReadAllBytes("$source\$file")) }
    if ((Get-FileHash "$dir\$dll").Hash -ne $LibraryHash) { throw 'Unexpected library copy.' }
    [IO.File]::WriteAllText("$dir\monitor\url",$PingUrl)
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    foreach ($task in $name,"$name report") {
        $arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy AllSigned -File ""$dir\romexis_workstation.ps1"" -At $At"
        $start = $time
        if ($task -eq $name) {
            $principal = New-ScheduledTaskPrincipal -UserId $account.SID.Value -LogonType Interactive -RunLevel Limited
        } else {
            $arguments += ' -Report'
            $start = $time.AddMinutes(5)
            $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount
        }
        $action = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument $arguments -WorkingDirectory $dir
        $trigger = New-ScheduledTaskTrigger -Daily -At $start
        $trigger.StartBoundary = $start.ToString("yyyy-MM-dd'T'HH:mm:ss",[cultureinfo]::InvariantCulture)
        Register-ScheduledTask -TaskName $task -Description $description -Principal $principal -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
        Get-ScheduledTaskInfo -TaskName $task -TaskPath '\' | Select-Object TaskName,NextRunTime
    }
}
