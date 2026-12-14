"""Review only distinct, supported receipts from the two sides of a deposit."""
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dental_practice_admin import akahu, reconcile
from dental_practice_admin.app import create_app
from dental_practice_admin.storage import MatchRow, Storage
from tests.settings import fake_settings

STAMP = datetime.now(UTC).isoformat()


def receipt(db: Storage, key: str, method: str, day: str, amount: int,
            patient: str = "one") -> None:
    row = {"id": key, "invoiceId": "bill-" + key, "patientId": patient,
           "amount": amount / 100, "createdAt": day + "T00:00:00Z", "status": "complete",
           "extendedData": {"transactionType": {"name": method}}}
    db.update_cache("payment", [(f"{key}:bill-{key}", patient, row)], [], STAMP)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Storage]:
    store = Storage(fake_settings(tmp_path).database_path)
    store.update_cache("patient", [
        ("one", "one", {"name": "Casey Fake"}), ("two", "two", {"name": "Sam Fake"})], [], None)
    store.record_fetch([])
    yield store
    store.close()


def review(tmp_path: Path) -> str:
    with TestClient(create_app(fake_settings(tmp_path, workspace_slug="test-room"))) as web:
        return web.get("/reconcile").text


def test_reconcile_lists_only_open_work_and_reconciled_holds_the_rest(
    db: Storage, tmp_path: Path,
) -> None:
    db.record_deposits([akahu.Deposit(k, "2026-12-03", 3000, k, "", "", "")
                        for k in ("waiting", "linked", "ignored")], STAMP)
    receipt(db, "paid", "Direct Deposit", "2026-12-03", 3000)
    db.match_deposit("linked", [MatchRow("one", "bill-paid", 3000, "paid")], "staff")
    db.exclude_deposit("ignored", "not patient", "staff")
    with TestClient(create_app(fake_settings(tmp_path))) as web:
        todo = web.get("/reconcile").text
        assert "Reconcile (1)" in todo and todo.count('data-automation-id="deposit-row"') == 1
        assert 'id="deposit-waiting"' in todo
        done = web.get("/reconcile?tab=reconciled").text
        assert done.count('data-automation-id="deposit-row"') == 2
        assert "Casey Fake" in done and "Not a patient payment: not patient" in done
        bank = web.get("/reconcile?tab=bank").text
        assert bank.count('data-automation-id="deposit-row"') == 3
        assert 'href="/reconcile#deposit-waiting">To reconcile' in bank
        assert 'href="/reconcile?tab=reconciled#deposit-linked">Reconciled' in bank
        assert 'href="/reconcile?tab=reconciled#deposit-ignored">Not a patient payment' in bank
        receipt(db, "cash", "Cash", "2026-12-03", 2000, patient="two")
        books = web.get("/reconcile?tab=transactions").text
        assert books.count("<tr data-filter-row>") == 2
        assert 'href="/reconcile?tab=reconciled#deposit-linked">3 Dec' in books
        assert "Sam Fake" in books and "Not in a bank deposit" in books


def test_each_batch_payment_links_to_its_own_invoice(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit("card", "2026-12-10", 5000, "Shift4", None,
                                      "Shift4", "FAKE 09/12")], STAMP)
    db.update_cache("payment_from", [], [], "2026-12-01")
    for key in ("a", "b"):
        receipt(db, key, "Shift4", "2026-12-09", 2500)
    page = review(tmp_path)
    for key in ("a", "b"):
        path = f"https://fake.principle.invalid/test-room/patients/one/account/invoices/bill-{key}"
        assert f'href="{path}"' in page
    assert 'target="_blank"' in page and "noreferrer" in page


def test_acc_requires_the_whole_next_day_and_rechecks_at_confirmation(
    db: Storage, tmp_path: Path,
) -> None:
    db.record_deposits([akahu.Deposit("acc", "2026-12-03", 6839, "ACC Claims", "ACC Claims",
                                      None, "FAKE")], STAMP)
    receipt(db, "earlier", "acc", "2026-11-28", 6839)
    receipt(db, "right", "acc", "2026-12-04", 6839)
    uncertain = review(tmp_path)
    assert 'data-sum="acc"' not in uncertain and "Another ACC payment" in uncertain
    receipt(db, "partner", "ACC Payment", "2026-11-28", 14771)
    db.record_deposits([akahu.Deposit("first", "2026-11-27", 21610, "ACC Claims",
                                      "ACC Claims", None, "FAKE2")], STAMP)
    page = review(tmp_path)
    assert 'data-sum="acc"' in page and 'data-sum="first"' in page
    assert "bill-right" in page and "bill-earlier" in page
    receipt(db, "extra", "ACC Payment", "2026-12-04", 1)
    assert 'data-sum="acc"' not in review(tmp_path)
    with TestClient(create_app(fake_settings(tmp_path))) as web:
        assert web.post("/reconcile/acc/match", json={"sum_match": True, "items": [
            {"payment": "right:bill-right", "cents": 6839}]}).status_code == 409


