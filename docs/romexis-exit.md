# Romexis desktop exit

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

On a workstation use the standalone script in the same release.

    .\scripts\romexis_exit.ps1 -Install -At $time -PingUrl $ping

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
