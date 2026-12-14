"""A page reception leaves open shows a problem that arose after it was loaded."""
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from dental_practice_admin.schedules import POLL_SECONDS
from dental_practice_admin.storage import Coverage, Outcome, Storage
from tests.test_automation import settings

pytestmark = pytest.mark.e2e

# Milliseconds of page time in which an open page has fetched its banners once.
AFTER_ONE_CHECK = (POLL_SECONDS + 1) * 1000


def test_phone_warning_appears_and_clears_without_a_reload(
    page: Page, spine: dict[str, str],
) -> None:
    page.clock.install()
    page.goto(f"{spine['APP_URL']}/history")
    store = Storage(settings(Path(spine["ADMIN_DATA_ROOT"])).database_path)
    ids = []
    try:
        warning = page.get_by_test_id("phone-warning")
        for down in (True, False):
            run_id = store.start_run("text_check", "scheduler", "fake")
            ids.append(run_id)
            rows = [{"id": "", "problem": "No ping"}] if down else []
            store.finish_run(run_id, Outcome.SUCCEEDED, Coverage.COMPLETE, "Check",
                             {"phone": "Synthetic", "for_staff": rows})
            page.clock.fast_forward(61_000)
            if down:
                expect(warning).to_contain_text("Check the practice phone")
                expect(warning.get_by_role("link")).to_have_attribute("href", f"/runs/{run_id}")
                other = page.get_by_test_id("staff-attention")
                expect(other.locator(f'a[href="/runs/{run_id}"]')).to_have_count(0)
            else:
                expect(warning).to_have_count(0)
    finally:
        for run_id in ids:
            store.db.execute("DELETE FROM task_runs WHERE run_id=?", (run_id,))
        store.close()


def test_a_page_left_open_shows_a_new_problem_within_one_launcher_check_without_reloading(
    page: Page, spine: dict[str, str],
) -> None:
    page.clock.install()
    page.goto(f"{spine['APP_URL']}/history")
    expect(page.get_by_test_id("staff-attention")).to_have_count(0)
    page.evaluate("window.leftOpen = true")

    store = Storage(settings(Path(spine["ADMIN_DATA_ROOT"])).database_path)
    run_id = store.start_run("text_check", "scheduler", "fake")
    try:
        store.finish_run(run_id, Outcome.SUCCEEDED, Coverage.COMPLETE, "1 text did not go",
                         {"for_staff": [{"patient": "Fake Patient", "failed": "today"}]})
        page.clock.fast_forward(AFTER_ONE_CHECK)
        expect(page.get_by_test_id("staff-attention")).to_contain_text(
            "Text check: 1 for staff to fix")
        expect(page.locator(f'#staff-banners a[href="/runs/{run_id}"]')).to_have_count(1)
        assert page.evaluate("window.leftOpen") is True
    finally:
        store.db.execute("DELETE FROM task_runs WHERE run_id=?", (run_id,))
        store.close()


def test_an_answer_without_banners_counts_as_lost_touch_and_later_checks_still_run(
    page: Page, spine: dict[str, str],
) -> None:
    page.clock.install()
    page.goto(f"{spine['APP_URL']}/history")
    page.route("**/banners", lambda route: route.fulfill(status=200, body="<p>proxy page</p>"))
    page.clock.fast_forward(AFTER_ONE_CHECK)
    expect(page.get_by_test_id("banners-stale")).to_be_visible()
    page.unroute("**/banners")
    page.clock.fast_forward(AFTER_ONE_CHECK)
    expect(page.get_by_test_id("banners-stale")).to_have_count(0)


def test_a_page_left_open_past_its_sign_in_tells_staff_to_sign_in_again(
    page: Page, spine: dict[str, str],
) -> None:
    page.clock.install()
    page.goto(f"{spine['APP_URL']}/history")
    page.route("**/banners", lambda route: route.fulfill(
        status=401, content_type="application/json",
        body='{"detail": "Sign in with an approved Google account."}'))
    page.clock.fast_forward(AFTER_ONE_CHECK)
    expect(page.get_by_test_id("banners-signed-out")).to_contain_text(
        "signed out, so warnings are not showing")
    expect(page.get_by_test_id("banners-stale")).to_have_count(0)


def test_an_unchanged_banner_is_left_as_it_is(page: Page, spine: dict[str, str]) -> None:
    """An open "Technical details" stays open: nothing inside an unchanged banner is replaced."""
    page.clock.install()
    page.goto(f"{spine['APP_URL']}/history")
    page.evaluate("document.getElementById('staff-banners')"
                  ".insertAdjacentHTML('beforeend', '<span data-left=\"yes\"></span>')")
    page.clock.fast_forward(AFTER_ONE_CHECK)
    page.clock.fast_forward(AFTER_ONE_CHECK)
    expect(page.locator("#staff-banners [data-left=yes]")).to_have_count(1)


def test_a_page_that_cannot_reach_the_app_says_so_until_it_can_again(
    page: Page, spine: dict[str, str],
) -> None:
    page.clock.install()
    page.goto(f"{spine['APP_URL']}/history")
    page.route("**/banners", lambda route: route.abort())
    page.clock.fast_forward(AFTER_ONE_CHECK)
    expect(page.get_by_test_id("banners-stale")).to_be_visible()
    page.unroute("**/banners")
    page.clock.fast_forward(AFTER_ONE_CHECK)
    expect(page.get_by_test_id("banners-stale")).to_have_count(0)


def test_staff_mark_a_listed_row_handled_and_the_banner_counts_one_fewer(
    page: Page, spine: dict[str, str],
) -> None:
    store = Storage(settings(Path(spine["ADMIN_DATA_ROOT"])).database_path)
    run_id = store.start_run("text_check", "scheduler", "fake")
    try:
        store.finish_run(run_id, Outcome.SUCCEEDED, Coverage.COMPLETE, "2 texts did not go",
                         {"for_staff": [{"patient": "Fake Patient", "id": "fake-message-a"},
                                        {"patient": "Fake Other", "id": "fake-message-b"}]})
        page.goto(f"{spine['APP_URL']}/runs/{run_id}")
        expect(page.get_by_test_id("staff-attention")).to_contain_text("2 for staff to fix")
        page.locator('[data-handle="fake-message-a"]').click()
        expect(page.get_by_test_id("staff-attention")).to_contain_text("1 for staff to fix")
        expect(page.get_by_test_id("for-staff")).not_to_contain_text("Fake Patient")
        expect(page.get_by_test_id("handled")).not_to_be_visible()
        page.get_by_test_id("handled-rows").locator("summary").click()
        expect(page.get_by_test_id("handled")).to_contain_text("Handled by")
        page.locator('[data-unhandle="fake-message-a"]').click()
        expect(page.get_by_test_id("for-staff")).to_contain_text("Fake Patient")
        expect(page.get_by_test_id("staff-attention")).to_contain_text("2 for staff to fix")
    finally:
        store.db.execute("DELETE FROM task_runs WHERE run_id=?", (run_id,))
        store.db.execute("DELETE FROM handled_items WHERE task='text_check' AND item LIKE"
                         " 'fake-message-%'")
        store.close()
