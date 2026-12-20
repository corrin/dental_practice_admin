import importlib.metadata
import io
import json
import sqlite3
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
from scripts import admin_update as updater


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    state = tmp_path / "state"
    state.mkdir()
    actions: list[str] = []
    monkeypatch.setattr(updater, "STATE", state)
    monkeypatch.setattr(updater, "ROOT", tmp_path)
    monkeypatch.setattr(updater, "check_ready", lambda: None)
    monkeypatch.setattr(updater, "launcher", lambda enable: actions.append(str(enable)))
    monkeypatch.setattr(updater, "service", actions.append)
    for folder in (".venv", "node_modules"):
        for base, name in [(tmp_path, "old"), (tmp_path / ".update", "candidate")]:
            (base / folder).mkdir(parents=True)
            (base / folder / name).touch()
    (tmp_path / ".env").write_text(f'ADMIN_DATA_ROOT="{tmp_path}"\n', encoding="utf-8")
    (tmp_path / "production").mkdir()
    db = sqlite3.connect(tmp_path / "production/dental_practice_admin.db")
    db.execute("CREATE TABLE task_runs(outcome TEXT)")
    db.close()
    return actions


def test_staged_project_supports_schedules_and_chat(tmp_path: Path, host: list[str]) -> None:
    info = tmp_path / ".venv/Lib/site-packages/dental_practice_admin-0.1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: dental-practice-admin\nVersion: 0.1.0\n")
    docs = tmp_path / "docs/principle"
    docs.mkdir(parents=True)
    (docs / "README.md").write_text("reference")
    site = tmp_path / "site"
    updater.stage_project(site)
    package, = importlib.metadata.distributions(path=[str(site)], name="dental-practice-admin")
    assert package.version == "0.1.0"
    path = package.locate_file("dental_practice_admin/knowledge/README.md")
    assert Path(str(path)).read_text() == "reference"


def test_idle_check_does_not_interrupt_a_run(tmp_path: Path, host: list[str]) -> None:
    db = sqlite3.connect(tmp_path / "production/dental_practice_admin.db")
    db.execute("INSERT INTO task_runs VALUES ('running')")
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="Active"):
        updater.swap({})
    assert host == ["False", "True"]
    assert not (updater.STATE / "swap.json").exists()


def test_healthy_app_keeps_installer_baseline(tmp_path: Path, host: list[str]) -> None:
    updater.swap({"digest": "verified"})
    updater.restore()
    assert host == ["False", "Stop", "Start", "True"]
    assert (tmp_path / ".venv/candidate").exists()
    assert (tmp_path / ".baseline-venv/old").exists()
    assert json.loads((updater.STATE / "installed.json").read_bytes())["digest"] == "verified"


