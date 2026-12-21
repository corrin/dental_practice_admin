"""Run records, and the pages staff read them on."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from dental_practice_admin import schedules, scripts
from dental_practice_admin.app import create_app
from dental_practice_admin.storage import Coverage, Outcome, Storage
from tests.settings import fake_settings


@pytest.fixture
def store(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "runs.db")


def test_a_started_run_is_not_yet_trustworthy(store: Storage) -> None:
    """An unfinished run must never read as a result.

    A crashed task leaves its row RUNNING; if that counted as trustworthy the page would
    present an empty summary as a completed day.
    """
    run_id = store.start_run("daily_diary", "windows:test", "fake")
    run = store.run(run_id)
    assert run is not None
    assert run.outcome is Outcome.RUNNING
    assert run.finished_at is None
    assert not run.is_trustworthy


def test_partial_coverage_is_never_trustworthy(store: Storage) -> None:
    """Success with partial coverage is still not a full picture.

    Treating outcome alone as the signal is the mistake: the task succeeded, so a check of
    `outcome == succeeded` would pass while the report covered half the diary.
    """
    run_id = store.start_run("daily_diary", "windows:test", "fake")
    store.finish_run(run_id, Outcome.SUCCEEDED, Coverage.PARTIAL, "8 of ? booked")
    run = store.run(run_id)
    assert run is not None
    assert run.outcome is Outcome.SUCCEEDED
    assert not run.is_trustworthy


def test_detail_round_trips(store: Storage) -> None:
    """The stored report must come back as the same structure the page renders."""
    run_id = store.start_run("daily_diary", "windows:test", "fake")
    store.finish_run(
        run_id,
        Outcome.SUCCEEDED,
        Coverage.COMPLETE,
        "ok",
        detail={"byStatus": {"scheduled": 2}, "byPractitioner": []},
    )
    run = store.run(run_id)
    assert run is not None
    assert run.detail == {"byStatus": {"scheduled": 2}, "byPractitioner": []}


def test_runs_are_listed_newest_first(store: Storage) -> None:
    """Oldest-first would bury today's run below months of history."""
    first = store.start_run("daily_diary", "a", "fake")
    store.finish_run(first, Outcome.SUCCEEDED, Coverage.COMPLETE, "first")
    second = store.start_run("daily_diary", "b", "fake")
    store.finish_run(second, Outcome.SUCCEEDED, Coverage.COMPLETE, "second")
    assert next(run.run_id for run in store.recent_runs()) == second


def test_sign_ins_are_recorded_newest_first(store: Storage) -> None:
    """Who signed in, and when.

    Caddy's access log has addresses, not people. If this record were dropped, "which staff member
    opened this, and when" would be unanswerable after the fact.
    """
    store.record_sign_in("nurse@practice.nz", "203.0.113.7")
    store.record_sign_in("reception@practice.nz", None)
    recorded = store.recent_sign_ins()
    assert [email for _at, email, _ip in recorded] == [
        "reception@practice.nz",
        "nurse@practice.nz",
    ]
    assert recorded[1][2] == "203.0.113.7"


@dataclass
class Pages:
    """A test client and a separate handle for seeding rows it should then display."""

    client: TestClient
    store: Storage


@pytest.fixture
def pages(tmp_path: Path) -> Iterator[Pages]:
    """The application with its settings pointed at a temporary directory.

    Only the settings are overridden. The real `storage` dependency then opens its own
    connection per request, on the thread that serves it, which is what production does -- a
    shared connection handed in here would pass tests that production cannot run.
    """
    configured = fake_settings(tmp_path)
    app = create_app(configured)
    seeding = Storage(configured.database_path)
    with TestClient(app) as client:
        yield Pages(client=client, store=seeding)
    seeding.close()


def test_the_fake_is_announced_on_every_page(pages: Pages) -> None:
    """A page built from fake data must say so.

    Without the banner a development screenshot is indistinguishable from a real report, and
    ARCHITECTURE.md requires a fake run to be unmistakable.
    """
    body = pages.client.get("/").text
    assert 'data-automation-id="fake-banner"' in body


