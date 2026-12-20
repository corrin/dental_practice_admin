"""Resolve compatible runtime releases without executing third-party builds."""

import hashlib
import json
import os
import re
import subprocess
import tomllib
import urllib.request
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

FILES = ("uv.lock", "package-lock.json", "package.json")
REGISTRY = "https://registry.npmjs.org/"


def compatible(version: str) -> str:
    """Preserve the major line, or the minor line before 1.0."""
    major, minor, *_ = map(int, (version + ".0").split("."))
    return f"<{major + 1}" if major else f"<0.{minor + 1}"


def python_versions() -> dict[str, str]:
    """Use uv's runtime graph so dev-only updates cannot trigger deployment."""
    lines = subprocess.check_output([
        "uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project",
        "--no-header", "--no-annotate",
    ], text=True).splitlines()
    versions: dict[str, str] = {}
    for line in lines:
        name, version = line.split(" ;")[0].split("==")
        if name in versions and version != versions[name]:
            raise ValueError(f"Conflicting platform pins for {name}")
        versions[name] = version
    return versions


@cache
def npm_metadata(name: str) -> dict[str, Any]:
    """Fetch release times from the registry, never a package-provided URL."""
    with urllib.request.urlopen(REGISTRY + name, timeout=20) as response:
        return dict(json.load(response))


def npm_versions() -> dict[str, str]:
    """Require registry tarballs with integrity hashes."""
    versions = {}
    for path, package in json.loads(Path("package-lock.json").read_bytes())["packages"].items():
        if not path:
            continue
        if not (package["resolved"].startswith(REGISTRY)
                and package["integrity"].startswith("sha512-")):
            raise ValueError(f"Untrusted npm source for {path}")
        versions[path.removeprefix("node_modules/")] = package["version"]
    return versions


def update_npm() -> None:
    """Advance exact direct pins before refreshing their transitive dependencies."""
    package = Path("package.json")
    project = json.loads(package.read_bytes())
    for name, pin in project["dependencies"].items():
        old = tuple(map(int, pin.split(".")))
        # npm caret ranges for 0.0.x permit only that exact patch.
        if old[:2] == (0, 0):
            continue
        prefix = 1 if old[0] else 2
        choices = [tuple(map(int, v.split("."))) for v in npm_metadata(name)["versions"]
                   if re.fullmatch(r"\d+\.\d+\.\d+", v)]
        latest = max([old, *(v for v in choices if old[:prefix] == v[:prefix])])
        project["dependencies"][name] = ".".join(map(str, latest))
    package.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
    subprocess.run([
        "npm.cmd" if os.name == "nt" else "npm", "update", "--package-lock-only",
        "--ignore-scripts", "--no-fund", "--no-audit", "--registry", REGISTRY,
    ], check=True)


def inventory() -> dict[str, str]:
    """Identify runtime packages independently of platform-specific lockfile metadata."""
    return {**{"py:" + k: v for k, v in python_versions().items()},
            **{"npm:" + k: v for k, v in npm_versions().items()}}


def resolve() -> None:
    """Build a digest over the three exact files tested and delivered together."""
    baseline = inventory()
    installed = json.loads(os.environ.get("INSTALLED_VERSIONS") or "null") or baseline
    args = ["uv", "lock", "--no-build", "--no-config", "--no-sources",
            "--default-index", "https://pypi.org/simple"]
    for name, version in baseline.items():
        if name.startswith("py:"):
            floor = installed.get(name, version)
            args += ["-P", f"{name[3:]} >={floor},{compatible(floor)}"]
    subprocess.run(args, check=True)
    update_npm()
    versions = inventory()
    subprocess.run(["uv", "lock", "--check", "--no-build"], check=True)
    if any(not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", v)
           for k, v in versions.items() if installed.get(k) != v):
        raise ValueError("Expected final releases")
    dates = []
    for pkg in tomllib.loads(Path("uv.lock").read_text(encoding="utf-8"))["package"]:
        if pkg["source"] == {"editable": "."}:
            continue
        if pkg["source"] != {"registry": "https://pypi.org/simple"}:
            raise ValueError("Unexpected Python source")
        key = "py:" + pkg["name"]
        if key in versions and installed.get(key) != pkg["version"]:
            dates.append(min(datetime.fromisoformat(w["upload-time"]) for w in pkg["wheels"]))
    for key, version in versions.items():
        if key.startswith("npm:") and installed.get(key) != version:
            name = key[4:].split("node_modules/")[-1]
            dates.append(datetime.fromisoformat(npm_metadata(name)["time"][version]))
    files = {f: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in FILES}
    digest = hashlib.sha256("".join(files.values()).encode("ascii")).hexdigest()
    current = digest == os.environ.get("INSTALLED_DIGEST")
    manifest: dict[str, Any] = {
        "source_sha": os.environ["SOURCE_SHA"], "run_id": os.environ["GITHUB_RUN_ID"],
        "files": files, "digest": digest, "versions": versions,
        "status": "current" if current else "candidate",
        "releaseUtc": min(dates).isoformat() if dates else None,
        "builtUtc": datetime.now(UTC).isoformat(),
    }
    Path("manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print("status=" + manifest["status"], file=output)


if __name__ == "__main__":
    resolve()

