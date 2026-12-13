"""Staff fetch deposits from the bank and match one by hand, in the browser."""
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from dental_practice_admin import akahu
from dental_practice_admin.reconcile import short_day
from dental_practice_admin.storage import Storage
from tests.settings import fake_settings
from tests.test_card_settlements import load_cards

pytestmark = pytest.mark.e2e


@pytest.fixture
def card_replay(spine: dict[str, str]) -> Iterator[str]:
    store = Storage(fake_settings(Path(spine["ADMIN_DATA_ROOT"])).database_path)
    snapshot = sqlite3.connect(":memory:")
    store.db.backup(snapshot)
    try:
        load_cards(store)
        yield spine["APP_URL"] + "/reconcile"
    finally:
        snapshot.backup(store.db)
        snapshot.close()
        store.close()


def test_staff_confirm_smartpay_and_investigate_paymark(page: Page, card_replay: str) -> None:
    page.goto(card_replay)
    rows = page.get_by_test_id("deposit-row")
    exact = rows.filter(has_text="$1,874.25")
    exact.get_by_text("See the 8 payments").click()
    expect(exact.get_by_role("listitem")).to_have_count(8)
    exact.get_by_role("button", name="OK").click()
    expect(exact).to_have_count(0)
    page.get_by_role("link", name="Reconciled").click()
    expect(exact.get_by_text("Sum", exact=True)).to_be_visible()
    recorded = f"Recorded {short_day('2026-12-09')}"
    expect(exact.get_by_role("listitem").filter(has_text=recorded)).to_have_count(8)
    exact.get_by_role("button", name="Unreconcile").click()
    expect(exact).to_have_count(0)
    page.get_by_role("link", name="Reconcile (").click()
    expect(exact.get_by_text("See the 8 payments")).to_be_visible()
    short = rows.filter(has_text="$1,876.25")
    expect(short).to_contain_text("$26.25 of")
    expect(short).to_contain_text("takings isn't in Principle.")
    expect(short.get_by_role("button", name="Done")).to_be_visible()
    expect(short.get_by_role("button", name="OK")).to_have_count(0)
    short.get_by_role("link", name="Find & Match").click()
    expect(page.locator("[data-payment]:checked")).to_have_count(3)
    expect(page.get_by_test_id("running-total")).to_contain_text("$26.25 still to find")
    expect(page.get_by_test_id("match-ok")).to_be_disabled()
    expect(page.get_by_test_id("payment-list")).not_to_contain_text("Shift4")
    page.locator("[data-payment]:checked").first.uncheck()
    expect(page.locator("[data-payment]:checked")).to_have_count(2)


def test_staff_match_a_transfer_to_the_payment_already_in_principle(
    page: Page, spine: dict[str, str],
) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(spine["APP_URL"] + "/")
    page.get_by_test_id("staff-nav").get_by_role("link", name="Bank reconciliation").click()
    page.get_by_test_id("fetch-now").click()
    rows = page.get_by_test_id("deposit-row")
    expect(rows).to_have_count(2, timeout=60000)
    expect(page.get_by_test_id("fetch-problems")).to_have_count(0)

    rows.filter(has_text="FAKE PAYER SMITH").get_by_role("link", name="Find & Match").click()
    ok = page.get_by_test_id("match-ok")
    expect(ok).to_be_disabled()
    page.get_by_role("button", name="Same date and amount").click()
    expect(page.get_by_label("Recorded date")).to_have_value(
        page.get_by_test_id("deposit").locator("td").first.inner_text())
    expect(page.get_by_label("Payment amount")).to_have_value("185.00")
    page.get_by_role("link", name="Clear filters").click()
    page.get_by_role("checkbox", name="Match Lily Fake").check()
    expect(ok).to_be_enabled()
    ok.click()

    expect(rows).to_have_count(1)
    page.get_by_role("link", name="Reconciled").click()
    expect(rows.filter(has_text="Automatic")).to_have_count(1)
    expect(rows.filter(has_text="FAKE PAYER SMITH")).to_contain_text("Lily Fake")
    assert not errors


def test_staff_review_and_confirm_a_southern_cross_sum(
    page: Page, spine: dict[str, str],
) -> None:
    store = Storage(fake_settings(Path(spine["ADMIN_DATA_ROOT"])).database_path)
    now = datetime.now(UTC)
    today = now.astimezone(akahu.NZ).date()
    store.record_deposits([akahu.Deposit("fake-sum", today.isoformat(), 53875,
                           "Direct Credit SouthernCros TEST-SUM SOUTHERN CROSS",
                           "SouthernCros", None, "TEST-SUM")], now.isoformat())
    for key, amount in (("one", 190), ("two", 135), ("three", 78.75), ("four", 135)):
        payment = {"id": key, "invoiceId": key, "patientId": key, "amount": amount,
                   "createdAt": (today - timedelta(days=1)).isoformat() + "T12:00:00+12:00",
                   "extendedData": {"transactionType": {"name": "Southern Cross"}}}
        store.update_cache("payment", [(f"{key}:{key}", key, payment)], [], now.isoformat())
        store.update_cache("patient", [(key, key, {"name": f"Fake {key}"})], [], None)
    store.record_fetch([])
    store.close()

    page.goto(spine["APP_URL"] + "/reconcile")
    row = page.get_by_test_id("deposit-row").filter(has_text="TEST-SUM")
    row.get_by_text("See the 4 payments").click()
    expect(row.get_by_text("$135.00")).to_have_count(2)
    expect(row.get_by_text("Fake three")).to_be_visible()
    row.get_by_role("button", name="OK").click()
    expect(row).to_have_count(0)
    page.get_by_role("link", name="Reconciled").click()
    expect(row.get_by_role("listitem")).to_have_count(4)
    expect(row.get_by_text("Sum", exact=True)).to_be_visible()
    prior = short_day((today - timedelta(days=1)).isoformat())
    expect(row.get_by_role("listitem").filter(has_text=f"Recorded {prior}")).to_have_count(4)