def test_direct_deposit_needs_a_unique_name_day_and_amount(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit("third", "2026-12-03", 3000, "Direct Credit",
                                      "casey fake", "", "")], STAMP)
    receipt(db, "old", "Direct Deposit", "2026-11-26", 3000)
    receipt(db, "other", "Direct Deposit", "2026-12-03", 3000, "two")
    assert 'data-sum="third"' not in review(tmp_path)
    receipt(db, "right", "Direct Deposit", "2026-12-03", 3000)
    page = review(tmp_path)
    assert 'data-sum="third"' in page and "bill-right" in page
    with TestClient(create_app(fake_settings(tmp_path))) as web:
        find = web.get("/reconcile/third").text
        assert find.split('data-payment="', 1)[1].startswith("right:")
        assert "Full name, date and amount agree" in find and "checked>" not in find
    receipt(db, "duplicate", "Direct Deposit", "2026-12-03", 3000)
    page = review(tmp_path)
    assert 'data-sum="third"' not in page and "Multiple matching payments" in page


def test_bill_payment_initial_needs_unique_name_and_receipt(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit("bill", "2026-09-29", 7100, "Bill Payment casey f",
                                      "casey f", None, None)], STAMP)
    receipt(db, "old", "Direct Deposit", "2026-09-28", 7100)
    assert 'data-sum="bill"' not in review(tmp_path)
    receipt(db, "today", "Direct Deposit", "2026-09-29", 7100)
    page = review(tmp_path)
    assert 'data-sum="bill"' in page and "surname initial" in page
    receipt(db, "other", "Direct Deposit", "2026-09-29", 7100, "two")
    assert 'data-sum="bill"' not in review(tmp_path)
    db.update_cache("payment", [], ["other:bill-other"], STAMP)
    db.update_cache("patient", [("three", "three", {"name": "Casey Fiction"})], [], None)
    assert 'data-sum="bill"' not in review(tmp_path)


@pytest.mark.parametrize(("part", "code", "ref"), [
    ("Fake", "Casey", ""), ("CASEYFAKE", "CASEYFAKE", "CASEYFAKE"),
])
def test_full_name_in_bank_order(db: Storage, tmp_path: Path, part: str,
                                 code: str, ref: str) -> None:
    db.record_deposits([akahu.Deposit("transfer", "2026-12-03", 3000, "Automatic Payment",
                                      part, code, ref)], STAMP)
    receipt(db, "right", "Direct Deposit", "2026-12-03", 3000)
    receipt(db, "other", "Direct Deposit", "2026-12-03", 3000, "two")
    assert 'data-sum="transfer"' in review(tmp_path)
    db.record_deposits([akahu.Deposit("conflict", "2026-12-03", 3000, "Automatic Payment",
                                      part, code, "Sam")], STAMP)
    assert 'data-sum="conflict"' not in review(tmp_path)


def test_automatic_links_only_unique_existing_transfers(db: Storage, tmp_path: Path) -> None:
    settings = fake_settings(tmp_path)
    db.record_deposits([akahu.Deposit("bank", "2026-12-03", 3000, "Direct Credit",
                                      "casey fake", "", "")], STAMP)
    receipt(db, "right", "Direct Deposit", "2026-12-03", 3000)
    receipt(db, "other", "Direct Deposit", "2026-12-03", 3000, "two")
    reconcile.auto_reconcile(settings, db, {"bank"})
    assert not db.deposits("matched")
    db.update_cache("payment", [], ["other:bill-other"], STAMP)
    reconcile.auto_reconcile(settings, db, set())
    assert not db.deposits("matched")
    reconcile.auto_reconcile(settings, db, {"bank"})
    assert db.deposits("matched")[0]["matches"][0]["principle_transaction_id"] == "right"


