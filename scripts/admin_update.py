"""Install tested dependency sets without running package hooks as administrator."""

import argparse
import hashlib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT.parent / "DentalPracticeUpdates" / "admin"
FILES = ("uv.lock", "package-lock.json", "package.json")
REPO = "corrin/dental_practice_admin"
WORKFLOW = f"{REPO}/.github/workflows/publish-dependencies.yml"
SERVICE = "dental-practice-admin"
TASK = r"\Dental Practice Admin\Task runner"


def command(*args: str, cwd: Path = ROOT) -> str:
    """Never forward child output, which can include configuration values."""
    return subprocess.run(args, cwd=cwd, capture_output=True, check=True, text=True,
                          timeout=240).stdout.strip()


def git(*args: str) -> str:
    """SYSTEM and the installing administrator have different SIDs."""
    return command("git", "-c", f"safe.directory={ROOT.as_posix()}", *args)


def check_idle() -> None:
    """Check the installed database without importing the application."""
    data, = (line.partition("=")[2].strip().strip('"') for line in
             (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines()
             if line.startswith("ADMIN_DATA_ROOT="))
    url = (Path(data) / "production/dental_practice_admin.db").as_uri()
    db = sqlite3.connect(url + "?mode=ro", uri=True)
    try:
        if db.execute("SELECT 1 FROM task_runs WHERE outcome='running' LIMIT 1").fetchone():
            raise RuntimeError("Active run")
    finally:
        db.close()


def digest(files: dict[str, bytes]) -> str:
    """Match the digest over exact file bytes in the release workflow."""
    hashes = "".join(hashlib.sha256(files[name]).hexdigest() for name in FILES)
    return hashlib.sha256(hashes.encode("ascii")).hexdigest()


def write_state(name: str, data: dict[str, Any]) -> None:
    """Publish the complete record atomically."""
    temp = STATE / f"{name}.tmp"
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(STATE / name)


def check_install(target: str) -> None:
    """A normal release must not overwrite a newer tested dependency set."""
    if not re.fullmatch("[a-f0-9]{40}", target):
        raise ValueError("Expected full commit")
    installed = json.loads((STATE / "installed.json").read_bytes())
    base = installed.get("installed_sha", installed["source_sha"])
    if (STATE / "swap.json").exists() or git("diff", "--name-only", base, target,
                                           "--", "pyproject.toml"):
        raise RuntimeError("Reconcile installed security updates with the new release")
    if (git("diff", "--name-only", base, target, "--", *FILES)
            and baseline_digest(target) != installed["digest"]):
        raise RuntimeError("Release would replace the patched dependency set")


def baseline_digest(commit: str) -> str:
    """Uv writes LF. Windows npm output has CRLF. Git stores both as LF blobs."""
    files = {}
    for name in FILES:
        blob = subprocess.check_output(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "show", f"{commit}:{name}"],
            cwd=ROOT, timeout=30, stderr=subprocess.PIPE,
        )
        files[name] = blob if name == "uv.lock" else blob.replace(b"\n", b"\r\n")
    return digest(files)


