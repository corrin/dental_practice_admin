"""Local bank reconciliation (docs/bank-reconciliation.md).

Showing the page reads only this app's database. Check again reads Akahu and Principle into it.
Principle is never written: a match records which payments or invoices a deposit was for, and
staff still key payments into Principle as they do today.
"""
from __future__ import annotations

import asyncio
import re
from collections import Counter
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

import httpx2 as httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from dental_practice_admin import akahu
from dental_practice_admin.app import local_time, render, storage
from dental_practice_admin.audit import Audit
from dental_practice_admin.auth import CurrentStaff
from dental_practice_admin.config import PRINCIPLE_WEB_URLS, Settings, current_settings
from dental_practice_admin.principle import CallError, PrincipleClient, PrincipleError
from dental_practice_admin.storage import MatchRefusedError, MatchRow, Storage

# Deposits are re-read from the oldest one still open, and never less than this far back.
FETCH_BACK = timedelta(days=14)
# Find & Match lists payments recorded this close to the deposit. Phase 0 found nearly every
# transfer already recorded in Principle within a week of reaching the bank.
NEAR = timedelta(days=7)
# Data older than this is shown in red: an expired bank connection is noticed the same day.
STALE = timedelta(days=2)
NAME_LOOKUPS = 8

router = APIRouter(prefix="/reconcile")
Configured = Annotated[Settings, Depends(current_settings)]
Store = Annotated[Storage, Depends(storage)]


def cents(amount: float) -> int:
    """Principle's dollar amounts as whole cents, so sums compare exactly."""
    return round(amount * 100)


async def fetch(settings: Settings, store: Storage,
                bank: httpx.AsyncBaseTransport | None = None,
                principle: httpx.AsyncBaseTransport | None = None) -> list[str]:
    """Read new deposits and Principle's changes; return what failed, also kept for the page."""
    oldest = store.oldest_open_deposit()
    since = date.today() - FETCH_BACK
    if oldest is not None:
        since = min(since, date.fromisoformat(oldest))
    problems = []
    received: set[str] = set()
    try:
        statement = await akahu.statement(settings, since, bank)
        store.record_deposits(statement.deposits, statement.refreshed)
        received = {d.akahu_id for d in statement.deposits}
    except (httpx.HTTPError, akahu.AkahuError) as error:
        problems.append(f"Akahu: {error}")
    try:
        oldest = store.oldest_open_deposit()
        if oldest:
            since = min(since, date.fromisoformat(oldest))
        await _read_principle(settings, store, since - NEAR, principle)
    except (PrincipleError, CallError, httpx.HTTPError) as error:
        problems.append(f"Principle: {error}")
    store.record_fetch(problems)
    if not problems:
        auto_reconcile(settings, store, received)
    return problems


async def _read_principle(settings: Settings, store: Storage, since: date,
                          transport: httpx.AsyncBaseTransport | None) -> None:
    """Bring the unpaid invoices, complete payments and patient names up to date.

    Each kind is read from where the last read began, by `updatedFrom`, so a fetch takes
    seconds once the first full read is done. An invoice that is no longer unpaid, or a payment
    no longer complete, leaves the cache.
    """
    async with PrincipleClient(settings, transport) as client:
        began = datetime.now(UTC).isoformat()
        mark = store.cache_mark("invoice")
        put, drop = [], []
        async for invoice in client.rows("listInvoicesByDateRange",
                                         query={"updatedFrom": mark} if mark else {}):
            if invoice["status"] == "issued":
                put.append((invoice["id"], invoice["patientId"], invoice))
            else:
                drop.append(invoice["id"])
        store.update_cache("invoice", put, drop, began)

        mark = store.cache_mark("payment")
        coverage = store.cache_mark("payment_from")
        if not coverage or since.isoformat() < coverage:
            mark = None
        start = datetime.combine(since, datetime.min.time(), akahu.NZ).isoformat()
        put, drop = [], []
        async for payment in client.rows(
                "listTransactionsByDateRange",
                query={"updatedFrom": mark} if mark else {"createdFrom": start}):
            key = f"{payment['id']}:{payment['invoiceId']}"
            if payment["type"] == "payment" and payment["status"] == "complete":
                put.append((key, payment["patientId"], payment))
            else:
                drop.append(key)
        store.update_cache("payment", put, drop, began)
        if not mark:
            store.update_cache("payment_from", [], [], since.isoformat())

        known = store.cached("patient")
        wanted = {row["patientId"] for kind in ("invoice", "payment")
                  for row in store.cached(kind).values()} - set(known)
        lookups = asyncio.Semaphore(NAME_LOOKUPS)

        async def name(patient: str) -> tuple[str, str, dict[str, Any]] | None:
            async with lookups:
                try:
                    found = await client.get("getPatient", path_params={"patientId": patient})
                except (PrincipleError, CallError):
                    # One record Principle sends in a shape its specification forbids must
                    # not stop the rest; it is retried on the next fetch.
                    return None
            return patient, patient, {"name": found["name"]}

        names = await asyncio.gather(*(name(patient) for patient in sorted(wanted)))
        store.update_cache("patient", [n for n in names if n is not None], [], None)