def test_partner_reference_overrides_payer_name(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit("shared", "2026-12-03", 3000, "Direct Credit",
                                      "Casey Fake", "", "Sam")], STAMP)
    receipt(db, "payer", "Direct Deposit", "2026-12-03", 3000)
    page = review(tmp_path)
    assert 'data-sum="shared"' not in page and "Check the reference" in page


def test_check_instalment_and_remaining_balance(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit("third", "2026-12-03", 3000, "Direct Credit",
                                      "casey fake", "3rd", "167 remain")], STAMP)
    receipt(db, "right", "Direct Deposit", "2026-12-03", 3000)
    assert "Check the instalment number" in review(tmp_path)
    row = db.cached("payment")["right:bill-right"]
    for day in ("2026-10-23", "2026-11-04"):
        prior = dict(row, id=day, createdAt=day + "T00:00:00Z", amount=60)
        db.update_cache("payment", [(day + ":bill-right", "one", prior)], [], STAMP)
    assert "Check the remaining balance" in review(tmp_path)
    invoice = {"id": "bill-right", "reference": "FAKE", "total": 717, "patientId": "one",
               "createdAt": STAMP, "transactionAllocations": [
                   {"allocations": [{"allocatedAmount": 550}]}]}
    db.update_cache("invoice", [("bill-right", "one", invoice)], [], STAMP)
    with TestClient(create_app(fake_settings(tmp_path))) as web:
        assert "Invoice balance $167 agrees" in web.get("/reconcile/third").text
        result = web.post("/reconcile/third/match", json={"sum_match": True, "items": [
            {"payment": "right:bill-right", "cents": 3000}]})
        assert result.status_code == 200
        assert db.deposits("matched")[0]["method"] == "suggested"


def test_two_deposits_competing_for_one_receipt_require_review(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit(key, "2026-12-03", 3000, "Direct Credit",
                                      "casey fake", "", "") for key in ("a", "b")], STAMP)
    receipt(db, "right", "Direct Deposit", "2026-12-03", 3000)
    page = review(tmp_path)
    assert "data-sum=" not in page and "Multiple deposits" in page


def test_repeat_reference_identifies_patient_without_taking_another_week(
    db: Storage, tmp_path: Path,
) -> None:
    db.record_deposits([akahu.Deposit(key, day, 5000, "Automatic Payment", "Fake", "", ref)
                         for key, day, ref in [("old", "2026-12-03", "Casey-A"),
                                               ("week", "2026-12-10", "Casey-A"),
                                               ("partner", "2026-12-10", "Sam")]], STAMP)
    receipt(db, "matched", "Direct Deposit", "2026-12-03", 5000)
    receipt(db, "earlier", "Direct Deposit", "2026-11-26", 5000)
    db.match_deposit("old", [MatchRow("one", "bill-matched", 5000, "matched")], "staff")
    page = review(tmp_path)
    day = reconcile.short_day("2026-12-10")
    assert page.count(f"Enter a $50.00 Direct Deposit for Casey Fake, dated {day},") == 1
    assert "Same bank details as Casey Fake&#39;s earlier payments." in page
    with TestClient(create_app(fake_settings(tmp_path))) as web:
        find = web.get("/reconcile/week").text
        assert "Same bank details" in find and 'data-payment="earlier:' in find
        assert "Different date" in find and "checked>" not in find
    assert "data-sum=" not in page


def test_exact_insurer_batch_reconciles_itself_until_staff_reopen_it(
    db: Storage, tmp_path: Path,
) -> None:
    db.record_deposits([akahu.Deposit("sx", "2026-12-04", 5000, "Direct Credit SouthernCros",
                                      "SouthernCros", None, "FAKE")], STAMP)
    receipt(db, "a", "Southern Cross", "2026-12-03", 2500)
    receipt(db, "b", "Southern Cross", "2026-12-03", 2500, "two")
    reconcile.auto_reconcile(fake_settings(tmp_path), db, {"sx"})
    assert db.deposits("matched")[0]["method"] == "automatic"
    assert "Nothing to do" in review(tmp_path)
    db.reopen_deposit("sx", "matched")
    reconcile.auto_reconcile(fake_settings(tmp_path), db, {"sx"})
    page = review(tmp_path)
    assert not db.deposits("matched") and 'data-sum="sx"' in page
    day = reconcile.short_day("2026-12-03")
    assert f"Matches 2 Southern Cross payments on {day} exactly." in page
    assert "Someone unreconciled this deposit." in page


