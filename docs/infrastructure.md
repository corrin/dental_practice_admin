# Infrastructure

What each machine is for, what has been checked on it, and what nobody has checked yet. Every
claim is **Confirmed** (who checked, when, from which machine) or **Unknown** (an open
question). Update this file when a check confirms or overturns something.

## Rules for agents

- Say which machine a finding comes from. Something not seen from a machine is "not visible
  from X", never "broken" or "missing".
- Check backups on the Hyper-V host. A VM cannot see the host's backups, so reasoning about
  backups from inside OPENDENTAL is guessing.
- Moving an Unknown here to Confirmed needs a check on the machine it is about.

## Machines

### Dev: Corrin's PC

- Confirmed (Corrin): dental_practice_admin, SMS_Bridge, the practice's private tasks
  repository and open_dental_admin (the retired Daily Admin script) are developed here and
  pushed to GitHub.
- Confirmed (Claude, 2026-12-12, from the dev PC): SMS_Bridge releases are built here, because
  the build needs JustRemotePhone's SDK from the Call Centre install at
  `C:\Program Files (x86)\JustPhone\CallCenter\SDK\bin`.
- Confirmed (Claude, 2026-12-12, from the dev PC): this checkout's `.env` holds production
  Principle API credentials; read-only production queries run from here.
- Confirmed (Claude, 2026-12-12, from the dev PC): no remote access to OPENDENTAL. WinRM
  answers, but the PC doesn't trust the host and holds no credentials for it.
- Unknown: whether any configuration, secret or data exists only on this machine.

### OPENDENTAL: production Hyper-V VM (Windows Server 2022)

- Confirmed (server session, 2026-12-12): a VM; its disk reports as "Msft Virtual Disk".
- Confirmed (server session, 2026-12-12), it runs:
  - SMS_Bridge with JustRemotePhone Call Centre. The "SMS bridge" task starts it when
    MSAdministrator signs in, so it needs that sign-in. Automatic sign-in is enabled as
    `OPENDENTAL\MSAdministrator` (2026-12-12); a failed automatic sign-in on the old domain
    kept the bridge down from 01:08 to 11:41 that day.
  - The dental_practice_admin service (account `practice-app`, 127.0.0.1:8080) and its
    "Task runner" (every 5 minutes), which runs the practice tasks, `romexis_backup` included.
  - Caddy on 80/443 for the bridge's public host and the admin site.
  - SQL Server `.\ROMEXIS`.
  - MySQL 5.7 with `opendental`. Open Dental is retired: the practice moved to Principle in
    October 2026 (open_dental_admin commit d941f0a, 2026-12-07: "OpenDental is no longer used").
- Confirmed (server session, 2026-12-12): E: (500 GB, "Image Storage") holds `romexis_images`,
  `od_images`, `od_letters`, `DB Backups` and `ms_shared`.
- Unknown: whether E: is its own VHDX or passed through from the host.
- Confirmed (server session, 2026-12-12), backups made inside this VM:
  - Romexis: the `romexis_backup` practice task, nightly at 20:00, to
    `E:\DB Backups\romexis_db`, keeping 14.
  - Open Dental: the last database backup is 2 Oct 2026, in `E:\DB Backups\Open Dental`. The old
    task that made it was removed on 12 Dec.
- Confirmed (server session, 2026-12-12): nothing inside this VM copies data offsite. The Azure
  backup agent and IDrive are removed; Google Drive for desktop is installed but not signed in.
  The host's IDrive backs up the whole VM offsite nightly (see below).
- Confirmed (server session, 2026-12-12): Windows Update doesn't restart the VM while a user is
  signed in; the "Weekly maintenance reboot" task restarts it on Sundays at 03:00.

### Hyper-V host (NUC)

- Confirmed (server session, 2026-12-12): not reachable from OPENDENTAL (no ping, no shares).
  OPENDENTAL's only Windows Server Backup records are from July 2018, to `\\HYPERVISOR\bkp`.
- Confirmed (host session, 2026-12-12, non-elevated, read-only; `wbadmin` and the Hyper-V
  cmdlets were denied), IDrive 7.0.0.63 runs as a service with three daily backup sets:
  - IDrive's Hyper-V backup of the OPENDENTAL VM to the cloud, 23:57, incremental: both disks
    (`Open Dental.vhdx`, 126.6 GB; `Image Storage.vhdx`, 284.75 GB) and the VM configuration.
    It succeeded every night of the 14 checked except 3 Dec (internet failure) and 4 Dec (no
    record); the last success finished 12 Dec 05:27 (411.35 GB). This is the offsite copy of
    everything on OPENDENTAL, the Romexis and Open Dental backups on E: included. It stages to
    `C:\backups\temporary` (about 411 GB).
  - A local set to `C:\IDriveLocal`, about 05:18, succeeding daily, last 12 Dec 05:30. Its
    source list wasn't inspected.
  - "Default BackupSet" to the cloud, 22:08: fails every night since at least 27 Nov with
    "no files to backup". It is empty or misconfigured.
- Confirmed (host session, 2026-12-12): Google Drive is not installed on the host. The only
  Google Drive backup ever ran inside OPENDENTAL, and that has been broken since about 3 Oct.
- Confirmed (host session, 2026-12-12): USB drive D: (Samsung T9, 1863 GB, 217 GB free) holds
  four manual whole-VM exports: 12 Sep (marked KEEP), 18 Oct, 8 Nov and 15 Nov. No scheduled
  task makes them, so they're not weekly; the newest is four weeks old. Older exports from
  28 Mar and 19 Apr are on `C:\backups`.
- Confirmed (host session, 2026-12-12): C: has 52 GB free of 1675 GB. The running VMs, IDrive's
  staging copy and its local set all share that one NVMe disk.
- Unknown:
  - Whether OPENDENTAL's E: is `Image Storage.vhdx` (very likely: the host has no disk to pass
    through), pending `Get-VMHardDiskDrive` from an elevated shell.
  - What the IDrive local set covers.
  - Whether a restore from IDrive's Hyper-V backup has ever been tested.
  - Where the USB drive is kept between exports.

### Reception PC

- Confirmed (PRODUCTION.md in SMS_Bridge): meant to run the "SMS warning" task, which checks the
  bridge's `phone-status` every 5 minutes and shows staff a warning box.
- Unknown: whether that task is installed and working. Nobody was warned during the 10-hour
  bridge outage on 2026-12-12.

### Principle (cloud)

- Confirmed (Claude, 2026-12-12, from the dev PC): delivers each outbound text to the bridge once
  by webhook and doesn't retry; texts created while the bridge is down stay `pending`. Its API
  has no practice-wide list of texts, only per patient.