def _name(names: dict[str, dict[str, Any]], patient: str) -> str:
    return names[patient]["name"] if patient in names else f"Unreadable patient record {patient}"


def payment_method(payment: dict[str, Any]) -> str:
    """The method staff chose; `provider` is `manual` for every payment keyed at the desk."""
    kind = (payment.get("extendedData") or {}).get("transactionType")
    return str(kind["name"]) if kind else str(payment["provider"])


def invoice_balance(invoice: dict[str, Any]) -> int:
    """Outstanding cents after all transaction allocations."""
    paid = sum(a["allocatedAmount"] for t in invoice["transactionAllocations"]
               for a in t["allocations"])
    return cents(invoice["total"] - paid)


def open_items(store: Storage, *, include_claimed: bool = False
               ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Available payments and invoice balances. Account history includes linked payments."""
    names = store.cached("patient")
    claimed = {f"{t}:{i}" for t, i in store.claimed_payments()}
    payments = [
        {"key": key, "invoice_id": p["invoiceId"],
         "patient": _name(names, p["patientId"]), "method": payment_method(p),
         "patient_id": p["patientId"],
         "named": bool(names.get(p["patientId"], {}).get("name")),
         "day": akahu.nz_day(p["createdAt"]), "cents": cents(p["amount"])}
        for key, p in store.cached("payment").items() if include_claimed or key not in claimed]
    invoices = []
    for invoice in store.cached("invoice").values():
        owed = invoice_balance(invoice)
        if owed > 0:
            invoices.append({"key": invoice["id"], "patient_id": invoice["patientId"],
                             "patient": _name(names, invoice["patientId"]),
                             "reference": invoice["reference"],
                             "day": akahu.nz_day(invoice["createdAt"]), "cents": owed})
    return payments, sorted(invoices, key=lambda i: (i["patient"], i["day"]))


def _stale(stamp: str | None) -> bool:
    return stamp is None or datetime.now(UTC) - datetime.fromisoformat(stamp) > STALE


def southern_cross_sums(deposits: list[dict[str, Any]], payments: list[dict[str, Any]]
                        ) -> dict[str, list[dict[str, Any]]]:
    """Principle has no remittance number to distinguish identical settlements."""
    settlements = [d for d in deposits if re.search(
        r"\bSouthern\s*Cross?\b", d["description"], re.IGNORECASE)]
    counts = Counter((d["date"], d["amount_cents"]) for d in settlements)
    suggestions = {}
    for d in settlements:
        if counts[d["date"], d["amount_cents"]] != 1:
            continue
        prior = (date.fromisoformat(d["date"]) - timedelta(days=1)).isoformat()
        rows = [p for p in payments if p["day"] == prior
                and p["method"].casefold() == "southern cross"]
        if rows and all(p["named"] and p["cents"] > 0 for p in rows) and (
                sum(p["cents"] for p in rows) == d["amount_cents"]):
            suggestions[d["akahu_id"]] = rows
    return suggestions


CARD_METHODS = {
    "Smartpay": {"shift4", "credit card"},
    "Paymark": {"paymark eftpos", "paymark credit card", "eftpos"},
}


def card_day(d: dict[str, Any]) -> tuple[str, str] | None:
    """A Smartpay reference dates the takings even when settlement is delayed."""
    if (d["particulars"] or "").strip().casefold() == "paymark":
        return "Paymark", d["date"]
    if (d["code"] or "").strip().casefold() not in {"shift4", "smartpaysett"}:
        return None
    banked = date.fromisoformat(d["date"])
    ref = d["reference"] or ""
    match = re.search(r"(?:^|\s)(\d{1,2})/(\d{1,2})\s*$", ref)
    if match:
        day, month = map(int, match.groups())
        year = banked.year - int(month > banked.month)
        try:
            trading = date(year, month, day)
        except ValueError:
            return "Smartpay", ""
        if not timedelta(0) <= banked - trading <= NEAR:
            return "Smartpay", ""
    elif "/" in ref:
        return "Smartpay", ""
    else:
        trading = banked - timedelta(days=1)
    return "Smartpay", trading.isoformat()


def copay_evidence(invoices: list[dict[str, Any]], by_invoice: dict[str, list[dict[str, Any]]],
                   day: str, channel: str, difference: int
                   ) -> dict[str, Any] | None:
    """Explain a gap for review. A zero-dollar entry cannot settle an invoice."""
    if difference <= 0:
        return None
    candidates = []
    for invoice in invoices:
        if (invoice.get("deleted") or invoice.get("status") != "issued"
                or not invoice.get("issuedAt") or akahu.nz_day(invoice["issuedAt"]) != day):
            continue
        rows = by_invoice.get(invoice["id"], [])
        allocations = {t["transactionId"]: sum(cents(a["allocatedAmount"])
                                               for a in t["allocations"])
                       for t in invoice["transactionAllocations"]}
        if not rows or set(allocations) != {p["id"] for p in rows}:
            continue
        if any(p["patientId"] != invoice["patientId"] or p.get("deleted")
               or p.get("status") != "complete" or akahu.nz_day(p["createdAt"]) != day
               or cents(p["amount"]) != allocations[p["id"]] for p in rows):
            continue
        insurer = [p for p in rows if payment_method(p).casefold() == "southern cross"
                   and p["amount"] > 0]
        zeros = [p for p in rows if payment_method(p).casefold() in CARD_METHODS[channel]
                 and p["amount"] == 0]
        if len(insurer) != 1 or len(zeros) > 1 or len(rows) != 1 + len(zeros):
            continue
        insured = allocations[insurer[0]["id"]]
        total = cents(invoice["total"])
        if total - insured == difference:
            candidates.append({"confidence": "strong" if zeros else "possible",
                               "patient_id": invoice["patientId"], "invoice_id": invoice["id"],
                               "reference": invoice["reference"], "total": total,
                               "insured": insured, "owed": difference})
    if len(candidates) > 1:
        return {"confidence": "ambiguous"}
    return candidates[0] if candidates else None


def acc_review(deposits: list[dict[str, Any]], payments: list[dict[str, Any]]
               ) -> dict[str, list[dict[str, Any]]]:
    """Require a whole next-day batch and account for competing nearby receipts."""
    claims = [d for d in deposits if bank_fields(d)[0] == "acc claims"]
    counts = Counter(d["date"] for d in claims)
    days: dict[str, list[dict[str, Any]]] = {}
    for p in payments:
        if p["method"].casefold() in {"acc", "acc payment"}:
            days.setdefault(p["day"], []).append(p)
    balanced = {}
    for d in claims:
        day = (date.fromisoformat(d["date"]) + timedelta(days=1)).isoformat()
        rows = days.get(day, [])
        if (counts[d["date"]] == 1 and rows and all(p["named"] and p["cents"] > 0 for p in rows)
                and sum(p["cents"] for p in rows) == d["amount_cents"]):
            balanced[day] = d
    results = {}
    for day, d in balanced.items():
        banked = date.fromisoformat(d["date"])
        alternatives = [other for other, rows in days.items()
                        if other != day and abs(date.fromisoformat(other) - banked) <= NEAR
                        and (any(p["cents"] == d["amount_cents"] for p in rows)
                             or sum(p["cents"] for p in rows) == d["amount_cents"])]
        if any(other not in balanced or balanced[other]["amount_cents"] == d["amount_cents"]
               for other in alternatives):
            d["review"] = "Another ACC payment also fits. Check the remittance."
            continue
        d["label"] = "ACC"
        d["review"] = "All ACC payments recorded the next day. Check the remittance."
        if alternatives:
            d["review"] += " The other payment fits a separate full batch."
        results[d["akahu_id"]] = days[day]
    return results


def bank_fields(d: dict[str, Any]) -> tuple[str, ...]:
    """Preserve field boundaries so shared payers can distinguish recipients."""
    return tuple(" ".join((d[k] or "").casefold().split())
                 for k in ("particulars", "code", "reference"))


def transfer_review(store: Storage, deposits: list[dict[str, Any]], payments: list[dict[str, Any]],
                    by_invoice: dict[str, list[dict[str, Any]]], invoices: list[dict[str, Any]]
                    ) -> dict[str, list[dict[str, Any]]]:
    """Compare direct deposits with patient identity, bank details and invoice evidence."""
    history: dict[tuple[str, ...], set[str]] = {}
    for old in store.deposits("matched"):
        if len(old["matches"]) == 1 and old["reference"]:
            history.setdefault(bank_fields(old), set()).add(old["matches"][0]["patient_id"])
    names = store.cached("patient")
    bank_names: dict[str, set[str]] = {}
    initials: dict[str, set[str]] = {}
    for pid, person in names.items():
        parts = (person.get("name") or "").casefold().split()
        if len(parts) == 2:
            first, last = parts
            for form in (first + last, f"{last} {first}"):
                bank_names.setdefault(form, set()).add(pid)
            initials.setdefault(f"{first} {last[0]}", set()).add(pid)
    direct = [p for p in payments if p["named"] and p["method"].casefold() == "direct deposit"]
    candidates = []
    for d in deposits:
        if card_day(d) or not d["description"].casefold().startswith(
                ("direct credit", "automatic payment", "bill payment")):
            continue
        fields = bank_fields(d)
        if fields[0] == "acc claims":
            continue
        known = history.get(fields, set())
        joined = " ".join(filter(None, fields))
        full_names = {pid for pid, p in names.items() if len((p.get("name") or "").split()) >= 2
                      and p["name"].casefold() in (*fields, joined)}
        # A repeated full name can occupy all three fields. A different reference
        # must stay in the comparison, even when the payer's name matches.
        whole = fields[0] if fields[0] == fields[1] == fields[2] else joined
        alternate = bank_names.get(whole, set())
        partial = initials.get(fields[0], set()) if (
            d["description"].casefold().startswith("bill payment") and not any(fields[1:])
        ) else set()
        people = known | full_names | alternate | partial
        if len(people) != 1:
            if people:
                d["review"] = "Bank details point to different patients. Check the reference."
            continue
        patient = next(iter(people))
        ordinal = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", fields[1])
        remaining = re.fullmatch(r"\$?(\d+(?:\.\d{1,2})?)\s+remain(?:ing)?", fields[2])
        if not (known or alternate or partial):
            name = names[patient]["name"].casefold()
            if name != joined and (
                    (fields[2] and fields[2] != name and not remaining)
                    or (fields[1] and fields[1] != name and not ordinal)):
                d["review"] = "Check the reference and code before using the payer's name."
                continue
        d["review_patient"] = patient
        same = [p for p in direct if p["day"] == d["date"] and p["cents"] == d["amount_cents"]]
        rows = [p for p in same if p["patient_id"] == patient]
        if partial and (not rows or sum(
                p["day"] == d["date"] and p["cents"] == d["amount_cents"]
                and p["method"].casefold() == "direct deposit" for p in payments) != 1):
            d["review"] = "Check the surname. The first name and initial alone are inconclusive."
            continue
        if not rows:
            if patient in names:
                d["enter"] = names[patient]["name"]
                d["review"] = (f"Same bank details as {d['enter']}'s earlier payments."
                               if known else f"The bank name matches {d['enter']}.")
            continue
        if len(rows) > 1:
            d["review"] = "Multiple matching payments. Check the invoice."
            continue
        row = rows[0]
        reason = "Previous bank details" if known else "Full name"
        if partial:
            reason = "First name and surname initial"
        d["full_identity"] = bool(full_names or alternate) and not partial
        d["review"] = f"{reason}, date and amount agree."
        if ordinal:
            count = sum(payment_method(p).casefold() == "direct deposit" and
                        akahu.nz_day(p["createdAt"]) <= row["day"]
                        for p in by_invoice[row["invoice_id"]])
            if str(count) != ordinal[1]:
                d["review"] = "Check the instalment number against the invoice."
                continue
            d["review"] += f" Instalment {count}."
        if remaining:
            invoice = next((i for i in invoices if i["id"] == row["invoice_id"]), None)
            if (not invoice or invoice["patientId"] != patient or len(remaining[1]) > 15
                    or invoice_balance(invoice) != cents(float(remaining[1]))):
                d["review"] = "Check the remaining balance against the invoice."
                continue
            d["review"] += f" Invoice balance ${remaining[1]} agrees."
        candidates.append((d, row))
    counts = Counter(p["key"] for _, p in candidates)
    result = {}
    for d, row in candidates:
        if counts[row["key"]] > 1:
            d["review"] = "Multiple deposits fit the same payment. Check the reference."
        else:
            d["label"] = "Direct Deposit"
            result[d["akahu_id"]] = [row]
    return result


def is_fresh(store: Storage) -> bool:
    """The last check finished and both the bank and Principle are current."""
    last = store.last_fetch()
    return bool(last and not last[1] and not _stale(store.bank_refreshed())
                and not _stale(store.cache_mark("payment")))


def suggestions_for(store: Storage, deposits: list[dict[str, Any]],
                    payments: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Offer one-click confirmation only after a successful, current fetch."""
    fresh = is_fresh(store)
    for d in deposits:
        for key in ("review", "label", "review_patient", "warning", "copay", "enter", "moved"):
            d.pop(key, None)
    sums = southern_cross_sums(deposits, payments) if fresh else {}
    # Matched insurer payments and prior instalments still explain open balances.
    by_invoice: dict[str, list[dict[str, Any]]] = {}
    invoices = []
    if fresh:
        for payment in store.cached("payment").values():
            by_invoice.setdefault(payment["invoiceId"], []).append(payment)
        if not _stale(store.cache_mark("invoice")):
            invoices = list(store.cached("invoice").values())
        sums.update(acc_review(deposits, payments))
        sums.update(transfer_review(store, deposits, payments, by_invoice, invoices))
    coverage = store.cache_mark("payment_from")
    counts = Counter(card_day(d) for d in deposits)
    for d in deposits:
        card = card_day(d)
        if not card:
            continue
        channel, day = card
        d["channel"], d["card_day"] = card
        methods = CARD_METHODS[channel]
        rows = [p for p in payments if p["day"] == day and p["method"].casefold() in methods
                and p["cents"] != 0]
        d["card_rows"] = rows
        d["expected"] = sum(p["cents"] for p in rows)
        d["difference"] = d["amount_cents"] - d["expected"]
        if not day:
            d["warning"] = "Check the trading date in the reference."
        elif not fresh:
            d["warning"] = "Not checked yet. Press Check again."
        elif not coverage or day < coverage:
            d["warning"] = "Principle's payment history doesn't reach back to this day."
        elif counts[card] > 1:
            d["warning"] = "Several deposits cover this trading day. Check the terminal report."
        elif not rows:
            d["warning"] = "No unclaimed payments for this trading day."
        elif not all(p["named"] and p["cents"] > 0 for p in rows):
            d["warning"] = "Check the patient names and amounts in Principle."
        elif not d["difference"]:
            sums[d["akahu_id"]] = rows
        elif evidence := copay_evidence(invoices, by_invoice, day, channel, d["difference"]):
            d["copay"] = evidence
    # "Credit Card" counts as Smartpay, but staff also choose it for Paymark's credit cards:
    # the Smartpay deposit is then short exactly what the Paymark deposit is over.
    shortfall = {d["card_day"]: d for d in deposits if d.get("channel") == "Paymark"
                 and "warning" not in d and d["akahu_id"] not in sums and d["difference"] > 0}
    for d in deposits:
        paymark = shortfall.get(d.get("card_day", "")) if d.get("channel") == "Smartpay" else None
        if paymark and "warning" not in d and d["difference"] == -paymark["difference"]:
            fits = [p for p in d["card_rows"] if p["method"].casefold() == "credit card"
                    and p["cents"] == paymark["difference"]]
            d["moved"] = paymark["moved"] = {"cents": paymark["difference"],
                                             "payment": fits[0] if len(fits) == 1 else None}
    return sums


def holds(store: Storage, deposits: list[dict[str, Any]],
          sums: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
    """Why an exact match still needs a person, by deposit; the rest reconcile themselves."""
    payments = store.cached("payment")
    decided = {card_day(d) for status in ("matched", "excluded") for d in store.deposits(status)}
    claimed = store.claimed_payments()
    bank_counts = Counter((d["date"], d["amount_cents"]) for d in deposits)
    direct_counts = Counter((akahu.nz_day(p["createdAt"]), cents(p["amount"]))
                            for p in payments.values()
                            if payment_method(p).casefold() == "direct deposit")
    reasons = {}
    for d in deposits:
        if d["akahu_id"] not in sums:
            continue
        card = card_day(d)
        pair = (d["date"], d["amount_cents"])
        if d["method"] is not None:
            reasons[d["akahu_id"]] = "Someone unreconciled this deposit."
        elif card and card in decided:
            reasons[d["akahu_id"]] = ("Another deposit for this trading day is already"
                                      " reconciled. Check the terminal report.")
        # A balanced remainder can conceal a split day or an unresolved zero payment.
        elif card and any(
            payment_method(p).casefold() in CARD_METHODS[card[0]]
            and akahu.nz_day(p["createdAt"]) == card[1]
            and (p.get("deleted") or cents(p["amount"]) <= 0
                 or (p["id"], p["invoiceId"]) in claimed) for p in payments.values()
        ):
            reasons[d["akahu_id"]] = ("Principle has a $0.00, deleted or already matched card"
                                      " payment that day. Check the terminal report.")
        elif card or d.get("label") != "Direct Deposit":
            continue
        elif not d.get("full_identity"):
            reasons[d["akahu_id"]] = "Only the first name and surname initial match."
        elif bank_counts[pair] != 1:
            reasons[d["akahu_id"]] = "Another deposit has the same date and amount."
        elif direct_counts[pair] != 1:
            reasons[d["akahu_id"]] = ("Another Direct Deposit in Principle has the same date"
                                      " and amount.")
    return reasons


def auto_reconcile(settings: Settings, store: Storage, received: set[str]) -> None:
    """Link every exact match already recorded in Principle that nothing holds back."""
    deposits = store.deposits("open")
    payments = store.cached("payment")
    sums = suggestions_for(store, deposits, open_items(store)[0])
    held = holds(store, deposits, sums)
    for d in deposits:
        key = d["akahu_id"]
        if key not in received or key not in sums or key in held:
            continue
        rows = [MatchRow(p["patient_id"], p["invoice_id"], p["cents"], payments[p["key"]]["id"])
                for p in sums[key]]
        try:
            store.match_deposit(key, rows, "Bank reconciliation", method="automatic")
        except MatchRefusedError:
            continue
        audit(settings, "deposit_matched", akahu_id=key, staff="Bank reconciliation",
              method="automatic", matches=[asdict(row) for row in rows])


def short_day(day: str) -> str:
    """10 Dec, with the year only when it is not this year's."""
    parsed = date.fromisoformat(day)
    year = "" if parsed.year == datetime.now(akahu.NZ).year else f" {parsed.year}"
    return f"{parsed.day} {parsed:%b}{year}"


def dollars(amount: int) -> str:
    """Cents as $1,234.56."""
    return f"${amount / 100:,.2f}"


def todo(d: dict[str, Any], sums: dict[str, list[dict[str, Any]]],
         held: dict[str, str], fresh: bool) -> dict[str, Any]:
    """What one open deposit needs from a person: one instruction and its one button."""
    if not fresh:
        return {"say": "Not checked yet. Press Check again.",
                "detail": "The bank or Principle is out of date.", "primary": "find"}
    batch = sums.get(d["akahu_id"])
    if batch:
        if d.get("label") == "Direct Deposit":
            what = f"{batch[0]['patient']}'s Direct Deposit on {short_day(batch[0]['day'])}"
        else:
            kind = d.get("channel") or d.get("label") or "Southern Cross"
            what = (f"{len(batch)} {kind} payment{'s' if len(batch) != 1 else ''}"
                    f" on {short_day(batch[0]['day'])}")
        return {"say": f"Matches {what} exactly.", "detail": held.get(d["akahu_id"]),
                "primary": "ok", "batch": batch}
    if d.get("channel"):
        channel, day = d["channel"], d["card_day"]
        if d.get("warning"):
            return {"say": d["warning"], "primary": "done"}
        if moved := d.get("moved"):
            p = moved["payment"]
            say = (f"{p['patient']}'s {dollars(p['cents'])} Credit Card payment on"
                   f" {short_day(day)} went through Paymark.") if p else (
                f"{dollars(moved['cents'])} of Credit Card payments on {short_day(day)}"
                " went through Paymark.")
            return {"say": say, "primary": "done",
                    "detail": ("Amend it in Principle" if p else "Find them, amend each in"
                               " Principle") + " and set Transaction Type to Paymark Credit card,"
                              " then press Done."}
        gap = d["difference"]
        if gap > 0:
            hint = d.get("copay")
            return {"say": f"{dollars(gap)} of {short_day(day)} {channel} takings isn't in"
                           " Principle.",
                    "detail": "Find it on the terminal report, enter it in Principle,"
                              " then press Done.",
                    "copay": hint, "primary": "done"}
        return {"say": f"Principle has {dollars(-gap)} more {channel} than the bank for"
                       f" {short_day(day)}.",
                "detail": "Look for a payment entered twice, or one that was really cash."
                          " Fix it in Principle, then press Done.",
                "primary": "done"}
    if d.get("enter"):
        return {"say": f"Enter a {dollars(d['amount_cents'])} Direct Deposit for {d['enter']},"
                       f" dated {short_day(d['date'])}, in Principle.",
                "detail": d["review"] + " Then press Done.", "primary": "done"}
    return {"say": "Find out what this paid for.",
            "detail": d.get("review") or "No patient has this name or bank details.",
            "primary": "find"}


@router.get("", response_class=HTMLResponse)
def page(request: Request, staff: CurrentStaff, configured: Configured, store: Store,
         tab: Literal["open", "reconciled", "bank", "transactions"] = "open") -> HTMLResponse:
    """Open work, past decisions, every bank deposit, or every Principle payment."""
    refreshed, read = store.bank_refreshed(), store.cache_mark("payment")
    pending = store.deposits("open")
    transactions: list[dict[str, Any]] = []
    if tab == "bank":
        deposits = pending + store.deposits("matched") + store.deposits("excluded")
        deposits.sort(key=lambda d: (d["date"], d["akahu_id"]), reverse=True)
    elif tab == "transactions":
        deposits = []
        linked = {f"{m['principle_transaction_id']}:{m['invoice_id']}": d
                  for d in store.deposits("matched") for m in d["matches"]
                  if m["principle_transaction_id"]}
        transactions, _ = open_items(store, include_claimed=True)
        for p in transactions:
            p["bank"] = linked.get(p["key"])
        transactions.sort(key=lambda p: p["day"], reverse=True)
    elif tab == "open":
        deposits = sorted(pending, key=lambda d: (d["date"], d["akahu_id"]))
        sums = suggestions_for(store, deposits, open_items(store)[0])
        held, fresh = holds(store, deposits, sums), is_fresh(store)
        for d in deposits:
            d["todo"] = todo(d, sums, held, fresh)
    else:
        deposits = store.deposits("matched") + store.deposits("excluded")
        deposits.sort(key=lambda d: (d["date"], d["akahu_id"]), reverse=True)
        payments = store.cached("payment")
        for deposit in deposits:
            for match in deposit["matches"]:
                key = f"{match['principle_transaction_id']}:{match['invoice_id']}"
                if key in payments:
                    match["recorded"] = short_day(akahu.nz_day(payments[key]["createdAt"]))
    slug = configured.workspace_slug
    patients_url = (f"{PRINCIPLE_WEB_URLS[configured.environment]}/{slug}/patients"
                    if re.fullmatch(r"[a-z0-9-]+", slug) else None)
    return render(request, "reconcile.html", staff, configured, store, tab=tab,
                  patients_url=patients_url, pending=len(pending), deposits=deposits,
                  transactions=transactions,
                  names=store.cached("patient"), short_day=short_day,
                  refreshed=local_time(refreshed), bank_stale=_stale(refreshed),
                  principle_read=local_time(read), principle_stale=_stale(read),
                  last_fetch=store.last_fetch())


@router.post("/fetch")
async def fetch_now(staff: CurrentStaff, configured: Configured) -> dict[str, list[str]]:
    """Fetch now. The store is opened here, on the thread that uses it, as in /chatkit."""
    store = Storage(configured.database_path)
    try:
        return {"problems": await fetch(configured, store)}
    finally:
        store.close()


@router.get("/{akahu_id}", response_class=HTMLResponse)
def find_and_match(request: Request, akahu_id: str, staff: CurrentStaff,
                   configured: Configured, store: Store, q: str = "", recorded: str = "",
                   amount: str = "", same: bool = False) -> HTMLResponse:
    """Xero's Find & Match: payments already in Principle first, then unpaid invoices."""
    deposit = store.deposit(akahu_id)
    if deposit is None:
        raise HTTPException(404)
    payments, invoices = open_items(store)
    banked = date.fromisoformat(deposit["date"])
    card = card_day(deposit)
    selected: set[str] = set()
    deposits = store.deposits("open")
    suggestions = suggestions_for(store, deposits, payments)
    slip = next((d for d in deposits if d["akahu_id"] == akahu_id), {})
    preferred = {p["key"] for p in suggestions.get(akahu_id, [])} if not card else set()
    patient = slip.get("review_patient")
    if card:
        invoices = []
        payments = [p for p in payments if p["cents"] > 0 and
                    p["method"].casefold() in CARD_METHODS[card[0]]]
        if slip and not (q.strip() or recorded or amount or same or slip.get("warning")):
            selected = {p["key"] for p in slip["card_rows"]}
    if same:
        recorded = deposit["date"]
        amount = f"{deposit['amount_cents'] / 100:.2f}"
    dates: dict[str, set[str]] = {}
    for payment in payments:
        if payment["cents"] == deposit["amount_cents"]:
            dates.setdefault(payment["patient_id"], set()).add(payment["day"])
    search = q.strip().lower()
    if search:
        def found(row: dict[str, Any]) -> bool:
            text = " ".join(str(v) for v in row.values()) + f" {row['cents'] / 100:.2f}"
            return search in text.lower()
        payments, invoices = [p for p in payments if found(p)], [i for i in invoices if found(i)]
    if recorded:
        payments = [p for p in payments if p["day"] == recorded]
    if amount:
        if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", amount):
            raise HTTPException(422, "Enter a payment amount in dollars and cents.")
        requested = cents(float(amount))
        payments = [p for p in payments if p["cents"] == requested]
    for p in payments:
        p["repeat"] = (p["patient_id"] == patient and p["cents"] == deposit["amount_cents"]
                       and p["method"].casefold() == "direct deposit"
                       and p["day"] != deposit["date"])
    if not (search or recorded or amount or card):
        payments = [p for p in payments if abs(date.fromisoformat(p["day"]) - banked) <= NEAR
                    or p["repeat"]]
    invoices.sort(key=lambda i: i["patient_id"] != patient)
    payments.sort(key=lambda p: (p["key"] not in selected, p["key"] not in preferred,
                                 p["cents"] != deposit["amount_cents"],
                                 p["patient_id"] != patient,
                                 abs(date.fromisoformat(p["day"]) - banked), p["patient"]))
    repeated = any(p["cents"] == deposit["amount_cents"] and len(dates[p["patient_id"]]) > 1
                   for p in payments)
    return render(request, "reconcile_match.html", staff, configured, store, deposit=deposit,
                  repeated=repeated, recorded=recorded, amount=amount, card=card, selected=selected,
                  payments=payments, invoices=invoices, q=q, review=slip.get("review"),
                  preferred=preferred, review_patient=patient)


class Ticked(BaseModel):
    """One ticked row: a payment by its key, or an invoice with the amount it is paid."""

    payment: str | None = None
    invoice: str | None = None
    cents: int


class Match(BaseModel):
    """Everything ticked on Find & Match."""

    items: list[Ticked]
    sum_match: bool = False


def audit(settings: Settings, event: str, **values: Any) -> None:
    """Every decision on a deposit, so undoing one never loses who made it."""
    Audit(settings, "bank-reconciliation").write(event, **values)


@router.post("/{akahu_id}/match")
def match(akahu_id: str, body: Match, staff: CurrentStaff, configured: Configured,
          store: Store) -> dict[str, str]:
    """Record what a deposit was for, checked against the cache rather than the browser."""
    payments, invoices = open_items(store)
    deposit = store.deposit(akahu_id)
    card = card_day(deposit) if deposit else None
    if card:
        invoices = []
        payments = [p for p in payments if p["method"].casefold() in CARD_METHODS[card[0]]]
    method: Literal["manual", "sum", "suggested"] = "manual"
    if body.sum_match:
        deposits = store.deposits("open")
        batch = suggestions_for(store, deposits, payments).get(akahu_id)
        if not batch or body.items != [
                Ticked(payment=p["key"], cents=p["cents"]) for p in batch]:
            raise HTTPException(409, "The suggested match changed. Reload and review it.")
        method = "suggested" if batch[0]["method"].casefold() == "direct deposit" else "sum"
    open_payments = {p["key"]: p for p in payments}
    owed = {i["key"]: i for i in invoices}
    rows = []
    cached_payments = store.cached("payment")
    for item in body.items:
        if item.payment is not None and item.invoice is None:
            payment = open_payments.get(item.payment)
            if payment is None or payment["cents"] != item.cents:
                raise HTTPException(409, "That payment is no longer open.")
            cached = cached_payments[item.payment]
            rows.append(MatchRow(patient_id=cached["patientId"], invoice_id=cached["invoiceId"],
                                 amount_cents=item.cents,
                                 principle_transaction_id=cached["id"]))
        elif item.invoice is not None and item.payment is None:
            invoice = owed.get(item.invoice)
            if invoice is None or item.cents > invoice["cents"]:
                raise HTTPException(409, "That invoice no longer owes that much.")
            rows.append(MatchRow(patient_id=invoice["patient_id"], invoice_id=item.invoice,
                                 amount_cents=item.cents, principle_transaction_id=None))
        else:
            raise HTTPException(422, "Tick a payment or an invoice.")
    try:
        store.match_deposit(akahu_id, rows, staff.email,
                            method=method)
    except MatchRefusedError as error:
        raise HTTPException(409, str(error)) from None
    audit(configured, "deposit_matched", akahu_id=akahu_id, staff=staff.email,
          method=method,
          matches=[asdict(row) for row in rows])
    return {"url": "/reconcile"}


class Exclusion(BaseModel):
    """Why a deposit is not a patient payment."""

    reason: str


@router.post("/{akahu_id}/exclude")
def exclude(akahu_id: str, body: Exclusion, staff: CurrentStaff, configured: Configured,
            store: Store) -> dict[str, str]:
    """Not a patient payment, like QuickBooks' Exclude; the reason is required."""
    try:
        store.exclude_deposit(akahu_id, body.reason, staff.email)
    except MatchRefusedError as error:
        raise HTTPException(409, str(error)) from None
    audit(configured, "deposit_excluded", akahu_id=akahu_id, staff=staff.email,
          reason=body.reason)
    return {"url": "/reconcile"}


class Reopening(BaseModel):
    """The state a deposit is being taken back out of."""

    status: Literal["matched", "excluded"]


@router.post("/{akahu_id}/reopen")
def reopen(akahu_id: str, body: Reopening, staff: CurrentStaff, configured: Configured,
           store: Store) -> dict[str, str]:
    """Unreconcile a match or undo an exclusion. Principle is never touched."""
    undone = next((d for d in store.deposits(body.status) if d["akahu_id"] == akahu_id), None)
    try:
        store.reopen_deposit(akahu_id, body.status)
    except MatchRefusedError as error:
        raise HTTPException(409, str(error)) from None
    audit(configured, "deposit_reopened", akahu_id=akahu_id, staff=staff.email, undone=undone)
    return {"url": "/reconcile?tab=reconciled"}
