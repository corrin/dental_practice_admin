import json
from pathlib import Path
from typing import Any

import pytest
from scripts.record_payment_workflow import check_owner, transition, verify

from dental_practice_admin.reconcile import invoice_balance


def test_owner_must_match_both_contacts() -> None:
    patient = {"name": "[TEST] Fake Recording 2000-01-01", "email": "test@example.invalid",
               "contactNumbers": [{"number": "123"}]}
    check_owner(patient, "test@example.invalid", "123")
    changes: list[dict[str, object]] = [
        {"email": ""}, {"contactNumbers": []}, {"deleted": True}, {"name": "Someone"}]
    for bad in changes:
        with pytest.raises(ValueError):
            check_owner({**patient, **bad}, "test@example.invalid", "123")


def test_uncertain_write_never_repeats() -> None:
    assert transition("ready", "submit") == "check"
    with pytest.raises(ValueError):
        transition("check", "submit")
    assert transition("check", "verified") == "done"
    with pytest.raises(ValueError):
        transition("done", "submit")


def cycle() -> dict[str, Any]:
    return dict(json.loads(Path(__file__).with_name("payment_cycle.json").read_text()))


@pytest.mark.parametrize(("step", "action", "active", "balance"), [
    ("excess", "blocked", (), 12900),
    ("partial", "add", (31,), 9800),
    ("final", "add", (31, 98), 0),
    ("reverse-final", "delete", (31,), 9800),
    ("reverse-partial", "delete", (), 12900),
])
def test_recorded_cycle(step: str, action: str, active: tuple[int, ...], balance: int) -> None:
    evidence = cycle()[step]
    assert evidence["action"] == action
    verify(evidence["after"], active, "test")
    assert invoice_balance(evidence["after"]["invoice"]) == balance


def test_completed_payment_before_allocation_requires_check() -> None:
    partial = cycle()["partial"]
    first = partial["immediate"]
    assert first["transactions"] == partial["after"]["transactions"]
    with pytest.raises(ValueError):
        verify(first, (31,), "test")
    verify(partial["after"], (31,), "test")


@pytest.mark.parametrize("fault", [
    "duplicate", "patient", "invoice", "allocation", "credit", "pending", "deleted", "method"])
def test_reject_wrong_posting_even_when_balance_is_zero(fault: str) -> None:
    state = cycle()["final"]["after"]
    tx = state["transactions"][0]
    if fault == "duplicate":
        state["transactions"].append(tx)
    elif fault == "pending":
        state["transactions"].append(dict(tx, status="pending"))
    elif fault == "deleted":
        state["invoice"]["deleted"] = True
    elif fault == "method":
        tx["extendedData"]["transactionType"]["name"] = "Cash"
    elif fault in ("patient", "invoice"):
        tx[fault + "Id"] = "wrong"
    elif fault == "allocation":
        state["invoice"]["transactionAllocations"][0]["transactionId"] = "wrong"
    else:
        state["credits"] = []
    with pytest.raises(ValueError):
        verify(state, (31, 98), "test")
