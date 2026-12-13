"""Opt-in staging experiment. Keep traces private, including session-bearing network data."""

import argparse
import asyncio
import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from scripts.record_principle_wire import Capture, transport_for, write_recordings

from dental_practice_admin import browser
from dental_practice_admin.config import Environment, Settings
from dental_practice_admin.firestore import Firestore
from dental_practice_admin.principle import PrincipleClient
from dental_practice_admin.reconcile import cents, invoice_balance, payment_method

STEPS = ("excess", "partial", "final", "reverse-final", "reverse-partial")
AMOUNTS = (130, 31, 98, 98, 31)
EXPECTED = ((), (), (31,), (31, 98), (31,), ())


def check_owner(patient: dict[str, Any], email: str, mobile: str) -> None:
    """Refuse a different patient, even if its name resembles the recorder's."""
    if (not email or not mobile or patient.get("deleted")
            or not patient["name"].startswith("[TEST] Fake Recording ")
            or patient.get("email") != email
            or [n["number"] for n in patient["contactNumbers"]] != [mobile]):
        raise ValueError("Not the owner-controlled recorder")


def transition(state: str, event: str) -> str:
    """Never submit a second time after losing the browser response."""
    if (state, event) == ("ready", "submit"):
        return "check"
    if (state, event) == ("check", "verified"):
        return "done"
    raise ValueError("Inspect the saved evidence before taking any further action")


async def target(api: PrincipleClient, fs: Firestore, s: Settings) -> tuple[str, str]:
    """Require one recorder with the dedicated deposit invoice."""
    rows = await fs.read("", {"structuredQuery": {
        "from": [{"collectionId": "patients"}],
        "where": {"fieldFilter": {"field": {"fieldPath": "email"}, "op": "EQUAL",
                                  "value": {"stringValue": s.owner_email}}}}})
    targets = []
    for row in rows:
        doc = row.get("document")
        if not doc or not doc["fields"]["name"]["stringValue"].startswith("[TEST] Fake Recording "):
            continue
        pid = doc["name"].split("/")[-1]
        patient = await api.get("getPatient", path_params={"patientId": pid})
        if patient.get("deleted"):
            continue
        check_owner(patient, s.owner_email, s.owner_mobile)
        invoices = [i async for i in api.rows("listInvoices", path_params={"patientId": pid})]
        if len(invoices) == 1 and invoices[0]["total"] == 129:
            targets.append((pid, str(invoices[0]["id"])))
    if len(targets) != 1:
        raise ValueError("Expected one recorder with the test invoice")
    return targets[0]


async def snapshot(api: PrincipleClient, fs: Firestore, s: Settings, pid: str,
                   iid: str) -> dict[str, Any]:
    """Read back both representations as part of the staging write test."""
    ids = {"patientId": pid, "invoiceId": iid}
    patient = await api.get("getPatient", path_params={"patientId": pid})
    check_owner(patient, s.owner_email, s.owner_mobile)
    invoices = [i async for i in api.rows("listInvoices", path_params={"patientId": pid})]
    invoice, = invoices
    if (invoice["patientId"] != pid or invoice["id"] != iid or invoice.get("deleted")
            or invoice["total"] != 129 or [i["type"] for i in invoice["items"]] != ["deposit"]):
        raise ValueError("Unexpected test invoice")
    tx = [t async for t in api.rows("listTransactions", path_params=ids)]
    root = f"patients/{pid}"
    profile = await fs.read(root)
    credit_rows = await fs.read(root, {"structuredQuery": {"from": [{"collectionId": "credits"}]}})
    return {"name": patient["name"], "invoice": invoice, "transactions": tx,
            "profile": profile, "credits": credit_rows}


def verify(data: dict[str, Any], amounts: tuple[int, ...], prefix: str) -> None:
    """Check identity of the active transactions as well as the resulting invoice."""
    invoice = data["invoice"]
    tx = [t for t in data["transactions"] if not t.get("deleted") and t["status"] == "complete"]
    if (invoice.get("deleted") or len({t["id"] for t in tx}) != len(tx)
            or any(t["status"] == "pending" for t in data["transactions"])
            or invoice_balance(invoice) != (129 - sum(amounts)) * 100
            or invoice["status"] != ("paid" if sum(amounts) == 129 else "issued")
            or sorted(t["amount"] for t in tx) != list(amounts)
            or any(t["type"] != "payment" or payment_method(t) != "Direct Deposit"
                   or t.get("description") != f"{prefix} {int(t['amount'])}"
                   or t["invoiceId"] != invoice["id"] or t["patientId"] != invoice["patientId"]
                   for t in tx)):
        raise ValueError("Unexpected settlement, inspect the private recording")
    for t in tx:
        allocated = sum(cents(a["allocatedAmount"]) for g in invoice["transactionAllocations"]
                        if g["transactionId"] == t["id"] for a in g["allocations"])
        if allocated != cents(t["amount"]):
            raise ValueError("Payment allocation mismatch")
    summary = data["profile"]["fields"]["accountSummary"]["mapValue"]["fields"]
    paid = sum(amounts)
    for group, field, value in (
        ("paymentSummary", "outstanding", 129 - paid),
        ("paymentSummary", "paymentsReceived", paid),
        ("creditSummary", "creditRemaining", 129 if paid == 129 else 0),
    ):
        if number(summary[group]["mapValue"]["fields"][field]) != value:
            raise ValueError(f"Account mismatch: {field}")
    active = [r["document"]["fields"] for r in data["credits"] if "document" in r
              and not r["document"]["fields"]["deleted"]["booleanValue"]]
    if [number(c["amount"]) for c in active] != ([129] if paid == 129 else []):
        raise ValueError("Deposit credit mismatch")


