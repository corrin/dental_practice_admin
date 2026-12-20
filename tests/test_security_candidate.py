import json
from pathlib import Path

import pytest
from scripts import security_candidate as candidate


@pytest.mark.parametrize("pin,limit", [("1.99.0", "<2"), ("0.9.3", "<0.10")])
def test_candidate_version_limits(pin: str, limit: str) -> None:
    assert candidate.compatible(pin) == limit


def test_candidate_rejects_external_tarball(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("package-lock.json").write_text(
        json.dumps(
            {
                "packages": {
                    "node_modules/tool": {
                        "resolved": "https://example.invalid/tool",
                        "integrity": "sha512-1",
                    }
                }
            }
        )
    )
    with pytest.raises(ValueError, match="Untrusted"):
        candidate.npm_versions()


def test_same_files_skip_rebuild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SOURCE_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "12")
    monkeypatch.setenv("GITHUB_OUTPUT", "result")
    monkeypatch.setenv("INSTALLED_DIGEST", "b" * 64)
    monkeypatch.setenv("INSTALLED_VERSIONS", "{}")
    monkeypatch.setattr(candidate, "update_npm", lambda: None)
    monkeypatch.setattr(candidate, "inventory", lambda: {"py:tool": "1.3"})
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: None)
    Path("uv.lock").write_text("package = []")
    Path("package.json").write_text("{}")
    Path("package-lock.json").write_text("{}")
    candidate.resolve()
    metadata = json.loads(Path("manifest.json").read_bytes())
    assert metadata["status"] == "candidate"
    monkeypatch.setenv("INSTALLED_DIGEST", metadata["digest"])
    candidate.resolve()
    assert Path("result").read_text().splitlines() == ["status=candidate", "status=current"]
    Path("package.json").write_text('{"dependencies": {}}')
    candidate.resolve()
    assert json.loads(Path("manifest.json").read_bytes())["status"] == "candidate"
