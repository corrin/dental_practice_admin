import hashlib
import importlib.metadata
import io
import json
import sqlite3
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


@pytest.mark.parametrize("change", ["ok", "source", "run", "artifact", "file", "status"])
def test_only_expected_artifact_is_accepted(change: str) -> None:
    files = {name: name.encode() for name in updater.FILES}
    manifest = {"status": "tested", "digest": updater.digest(files), "source_sha": "abc",
                "run_id": "15"}
    if change == "file":
        files["uv.lock"] = b"modified"
    if change == "status":
        manifest["status"] = "candidate"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", json.dumps(manifest))
    raw = buffer.getvalue()
    item = {"digest": "sha256:" + hashlib.sha256(raw).hexdigest()}
    if change == "ok":
        assert updater.extract(raw, item, "abc", "15") == (manifest, files)
    else:
        with pytest.raises(ValueError):
            updater.extract(raw + b"x" if change == "artifact" else raw, item,
                            "bad" if change == "source" else "abc",
                            "16" if change == "run" else "15")


@pytest.mark.parametrize("changed", ["", "security-candidate.yml", "security_candidate.py"])
def test_only_installed_build_instructions_are_trusted(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    def remote(path: str, token: str) -> bytes:
        assert path.endswith("?ref=" + "a" * 40)
        sha = "different" if changed and changed in path else "installed"
        return json.dumps({"type": "file", "sha": sha}).encode()

    monkeypatch.setattr(updater, "request", remote)
    monkeypatch.setattr(updater, "git", lambda *args: "installed")
    if changed:
        with pytest.raises(ValueError, match="Unapproved"):
            updater.verify_builder("a" * 40, "example")
    else:
        updater.verify_builder("a" * 40, "example")


def test_workflow_dispatch_waits_for_tests(
    host: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake(path: str, token: str, data: Any = None) -> bytes:
        calls.append(path)
        if data:
            return b'{"workflow_run_id": 123}'
        return b'{"status":"in_progress"}'

    monkeypatch.setattr(updater, "request", fake)
    for _ in range(2):
        assert updater.candidate("abc", "example", {"digest": "hash"}) is None
    assert calls == ["/workflows/security-candidate.yml/dispatches", "/runs/123"]
