"""Practice boundaries, response contracts and persistent incompatibility notices."""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from agents.tool_context import ToolContext
from pydantic import SecretStr

from dental_practice_admin.config import Environment, Settings
from dental_practice_admin.principle import (
    SEARCH_LAG,
    CallError,
    PrincipleClient,
    PrincipleError,
    api_tools,
)
from dental_practice_admin.storage import Storage
from tests.settings import API_URLS, fake_settings


def _context(name: str) -> ToolContext[None]:
    return ToolContext(context=None, tool_name=name, tool_call_id="fake-call", tool_arguments="{}")


@pytest.mark.parametrize("in_scope", [True, False])
async def test_patient_without_practice_field_requires_scoped_id_match(
    fake_settings: Settings, in_scope: bool,
) -> None:
    patient = {"id": "fake-patient", "name": "Fake Dummy", "email": "fake@example.invalid",
               "gender": "notSpecified", "address": "Fake address", "dateOfBirth": "2000-01-01",
               "status": "active"}
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/fake-patient"):
            return httpx.Response(200, json=patient)
        assert request.url.params["practiceId"] == fake_settings.practice_id
        assert request.url.params["name"] == patient["name"]
        return httpx.Response(200, json={"data": [patient] if in_scope else []})

    async with PrincipleClient(fake_settings, transport=httpx.MockTransport(respond)) as client:
        if in_scope:
            assert await client.call("getPatient", {"patientId": patient["id"]}) == patient
            tool = next(t for t in await api_tools(fake_settings, httpx.MockTransport(respond))
                        if t.name == "getPatient")
            result = await tool.on_invoke_tool(_context(tool.name),
                                              json.dumps({"patientId": patient["id"]}))
            assert json.loads(result) == {"result": patient}
        else:
            with pytest.raises(CallError, match="outside"):
                await client.call("updatePatient", {
                    **{k: v for k, v in patient.items() if k not in {"id", "status"}},
                    "patientId": patient["id"], "address": "Fake edit"})
    assert all(request.method == "GET" for request in requests)

async def test_generated_search_is_scoped_and_never_claims_a_patient_total(
    fake_settings: Settings,
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": []})

    tools = {t.name: t for t in await api_tools(fake_settings, httpx.MockTransport(respond))}
    result = json.loads(
        await tools["searchPatients"].on_invoke_tool(
            _context("searchPatients"),
            json.dumps({"name": "fake-patient", "dateOfBirth": None, "phoneNumber": None}),
        )
    )
    assert result == {"result": {"data": []}}
    assert requests[0].url.params["practiceId"] == fake_settings.practice_id
    assert requests[0].url.params["name"] == "fake-patient"
    assert "dateOfBirth" not in requests[0].url.params
    assert "listPractices" not in tools


@pytest.mark.parametrize(
    "arguments",
    [
        {"practiceId": "another-practice"},
        {"url": "https://example.com"},
        {"name": 42, "dateOfBirth": None, "phoneNumber": None},
        {"name": None, "dateOfBirth": "not-a-date", "phoneNumber": None},
    ],
)
async def test_invalid_tool_arguments_cannot_reach_principle(
    fake_settings: Settings,
    arguments: dict[str, Any],
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": []})

    tool = next(
        t
        for t in await api_tools(fake_settings, httpx.MockTransport(respond))
        if t.name == "searchPatients"
    )
    await tool.on_invoke_tool(_context(tool.name), json.dumps(arguments))
    assert not requests


def _production(tmp_path: Path) -> Settings:
    return fake_settings(tmp_path, environment=Environment.PRODUCTION,
                         api_base_url=API_URLS[Environment.PRODUCTION],
                         api_key=SecretStr("fake-key"), practice_id="fake-practice")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"data": "private patient data"}),
        httpx.Response(200, text="not JSON"),
        httpx.Response(405),
    ],
)
async def test_production_incompatibility_is_persistent_and_contains_no_record_values(
    tmp_path: Path,
    response: httpx.Response,
) -> None:
    settings = _production(tmp_path)
    async with PrincipleClient(
        settings, transport=httpx.MockTransport(lambda _: response)
    ) as client:
        for _ in range(2):
            with pytest.raises(PrincipleError):
                await client.get("searchPatients", query={"practiceId": "fake-practice"})
    store = Storage(settings.database_path)
    try:
        warnings = store.interface_warnings()
        assert len(warnings) == 1
        assert warnings[0]["operation"] == "searchPatients"
        assert "private patient data" not in json.dumps(warnings)
    finally:
        store.close()


@pytest.mark.parametrize("status", [401, 403, 429, 503])
async def test_access_and_service_failures_do_not_claim_an_interface_change(
    tmp_path: Path,
    status: int,
) -> None:
    settings = _production(tmp_path)
    async with PrincipleClient(
        settings,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(status, json={"message": "fake failure"})
        ),
    ) as client:
        with pytest.raises(PrincipleError):
            await client.get("searchPatients", query={"practiceId": "fake-practice"})
    store = Storage(settings.database_path)
    try:
        assert not store.interface_warnings()
    finally:
        store.close()


async def test_a_documented_not_found_does_not_claim_an_interface_change(tmp_path: Path) -> None:
    """An unknown patient is a 404 getPatient documents, not a changed API."""
    settings = _production(tmp_path)
    async with PrincipleClient(
        settings,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(404, json={"message": "fake not found"})
        ),
    ) as client:
        with pytest.raises(PrincipleError) as error:
            await client.get("getPatient", path_params={"patientId": "fake-missing"})
    assert error.value.status == 404
    store = Storage(settings.database_path)
    try:
        assert not store.interface_warnings()
    finally:
        store.close()


