import pytest
from scripts.record_payment_workflow import check_owner, transition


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
