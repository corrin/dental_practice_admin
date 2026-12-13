"""Replay bank days and complete Principle card payments with synthetic identities."""
import json
from datetime import UTC, datetime
from pathlib import Path

from dental_practice_admin import akahu, reconcile
from dental_practice_admin.storage import Storage


def load_cards(store: Storage) -> None:
    replay = json.loads(Path(__file__).with_name("card_replay.json").read_text())
    stamp = datetime.now(UTC).isoformat()
    deposits = [
        akahu.Deposit(str(i), day, amount, "SMARTPAY LIMITED" if ref else "EFTPOS PAYMARK",
                      None if ref else channel, channel if ref else None,
                      f"FAKE {ref}" if ref else "ALL CARDS")
        for i, (day, amount, channel, ref, _, _) in enumerate(replay["deposits"])]
    store.record_deposits(deposits, stamp)
    payments = []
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
