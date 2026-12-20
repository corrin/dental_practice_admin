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
API = "https://api.github.com/repos/corrin/dental_practice_admin/actions"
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
    req = urllib.request.Request(API + path, headers={
        "X-GitHub-Api-Version": "2026-03-10", "Content-Type": "application/json",
    }, data=json.dumps(body).encode() if body else None)
    req.add_unredirected_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read(4_000_000)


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
