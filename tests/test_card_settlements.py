"""Replay bank days and complete Principle card payments with synthetic identities."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from typing import Any

from dental_practice_admin import akahu, reconcile
from dental_practice_admin.storage import MatchRefusedError, MatchRow, Storage
from tests.settings import fake_settings


def load_cards(store: Storage) -> None:
    replay = json.loads(Path(__file__).with_name("card_replay.json").read_text())
    stamp = datetime.now(UTC).isoformat()
    deposits = [
        akahu.Deposit(str(i), day, amount, "SMARTPAY LIMITED" if ref else "EFTPOS PAYMARK",
                      None if ref else channel, channel if ref else None,
                      f"FAKE {ref}" if ref else "ALL CARDS")
        for i, (day, amount, channel, ref, _, _) in enumerate(replay["deposits"])]
    store.record_deposits(deposits, stamp)
    payments: list[tuple[str, str, dict[str, Any]]] = []
    names = {}
    for day, rows in replay["payments"].items():
        for method, amount, person in rows:
            key = str(len(payments))
            patient = f"fake-{person}"
            names[patient] = {"name": f"Fake {person}"}
            payments.append((f"{key}:{key}", patient, {
                "id": key, "patientId": patient, "invoiceId": key, "amount": amount / 100,
                "createdAt": day + "T12:00:00+12:00",
                "extendedData": {"transactionType": {"name": method}}}))
    store.update_cache("patient", [(k, k, v) for k, v in names.items()], [], None)
    store.update_cache("payment", payments, [], stamp)
    store.update_cache("payment_from", [], [], "2026-09-20")
    store.record_fetch([])


def test_automatic_cards_respect_review_and_undo(tmp_path: Path) -> None:
    settings = fake_settings(tmp_path)
    store = Storage(settings.database_path)
    load_cards(store)
    keys = {d["akahu_id"] for d in store.deposits("open")}
    store.record_fetch(["Bank unavailable"])
    reconcile.auto_reconcile(settings, store, keys)
    assert not store.deposits("matched")
    store.record_fetch([])
    reconcile.auto_reconcile(settings, store, keys)
    done = store.deposits("matched")
    assert len(done) == 61
    assert {d["method"] for d in done} == {"automatic"}
    assert all(m["principle_transaction_id"] for d in done for m in d["matches"])
    store.reopen_deposit(done[0]["akahu_id"], "matched")
    reconcile.auto_reconcile(settings, store, keys)
    assert len(store.deposits("matched")) == 60
    assert len(store.deposits("open")) == 24
    store.close()


def test_every_card_day_and_difference(tmp_path: Path) -> None:
    store = Storage(tmp_path / "cards.db")
    load_cards(store)
    deposits = store.deposits("open")
    payments, _ = reconcile.open_items(store)
    sums = reconcile.suggestions_for(store, deposits, payments)
    assert len(sums) == 61
    replay = json.loads(Path(__file__).with_name("card_replay.json").read_text())
    assert len(deposits) == 84 and len(payments) == 695
    for d in deposits:
        key = d["akahu_id"]
        _, _, channel, _, day, difference = replay["deposits"][int(key)]
        assert (key in sums) == (difference == 0)
        assert d["card_day"] == day and d["difference"] == difference
        methods = {"Shift4", "Credit Card"} if channel == "Shift4" else {
            "Paymark Credit card", "Paymark EFTPOS", "EFTPOS"}
        assert d["card_rows"] == [p for p in payments if
                                  p["day"] == day and p["method"] in methods and p["cents"] > 0]
    store.close()


def test_ambiguous_incomplete_and_stale_cards_are_never_suggested(tmp_path: Path) -> None:
    store = Storage(tmp_path / "cards.db")
    load_cards(store)
    payments, _ = reconcile.open_items(store)
    d = next(d for d in store.deposits("open") if d["amount_cents"] == 187425)
    late = dict(d, date="2026-12-12")
    assert reconcile.suggestions_for(store, [late], payments)
    assert not reconcile.suggestions_for(store, [d, dict(late, akahu_id="two")], payments)
    assert not reconcile.suggestions_for(store, [dict(d, reference="99/12")], payments)
    assert reconcile.card_day(dict(d, date="2027-01-02", reference="31/12")) == (
        "Smartpay", "2026-12-31")
    store.update_cache("payment_from", [], [], "2026-12-10")
    assert not reconcile.suggestions_for(store, [d], payments)
    assert "reach back" in d["warning"]
    store.update_cache("payment_from", [], [], "2026-09-20")
    store.record_fetch(["Payment refresh failed"])
    assert not reconcile.suggestions_for(store, [d], payments)
    assert d["warning"] == "Not checked yet. Press Check again."
    store.record_fetch([])
    store.update_cache("payment", [], [], "2020-01-01T00:00:00+00:00")
    assert not reconcile.suggestions_for(store, [d], payments)
    store.close()


def test_two_staff_cannot_confirm_the_same_card_batch(tmp_path: Path) -> None:
    path = tmp_path / "shared.db"
    store = Storage(path)
    load_cards(store)
    sums = reconcile.suggestions_for(store, store.deposits("open"), reconcile.open_items(store)[0])
    key, batch = next(iter(sums.items()))
    matches = [MatchRow(p["patient_id"], p["key"].split(":")[1], p["cents"],
                        p["key"].split(":")[0]) for p in batch]
    ready = Barrier(2, timeout=10)

    def confirm(staff: str) -> bool:
        db = Storage(path)
        try:
            ready.wait()
            db.match_deposit(key, matches, staff, method="sum")
            return True
        except MatchRefusedError:
            return False
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(confirm, ["one", "two"])) == 1
    assert len(store.claimed_payments()) == len(batch)
    store.close()
