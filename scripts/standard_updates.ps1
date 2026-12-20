# Windows owns update installation and restart timing. Domain policy takes precedence.
function Install-StandardUpdates {
    if ((Get-CimInstance Win32_ComputerSystem).PartOfDomain) { return }
    $key = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
    if (!(Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
    $existing = Get-ItemProperty $key
    $settings = @{
        NoAutoUpdate = 0
        AUOptions = 4
        NoAutoRebootWithLoggedOnUsers = 0
        ScheduledInstallDay = 0
        ScheduledInstallTime = 3
    }
    foreach ($name in $settings.Keys) {
        if ($name -like 'Scheduled*' -and $null -ne $existing.$name) { continue }
        if ($existing.$name -ne $settings[$name]) {
            New-ItemProperty $key -Name $name -Value $settings[$name] -PropertyType DWord -Force | Out-Null
        }
    }
}
