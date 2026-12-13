"""The Windows entry point executes installed files and reports failure through its exit code."""
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import SecretStr

from dental_practice_admin import schedules, task_files
from dental_practice_admin.config import ConfigurationError, Settings
from dental_practice_admin.storage import Coverage, Outcome, Storage
from tests.test_automation import settings
from tests.test_task_lifecycle import REVISION, install_fake


@pytest.mark.parametrize("coverage,raises,exit_code", [
    ("complete", False, 0), ("partial", False, 1), ("partial", True, 1),
])
def test_launcher_records_the_installed_task_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    coverage: str, raises: bool, exit_code: int,
) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    source = ("async def run(services, inputs):\n"
              + ("    raise RuntimeError('synthetic failure')\n" if raises else
                 f"    return {{'summary': 'Synthetic result', 'detail': {{'value': 7}}, "
                 f"'coverage': '{coverage}'}}\n"))
    (configured.data_dir / "installed" / "fake_report" / REVISION / "source.txt").write_text(
        source, encoding="utf-8")
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [7]})
    schedules.save(configured, schedule, "fake-staff")
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(
            next_run_time=datetime.now(UTC) - timedelta(seconds=1))
    monkeypatch.setattr(schedules, "Settings", lambda: configured)
    monkeypatch.setattr(task_files, "sync", lambda _: None)
    assert schedules.main() == exit_code
    store = Storage(configured.database_path)
    try:
        [result] = store.recent_runs()
        assert result.outcome is (Outcome.UNCERTAIN if raises else Outcome.SUCCEEDED)
        assert result.coverage is Coverage(coverage)
        assert result.finished_at is not None
        if not raises:
            assert result.detail is not None and result.detail["value"] == 7
        assert (configured.data_dir / "audits" / f"{result.run_id}.jsonl").is_file()
    finally:
        store.close()


def test_unreachable_repository_keeps_installed_tasks_running_and_tells_staff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [7]})
    schedules.save(configured, schedule, "fake-staff")
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(
            next_run_time=datetime.now(UTC) - timedelta(seconds=1))
    monkeypatch.setattr(schedules, "Settings", lambda: configured)

    def unreachable(_: object) -> None:
        raise ConnectionError("synthetic outage")

    monkeypatch.setattr(task_files, "sync", unreachable)
    assert schedules.main() == 0
    store = Storage(configured.database_path)
    try:
        [result] = store.recent_runs()
        assert result.outcome is Outcome.SUCCEEDED
        assert [note["text"] for note in schedules.attention(configured, store)] == [
            "New and changed reports can't be fetched; ask your administrator"]
        monkeypatch.setattr(task_files, "sync", lambda _: None)
        assert schedules.main() == 0
        assert schedules.attention(configured, store) == []
    finally:
        store.close()


def _due_now(tmp_path: Path, result: str) -> Settings:
    """A fake task scheduled and due now, whose run returns `result` (a Python expression)."""
    configured = settings(tmp_path)
    install_fake(tmp_path)
    (configured.data_dir / "installed" / "fake_report" / REVISION / "source.txt").write_text(
        f"async def run(services, inputs):\n    return {result}\n", encoding="utf-8")
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [7]})
    schedules.save(configured, schedule, "fake-staff")
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(
            next_run_time=datetime.now(UTC) - timedelta(seconds=1))
    return configured


def _healthchecks(seen: list[httpx.Request], status: int = 200) -> httpx.MockTransport:
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text="OK")
    return httpx.MockTransport(respond)


@pytest.mark.parametrize("result,reported", [
    ("{'summary': 'Backed up', 'detail': {'for_staff': []}, 'coverage': 'complete'}",
     "/fake-ping-key/fake_report"),
    ("{'summary': 'Backup failed', 'detail': {'for_staff': [{'problem': 'Fake Patient'}]},"
     " 'coverage': 'complete'}", "/fake-ping-key/fake_report/fail"),
    ("{'summary': 'Half done', 'detail': {}, 'coverage': 'partial'}",
     "/fake-ping-key/fake_report/fail"),
])
async def test_the_owner_hears_from_outside_whether_each_automatic_run_needed_nobody(
        tmp_path: Path, result: str, reported: str) -> None:
    configured = _due_now(tmp_path, result)
    seen: list[httpx.Request] = []
    await schedules.run_due(configured, transport=_healthchecks(seen))
    assert [request.url.path for request in seen] == [reported, "/fake-ping-key/launcher"]
    assert all(request.url.params["create"] == "1" for request in seen)
    # Run details can name patients, so nothing but the check's name leaves the practice.
    assert all(request.content == b"" for request in seen)