async def test_extra_response_fields_do_not_trigger_an_incompatibility(tmp_path: Path) -> None:
    settings = _production(tmp_path)
    async with PrincipleClient(
        settings,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"data": [], "newMetadata": "fake-extra"})
        ),
    ) as client:
        result = await client.get("searchPatients", query={"practiceId": "fake-practice"})
    assert result["data"] == []
    store = Storage(settings.database_path)
    try:
        assert not store.interface_warnings()
    finally:
        store.close()


@pytest.mark.parametrize("segment", ["..", "../another-practice", "x/y", "%2e%2e", "x?y=z"])
async def test_path_parameters_cannot_escape_the_generated_route(
    fake_settings: Settings,
    segment: str,
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": {}})

    tool = next(
        t
        for t in await api_tools(fake_settings, httpx.MockTransport(respond))
        if t.name == "getPractitioner"
    )
    await tool.on_invoke_tool(_context(tool.name), json.dumps({"practitionerId": segment}))
    assert not requests


def test_warning_only_resolves_after_a_different_released_interface(tmp_path: Path) -> None:
    store = Storage(tmp_path / "warnings.db")
    try:
        store.interface_warning("searchPatients", "release-one", "response_schema")
        store.resolve_interface_warning("searchPatients", "release-one")
        assert store.interface_warnings()
        store.resolve_interface_warning("searchPatients", "release-two")
        assert not store.interface_warnings()
    finally:
        store.close()



INVOICE = {
    "id": "fake-invoice", "reference": "INV-1", "status": "issued", "patientId": "fake-patient",
    "practice": {"id": "fake-practice", "name": "Fake"}, "items": [],
    "subtotal": 100, "tax": 0, "total": 100,
    "allocations": [{"allocatedAmount": 100, "target": {
        "type": "practitioner", "practitioner": {"id": "fake-dr", "name": "Dr Fake"}}}],
    "transactionAllocations": [],
    "createdAt": "2026-09-01T00:00:00+00:00", "updatedAt": "2026-09-01T00:00:00+00:00",
}


async def test_invoices_with_practitioner_allocations_are_read(fake_settings: Settings) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [INVOICE], "meta": {"limit": 100, "total": 1}})

    async with PrincipleClient(fake_settings, transport=httpx.MockTransport(respond)) as client:
        rows = [row async for row in client.rows("listInvoicesByDateRange")]
    assert [row["id"] for row in rows] == ["fake-invoice"]


def _transaction(invoice_id: str) -> dict[str, object]:
    return {"id": "fake-payment", "invoiceId": invoice_id, "patientId": "fake-patient",
            "practiceId": "fake-practice", "provider": "manual", "reference": "1",
            "type": "payment", "status": "complete", "amount": 50,
            "createdAt": "2026-09-01T00:00:00+00:00", "updatedAt": "2026-09-01T00:00:00+00:00"}


@pytest.mark.parametrize(("second_page", "accepted"), [("invoice-b", True), ("invoice-a", False)])
async def test_a_split_payment_is_one_row_per_invoice(
    fake_settings: Settings, second_page: str, accepted: bool,
) -> None:
    pages = [
        {"data": [_transaction("invoice-a")],
         "meta": {"limit": 1, "total": 1, "nextOffsetId": "2026-09-01T00:00:00+00:00"}},
        {"data": [_transaction(second_page)], "meta": {"limit": 1, "total": 1}},
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages["offsetId" in request.url.params])

    async with PrincipleClient(fake_settings, transport=httpx.MockTransport(respond)) as client:
        walk = client.rows("listTransactionsByDateRange", page_size=1)
        if accepted:
            assert len([row async for row in walk]) == 2
        else:
            with pytest.raises(PrincipleError):
                _ = [row async for row in walk]


async def test_a_new_patient_search_never_finds_is_refused_once_the_lag_has_passed(
    fake_settings: Settings,
) -> None:
    """Waiting out the search lag never brings a patient outside the practice into it."""
    patient = {"id": "fake-new", "name": "Fake Newcomer", "email": "fake@example.invalid",
               "gender": "notSpecified", "address": "", "dateOfBirth": "2000-01-01",
               "status": "active",
               "createdAt": (datetime.now(UTC) - SEARCH_LAG + timedelta(seconds=1)).isoformat()}

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/fake-new"):
            return httpx.Response(200, json=patient)
        return httpx.Response(200, json={"data": []})

    async with PrincipleClient(fake_settings, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(CallError, match="outside"):
            await client.call("getPatient", {"patientId": patient["id"]})


async def test_a_patient_just_renamed_is_read_once_search_catches_up(
    fake_settings: Settings,
) -> None:
    """Principle's search lags an update as it lags a create, so a rename is waited out too."""
    renamed = datetime.now(UTC).isoformat()
    patient = {"id": "fake-renamed", "name": "Fake Renamed", "email": "fake@example.invalid",
               "gender": "notSpecified", "address": "", "dateOfBirth": "2000-01-01",
               "status": "active",
               "createdAt": "2020-01-01T00:00:00+00:00", "updatedAt": renamed}
    searches = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal searches
        if request.url.path.endswith("/fake-renamed"):
            return httpx.Response(200, json=patient)
        searches += 1
        return httpx.Response(200, json={"data": [patient] if searches > 1 else []})

    async with PrincipleClient(fake_settings, transport=httpx.MockTransport(respond)) as client:
        read = await client.call("getPatient", {"patientId": patient["id"]})
    assert read["id"] == patient["id"]