@pytest.mark.parametrize(("receipts", "say"), [
    (1, "$25.00 of {day} Smartpay takings isn&#39;t in Principle."),
    (3, "Principle has $25.00 more Smartpay than the bank for {day}."),
])
def test_a_card_day_that_does_not_add_up_says_what_to_fix(
    db: Storage, tmp_path: Path, receipts: int, say: str,
) -> None:
    db.record_deposits([akahu.Deposit("card", "2026-12-10", 5000, "Shift4", None,
                                      "Shift4", "FAKE 09/12")], STAMP)
    db.update_cache("payment_from", [], [], "2026-12-01")
    for key in "abc"[:receipts]:
        receipt(db, key, "Shift4", "2026-12-09", 2500)
    page = review(tmp_path)
    say = say.format(day=reconcile.short_day("2026-12-09"))
    assert say in page and "data-fetch>Done</button>" in page
    assert "data-sum=" not in page


@pytest.mark.parametrize(("credit", "say", "detail"), [
    (2500, "Sam Fake&#39;s $25.00 Credit Card payment on {day} went through Paymark.",
     "Amend it in Principle and set Transaction Type to Paymark Credit card, then press Done."),
    (1500, "$25.00 of Credit Card payments on {day} went through Paymark.",
     "Find them, amend each in Principle and set Transaction Type to Paymark Credit card,"
     " then press Done."),
])
def test_a_card_payment_under_the_wrong_terminal_is_one_fix(
    db: Storage, tmp_path: Path, credit: int, say: str, detail: str,
) -> None:
    db.record_deposits([
        akahu.Deposit("smart", "2026-12-10", 5000, "Direct Credit Shift4", "051",
                      "Shift4", "FAKE 09/12"),
        akahu.Deposit("pay", "2026-12-09", 7500, "EFTPOS PAYMARK", "PAYMARK", "1", "ALL CARDS"),
    ], STAMP)
    db.update_cache("payment_from", [], [], "2026-12-01")
    receipt(db, "a", "Shift4", "2026-12-09", 5000)
    receipt(db, "b", "EFTPOS", "2026-12-09", 5000)
    receipt(db, "c", "Credit Card", "2026-12-09", credit, "two")
    if credit != 2500:
        receipt(db, "d", "Credit Card", "2026-12-09", 2500 - credit)
    page = review(tmp_path)
    assert page.count(say.format(day=reconcile.short_day("2026-12-09"))) == 2
    assert page.count(detail) == 2
    assert "entered twice" not in page and "takings isn&#39;t in" not in page


def test_an_unknown_payer_asks_what_it_paid_for(db: Storage, tmp_path: Path) -> None:
    db.record_deposits([akahu.Deposit("odd", "2026-12-03", 23000, "Direct Credit",
                                      "nobody known", "", "")], STAMP)
    db.update_cache("payment", [], [], STAMP)
    page = review(tmp_path)
    assert "Find out what this paid for." in page
    assert "No patient has this name or bank details." in page
    assert 'class="btn btn-primary" href="/reconcile/odd">Find &amp; Match' in page
    assert "Not a patient payment</summary>" in page


def test_dates_carry_the_year_only_outside_this_year() -> None:
    this_year = datetime.now(akahu.NZ).year
    assert reconcile.short_day(f"{this_year}-12-10") == "10 Dec"
    assert reconcile.short_day(f"{this_year - 1}-12-10") == f"10 Dec {this_year - 1}"


def test_out_of_date_rows_say_check_again_instead_of_guessing(
    db: Storage, tmp_path: Path,
) -> None:
    db.record_deposits([
        akahu.Deposit("odd", "2026-12-03", 23000, "Direct Credit", "nobody known", "", ""),
        akahu.Deposit("card", "2026-12-10", 5000, "Shift4", None, "Shift4", "FAKE 09/12"),
    ], "2020-01-01T00:00:00+00:00")
    page = review(tmp_path)
    assert page.count("Not checked yet. Press Check again.") == 2
    assert "No patient has this name" not in page and "Fetch now" not in page
    assert "data-fetch>Done</button>" not in page
