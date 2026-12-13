"""Bank reconciliation: deposits from Akahu, matched by hand against Principle."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dental_practice_admin import akahu, reconcile
from dental_practice_admin.app import create_app
from dental_practice_admin.config import ConfigurationError, Settings
from dental_practice_admin.reconcile import short_day
from dental_practice_admin.storage import MatchRefusedError, MatchRow, Storage
from tests.fake.store import canonical
from tests.fake_akahu import (
    FAKE_AKAHU_ENV,
    FAKE_AKAHU_SETTINGS,
    FakeAkahu,
    transaction,
    transport,
)
from tests.fake_akahu import transport as akahu_transport
from tests.servers import FakePrincipleServer
from tests.settings import fake_environment, fake_settings


@pytest.fixture
def bank_settings(tmp_path: Path) -> Settings:
    return fake_settings(tmp_path)


async def test_statement_has_every_deposit_and_no_payments_out(bank_settings: Settings) -> None:
    bank = FakeAkahu()
    found = await akahu.statement(bank_settings, date.today() - timedelta(days=14),
                                  transport(bank))
    assert [d.akahu_id for d in found.deposits] == [
        "trans_fake_transfer", "trans_fake_card", "trans_fake_cheque"]
    transfer = found.deposits[0]
    assert transfer.date == (date.today() - timedelta(days=3)).isoformat()
    assert transfer.amount_cents == 18500
    assert (transfer.particulars, transfer.code, transfer.reference) == ("SMITH", None, "LILY")
    assert found.refreshed == bank.refreshed


async def test_statement_starts_at_the_day_asked_for(bank_settings: Settings) -> None:
    bank = FakeAkahu([transaction("old", 15, 10.0, "OLD"),
                      transaction("first", 14, 10.0, "FIRST"), transaction("new", 2, 20.0, "NEW")])
    found = await akahu.statement(bank_settings, date.today() - timedelta(days=14),
                                  transport(bank))
    assert [d.akahu_id for d in found.deposits] == ["first", "new"]


async def test_more_than_one_active_account_is_refused(bank_settings: Settings) -> None:
    bank = FakeAkahu()
    bank.accounts.append({**bank.accounts[0], "_id": "acc_fake_other"})
    with pytest.raises(akahu.AkahuError):
        await akahu.statement(bank_settings, date.today(), transport(bank))


async def test_refused_credentials_raise(bank_settings: Settings) -> None:
    wrong = bank_settings.model_copy(update={"akahu_user_token": SecretStr("revoked")})
    with pytest.raises(httpx.HTTPStatusError):
        await akahu.statement(wrong, date.today(), transport())


def test_the_bank_settings_use_akahus_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    for name, value in (fake_environment(tmp_path) | FAKE_AKAHU_ENV).items():
        monkeypatch.setenv(name, value)
    assert Settings().model_dump(include=set(FAKE_AKAHU_SETTINGS)) == FAKE_AKAHU_SETTINGS


@pytest.mark.parametrize("missing", sorted(FAKE_AKAHU_SETTINGS))
def test_the_application_refuses_to_start_without_the_bank(
    missing: str, tmp_path: Path,
) -> None:
    configured = fake_settings(tmp_path, **{missing: SecretStr("")})
    with pytest.raises(ConfigurationError):
        configured.require_web_configured()


def _deposit(ident: str, cents: int) -> akahu.Deposit:
    return akahu.Deposit(akahu_id=ident, date="2026-10-01", amount_cents=cents,
                         description="FAKE PAYER", particulars=None, code=None, reference=None)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Storage]:
    opened = Storage(tmp_path / "bank.db")
    opened.record_deposits([_deposit("dep-1", 18500), _deposit("dep-2", 3000)], "2026-10-01")
    yield opened
    opened.close()


def _payment(cents: int, ident: str = "pay-1", invoice: str = "inv-1") -> MatchRow:
    return MatchRow(patient_id="pat-1", invoice_id=invoice, amount_cents=cents,
                    principle_transaction_id=ident)


def test_fetching_again_neither_duplicates_nor_reopens_a_deposit(store: Storage) -> None:
    store.match_deposit("dep-1", [_payment(18500)], "staff@fake.invalid")
    store.record_deposits([_deposit("dep-1", 18500)], "2026-10-02")
    assert [d["akahu_id"] for d in store.deposits("matched")] == ["dep-1"]
    assert [d["akahu_id"] for d in store.deposits("open")] == ["dep-2"]
    assert store.bank_refreshed() == "2026-10-02"


@pytest.mark.parametrize("rows", [
    [_payment(18000)],
    [_payment(18500), _payment(100, "pay-2")],
    [MatchRow(patient_id="pat-1", invoice_id="inv-1", amount_cents=0,
              principle_transaction_id=None), _payment(18500)],
    [],
])
def test_a_match_must_add_up_to_the_deposit_exactly(store: Storage, rows: list[MatchRow]) -> None:
    with pytest.raises(MatchRefusedError):
        store.match_deposit("dep-1", rows, "staff@fake.invalid")
    assert store.deposit("dep-1")["status"] == "open"  # type: ignore[index]


def test_a_split_invoice_and_a_payment_can_make_up_one_deposit(store: Storage) -> None:
    store.match_deposit("dep-1", [
        _payment(15500),
        MatchRow(patient_id="pat-2", invoice_id="inv-2", amount_cents=3000,
                 principle_transaction_id=None)], "staff@fake.invalid")
    assert store.deposit("dep-1")["status"] == "matched"  # type: ignore[index]


def test_one_payment_cannot_cover_two_deposits(store: Storage) -> None:
    store.match_deposit("dep-2", [_payment(3000)], "staff@fake.invalid")
    with pytest.raises(MatchRefusedError):
        store.match_deposit("dep-1", [_payment(18500)], "staff@fake.invalid")


@pytest.mark.parametrize("reason", ["", "   "])
def test_exclude_needs_a_reason(store: Storage, reason: str) -> None:
    with pytest.raises(MatchRefusedError):
        store.exclude_deposit("dep-1", reason, "staff@fake.invalid")
    assert store.deposit("dep-1")["status"] == "open"  # type: ignore[index]


def test_unreconcile_frees_the_payment_and_reopens_the_deposit(store: Storage) -> None:
    store.match_deposit("dep-1", [_payment(18500)], "staff@fake.invalid")
    store.reopen_deposit("dep-1", "matched")
    assert store.deposit("dep-1")["status"] == "open"  # type: ignore[index]
    assert not store.claimed_payments()
    with pytest.raises(MatchRefusedError):
        store.reopen_deposit("dep-1", "matched")


def test_a_decided_deposit_keeps_the_amount_it_was_decided_on(store: Storage) -> None:
    store.match_deposit("dep-1", [_payment(18500)], "staff@fake.invalid")
    store.record_deposits([_deposit("dep-1", 99900)], "2026-10-02")
    assert store.deposit("dep-1")["amount_cents"] == 18500  # type: ignore[index]


@pytest.fixture
def practice(principle_settings: Settings) -> Settings:
    return principle_settings


async def _fetch(settings: Settings, bank: FakeAkahu | None = None) -> list[str]:
    store = Storage(settings.database_path)
    try:
        return await reconcile.fetch(settings, store, akahu_transport(bank))
    finally:
        store.close()


async def test_fetch_reads_deposits_payments_unpaid_invoices_and_names(
    practice: Settings,
) -> None:
    assert await _fetch(practice) == []
    store = Storage(practice.database_path)
    payments, invoices = reconcile.open_items(store)
    assert len(store.deposits("open")) == 2
    card, = store.deposits("matched")
    assert card["method"] == "automatic" and len(card["matches"]) == 2
    assert {(p["patient"], p["method"], p["cents"]) for p in payments} == {
        ("Lily Fake", "Direct Deposit", 18500)}
    assert {(i["key"], i["cents"]) for i in invoices} == {("tom-1", 9000), ("spaced-1", 6000)}
    assert next(i for i in invoices if i["key"] == "spaced-1")["patient"].startswith(
        "Unreadable")
    assert store.last_fetch()[1] == []  # type: ignore[index]
    store.close()


async def test_a_paid_invoice_leaves_on_the_next_fetch(
    practice: Settings, fake_principle: FakePrincipleServer,
) -> None:
    await _fetch(practice)
    fake_principle.sql("UPDATE invoices SET status = 'paid', paid = total,"
                       " updated_at = ? WHERE id = 'tom-1'",
                       (canonical(datetime.now(UTC).isoformat()),))
    await _fetch(practice)
    store = Storage(practice.database_path)
    assert {i["key"] for i in reconcile.open_items(store)[1]} == {"spaced-1"}
    store.close()


async def test_a_failed_bank_read_is_kept_for_the_page(
    practice: Settings,
) -> None:
    revoked = practice.model_copy(update={"akahu_user_token": SecretStr("revoked")})
    problems = await _fetch(revoked)
    assert [p.split(":")[0] for p in problems] == ["Akahu"]
    store = Storage(practice.database_path)
    assert store.last_fetch()[1] == problems  # type: ignore[index]
    store.close()


@pytest.fixture
async def web(practice: Settings) -> AsyncIterator[TestClient]:
    await _fetch(practice)
    with TestClient(create_app(practice)) as client:
        yield client


def test_find_and_match_offers_the_recorded_payment_first(web: TestClient) -> None:
    page = web.get("/reconcile/trans_fake_transfer").text
    assert page.index("Lily Fake") < page.index("Unpaid invoices")
    assert "Card Fake-One" not in page


def test_a_deposit_is_matched_to_a_payment_already_in_principle(web: TestClient) -> None:
    response = web.post("/reconcile/trans_fake_transfer/match", json={"items": [
        {"payment": "pay-lily:lily-1", "cents": 18500}]})
    assert response.status_code == 200
    assert "trans_fake_transfer" in web.get("/reconcile?tab=reconciled").text
    assert "Lily Fake" not in web.get("/reconcile/trans_fake_card").text


def test_repeated_deposits_warn_on_the_date_and_show_which_week_was_matched(
    web: TestClient, practice: Settings,
) -> None:
    url = "/reconcile/trans_fake_transfer"
    store = Storage(practice.database_path)
    payment = store.cached("payment")["pay-lily:lily-1"]
    day = akahu.nz_day(payment["createdAt"])
    earlier = datetime.fromisoformat(payment["createdAt"]) - timedelta(days=7)
    prior = dict(payment, id="prior", createdAt=earlier.isoformat())
    assert "Check the recorded date" not in web.get(url).text
    store.update_cache("payment", [("prior:lily-1", prior["patientId"], prior)], [], None)
    store.close()
    assert "Check the recorded date" in web.get(url + "?q=Lily").text
    exact = web.get(url, params={"q": "Lily", "recorded": day, "amount": "185"}).text
    assert 'data-payment="pay-lily:lily-1"' in exact
    assert 'data-payment="prior:lily-1"' not in exact
    assert "Check the recorded date" in exact
    different = web.get(url, params={"recorded": day, "amount": "185.01"}).text
    assert 'data-payment="pay-lily:lily-1"' not in different
    assert web.post(url + "/match", json={"items": [
        {"payment": "pay-lily:lily-1", "cents": 18500}]}).status_code == 200
    page = web.get("/reconcile?tab=reconciled").text
    assert ">Manual<" in page
    assert f"Recorded {short_day(day)}" in page
    assert f"Recorded {short_day(akahu.nz_day(prior['createdAt']))}" not in page


def test_legacy_match_keeps_its_payment_without_guessing_the_method(
    web: TestClient, practice: Settings,
) -> None:
    assert web.post("/reconcile/trans_fake_transfer/match", json={"items": [
        {"payment": "pay-lily:lily-1", "cents": 18500}]}).status_code == 200
    store = Storage(practice.database_path)
    store.db.execute("ALTER TABLE bank_deposits DROP COLUMN method")
    store.close()
    page = web.get("/reconcile?tab=reconciled").text
    assert "Lily Fake" in page and "Recorded " in page
    assert ">Manual<" not in page and ">Sum<" not in page


# Each adds up to its deposit, so only the check named is left to refuse it.
@pytest.mark.parametrize(("deposit", "items"), [
    ("trans_fake_cheque", [{"payment": "pay-lily:lily-1", "cents": 1}]),  # not its amount
    ("trans_fake_transfer", [{"invoice": "tom-1", "cents": 18500}]),  # more than is owed
    ("trans_fake_transfer", [{"payment": "no-such:payment", "cents": 18500}]),  # unknown
    ("trans_fake_transfer",
     [{"payment": "pay-lily:lily-1", "invoice": "tom-1", "cents": 18500}]),  # ambiguous
])
def test_a_match_the_cache_does_not_support_is_refused(
    web: TestClient, deposit: str, items: list[dict[str, object]],
) -> None:
    response = web.post(f"/reconcile/{deposit}/match", json={"items": items})
    assert response.status_code in {409, 422}
    assert deposit in web.get("/reconcile").text


def test_a_split_invoice_matches_part_of_what_is_owed(web: TestClient) -> None:
    response = web.post("/reconcile/trans_fake_cheque/match", json={"items": [
        {"invoice": "tom-1", "cents": 1}]})
    assert response.status_code == 200


def test_exclude_needs_a_reason_and_undo_restores(web: TestClient) -> None:
    assert web.post("/reconcile/trans_fake_cheque/exclude",
                    json={"reason": " "}).status_code == 409
    assert web.post("/reconcile/trans_fake_cheque/exclude",
                    json={"reason": "Bank account check"}).status_code == 200
    assert "Bank account check" in web.get("/reconcile?tab=reconciled").text
    assert web.post("/reconcile/trans_fake_cheque/reopen",
                    json={"status": "excluded"}).status_code == 200
    assert "trans_fake_cheque" in web.get("/reconcile").text


def test_undoing_a_match_keeps_who_made_it_in_the_audit(
    web: TestClient, practice: Settings,
) -> None:
    web.post("/reconcile/trans_fake_transfer/match", json={"items": [
        {"payment": "pay-lily:lily-1", "cents": 18500}]})
    web.post("/reconcile/trans_fake_transfer/reopen", json={"status": "matched"})
    events = [json.loads(line) for line in (
        practice.data_dir / "audits" / "bank-reconciliation.jsonl").read_text().splitlines()]
    assert events[0]["method"] == "automatic"
    events = events[1:]
    assert [e["event"] for e in events] == ["deposit_matched", "deposit_reopened"]
    assert events[1]["undone"]["decided_by"] == events[0]["staff"]


def test_southern_cross_needs_the_whole_previous_day(web: TestClient, practice: Settings) -> None:
    store = Storage(practice.database_path)
    store.reopen_deposit("trans_fake_card", "matched")
    today = datetime.now(akahu.NZ).date()
    prior = (today - timedelta(days=1)).isoformat()
    stamp = datetime.now(UTC).isoformat()
    store.record_deposits([akahu.Deposit("sx", today.isoformat(), 12500,
                           "Direct Credit SouthernCros FAKE", None, None, "FAKE")], stamp)

    def add(key: str, amount: int, day: str = prior, method: str = "Southern Cross") -> None:
        payment = {"id": key, "invoiceId": key, "patientId": "fake", "amount": amount,
                   "createdAt": day + "T12:00:00+12:00",
                   "extendedData": {"transactionType": {"name": method}}}
        store.update_cache("payment", [(f"{key}:{key}", "fake", payment)], [], stamp)

    add("a", 40)
    add("b", 40)
    add("c", 25)
    add("wrong-day", 20, today.isoformat())
    add("wrong-method", 20, method="Cash")
    assert 'data-sum="sx"' not in web.get("/reconcile").text
    add("d", 20)
    assert 'data-sum="sx"' not in web.get("/reconcile").text
    store.update_cache("patient", [("fake", "fake", {"name": "Example Fake"})], [], None)
    page = web.get("/reconcile").text
    assert "4 payments" in page and 'data-sum="sx"' in page
    assert "wrong-day" not in page and "wrong-method" not in page
    body = {"sum_match": True, "items": [
        {"payment": f"{key}:{key}", "cents": amount}
        for key, amount in zip("abcd", [4000, 4000, 2500, 2000], strict=True)]}
    add("extra", 1)
    assert 'data-sum="sx"' not in web.get("/reconcile").text
    assert web.post("/reconcile/sx/match", json=body).status_code == 409
    store.update_cache("payment", [], ["extra:extra"], stamp)
    assert web.post("/reconcile/sx/match", json=body).status_code == 200
    assert store.claimed_payments() == {(k, k) for k in "abcd"}
    page = web.get("/reconcile?tab=reconciled").text
    assert ">Sum<" in page
    assert page.count(f"Recorded {short_day(prior)}") == 4
    assert web.post("/reconcile/sx/reopen", json={"status": "matched"}).status_code == 200
    assert 'data-sum="sx"' in web.get("/reconcile").text
    assert web.post("/reconcile/sx/match", json={"items": body["items"]}).status_code == 200
    page = web.get("/reconcile?tab=reconciled").text
    assert ">Manual<" in page and ">Sum<" not in page
    store.close()
