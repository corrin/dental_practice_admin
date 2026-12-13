"""A card shortage in Principle is evidence to review, never permission to post."""
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from dental_practice_admin import akahu, reconcile
from dental_practice_admin.storage import MatchRow, Storage
from tests.test_card_settlements import load_cards

DAY = "2026-12-10"
STAMP = DAY + "T04:14:08+00:00"


def add_split(store: Storage, key: str = "split", *, change: str = "") -> None:
    zero = next(p for p in store.cached("payment").values()
                if p["amount"] == 0 and reconcile.payment_method(p) == "Paymark EFTPOS")
    patient = zero["patientId"]
    invoice_id = zero["invoiceId"] if key == "split" else key
    zero_id = zero["id"] if key == "split" else key + "-zero"
    card = dict(zero, id=zero_id, invoiceId=invoice_id, status="complete", deleted=False)
    insurer = dict(card, id=key, amount=78.75,
                   extendedData={"transactionType": {"name": "Southern Cross"}})
    allocations: list[dict[str, Any]] = [
        {"transactionId": zero_id, "allocations": []},
        {"transactionId": key, "allocations": [{"allocatedAmount": 78.75}]}]
    invoice: dict[str, Any] = {
        "id": invoice_id, "reference": key, "patientId": patient, "total": 105,
        "issuedAt": STAMP, "createdAt": STAMP, "status": "issued", "deleted": False,
        "transactionAllocations": allocations}
    if change == "wrong terminal":
        card["extendedData"] = {"transactionType": {"name": "Shift4"}}
    if change == "other patient":
        insurer["patientId"] = "different"
    if change == "other invoice":
        insurer["invoiceId"] = "different"
    if change == "wrong allocation":
        allocations[1]["transactionId"] = "different"
    if change == "other day":
        invoice["issuedAt"] = "2026-12-09T01:00:00+00:00"
    if change == "other terminal day":
        card["createdAt"] = "2026-12-09T01:00:00+00:00"
    if change == "one cent":
        invoice["total"] = 105.01
    if change == "deleted":
        card["deleted"] = True
    if change == "paid":
        allocations.append({"transactionId": "later", "allocations": [{"allocatedAmount": 26.25}]})
    if change == "missing zero":
        allocations.pop(0)
    stamp = datetime.now(UTC).isoformat()
    payments = [insurer, card]
    if change == "later payment":
        payments.append(dict(card, id="later", amount=26.25, createdAt="2026-12-11T01:00:00Z"))
    store.update_cache("payment", [(f"{p['id']}:{p['invoiceId']}", p["patientId"], p)
                                   for p in payments],
                       [f"{zero_id}:{invoice_id}"] if change == "missing zero" else [], stamp)
    store.update_cache("invoice", [(invoice_id, patient, invoice)], [], stamp)
    if change == "claimed insurer":
        store.record_deposits([akahu.Deposit("ins", DAY, 7875, "Insurer", None, None, None)], stamp)
        store.match_deposit("ins", [MatchRow(patient, invoice_id, 7875, key)], "staff")


@pytest.fixture
def cards(tmp_path: Path) -> Iterator[Storage]:
    store = Storage(tmp_path / "cards.db")
    load_cards(store)
    yield store
    store.close()


def review(store: Storage, amount: int = 187625) -> dict[str, Any] | None:
    deposits = store.deposits("open")
    payments, _ = reconcile.open_items(store)
    d = next(d for d in deposits if d["amount_cents"] == amount)
    sums = reconcile.suggestions_for(store, deposits, payments)
    assert d["akahu_id"] not in sums
    return d.get("copay")


def test_already_reconciled_insurer_still_explains_the_copay(cards: Storage) -> None:
    add_split(cards, change="claimed insurer")
    before = cards.db.total_changes
    hint = review(cards)
    assert hint and hint["confidence"] == "strong"
    assert hint["reference"] == "split" and hint["owed"] == 2625
    assert hint["insured"] == 7875 and hint["total"] == 10500
    assert review(cards) == hint
    assert review(cards, 174600) is None
    assert cards.db.total_changes == before


def test_missing_terminal_evidence_only_allows_investigation(cards: Storage) -> None:
    add_split(cards, change="missing zero")
    hint = review(cards)
    assert hint and hint["confidence"] == "possible"


def test_two_identical_copays_do_not_pick_a_winner(cards: Storage) -> None:
    add_split(cards)
    add_split(cards, "second")
    assert review(cards) == {"confidence": "ambiguous"}


@pytest.mark.parametrize("change", [
    "wrong terminal", "wrong allocation", "other patient", "other invoice", "other day",
    "other terminal day", "one cent", "deleted", "paid", "later payment",
])
def test_contradictory_evidence_blocks_a_copay(cards: Storage, change: str) -> None:
    add_split(cards, change=change)
    assert review(cards) is None


def test_stale_invoices_cannot_support_a_copay(cards: Storage) -> None:
    add_split(cards)
    cards.update_cache("invoice", [], [], "2020-01-01T00:00:00+00:00")
    assert review(cards) is None