async def test_a_missed_run_is_reported_as_failed(tmp_path: Path) -> None:
    configured = _due_now(tmp_path, "{'summary': 'x', 'detail': {}, 'coverage': 'complete'}")
    seen: list[httpx.Request] = []
    late = datetime.now(UTC) + timedelta(seconds=schedules.POLL_SECONDS * 3)
    await schedules.run_due(configured, at=late, transport=_healthchecks(seen))
    assert seen[0].url.path == "/fake-ping-key/fake_report/fail"


async def test_healthchecks_being_down_changes_no_run_and_is_recorded(tmp_path: Path) -> None:
    configured = _due_now(tmp_path, "{'summary': 'x', 'detail': {}, 'coverage': 'complete'}")
    seen: list[httpx.Request] = []
    assert await schedules.run_due(configured, transport=_healthchecks(seen, 503)) == 0
    store = Storage(configured.database_path)
    try:
        [run] = store.recent_runs()
        assert run.outcome is Outcome.SUCCEEDED
    finally:
        store.close()
    record = (configured.data_dir / "audits" / "healthchecks-failed.jsonl").read_text(
        encoding="utf-8")
    assert "HTTPStatusError" in record and "fake-ping-key" not in record


def test_the_launcher_refuses_to_run_tasks_nobody_outside_would_hear_about(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = settings(tmp_path).model_copy(
        update={"healthchecks_ping_url": SecretStr("")})
    monkeypatch.setattr(schedules, "Settings", lambda: configured)
    with pytest.raises(ConfigurationError, match="ADMIN_HEALTHCHECKS_PING_URL"):
        schedules.main()


def saved_with_a_revision(name: str, revision: str, inputs: dict[str, object]) -> None:
    """The shape of schedules saved while each pinned a revision; the launcher reads only args."""


def test_a_schedule_saved_with_a_revision_runs_the_installed_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    with schedules.open_schedules(configured) as scheduler:
        scheduler.add_job(saved_with_a_revision, "interval", minutes=5, id="f" * 32,
                          name="fake_report", args=["fake_report", "e" * 40, {"numbers": [7]}],
                          next_run_time=datetime.now(UTC) - timedelta(seconds=1))
    monkeypatch.setattr(schedules, "Settings", lambda: configured)
    monkeypatch.setattr(task_files, "sync", lambda _: None)
    assert schedules.main() == 0
    store = Storage(configured.database_path)
    try:
        [result] = store.recent_runs()
        assert result.outcome is Outcome.SUCCEEDED
    finally:
        store.close()


def test_removed_schedule_stays_manageable(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from dental_practice_admin.app import create_app
    from dental_practice_admin.config import SignIn
    from tests.fake_akahu import FAKE_AKAHU_SETTINGS

    configured = settings(tmp_path).model_copy(update={
        "sign_in": SignIn.DEVELOPER, "openai_api_key": SecretStr("fake-ai"),
        **FAKE_AKAHU_SETTINGS,
    })
    install_fake(tmp_path)
    with schedules.open_schedules(configured) as scheduler:
        scheduler.add_job(saved_with_a_revision, "interval", minutes=5, id="f" * 32,
                          name="fake_report", args=["fake_report", "e" * 40, {"numbers": [7]}])
    with TestClient(create_app(configured)) as client:
        assert client.get("/").context["jobs"][0]["inputs"] == {"numbers": [7]}
        (configured.data_dir / "installed/fake_report/current").unlink()
        page = client.get("/tasks/manage")
        assert "fake_report (unavailable)" in page.text
        assert "Remove</button>" in page.text
        assert 'onclick="editSchedule(' not in page.text
