"""Bank reconciliation, Phase 1: every deposit, matched by hand (docs/bank-reconciliation.md).

Showing the page reads only this app's database. Fetch now reads Akahu and Principle into it.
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
from dental_practice_admin.config import Settings, current_settings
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
    try:
        statement = await akahu.statement(settings, since, bank)
        store.record_deposits(statement.deposits, statement.refreshed)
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


def open_items(store: Storage) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Payments no deposit covers yet, and unpaid invoices with what is still owed."""
    names = store.cached("patient")
    claimed = {f"{t}:{i}" for t, i in store.claimed_payments()}
    payments = [
        {"key": key, "patient": _name(names, p["patientId"]), "method": payment_method(p),
         "patient_id": p["patientId"],
         "named": bool(names.get(p["patientId"], {}).get("name")),
         "day": akahu.nz_day(p["createdAt"]), "cents": cents(p["amount"])}
        for key, p in store.cached("payment").items() if key not in claimed]
    invoices = []
    for invoice in store.cached("invoice").values():
        paid = sum(a["allocatedAmount"] for t in invoice["transactionAllocations"]
                   for a in t["allocations"])
        owed = cents(invoice["total"] - paid)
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


def copay_evidence(store: Storage, day: str, channel: str, difference: int
                   ) -> dict[str, Any] | None:
    """Explain a gap for review. A zero-dollar entry cannot settle an invoice."""
    if difference <= 0 or _stale(store.cache_mark("invoice")):
        return None
    # The insurer payment can already belong to a reconciled settlement.
    by_invoice: dict[str, list[dict[str, Any]]] = {}
    for payment in store.cached("payment").values():
        by_invoice.setdefault(payment["invoiceId"], []).append(payment)
    candidates = []
    for invoice in store.cached("invoice").values():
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
                               "reference": invoice["reference"], "total": total,
                               "insured": insured, "owed": difference})
    if len(candidates) > 1:
        return {"confidence": "ambiguous"}
    return candidates[0] if candidates else None


def suggestions_for(store: Storage, deposits: list[dict[str, Any]],
                    payments: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Offer one-click confirmation only after a successful, current fetch."""
    last = store.last_fetch()
    fresh = bool(last and not last[1] and not _stale(store.bank_refreshed())
                 and not _stale(store.cache_mark("payment")))
    sums = southern_cross_sums(deposits, payments) if fresh else {}
    coverage = store.cache_mark("payment_from")
    counts = Counter(card_day(d) for d in deposits)
    for d in deposits:
        card = card_day(d)
        if not card:
            continue
        channel, day = card
        d.pop("copay", None)
        d["channel"], d["card_day"] = card
        methods = CARD_METHODS[channel]
        rows = [p for p in payments if p["day"] == day and p["method"].casefold() in methods
                and p["cents"] != 0]
        d["card_rows"] = rows
        d["expected"] = sum(p["cents"] for p in rows)
        d["difference"] = d["amount_cents"] - d["expected"]
        if not day:
            d["warning"] = "Check the trading date in the reference."
        elif not fresh or not coverage or day < coverage:
            d["warning"] = "Payment history incomplete or out of date. Use Fetch now."
        elif counts[card] > 1:
            d["warning"] = "Several deposits cover this trading day. Check the terminal report."
        elif not rows:
            d["warning"] = "No unclaimed payments for this trading day."
        elif not all(p["named"] and p["cents"] > 0 for p in rows):
            d["warning"] = "Check the patient names and amounts in Principle."
        elif not d["difference"]:
            sums[d["akahu_id"]] = rows
        elif evidence := copay_evidence(store, day, channel, d["difference"]):
            d["copay"] = evidence
    return sums


@router.get("", response_class=HTMLResponse)
def page(request: Request, staff: CurrentStaff, configured: Configured, store: Store,
         tab: Literal["open", "matched", "excluded"] = "open") -> HTMLResponse:
    """Every deposit in one state: To reconcile, Reconciled or Excluded."""
    refreshed, read = store.bank_refreshed(), store.cache_mark("payment")
    deposits = store.deposits(tab)
    sums = suggestions_for(store, deposits, open_items(store)[0]) if tab == "open" else {}
    if tab == "matched":
        payments = store.cached("payment")
        for deposit in deposits:
            for match in deposit["matches"]:
                key = f"{match['principle_transaction_id']}:{match['invoice_id']}"
                if key in payments:
                    match["recorded"] = akahu.nz_day(payments[key]["createdAt"])
    return render(request, "reconcile.html", staff, configured, store, tab=tab,
                  deposits=deposits, sums=sums, names=store.cached("patient"),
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
    if card:
        invoices = []
        payments = [p for p in payments if p["cents"] > 0 and
                    p["method"].casefold() in CARD_METHODS[card[0]]]
        if not (q.strip() or recorded or amount or same):
            deposits = store.deposits("open")
            suggestions_for(store, deposits, payments)
            slip = next((d for d in deposits if d["akahu_id"] == akahu_id), None)
            if slip and not slip.get("warning"):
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
    if not (search or recorded or amount or card):
        payments = [p for p in payments
                    if abs(date.fromisoformat(p["day"]) - banked) <= NEAR]
    payments.sort(key=lambda p: (p["key"] not in selected, p["cents"] != deposit["amount_cents"],
                                 abs(date.fromisoformat(p["day"]) - banked), p["patient"]))
    repeated = any(p["cents"] == deposit["amount_cents"] and len(dates[p["patient_id"]]) > 1
                   for p in payments)
    return render(request, "reconcile_match.html", staff, configured, store, deposit=deposit,
                  repeated=repeated, recorded=recorded, amount=amount, card=card, selected=selected,
                  payments=payments, invoices=invoices, q=q)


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
    if body.sum_match:
        batch = suggestions_for(store, store.deposits("open"), payments).get(akahu_id)
        if not batch or body.items != [
                Ticked(payment=p["key"], cents=p["cents"]) for p in batch]:
            raise HTTPException(409, "The suggested match changed. Reload and review it.")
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
                            method="sum" if body.sum_match else "manual")
    except MatchRefusedError as error:
        raise HTTPException(409, str(error)) from None
    audit(configured, "deposit_matched", akahu_id=akahu_id, staff=staff.email,
          method="sum" if body.sum_match else "manual",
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
    return {"url": f"/reconcile?tab={body.status}"}