def number(field: dict[str, Any]) -> float:
    """Decode both integer and decimal Firestore values."""
    return float(field["integerValue"] if "integerValue" in field else field["doubleValue"])


def trace_action(path: Path, step: str) -> str:
    """Require the browser actions, frames and financial request/response pair."""
    with zipfile.ZipFile(path) as trace:
        events = [json.loads(line) for line in trace.read("trace.trace").splitlines()]
        kinds = {e["type"] for e in events}
        if not {"frame-snapshot", "screencast-frame"} <= kinds or not any(
                e.get("method") == "click" for e in events):
            raise ValueError("Missing browser actions or screen evidence")
        calls = [json.loads(line)["snapshot"]
                 for line in trace.read("trace.network").splitlines()]
        writes = [r for r in calls if "http-accounting-" in r["request"]["url"]]
        if step == "excess":
            if writes:
                raise ValueError("Unexpected request on overpayment")
            return "blocked"
        call, = writes
        request = json.loads(trace.read(call["request"]["postData"]["_file"]))["data"]
        response = json.loads(trace.read(call["response"]["content"]["_file"]))
        action = "delete" if step.startswith("reverse") else "add"
        if (call["response"]["status"] != 200 or not response["result"]["id"]
                or request["transaction"]["amount"] != AMOUNTS[STEPS.index(step)]
                or request["action"] != action):
            raise ValueError("Unexpected accounting exchange")
        return action


async def record(resume: str | None = None) -> None:
    """Record a complete cycle with a durable checkpoint before every browser action."""
    s = Settings(environment=Environment.STAGING)
    s.require_data_root()
    if (s.environment != Environment.STAGING or not s.owner_email or not s.owner_mobile
            or not s.workspace_slug or any((p / ".git").exists()
                                           for p in s.data_dir.resolve().parents)):
        raise ValueError("Expected configured staging outside the repository")
    if resume:
        datetime.strptime(resume, "%Y%m%d-%H%M%S")
    out = s.data_dir / "payment-workflows" / (resume or datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=bool(resume))
    print(out.name, flush=True)
    metadata = out / "run.json"
    if resume:
        prefix = json.loads(metadata.read_text())["prefix"]
    else:
        prefix = "Fake recording " + uuid4().hex[:12]
    source = Path(__file__).with_name("payment_workflow.js").read_text()
    wire = Capture(transport_for(s))
    fire = Capture(transport_for(s))
    fs = Firestore(s, transport=fire)
    try:
        async with PrincipleClient(s, transport=wire) as api:
            pid, iid = await target(api, fs, s)
            identity = {"prefix": prefix, "patient": pid, "invoice": iid}
            if resume:
                if json.loads(metadata.read_text()) != identity:
                    raise ValueError("Recorder invoice changed")
            else:
                metadata.write_text(json.dumps(identity))
            # A restored login can remove the password input during form submission.
            clean = s.model_copy(update={"data_root": out / uuid4().hex})
            async with browser.session(clean) as session:
                for idx, step in enumerate(STEPS):
                    path = out / step
                    if resume and path.exists():
                        state = path / "state"
                        if state.read_text() == "check":
                            trace_action(path / "trace.zip", step)
                            if step == "excess" and not json.loads(
                                    (path / "browser.json").read_text())["disabled"]:
                                raise ValueError("Overpayment guard not verified")
                            saved = await snapshot(api, fs, s, pid, iid)
                            verify(saved, EXPECTED[idx + 1], prefix)
                            (path / "verified.json").write_text(json.dumps(saved))
                            state.write_text(transition(state.read_text(), "verified"))
                        if state.read_text() != "done":
                            raise ValueError("Incomplete checkpoint")
                        continue
                    path.mkdir()
                    before = await snapshot(api, fs, s, pid, iid)
                    (path / "before.json").write_text(json.dumps(before))
                    verify(before, EXPECTED[idx], prefix)
                    amount = AMOUNTS[idx]
                    journal = path / "state"
                    journal.write_text(transition("ready", "submit"))
                    result = await browser.code(session, source, {
                        "patient": pid, "invoice": iid, "name": before["name"],
                        "reference": before["invoice"]["reference"], "slug": s.workspace_slug,
                        "note": f"{prefix} {amount}", "step": step, "amount": amount,
                        "balance": 129 - sum(EXPECTED[idx]), "trace": str(path / "trace.zip")})
                    (path / "browser.json").write_text(json.dumps(result))
                    trace_action(path / "trace.zip", step)
                    if step == "excess" and not result["disabled"]:
                        raise ValueError("Overpayment accepted by form")
                    after = await snapshot(api, fs, s, pid, iid)
                    (path / "after.json").write_text(json.dumps(after))
                    try:
                        verify(after, EXPECTED[idx + 1], prefix)
                    except ValueError:
                        # The transaction can precede its allocations and account totals.
                        for delay in (2, 5, 10):
                            await asyncio.sleep(delay)
                            saved = await snapshot(api, fs, s, pid, iid)
                            try:
                                verify(saved, EXPECTED[idx + 1], prefix)
                            except ValueError:
                                continue
                            (path / "verified.json").write_text(json.dumps(saved))
                            break
                        else:
                            raise
                    journal.write_text(transition(journal.read_text(), "verified"))
                    print(step, "verified", flush=True)
    finally:
        await fs.aclose()
        write_recordings([e for e in wire.exchanges + fire.exchanges
                          if not e.name.startswith("firebase/")], out / ("wire-" + uuid4().hex))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", required=True)
    parser.add_argument("--resume")
    asyncio.run(record(parser.parse_args().resume))
