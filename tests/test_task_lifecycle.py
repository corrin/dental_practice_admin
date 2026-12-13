"""File-backed development and approved local execution, independent of GitHub."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import portalocker
import pytest
from git import Repo
from jsonschema import ValidationError as SchemaError
from pydantic import SecretStr, ValidationError

from dental_practice_admin import schedules, scripts, task_files
from dental_practice_admin.audit import Audit, observed, recording
from dental_practice_admin.storage import Outcome, Storage
from tests.test_automation import SOURCE, draft, settings

REVISION = "a" * 40
CONTRACT = {"type": "object", "properties": {"numbers": {"type": "array",
            "items": {"type": "number"}}}, "required": ["numbers"], "additionalProperties": False}


def install_fake(root: Path, name: str = "fake_report") -> task_files.Definition:
    definition = task_files.Definition(name=name, title=name.replace("_", " ").capitalize(),
        description="Synthetic arithmetic", inputs=CONTRACT)
    folder = settings(root).data_dir / "installed" / definition.name / REVISION
    folder.mkdir(parents=True)
    (folder / "task.json").write_text(definition.model_dump_json(), encoding="utf-8")
    (folder / "source.txt").write_text(SOURCE, encoding="utf-8")
    (folder.parent / "current").write_text(REVISION, encoding="utf-8")
    return definition


def test_local_refinements_share_history_without_any_remote(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    first = draft()
    first_id = scripts.save_draft(configured, first)
    second = first.model_copy(update={"source": SOURCE + "\n# Synthetic fixture inputs.\n"})
    second_id = scripts.save_draft(configured, second)
    assert first.task_id == second.task_id
    assert scripts.load_draft(configured, first_id, first.owner).source == SOURCE
    assert scripts.load_draft(configured, second_id, first.owner).source == second.source
    with Repo(task_files.folder_for(configured, first.task_id)) as repo:
        assert len(list(repo.iter_commits())) == 2
        assert not repo.remotes
    with pytest.raises(FileNotFoundError):
        scripts.save_draft(configured, first.model_copy(update={"owner": "other@fake.invalid"}))


async def test_audit_precedes_calls_and_preserves_failure_without_credentials(
    tmp_path: Path,
) -> None:
    audit = Audit(settings(tmp_path), "fake-audit")

    @observed("synthetic")
    async def operation(arguments: dict[str, Any]) -> None:
        events = [json.loads(line) for line in audit.path.read_text().splitlines()]
        assert events[-1]["event"] == "call"
        raise ValueError("fake-password")

    with recording(audit), pytest.raises(ValueError):
        await operation({"patient": "fake-patient", "authorization": "fake-sensitive",
                         "value": "fake-password"})
    text = audit.path.read_text()
    assert "fake-patient" in text
    assert "fake-sensitive" not in text and "fake-password" not in text
    assert json.loads(text.splitlines()[-1])["event"] == "call_failed"


async def test_failure_to_save_audit_prevents_execution(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    (configured.data_dir / "audits").mkdir(parents=True)
    (configured.data_dir / "audits").rmdir()
    (configured.data_dir / "audits").write_text("not a directory")
    executed = False

    async def operation(run_id: str) -> scripts.Result:
        nonlocal executed
        executed = True
        return scripts.Result(summary="fake", detail={}, coverage="complete")

    with pytest.raises(OSError):
        await scripts.recorded(configured, draft(), "fake", operation)
    assert not executed


async def test_due_runs_use_local_approved_files_and_do_not_repeat(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch
                                                                ) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [2, 5]})
    schedules.save(configured, schedule, "fake-staff")
    at = datetime(2026, 10, 4, 3, 2, tzinfo=UTC)
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(next_run_time=at - timedelta(minutes=2))

    def unavailable(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Runtime execution attempted Git/GitHub access")

    monkeypatch.setattr(task_files, "repository", unavailable)
    monkeypatch.setenv("GIT_PYTHON_GIT_EXECUTABLE", "fake-missing-git")
    assert await schedules.run_due(configured, at) == 0
    assert await schedules.run_due(configured, at) == 0
    store = Storage(configured.database_path)
    try:
        runs = store.recent_runs()
        assert len(runs) == 1
        assert runs[0].outcome is Outcome.SUCCEEDED
        assert runs[0].detail is not None and runs[0].detail["total"] == 7
        audit = configured.data_dir / "audits" / f"{runs[0].run_id}.jsonl"
        assert json.loads(audit.read_text().splitlines()[0])["script"]["revision"] == REVISION
    finally:
        store.close()


async def test_missed_occurrence_is_visible_and_not_executed(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [1]})
    schedules.save(configured, schedule, "fake-staff")
    at = datetime(2026, 10, 4, 3, 10, tzinfo=UTC)
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(next_run_time=at - timedelta(minutes=10))
    assert await schedules.run_due(configured, at) == 1
    store = Storage(configured.database_path)
    try:
        assert [run.outcome for run in store.recent_runs()] == [Outcome.MISSED]
    finally:
        store.close()


def test_invalid_inputs_or_uninstalled_task_cannot_be_scheduled(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    with pytest.raises(SchemaError):
        schedules.save(configured, schedules.Schedule(name="fake_report",
                       inputs={"numbers": "wrong"}), "fake-staff")
    with pytest.raises(FileNotFoundError):
        schedules.save(configured, schedules.Schedule(name="missing_report"), "fake-staff")
    with pytest.raises(ValidationError):
        schedules.Schedule(name="fake_report", minutes=7)
    with schedules.open_schedules(configured) as scheduler:
        assert not scheduler.get_jobs()


def test_library_trigger_keeps_local_time_across_dst(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apscheduler.triggers.cron.get_localzone",
                        lambda: ZoneInfo("Pacific/Auckland"))
    trigger = schedules.Schedule(name="fake_report", at="16:00", weekdays="*").trigger()
    before = trigger.get_next_fire_time(None, datetime(2026, 9, 26, tzinfo=UTC))
    after = trigger.get_next_fire_time(before, before + timedelta(seconds=1))
    assert before.hour == after.hour == 16
    assert before.utcoffset() != after.utcoffset()


def test_cleanup_expires_only_inactive_unsubmitted_drafts(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    expired, active, reviewed = draft(), draft(), draft()
    for script in (expired, active, reviewed):
        scripts.save_draft(configured, script)
    old = datetime.now(UTC) - timedelta(days=91)
    for script in (expired, reviewed):
        (task_files.folder_for(configured, script.task_id) / "activity").write_text(old.isoformat())
    (task_files.folder_for(configured, reviewed.task_id) / "review.json").write_text("{}")
    Audit(configured, "retained").write("started", source=SOURCE)
    task_files.cleanup(configured)
    with Repo(task_files.folder_for(configured, expired.task_id)) as repo:
        assert not repo.heads
    assert task_files.folder_for(configured, active.task_id).exists()
    assert task_files.folder_for(configured, reviewed.task_id).exists()
    assert (configured.data_dir / "audits" / "retained.jsonl").exists()


def test_clean_review_contains_no_draft_history_inputs_or_audits_and_installs_only_after_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = settings(tmp_path).model_copy(update={"task_repository": "fake/practice"})
    script = draft().model_copy(update={"inputs": {"numbers": [42], "patient": "fake-private"}})
    identifier = scripts.save_draft(configured, script)
    definition = task_files.Definition(name="fake_report", title="Fake report",
                                      description="Synthetic arithmetic", inputs=CONTRACT)
    review = task_files.Review(draft_id=identifier, definition=definition,
                              tests="def test_fake():\n    assert 2 + 5 == 7\n",
                              checked_for_patient_data=True)
    repo = MagicMock()
    repo.default_branch = "main"
    repo.get_branch.return_value.commit.sha = "b" * 40
    repo.create_git_commit.return_value.sha = "c" * 40
    pr = SimpleNamespace(number=7, html_url="https://github.com/fake/practice/pull/7", merged=False,
        merge_commit_sha=REVISION,
        base=SimpleNamespace(repo=SimpleNamespace(full_name="fake/practice")))
    repo.create_pull.return_value = repo.get_pull.return_value = pr
    exported: dict[str, str] = {}

    def capture(tree: list[Any], base: Any) -> Any:
        for element in tree:
            wire = element._identity
            exported[wire["path"]] = wire["content"]
        return SimpleNamespace(sha="d" * 40)

    repo.create_git_tree.side_effect = capture
    monkeypatch.setattr(task_files, "repository", lambda _: repo)
    assert task_files.publish(configured, review, script.owner) == pr.html_url
    assert set(exported) == {"tasks/fake_report/" + name
                             for name in ("task.json", "source.txt", "test_task.py")}
    assert "fake-private" not in "".join(exported.values())
    assert script.revision not in "".join(exported.values())
    assert script.thread not in "".join(exported.values())


def test_public_repository_is_refused_before_any_export(tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    configured = settings(tmp_path).model_copy(update={"task_repository": "fake/public",
                                                       "github_token": SecretStr("fake-gh")})
    github = MagicMock()
    github.get_repo.return_value.private = False
    monkeypatch.setattr(task_files, "Github", lambda **_: github)
    with pytest.raises(ValueError):
        task_files.repository(configured)


async def test_restart_marks_abandoned_occurrence_uncertain_without_replaying(
    tmp_path: Path,
) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [2]})
    schedules.save(configured, schedule, "fake-staff")
    store = Storage(configured.database_path)
    identifier = store.start_run("fake_report", "scheduler", "fake")
    try:
        await schedules.run_due(configured)
        assert store.run(identifier).outcome is Outcome.UNCERTAIN  # type: ignore[union-attr]
        assert len(store.recent_runs()) == 1
    finally:
        store.close()


async def test_schedule_management_does_not_wait_for_a_running_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [2]})
    schedules.save(configured, schedule, "fake-staff")
    at = datetime.now(UTC)
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(next_run_time=at)
    started, release = asyncio.Event(), asyncio.Event()

    async def work(*args: Any) -> scripts.Result:
        started.set()
        await release.wait()
        return scripts.Result(summary="fake", detail={}, coverage="complete")

    def read_schedules() -> int:
        with schedules.open_schedules(configured) as scheduler:
            return len(scheduler.get_jobs())

    monkeypatch.setattr(scripts, "worker_run", work)
    running = asyncio.create_task(schedules.run_due(configured, at))
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert await asyncio.wait_for(asyncio.to_thread(read_schedules), 3) == 1
    finally:
        release.set()
        await running


async def test_long_missed_interval_is_reported_without_building_a_backlog(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [2]}, minutes=5)
    schedules.save(configured, schedule, "fake-staff")
    at = datetime.now(UTC)
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(next_run_time=at - timedelta(days=90))
    assert await schedules.run_due(configured, at) == 1
    store = Storage(configured.database_path)
    try:
        assert [r.outcome for r in store.recent_runs()] == [Outcome.MISSED]
    finally:
        store.close()


def fake_repository(revision: str, tasks: dict[str, dict[str, bytes]]) -> MagicMock:
    """A practice repository whose default branch holds `tasks` and one shared module."""
    repo = MagicMock()
    repo.default_branch = "main"
    repo.get_branch.return_value.commit.sha = revision

    repo.get_git_tree.return_value.tree = [
        SimpleNamespace(path=path, sha=revision) for path in ("tasks", "shared")]
    change = MagicMock()
    change.get_pulls.return_value = [SimpleNamespace(
        merged_at=datetime.now(UTC), base=SimpleNamespace(ref="main"), merge_commit_sha="a" * 40)]
    repo.get_commits.return_value = [change]

    def contents(path: str, ref: str) -> Any:
        assert ref == revision
        if path == "shared":
            return [SimpleNamespace(type="file", name="practice_time.py",
                                    decoded_content=b"NOON = 12\n")]
        if path == "tasks":
            return [SimpleNamespace(type="dir", name=name) for name in tasks]
        _, name, filename = path.split("/")
        return SimpleNamespace(decoded_content=tasks[name][filename])

    repo.get_contents.side_effect = contents
    return repo


def task(name: str, source: str = SOURCE) -> dict[str, bytes]:
    definition = task_files.Definition(name=name, title=name.replace("_", " ").capitalize(),
                                      description="Synthetic", inputs=CONTRACT)
    return {"task.json": definition.model_dump_json().encode(), "source.txt": source.encode(),
            "test_task.py": b"def test_example(): assert True"}


def test_tasks_follow_the_default_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = settings(tmp_path)
    first, second = "1" * 40, "2" * 40
    changed = SOURCE.replace("Synthetic report", "Changed report")
    for revision, tasks in ((first, {"fake_report": task("fake_report")}),
                            (second, {"fake_report": task("fake_report", changed),
                                      "other_report": task("other_report")})):
        repo = fake_repository(revision, tasks)
        monkeypatch.setattr(task_files, "repository", lambda _, repo=repo: repo)
        task_files.sync(configured)
    assert task_files.current(configured, "fake_report") == second
    assert task_files.current(configured, "other_report") == second
    assert task_files.load(configured, "fake_report", second, {"numbers": []}, "staff"
                           ).source == changed
    assert task_files.load(configured, "fake_report", first, {"numbers": []}, "staff"
                           ).source == SOURCE
    installed = configured.data_dir / "installed" / "fake_report" / second
    assert (installed / "shared" / "practice_time.py").read_text() == "NOON = 12\n"

    removed = fake_repository("3" * 40, {"other_report": task("other_report")})
    monkeypatch.setattr(task_files, "repository", lambda _: removed)
    task_files.sync(configured)
    with pytest.raises(FileNotFoundError):
        task_files.current(configured, "fake_report")
    assert task_files.current(configured, "other_report") == "3" * 40

    removed.get_contents.reset_mock()
    task_files.sync(configured)
    removed.get_contents.assert_not_called()


@pytest.mark.parametrize("path", ["tasks", "shared"])
@pytest.mark.parametrize("fault", ["direct", "unmerged", "wrong_base", "different_tree"])
def test_unapproved_code_preserves_installed_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, fault: str,
) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    repo = fake_repository("5" * 40, {"fake_report": task("fake_report", "changed")})
    changes = repo.get_commits.return_value
    pull = changes[0].get_pulls.return_value[0]
    if fault == "direct":
        target = path
        direct = [SimpleNamespace(get_pulls=lambda: [])]
        repo.get_commits.side_effect = lambda sha, path: direct if path == target else changes
    elif fault == "unmerged":
        pull.merged_at = None
    elif fault == "wrong_base":
        pull.base.ref = "feature"
    else:
        head = repo.get_git_tree.return_value
        other = SimpleNamespace(tree=[item for item in head.tree if item.path != path])
        repo.get_git_tree.side_effect = lambda sha: head if sha == "5" * 40 else other
    monkeypatch.setattr(task_files, "repository", lambda _: repo)
    with pytest.raises(ValueError, match="merged PR"):
        task_files.sync(configured)
    assert task_files.current(configured, "fake_report") == REVISION
    repo.get_contents.assert_not_called()


def test_repository_without_shared_code_needs_only_task_approval() -> None:
    repo = fake_repository("5" * 40, {})
    repo.get_git_tree.return_value.tree = repo.get_git_tree.return_value.tree[:1]
    changes = repo.get_commits.return_value
    repo.get_commits.side_effect = lambda sha, path: changes if path == "tasks" else []
    task_files._verify_task_code(repo, "5" * 40)


def test_one_invalid_task_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    broken = task("other_report")
    broken["task.json"] = b'{"name":"other_report"}'
    monkeypatch.setattr(task_files, "repository", lambda _: fake_repository(
        "4" * 40, {"fake_report": task("fake_report", "changed"), "other_report": broken}))
    with pytest.raises(ValidationError):
        task_files.sync(configured)
    assert task_files.current(configured, "fake_report") == REVISION
    assert not (configured.data_dir / "installed" / "other_report").exists()


async def test_installed_task_imports_the_practice_shared_modules(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    install_fake(tmp_path)
    folder = configured.data_dir / "installed" / "fake_report" / REVISION
    (folder / "shared").mkdir()
    (folder / "shared" / "fake_practice_constants.py").write_text("SYNTHETIC_TOTAL = 7\n")
    (folder / "source.txt").write_text(
        "from fake_practice_constants import SYNTHETIC_TOTAL\n\n"
        "async def run(services, inputs):\n"
        "    return {'summary': 'Synthetic', 'detail': {'total': SYNTHETIC_TOTAL},\n"
        "            'coverage': 'complete'}\n")
    loaded = task_files.load(configured, "fake_report", REVISION, {"numbers": []}, "staff")
    result = await scripts.execute(configured, loaded)
    assert result.detail == {"total": 7}


async def _due_now(configured: Any, schedule: schedules.Schedule, at: datetime) -> None:
    schedules.save(configured, schedule, "fake-staff")
    with schedules.open_schedules(configured) as scheduler:
        scheduler.get_job(schedule.id).modify(next_run_time=at)


async def test_a_long_task_does_not_stop_the_next_launch_running_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR 0009: a long run does not hold up others."""
    configured = settings(tmp_path)
    install_fake(tmp_path)
    install_fake(tmp_path, "other_report")
    started, release = asyncio.Event(), asyncio.Event()

    async def work(_settings: Any, script: scripts.Script, _run_id: str) -> scripts.Result:
        if script.inputs == {"numbers": [2]}:
            started.set()
            await release.wait()
        return scripts.Result(summary="fake", detail={}, coverage="complete")

    monkeypatch.setattr(scripts, "worker_run", work)
    at = datetime.now(UTC)
    await _due_now(configured, schedules.Schedule(name="fake_report", inputs={"numbers": [2]}),
                   at)
    long_run = asyncio.create_task(schedules.run_due(configured, at))
    try:
        await asyncio.wait_for(started.wait(), 5)
        await _due_now(configured, schedules.Schedule(name="other_report",
                                                      inputs={"numbers": [3]}), at)
        assert await asyncio.wait_for(schedules.run_due(configured, at), 10) == 0
        store = Storage(configured.database_path)
        try:
            outcomes = {run.task: run.outcome for run in store.recent_runs()}
        finally:
            store.close()
        assert outcomes["other_report"] is Outcome.SUCCEEDED
        assert outcomes["fake_report"] is Outcome.RUNNING
    finally:
        release.set()
        await long_run