def download(url: str) -> bytes:
    """Fetch bounded public release metadata and assets without credentials."""
    req = urllib.request.Request(url, headers={"User-Agent": "dental-practice-admin"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = bytes(response.read(4_000_001))
        if len(data) > 4_000_000:
            raise ValueError("Oversized release")
        return data


def extract(raw: bytes, run: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Accept only lock files. No archive paths are written to disk."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sorted(archive.namelist()) != sorted((*FILES, "manifest.json")) or any(
            f.file_size > 4_000_000 for f in archive.infolist()
        ):
            raise ValueError("Unexpected archive")
        manifest = json.loads(archive.read("manifest.json"))
        files = {name: archive.read(name) for name in FILES}
    if (manifest["run_id"] != run or manifest["digest"] != digest(files)
            or manifest["status"] != "tested" or not manifest["versions"]
            or not re.fullmatch("[0-9a-f]{40}", manifest["source_sha"])):
        raise ValueError("Untested artifact")
    return manifest, files


def candidate(installed: dict[str, Any]) -> tuple[dict[str, Any], dict[str, bytes]] | None:
    """Trust only immutable releases signed by this repository's main workflow."""
    releases = json.loads(download(f"https://api.github.com/repos/{REPO}/releases?per_page=30"))
    run = max(int(r["tag_name"].removeprefix("admin-deps-")) for r in releases
              if re.fullmatch("admin-deps-[1-9][0-9]*", r["tag_name"])
              and not r["draft"] and not r["prerelease"] and r["immutable"])
    previous = installed.get("release_id", 0)
    if run < previous:
        raise ValueError("Release rollback")
    if run == previous:
        return None
    base = f"https://github.com/{REPO}/releases/download/admin-deps-{run}/admin-deps"
    raw = download(base + ".zip")
    manifest, files = extract(raw, str(run))
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / "admin-deps.zip"
        bundle = archive.with_suffix(".jsonl")
        archive.write_bytes(raw)
        bundle.write_bytes(download(base + ".jsonl"))
        command("gh", "attestation", "verify", str(archive), "--bundle", str(bundle),
                "--repo", REPO, "--signer-workflow", WORKFLOW, "--deny-self-hosted-runners",
                "--source-ref", "refs/heads/main", "--source-digest", manifest["source_sha"])
    if (manifest["app_tree"] != git("rev-parse", "HEAD:src")
            or manifest["pyproject_sha"] != git("rev-parse", "HEAD:pyproject.toml")):
        raise ValueError("Incompatible application")
    versions = manifest["versions"]
    for name, old in installed.get("versions", {}).items():
        if (name in versions and versions[name] != old
                and tuple(map(int, versions[name].split("."))) < tuple(map(int, old.split(".")))):
            raise ValueError("Package downgrade")
    manifest["release_id"] = run
    manifest["installed_sha"] = git("rev-parse", "HEAD")
    return manifest, files


def stage_project(site: Path) -> None:
    """Retain package metadata and bundled reference files without running a build as SYSTEM."""
    installed = ROOT / ".venv/Lib/site-packages"
    metadata, = installed.glob("dental_practice_admin-*.dist-info")
    shutil.copytree(metadata, site / metadata.name)
    shutil.copytree(ROOT / "docs/principle", site / "dental_practice_admin/knowledge")
    (site / "project.pth").write_text(str(ROOT / "src") + "\n", encoding="utf-8")


def stage(files: dict[str, bytes]) -> None:
    """Prepare both runtimes while the app continues to serve requests."""
    work = ROOT / ".update"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    for name in FILES:
        (work / name).write_bytes(files[name])
    # A browser revision switch also requires installing the matching browser.
    key = "node_modules/playwright-core"
    current = json.loads((ROOT / "package-lock.json").read_bytes())["packages"][key]
    if json.loads(files["package-lock.json"])["packages"][key] != current:
        raise RuntimeError("Browser release required")
    shutil.copyfile(ROOT / "pyproject.toml", work / "pyproject.toml")
    command("uv", "venv", "--relocatable", "--python", sys.executable, cwd=work)
    command("uv", "sync", "--frozen", "--no-dev", "--no-build", "--no-install-project", cwd=work)
    site = work / ".venv/Lib/site-packages"
    stage_project(site)
    command("npm.cmd", "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund", cwd=work)


def service(action: str) -> None:
    """Wait for the service manager, then verify the backend's readiness."""
    command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            f"$ErrorActionPreference='Stop'; {action}-Service {SERVICE}")
    if action == "Start":
        for _ in range(40):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=2) as response:
                    health = json.load(response)
                if health["status"] == "ok" and health["principle"] == "production":
                    return
            except OSError:
                pass
            time.sleep(2)
        raise RuntimeError("Service unavailable")


