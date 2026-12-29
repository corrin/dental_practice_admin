# Romexis desktop exit

## Managed workstations

Use 64-bit Windows PowerShell on the management PC. Open an authenticated
administrator PSSession to the workstation. Select the local standard
account that uses imaging. Verify the SHA256 of PmBridge_64.dll against
a known installation of version 6.5.3.448. Supply a dedicated non-exportable
code signing certificate in CurrentUser/My. Only its public certificate is
installed in the workstation's machine Root and TrustedPublisher stores.
Only sign reviewed releases with this key. Renew and reinstall before expiry.

    .\scripts\install_romexis_workstation.ps1 -Session $session -User $imagingUser -At $time -PingUrl $ping -Signer $thumbprint -LibraryHash $sha256

Use a separate Healthchecks cron check per PC, scheduled at the exit time
in the local time zone with 15 minutes of grace and an owner channel.
The interactive task runs with limited rights. Five minutes later a SYSTEM
task checks the result and looks for remaining clients across sessions.
Only this reporter needs access to the check URL. Both use AllSigned in
their own processes. The scripts and library are in the protected
RomexisDesktopExit folder under Program Files. An installation or configuration
change requires review and a repeat install. Check both task results and the
monitor after installation. Never import a study solely to exercise the task.

On failure, check for pending work and other signed-in users. Save and
exit normally before reopening through Principle. For a user change or
removal, pause the check and unregister both Romexis desktop exit and
Romexis desktop exit report. Remove the protected folder and retire the
public certificate from both stores when no other task uses it.

## Single-user server desktop

Use 64-bit Windows PowerShell as the Windows user who opens Romexis.
The installer accepts Planmeca PMBridge 6.5.3.448 with its default local
port. Use a PC where persistent PowerShell policy permits local scripts.
A temporary policy override does not apply to a future scheduled run.
Check the Windows time zone first. Each PC needs a separate
Healthchecks.io cron check at the chosen local time, a grace period
and an owner notification channel. Use the individual check URL.
Keep it private. Never distribute a project key to staff PCs.

From a trusted checkout run the appropriate command. Supply the time
as HH:mm and the check URL at the prompts. Repeating the same install
updates the task. The server desktop mode leaves the web app alone.

    $time = Read-Host 'Local exit time'
    $ping = Read-Host 'Individual check URL'
    .\scripts\install_server.ps1 -RomexisDesktopOnly -At $time -PingUrl $ping

Run the task with Romexis closed and check the result, next run and
Healthchecks timestamp. Before deploying to more PCs, test a normal
exit and relaunch on one workstation using a designated test record.
Confirm Principle selects that record and receives images.

The task runs with limited rights only while that user is logged on.
A sleeping, off or logged-out PC can miss the run and trigger a
missed check. There is no catch-up. At the next start, check for
unfinished work and exit the desktop normally if safe. Multiple clients,
an unverified listener or a refusal to exit need manual review. Do not
force an exit. Leave Principle Bridge and the Romexis service running.
Check the task history and the test record before resuming imaging.

To stop it, disable Romexis desktop exit in Task Scheduler and pause
its corresponding check. To remove it, unregister that task and remove
the RomexisDesktopExit folder under the installing user's LocalAppData.