async def test_a_task_still_running_is_not_started_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR 0009: a task never runs twice at once."""
    configured = settings(tmp_path)
    install_fake(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()
    runs = 0

    async def work(*_args: Any) -> scripts.Result:
        nonlocal runs
        runs += 1
        started.set()
        await release.wait()
        return scripts.Result(summary="fake", detail={}, coverage="complete")

    monkeypatch.setattr(scripts, "worker_run", work)
    schedule = schedules.Schedule(name="fake_report", inputs={"numbers": [2]})
    first = datetime.now(UTC)
    await _due_now(configured, schedule, first)
    long_run = asyncio.create_task(schedules.run_due(configured, first))
    try:
        await asyncio.wait_for(started.wait(), 5)
        second = first + timedelta(minutes=1)
        with schedules.open_schedules(configured) as scheduler:
            scheduler.get_job(schedule.id).modify(next_run_time=second)
        assert await asyncio.wait_for(schedules.run_due(configured, second), 10) == 1
        assert runs == 1
        store = Storage(configured.database_path)
        try:
            assert Outcome.MISSED in [run.outcome for run in store.recent_runs()]
        finally:
            store.close()
    finally:
        release.set()
        await long_run


async def test_a_launch_between_claiming_and_running_leaves_the_run_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run is claimed before it starts; a launch in that moment must not call it interrupted."""
    configured = settings(tmp_path)
    install_fake(tmp_path)
    at = datetime.now(UTC)
    await _due_now(configured, schedules.Schedule(name="fake_report", inputs={"numbers": [2]}),
                   at)
    claimed = schedules.run_claimed
    seen_in_between: list[Outcome] = []

    async def launch_in_between(*args: Any, **kwargs: Any) -> int:
        await schedules.run_due(configured, at)
        store = Storage(configured.database_path)
        try:
            seen_in_between.extend(run.outcome for run in store.recent_runs())
        finally:
            store.close()
        return await claimed(*args, **kwargs)

    monkeypatch.setattr(schedules, "run_claimed", launch_in_between)
    assert await schedules.run_due(configured, at) == 0
    assert seen_in_between == [Outcome.RUNNING]


