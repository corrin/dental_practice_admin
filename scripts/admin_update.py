"""Install tested dependency sets without running package hooks as administrator."""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT.parent / "DentalPracticeUpdates" / "admin"
FILES = ("uv.lock", "package-lock.json", "package.json")
WORKFLOW = "security-candidate.yml"
API = "https://api.github.com/repos/corrin/dental_practice_admin"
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
    if git("diff", "--name-only", installed["source_sha"], target, "--",
           *FILES, "pyproject.toml") or (STATE / "swap.json").exists():
        raise RuntimeError("Reconcile installed security updates with the new release")


def request(path: str, token: str, body: dict[str, Any] | None = None) -> bytes:
    """GitHub redirects artifact downloads to a signed URL without credentials."""
    endpoint = path if path.startswith("/contents/") else "/actions" + path
    req = urllib.request.Request(API + endpoint, headers={
        "X-GitHub-Api-Version": "2026-03-10", "Content-Type": "application/json",
    }, data=json.dumps(body).encode() if body else None)
    req.add_unredirected_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as response:
        return bytes(response.read(4_000_000))


def extract(raw: bytes, item: dict[str, Any], source: str, run: str) -> tuple[
    dict[str, Any], dict[str, bytes]
]:
    """Only consume the four files tied to the selected successful run."""
    if item["digest"] != "sha256:" + hashlib.sha256(raw).hexdigest():
        raise ValueError("Artifact digest")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sorted(archive.namelist()) != sorted((*FILES, "manifest.json")) or any(
            f.file_size > 4_000_000 for f in archive.infolist()
        ):
            raise ValueError("Unexpected archive")
        manifest = json.loads(archive.read("manifest.json"))
        files = {name: archive.read(name) for name in FILES}
    if (manifest["source_sha"] != source or manifest["run_id"] != run
            or manifest["digest"] != digest(files)
            or manifest["status"] not in {"current", "tested"}):
        raise ValueError("Untested artifact")
    return manifest, files


def verify_builder(commit: str, token: str) -> None:
    """Only the installed release can grant trust to new build instructions."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Invalid workflow commit")
    for path in (f".github/workflows/{WORKFLOW}", "scripts/security_candidate.py"):
        item = json.loads(request(f"/contents/{path}?ref={commit}", token))
        if item["type"] != "file" or item["sha"] != git("rev-parse", f"HEAD:{path}"):
            raise ValueError("Unapproved build instructions")


def candidate(source: str, token: str, installed: dict[str, Any]) -> tuple[
    dict[str, Any], dict[str, bytes]
] | None:
    """Poll across ticks so an Actions queue cannot block the other patchers."""
    pending = STATE / "pending.json"
    if not pending.exists():
        inputs = {"source_sha": source, "installed_digest": installed["digest"],
                  "installed_versions": json.dumps(installed.get("versions", {}))}
        payload = {"ref": "main", "inputs": inputs}
        data = request(f"/workflows/{WORKFLOW}/dispatches", token, payload)
        write_state("pending.json", {"run": int(json.loads(data)["workflow_run_id"])})
        return None
    run = str(int(json.loads(pending.read_bytes())["run"]))
    path = f"/runs/{run}"
    info = json.loads(request(path, token))
    if info["status"] != "completed":
        if time.time() - pending.stat().st_mtime > 2400:
            pending.unlink()
            raise TimeoutError("Build deadline")
        return None
    pending.unlink()
    if (info["conclusion"] != "success" or info["event"] != "workflow_dispatch"
            or info["head_branch"] != "main" or info["path"] != f".github/workflows/{WORKFLOW}"
            or info["run_attempt"] != 1):
        raise RuntimeError("Workflow verification failed")
    verify_builder(info["head_sha"], token)
    items = json.loads(request(f"{path}/artifacts", token))["artifacts"]
    item, = (a for a in items if a["name"] == f"security-candidate-{source}")
    raw = request(f"/artifacts/{int(item['id'])}/zip", token)
    return extract(raw, item, source, run)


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
    """Never permit an API credential to reach child processes."""
    token = os.environ.pop("ADMIN_ACTIONS_TOKEN", "")
    if apply:
        STATE.mkdir(exist_ok=True)
        restore()
    source = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Local changes")
    installed_file = STATE / "installed.json"
    installed = (json.loads(installed_file.read_bytes()) if installed_file.exists()
                 else {"digest": digest({f: (ROOT / f).read_bytes() for f in FILES})})
    result["version"] = installed["digest"]
    if not apply:
        result["status"] = "pending"
        return
    if not token:
        raise ValueError("Missing Actions token")
    bundle = candidate(source, token, installed)
    if not bundle:
        result["status"] = "building"
        return
    manifest, files = bundle
    if installed["digest"] == manifest["digest"]:
        result["status"] = "current"
    else:
        if manifest["status"] != "tested":
            raise ValueError("Untested change")
        result.update(version=manifest["digest"], releaseUtc=manifest["releaseUtc"])
        stage(files)
        swap(manifest)
        result["status"] = "verified"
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
