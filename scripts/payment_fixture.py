"""Project the dedicated staging experiment into an identifier-free regression fixture."""

import argparse
import json
from pathlib import Path
from typing import Any

from scripts.record_payment_workflow import EXPECTED, STEPS, trace_action, verify

from dental_practice_admin.reconcile import payment_method


def project(data: dict[str, Any]) -> dict[str, Any]:
    """Keep financial values from the synthetic invoice and remove all person and site data."""
    inv = data["invoice"]
    tx = data["transactions"]
    ids = {p["id"]: f"tx-{idx}" for idx, p in enumerate(tx)}
    payments = []
    for p in tx:
        if payment_method(p) != "Direct Deposit" or p["status"] != "complete":
            raise ValueError("Unexpected payment")
        payments.append({
            "id": ids[p["id"]], "patientId": "fake", "invoiceId": "test",
            "type": "payment", "amount": p["amount"], "status": "complete",
            "description": f"test {int(p['amount'])}", "deleted": p["deleted"],
            "extendedData": {"transactionType": {"name": payment_method(p)}}})
    summary = data["profile"]["fields"]["accountSummary"]["mapValue"]["fields"]
    totals = {}
    for group, fields in (("paymentSummary", ("outstanding", "paymentsReceived")),
                          ("creditSummary", ("creditRemaining",))):
        totals[group] = {"mapValue": {"fields": {
            field: summary[group]["mapValue"]["fields"][field] for field in fields}}}
    return {
        "invoice": {"id": "test", "patientId": "fake", "status": inv["status"],
                    "total": inv["total"], "transactionAllocations": [
                        {"transactionId": ids[t["transactionId"]], "allocations": [
                            {"allocatedAmount": a["allocatedAmount"]} for a in t["allocations"]]}
                        for t in inv["transactionAllocations"]]},
        "transactions": payments,
        "profile": {"fields": {"accountSummary": {"mapValue": {"fields": totals}}}},
        "credits": [{"document": {"fields": {k: r["document"]["fields"][k]
                                            for k in ("deleted", "amount")}}}
                    for r in data["credits"] if "document" in r],
    }


def fixture(folder: Path) -> dict[str, Any]:
    """Validate each original checkpoint and trace before exporting the test cases."""
    prefix = json.loads((folder / "run.json").read_text())["prefix"]
    result = {}
    for index, step in enumerate(STEPS):
        path = folder / step
        if (path / "state").read_text() != "done":
            raise ValueError("Incomplete recording")
        action = trace_action(path / "trace.zip", step)
        if step == "excess" and not json.loads((path / "browser.json").read_text())["disabled"]:
            raise ValueError("Expected overpayment disabled")
        before = json.loads((path / "before.json").read_text())
        first = json.loads((path / "after.json").read_text())
        verify(before, EXPECTED[index], prefix)
        settled = path / "verified.json"
        after = json.loads(settled.read_text()) if settled.exists() else first
        verify(after, EXPECTED[index + 1], prefix)
        result[step] = {"action": action, "after": project(after)}
        if settled.exists():
            result[step]["immediate"] = project(first)
        elif step == "partial":
            # Retain a deterministic lag case even when the service responds immediately.
            lag = project(before)
            lag["transactions"] = project(after)["transactions"]
            result[step]["immediate"] = lag
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[1] / "tests" / "payment_cycle.json"
    output.write_text(json.dumps(fixture(args.folder), indent=2) + "\n", encoding="utf-8")