def test_interface_warning_is_visible_on_staff_pages(pages: Pages) -> None:
    pages.store.interface_warning("searchPatients", "fake-release", "response_schema")
    run_id = pages.store.start_run("daily_diary", "fake-user", "fake")
    for path in ("/", "/chat", f"/runs/{run_id}"):
        response = pages.client.get(path)
        assert response.status_code == 200
        assert 'data-automation-id="principle-interface-warning"' in response.text
        assert "searchPatients" in response.text


def test_compatible_pages_have_no_interface_warning(pages: Pages) -> None:
    assert 'data-automation-id="principle-interface-warning"' not in pages.client.get("/").text


def test_home_is_the_report_picker_with_schedules_tucked_away(pages: Pages) -> None:
    """Staff land on the reports; approval and schedules are one click away, closed."""
    body = pages.client.get("/").text
    assert "<h1 class=\"fs-2 mb-2\">Reports</h1>" in body
    [section] = re.findall(r"<details[^>]*approval-and-automatic-runs[^>]*>", body)
    assert "open" not in section.split("approval-and-automatic-runs")[1]
    assert 'href="/history"' in body


def test_frequent_runs_do_not_hide_other_scripts(pages: Pages) -> None:
    store = pages.store
    weekly = [store.start_run(f"weekly_{n}", "fake-user", "fake") for n in range(6)]
    frequent = [store.start_run("phone_standardiser", "fake-user", "fake") for _ in range(60)]
    store.finish_run(frequent[-1], Outcome.FAILED, Coverage.PARTIAL, "Latest attempt failed")
    draft = store.start_run("draft:private", "fake-user", "fake")
    response = pages.client.get("/tasks/manage")
    assert response.status_code == 200
    for run_id in [*weekly, frequent[-1]]:
        assert f'href="/runs/{run_id}"' in response.text
    for run_id in [*frequent[:-1], draft]:
        assert f'href="/runs/{run_id}"' not in response.text
    assert "Latest attempt failed" in response.text
    assert "Needs attention" in response.text
    assert store.run(frequent[0]) is not None


def test_a_partial_run_is_flagged_on_its_page(pages: Pages) -> None:
    """The warning must be on the page, not only in the summary string.

    A reader who skips the one-line summary and reads the practitioner table would
    otherwise take a partial day for a complete one.
    """
    store = pages.store
    run_id = store.start_run("daily_diary", "windows:test", "fake")
    store.finish_run(
        run_id,
        Outcome.SUCCEEDED,
        Coverage.PARTIAL,
        "2026-09-28: 6 attending of 8 booked (PARTIAL: one practitioner unnamed)",
        detail={"coverageNote": "one practitioner unnamed", "byStatus": {}, "byPractitioner": []},
    )
    body = pages.client.get(f"/runs/{run_id}").text
    assert 'data-automation-id="not-complete-warning"' in body
    assert "one practitioner unnamed" in body


def test_a_complete_run_carries_no_warning(pages: Pages) -> None:
    """The warning must be absent when it does not apply, or it stops meaning anything."""
    store = pages.store
    run_id = store.start_run("daily_diary", "windows:test", "fake")
    store.finish_run(
        run_id,
        Outcome.SUCCEEDED,
        Coverage.COMPLETE,
        "2026-09-28: 6 attending of 8 booked",
        detail={"byStatus": {"scheduled": 8}, "byPractitioner": []},
    )
    body = pages.client.get(f"/runs/{run_id}").text
    assert 'data-automation-id="not-complete-warning"' not in body


def test_an_unknown_run_is_a_404(pages: Pages) -> None:
    """A mistyped run id must not render an empty report as a real one."""
    assert pages.client.get("/runs/deadbeef").status_code == 404


def test_health_reports_which_principle_it_is_talking_to(pages: Pages) -> None:
    """The environment must be in the payload.

    scripts/verify.ps1 reads this; a health endpoint reporting only "ok" would call a service
    healthy while it was pointed at the wrong Principle.
    """
    payload = pages.client.get("/health").json()
    assert payload["status"] == "ok"
    assert payload["principle"] == "fake"


ATTENTION = 'data-automation-id="staff-attention"'
FOR_STAFF = [{"patient": "Fake Dummy", "field": "phone", "value": "ring mum",
              "problem": "not a number", "href": "https://principle.invalid/patients/fake"}]