def launcher(enable: bool) -> None:
    """Use the scheduler's persisted identity."""
    if enable:
        command("schtasks.exe", "/Change", "/TN", TASK, "/Enable")
    else:
        command("schtasks.exe", "/Change", "/TN", TASK, "/Disable")


def check_ready() -> None:
    """An administratively disabled launcher must remain disabled."""
    command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference='Stop'; "
            "$task=Get-ScheduledTask -TaskPath '\\Dental Practice Admin\\' "
            "-TaskName 'Task runner';"
            "if ($task.State -ne 'Ready') {throw 'Launcher unavailable'};"
            "if ((Get-Service dental-practice-admin).Status -ne 'Running') {throw 'Not ready'}")


def restore() -> None:
    """Recover a partial directory swap, including interruption between renames."""
    journal = STATE / "swap.json"
    if not journal.exists():
        return
    record = json.loads(journal.read_bytes())
    if record["phase"] == "swapping":
        service("Stop")
        for directory, backup in record["backup"].items():
            original = ROOT / directory
            previous = ROOT / backup
            if previous.exists():
                if original.exists():
                    shutil.rmtree(original)
                previous.rename(original)
        service("Start")
    if record["phase"] == "verified":
        write_state("installed.json", record["manifest"])
    launcher(True)
    journal.unlink()


def swap(manifest: dict[str, Any]) -> None:
    """Keep the launcher paused until either release answers its health check."""
    baseline = ".baseline-venv" if not (ROOT / ".baseline-venv").exists() else ".old-venv"
    backups = {".venv": baseline, "node_modules": ".old-node"}
    for prior in backups.values():
        if (ROOT / prior).exists():
            shutil.rmtree(ROOT / prior)
    check_ready()
    write_state("swap.json", {"phase": "paused"})
    try:
        launcher(False)
        check_idle()
        write_state("swap.json", {"phase": "swapping", "backup": backups})
        service("Stop")
        for directory, backup in backups.items():
            (ROOT / directory).rename(ROOT / backup)
            (ROOT / ".update" / directory).rename(ROOT / directory)
        service("Start")
        write_state("swap.json", {"phase": "verified", "manifest": manifest})
    finally:
        restore()


def update(apply: bool, result: dict[str, Any]) -> None:
    """Record the release number independently from legacy workflow IDs."""
    if apply:
        STATE.mkdir(exist_ok=True)
        restore()
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Local changes")
    installed_file = STATE / "installed.json"
    installed = (json.loads(installed_file.read_bytes()) if installed_file.exists()
                 else {"digest": baseline_digest("HEAD")})
    result["version"] = installed["digest"]
    bundle = candidate(installed)
    if bundle:
        manifest, files = bundle
        if (manifest["digest"] == installed["digest"]
                or manifest["versions"] == installed.get("versions")):
            if apply and installed_file.exists():
                installed["release_id"] = manifest["release_id"]
                write_state("installed.json", installed)
        else:
            if not manifest["releaseUtc"]:
                raise ValueError("Missing release time")
            result.update(version=manifest["digest"], releaseUtc=manifest["releaseUtc"])
            if not apply:
                result["status"] = "available"
                return
            stage(files)
            swap(manifest)
            result["status"] = "verified"
    if result.get("status") != "verified":
        result["status"] = "current"
    result["verifiedUtc"] = datetime.now(UTC).isoformat()


def main() -> int:
    """Return only operational metadata, even when a subprocess fails."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--idle", action="store_true")
    parser.add_argument("--install")
    args = parser.parse_args()
    result: dict[str, Any] = {"status": "failed", "version": None,
                              "releaseUtc": None, "verifiedUtc": None}
    try:
        if args.idle:
            check_idle()
            return 0
        if args.install:
            check_install(args.install)
            return 0
        update(args.apply, result)
    except Exception as exc:
        result.update(status="failed", error=type(exc).__name__)
    print(json.dumps(result))
    return int(result["status"] == "failed")


if __name__ == "__main__":
    sys.exit(main())