async def test_two_schedules_of_one_task_due_together_both_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Staff may schedule one task twice with different inputs; both run, one after the other."""
    configured = settings(tmp_path)
    install_fake(tmp_path)
    ran: list[dict[str, Any]] = []
    running = 0

    async def work(_settings: Any, script: scripts.Script, _run_id: str) -> scripts.Result:
        nonlocal running
        running += 1
        assert running == 1, "one task ran twice at once"
        ran.append(script.inputs)
        await asyncio.sleep(0.05)
        running -= 1
        return scripts.Result(summary="fake", detail={}, coverage="complete")

    monkeypatch.setattr(scripts, "worker_run", work)
    at = datetime.now(UTC)
    for numbers in ([2], [3]):
        await _due_now(configured, schedules.Schedule(name="fake_report",
                                                      inputs={"numbers": numbers}), at)
    assert await schedules.run_due(configured, at) == 0
    assert sorted(inputs["numbers"][0] for inputs in ran) == [2, 3]


async def test_a_run_whose_bookkeeping_fails_does_not_strand_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every other run of the launch still finishes and is recorded, and the launch is checked."""
    configured = settings(tmp_path)
    install_fake(tmp_path)
    install_fake(tmp_path, "other_report")

    async def work(_settings: Any, script: scripts.Script, _run_id: str) -> scripts.Result:
        if script.inputs == {"numbers": [2]}:
            await asyncio.sleep(0.2)
            raise RuntimeError("fake failure")
        return scripts.Result(summary="fake", detail={}, coverage="complete")

    monkeypatch.setattr(scripts, "worker_run", work)
    recorded, run = scripts.recorded, Storage.run
    armed = False

    async def then_arm(*args: Any, **kwargs: Any) -> Any:
        nonlocal armed
        result = await recorded(*args, **kwargs)
        armed = True
        return result

    def failing_once(self: Storage, run_id: str) -> Any:
        nonlocal armed
        if armed:
            armed = False
            raise sqlite3.OperationalError("fake: database is locked")
        return run(self, run_id)

    monkeypatch.setattr(scripts, "recorded", then_arm)
    at = datetime.now(UTC)
    await _due_now(configured, schedules.Schedule(name="fake_report", inputs={"numbers": [2]}),
                   at)
    await _due_now(configured, schedules.Schedule(name="other_report", inputs={"numbers": [3]}),
                   at)
    monkeypatch.setattr(Storage, "run", failing_once)
    assert await schedules.run_due(configured, at) == 1
    monkeypatch.setattr(Storage, "run", run)
    await asyncio.sleep(0.3)
    store = Storage(configured.database_path)
    try:
        assert Outcome.RUNNING not in [run.outcome for run in store.recent_runs()]
    finally:
        store.close()
    assert schedules.launcher_checked(configured) is not None


async def test_a_launch_that_cannot_claim_says_so(tmp_path: Path) -> None:
    """A launch held off the claiming lock fails with a record, never silently."""
    configured = settings(tmp_path)
    configured.data_dir.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(str(configured.data_dir / "launcher.lock"), timeout=0):
        assert await schedules.run_due(configured, datetime.now(UTC), claim_wait=0.1) == 1
    audit = configured.data_dir / "audits" / "launcher-failed.jsonl"
    assert "claiming" in audit.read_text(encoding="utf-8")