def test_failed_health_restores_both_runtimes(
    tmp_path: Path, host: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_once(action: str) -> None:
        host.append(action)
        if action == "Start" and host.count(action) == 1:
            raise RuntimeError("No health")

    monkeypatch.setattr(updater, "service", fail_once)
    with pytest.raises(RuntimeError, match="No health"):
        updater.swap({})
    assert host == ["False", "Stop", "Start", "Stop", "Start", "True"]
    assert (tmp_path / "node_modules/old").exists() and (tmp_path / ".venv/old").exists()
    assert not (updater.STATE / "installed.json").exists()


def test_restart_after_partial_swap_is_repeatable(tmp_path: Path, host: list[str]) -> None:
    updater.write_state("swap.json", {"phase": "swapping", "backup": {".venv": ".old"}})
    (tmp_path / ".venv").rename(tmp_path / ".old")
    updater.restore()
    updater.restore()
    assert (tmp_path / ".venv/old").exists()
    assert host == ["Stop", "Start", "True"]


@pytest.fixture
def release(host: list[str], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    files = {name: name.encode() for name in updater.FILES}
    metadata: dict[str, Any] = {
        "status": "tested", "digest": updater.digest(files), "source_sha": "a" * 40,
        "run_id": "15", "app_tree": "src", "pyproject_sha": "pyproject.toml",
        "versions": {"py:example": "2.0"}, "releaseUtc": "2026-01-01T00:00:00Z",
    }

    def download(url: str) -> bytes:
        if url.endswith(".jsonl"):
            return b"signed"
        if url.endswith(".zip"):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                for name, data in files.items():
                    archive.writestr(name, data)
                archive.writestr("manifest.json", json.dumps(metadata))
            return buffer.getvalue()
        return json.dumps([{"tag_name": f"admin-deps-{run}", "draft": False,
                            "prerelease": False, "immutable": True} for run in [9, 15]]).encode()

    def verify(*args: str) -> str:
        assert args[:3] == ("gh", "attestation", "verify")
        assert args[4] == "--bundle" and Path(args[5]).read_bytes() == b"signed"
        assert args[6:] == ("--repo", updater.REPO, "--signer-workflow", updater.WORKFLOW,
                            "--deny-self-hosted-runners", "--source-ref", "refs/heads/main",
                            "--source-digest", "a" * 40)
        return ""

    monkeypatch.setattr(updater, "download", download)
    monkeypatch.setattr(updater, "command", verify)
    monkeypatch.setattr(updater, "git", lambda *args: args[-1].partition(":")[2])
    return metadata


@pytest.mark.parametrize("field", ["source_sha", "run_id", "digest", "status", "app_tree",
                                   "pyproject_sha"])
def test_release_cannot_change_application_or_identity(release: dict[str, Any], field: str) -> None:
    release[field] = "changed"
    with pytest.raises(ValueError):
        updater.candidate({})


def test_signature_failure_prevents_install(
    release: dict[str, Any], monkeypatch: pytest.MonkeyPatch, host: list[str]
) -> None:
    def reject(*args: str) -> None:
        raise RuntimeError("Signature rejected")

    monkeypatch.setattr(updater, "command", reject)
    with pytest.raises(RuntimeError, match="Signature"):
        updater.candidate({})
    assert not host


def test_release_and_version_downgrades_fail(release: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="rollback"):
        updater.candidate({"release_id": 16})
    with pytest.raises(ValueError, match="downgrade"):
        updater.candidate({"versions": {"py:example": "2.1"}})


def test_legacy_baseline_and_dev_only_changes_need_no_restart(
    release: dict[str, Any], host: list[str]
) -> None:
    prior = {"run_id": "123456", "versions": release["versions"], "digest": "deployed"}
    updater.write_state("installed.json", prior)
    release["releaseUtc"] = None
    for _ in range(2):
        result: dict[str, Any] = {}
        updater.update(True, result)
        assert result["status"] == "current" and result["version"] == "deployed"
    recorded = json.loads((updater.STATE / "installed.json").read_bytes())
    assert recorded == {**prior, "release_id": 15}
    assert not host


def test_runtime_change_requires_publication_time(
    release: dict[str, Any], host: list[str]
) -> None:
    updater.write_state("installed.json", {"versions": {"py:example": "1.0"}, "digest": "old"})
    release["releaseUtc"] = None
    with pytest.raises(ValueError, match="release time"):
        updater.update(True, {})
    assert not host


def test_installer_allows_exact_baseline_sync(
    host: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(updater, "git", lambda *args: "uv.lock" if "uv.lock" in args else "")
    blobs = dict.fromkeys(updater.FILES, b"line\n")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"line\n")
    installed = {"source_sha": "a" * 40, "digest": updater.digest(blobs)}
    updater.write_state("installed.json", installed)
    with pytest.raises(RuntimeError, match="replace"):
        updater.check_install("b" * 40)
    blobs.update({"package-lock.json": b"line\r\n", "package.json": b"line\r\n"})
    updater.write_state("installed.json", {**installed, "digest": updater.digest(blobs)})
    updater.check_install("b" * 40)
