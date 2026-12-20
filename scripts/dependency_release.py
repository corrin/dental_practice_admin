"""Package the exact Windows dependency inputs exercised by the release tests."""
import hashlib
import json
import os
import subprocess
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from scripts.security_candidate import FILES, inventory, npm_metadata


def revision(ref: str) -> str:
    """Bind the release to the tested source and configuration."""
    return subprocess.check_output(["git", "rev-parse", ref], text=True).strip()


def package() -> None:
    """Bundle only dependency inputs and publication metadata."""
    versions = inventory()
    files = {name: Path(name).read_bytes() for name in FILES}
    # uv writes LF even on Windows. Match the installed manifest when Git checks out CRLF.
    files["uv.lock"] = files["uv.lock"].replace(b"\r\n", b"\n")
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    def prior(name: str) -> str:
        return subprocess.check_output(["git", "show", "HEAD^:" + name], text=True)

    versions_before = {
        "py:" + p["name"]: p["version"] for p in tomllib.loads(prior("uv.lock"))["package"]
    }
    versions_before.update({
        "npm:" + k.removeprefix("node_modules/"): v["version"]
        for k, v in json.loads(prior("package-lock.json"))["packages"].items() if k
    })
    dates = []
    for pkg in tomllib.loads(files["uv.lock"].decode())["package"]:
        key = "py:" + pkg["name"]
        if key in versions and versions_before.get(key) != pkg["version"]:
            dates.append(min(datetime.fromisoformat(w["upload-time"]) for w in pkg["wheels"]))
    for key, version in versions.items():
        if key.startswith("npm:") and versions_before.get(key) != version:
            name = key[4:].split("node_modules/")[-1]
            dates.append(datetime.fromisoformat(npm_metadata(name)["time"][version]))
    manifest = {
        "source_sha": revision("HEAD"), "app_tree": revision("HEAD:src"),
        "pyproject_sha": revision("HEAD:pyproject.toml"), "run_id": os.environ["GITHUB_RUN_ID"],
        "digest": hashlib.sha256("".join(hashes.values()).encode()).hexdigest(),
        "files": hashes, "versions": versions, "status": "tested",
        "releaseUtc": min(dates).isoformat() if dates else None,
        "builtUtc": datetime.now(UTC).isoformat(),
    }
    with zipfile.ZipFile("admin-deps.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", json.dumps(manifest))


if __name__ == "__main__":
    package()