def _launcher_checked(pages: Pages, ago: timedelta) -> None:
    """A launcher that checked schedules, and brought tasks up to date, `ago`."""
    configured = pages.client.app.state.settings  # type: ignore[attr-defined]
    when = (datetime.now(UTC) - ago).timestamp()
    for name in ("launcher", "task-sync"):
        heartbeat = configured.data_dir / "audits" / f"{name}.jsonl"
        heartbeat.parent.mkdir(parents=True, exist_ok=True)
        heartbeat.write_text("{}\n", encoding="utf-8")
        os.utime(heartbeat, (when, when))


def _ran(pages: Pages, outcome: str, coverage: str, detail: dict[str, object],
         initiator: str = "scheduler") -> str:
    run_id = pages.store.start_run("fake_report", initiator, "fake")
    if outcome != "running":
        pages.store.finish_run(run_id, Outcome(outcome), Coverage(coverage), "Synthetic",
                               detail)
    return run_id


def test_a_list_for_staff_is_announced_and_shown(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete", {"for_staff": FOR_STAFF})
    body = pages.client.get("/chat").text
    assert ATTENTION in body
    assert f'href="/runs/{run_id}"' in body
    run = pages.client.get(f"/runs/{run_id}").text
    assert 'data-automation-id="for-staff"' in run
    assert "ring mum" in run
    assert 'href="https://principle.invalid/patients/fake"' in run


def _tables(page: str) -> tuple[str, str]:
    """The run page's open table and its collapsed handled section, as HTML."""
    page = page.split('data-automation-id="technical-details"', 1)[0]
    handled = page.split('data-automation-id="handled-rows"', 1)
    return handled[0], handled[1] if len(handled) == 2 else ""


def test_handled_rows_are_collapsed_below_the_rows_still_open(pages: Pages) -> None:
    rows = [{"patient": "Fake Open", "id": "fake-open"},
            {"patient": "Fake Done", "id": "fake-done"}]
    run_id = _ran(pages, "succeeded", "complete", {"for_staff": rows})
    pages.store.mark_handled("fake_report", "fake-done", "fake-staff")
    open_rows, handled = _tables(pages.client.get(f"/runs/{run_id}").text)
    assert "Fake Open" in open_rows and "Fake Done" not in open_rows
    assert "1 handled" in handled and "Fake Done" in handled and "Fake Open" not in handled
    assert 'data-unhandle="fake-done"' in handled


def test_a_run_with_every_row_handled_says_nothing_is_left(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete",
                  {"for_staff": [{"patient": "Fake Done", "id": "fake-done"}]})
    pages.store.mark_handled("fake_report", "fake-done", "fake-staff")
    open_rows, handled = _tables(pages.client.get(f"/runs/{run_id}").text)
    assert "Nothing for staff to fix" in open_rows
    assert 'data-automation-id="for-staff"' not in open_rows
    assert "Fake Done" in handled


def test_a_row_without_an_id_always_stays_open(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete", {"for_staff": [{"patient": "Every patient"}]})
    open_rows, handled = _tables(pages.client.get(f"/runs/{run_id}").text)
    assert "Every patient" in open_rows and handled == ""


def test_an_undone_row_returns_to_the_open_rows(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete",
                  {"for_staff": [{"patient": "Fake Done", "id": "fake-done"}]})
    pages.store.mark_handled("fake_report", "fake-done", "fake-staff")
    pages.store.unmark_handled("fake_report", "fake-done")
    open_rows, handled = _tables(pages.client.get(f"/runs/{run_id}").text)
    assert "Fake Done" in open_rows and handled == ""


def test_stopped_automatic_runs_are_announced(pages: Pages) -> None:
    assert ATTENTION not in pages.client.get("/").text
    _ran(pages, "succeeded", "complete", {})
    assert ATTENTION in pages.client.get("/").text
    _launcher_checked(pages, timedelta(minutes=1))
    assert ATTENTION not in pages.client.get("/").text
    _launcher_checked(pages, timedelta(hours=1))
    assert ATTENTION in pages.client.get("/").text


def test_a_launcher_busy_with_a_long_run_is_not_called_stopped(pages: Pages) -> None:
    _launcher_checked(pages, timedelta(minutes=40))
    run_id = _ran(pages, "running", "partial", {})
    started = (datetime.now(UTC) - timedelta(minutes=32)).isoformat()
    pages.store.db.execute("UPDATE task_runs SET started_at=? WHERE run_id=?", (started, run_id))
    assert ATTENTION not in pages.client.get("/").text


def test_an_incomplete_last_run_is_announced(pages: Pages) -> None:
    run_id = _ran(pages, "uncertain", "partial", {})
    body = pages.client.get("/").text
    assert ATTENTION in body
    assert f'href="/runs/{run_id}"' in body


def test_a_healthy_or_running_task_is_not_announced(pages: Pages) -> None:
    _launcher_checked(pages, timedelta(minutes=1))
    _ran(pages, "succeeded", "complete", {"for_staff": []})
    assert ATTENTION not in pages.client.get("/").text
    _ran(pages, "running", "partial", {})
    assert ATTENTION not in pages.client.get("/").text


def test_a_run_started_by_a_person_is_not_announced(pages: Pages) -> None:
    _ran(pages, "uncertain", "partial", {"for_staff": FOR_STAFF}, initiator="fake-staff")
    assert ATTENTION not in pages.client.get("/").text


def test_a_person_re_running_a_scheduled_task_replaces_its_result(pages: Pages) -> None:
    _launcher_checked(pages, timedelta(minutes=1))
    _ran(pages, "uncertain", "partial", {})
    _ran(pages, "succeeded", "complete", {"for_staff": FOR_STAFF}, initiator="fake-staff")
    assert ATTENTION in pages.client.get("/").text
    _ran(pages, "succeeded", "complete", {}, initiator="fake-staff")
    assert ATTENTION not in pages.client.get("/").text


def test_the_tasks_page_shows_the_banner(pages: Pages) -> None:
    _launcher_checked(pages, timedelta(minutes=1))
    _ran(pages, "succeeded", "complete", {"for_staff": FOR_STAFF})
    assert ATTENTION in pages.client.get("/tasks/manage").text


@pytest.mark.parametrize("for_staff", [3, [{"patient": 3}], [{"href": "javascript:alert(1)"}],
                                       [{"patient": "Fake A"}, {"problem": "Fake"}]])
def test_a_malformed_list_for_staff_is_refused_when_a_task_returns(for_staff: object) -> None:
    with pytest.raises(ValidationError):
        scripts.Result.model_validate({"summary": "Synthetic", "coverage": "complete",
                                       "detail": {"for_staff": for_staff}})


def test_a_result_reads_plainly_with_technical_details_closed(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete", {"appointments": 3}, initiator="fake-staff")
    body = pages.client.get(f"/runs/{run_id}").text
    plain, technical = body.split('data-automation-id="technical-details"')
    assert '<h1 data-automation-id="run-title">Fake report</h1>' in plain
    assert "Synthetic" in plain
    assert run_id not in plain and "appointments" not in plain
    assert run_id in technical and "appointments" in technical
    assert re.search(r"<details[^>]*technical-details\"\s*>", body)


TEXTS = [{"patient": "Fake Dummy", "problem": "Text not sent", "id": "message-a"},
         {"patient": "Fake Other", "problem": "Text not sent", "id": "message-b"},
         {"patient": "Every patient", "problem": "Texts aren't going out", "id": ""}]


def test_text_check_only_counts_messages_still_needing_attention(pages: Pages) -> None:
    store = pages.store
    store.mark_handled("text_check", "message-a", "fake-staff")
    run_id = store.start_run("text_check", "scheduler", "fake")
    store.finish_run(run_id, Outcome.SUCCEEDED, Coverage.COMPLETE, "1 text not sent.",
                     {"phone": "OK", "for_staff": TEXTS[:1]})
    for url in ["/", "/history", f"/runs/{run_id}"]:
        page = pages.client.get(url).text
        assert "No failed texts need follow-up" in page
        assert "1 text not sent" not in page
    assert "1 handled" in page
    assert "Text check" not in pages.client.get("/banners").text
    store.unmark_handled("text_check", "message-a")
    assert "1 text needs follow-up" in pages.client.get("/").text


def test_phone_outage_is_separate_from_failed_messages(pages: Pages) -> None:
    store = pages.store
    store.mark_handled("text_check", "message-a", "fake-staff")
    run_id = store.start_run("text_check", "scheduler", "fake")
    store.finish_run(run_id, Outcome.SUCCEEDED, Coverage.COMPLETE, "2 texts not sent.",
                     {"phone": "No ping", "for_staff": TEXTS})
    for url in ["/", "/banners", "/history", f"/runs/{run_id}"]:
        body = pages.client.get(url).text
        assert "Check the practice phone" in body and "Wi-Fi" in body
        assert "1 text needs follow-up" in body
        assert "Fake Dummy" not in pages.client.get("/banners").text
    recovered = store.start_run("text_check", "scheduler", "fake")
    store.finish_run(recovered, Outcome.SUCCEEDED, Coverage.COMPLETE, "OK",
                     {"phone": "OK", "for_staff": TEXTS[:1]})
    assert "Check the practice phone" not in pages.client.get("/banners").text


def test_a_row_staff_have_handled_stops_counting_and_says_who_handled_it(pages: Pages) -> None:
    _launcher_checked(pages, timedelta(minutes=1))
    run_id = _ran(pages, "succeeded", "complete", {"for_staff": TEXTS})
    assert "Fake report: 3 for staff to fix" in pages.client.get("/").text
    page = pages.client.get(f"/runs/{run_id}").text
    # Rows the task gave an id can be marked handled; one without an id stays until it clears.
    assert page.count("data-handle=") == 2

    response = pages.client.post(f"/runs/{run_id}/handled", json={"item": "message-a"})

    assert response.status_code == 200
    assert "Fake report: 2 for staff to fix" in pages.client.get("/").text
    page = pages.client.get(f"/runs/{run_id}").text
    assert 'data-automation-id="handled"' in page and "Handled by" in page
    # The next run still lists the text; it stays handled because the task's id is the same.
    later = _ran(pages, "succeeded", "complete", {"for_staff": TEXTS})
    assert "Fake report: 2 for staff to fix" in pages.client.get("/").text
    assert "Handled by" in pages.client.get(f"/runs/{later}").text
    # A mis-click is undone the same way.
    pages.client.post(f"/runs/{later}/unhandled", json={"item": "message-a"})
    assert "Fake report: 3 for staff to fix" in pages.client.get("/").text


def test_only_a_row_the_run_listed_can_be_marked_handled(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete", {"for_staff": TEXTS})
    assert pages.client.post(f"/runs/{run_id}/handled",
                             json={"item": "message-z"}).status_code == 404
    assert pages.client.post(f"/runs/{run_id}/handled", json={"item": ""}).status_code == 422
    assert pages.store.handled("fake_report") == {}


def test_a_run_whose_rows_are_all_handled_reports_healthy(pages: Pages) -> None:
    run_id = _ran(pages, "succeeded", "complete", {"for_staff": TEXTS[:2]})
    run = pages.store.run(run_id)
    assert not schedules.healthy(pages.store, run)
    for item in ("message-a", "message-b"):
        pages.store.mark_handled("fake_report", item, "fake-staff")
    assert schedules.healthy(pages.store, run)


def test_text_check_displays_recorded_times_in_new_zealand(pages: Pages) -> None:
    run = pages.store.start_run("text_check", "scheduler", "fake")
    stamp = "2026-12-20T23:03:06+00:00"
    rows = [{"id": "", "failed": "", "observed_at": stamp},
            {"id": "fake", "failed": "2026-12-20T22:59:00+00:00", "observed_at": ""}]
    pages.store.finish_run(run, Outcome.SUCCEEDED, Coverage.COMPLETE, "Checked", {
        "phone": "Connected", "observed_at": stamp, "last_ping_at": "2026-12-20T23:00:00Z",
        "last_incoming_at": None, "for_staff": rows})
    for _ in range(2):
        body = pages.client.get(f"/runs/{run}").text.split("<pre>")[0]
        assert "21 Dec 2026, 12:00:00 NZDT" in body and "Last incoming text unknown" in body
        assert "21 Dec 2026, 11:59:00 NZDT" in body
        assert body.count("21 Dec 2026, 12:03:06 NZDT") == 2
