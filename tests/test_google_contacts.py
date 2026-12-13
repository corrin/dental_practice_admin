from pathlib import Path

import httpx2 as httpx
import pytest
from scripts.record_principle_wire import Capture, covers, joined, recorded, shape_of

from dental_practice_admin.config import ConfigurationError, Environment, Settings
from dental_practice_admin.google_contacts import PEOPLE, reconcile, sync
from tests.fake_contacts import Directory
from tests.settings import fake_settings


def client(book: Directory) -> httpx.AsyncClient:
    """Exercise the HTTP client against an isolated directory."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=book.app), base_url=PEOPLE)


async def test_preview_and_repeat_leave_the_phone_unchanged() -> None:
    book = Directory()
    wanted = {f"+6421{i:07d}": f"Fake {i}" for i in range(201)}
    async with client(book) as api:
        assert (await reconcile(api, wanted, apply=False))["create"] == 201
        assert book.writes == 0
        await reconcile(api, wanted, apply=True)
        before = book.writes
        assert not any((await reconcile(api, wanted, apply=True)).values())
        assert book.writes == before
        assert "people/staff" not in book.reads


async def test_shared_number_is_renamed_and_only_departed_number_is_removed() -> None:
    book = Directory()
    async with client(book) as api:
        await reconcile(api, {"+641": "Smith: Jane, Tom", "+642": "Fake Test"}, apply=True)
        wanted = {"+641": "Jane Smith"}
        counts = {"create": 0, "rename": 1, "delete": 1}
        assert await reconcile(api, wanted, apply=False) == counts
        assert await reconcile(api, wanted, apply=True) == counts
        assert not any((await reconcile(api, wanted, apply=False)).values())
        assert len(book.people) == 2
        assert book.people["people/staff"] == {"memberships": []}


@pytest.mark.parametrize("risk", ["empty", "incomplete", "staff", "other group", "collision"])
async def test_unverified_ownership_or_missing_data_stops_all_writes(risk: str) -> None:
    book = Directory()
    async with client(book) as api:
        await reconcile(api, {"+641": "Jane Smith"}, apply=True)
        before = book.writes
        contact = next(p for p in book.people.values() if p.get("names"))
        if risk == "incomplete":
            book.extra_count = 1
        elif risk == "staff":
            del contact["clientData"]
        elif risk == "other group":
            contact["memberships"].append(
                {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/staff"}})
        elif risk == "collision":
            del book.groups[0]["clientData"]
        with pytest.raises(ValueError):
            await reconcile(api, {} if risk == "empty" else {"+642": "Fake Test"}, apply=True)
        assert book.writes == before


async def test_fake_principle_never_writes_to_the_real_phone(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        await sync(fake_settings(tmp_path), {"+641": "Fake Test"}, apply=True)


async def test_contact_recordings_cover_every_operation_without_the_token_exchange() -> None:
    capture = Capture(httpx.ASGITransport(app=Directory().app))
    async with httpx.AsyncClient(transport=capture, base_url=PEOPLE) as api:
        await reconcile(api, {"+641": "Jane Smith", "+642": "Fake Test"}, apply=True)
        await reconcile(api, {"+641": "Jane Jones"}, apply=True)
    assert {exchange.name for exchange in capture.exchanges} == {
        "google-contacts/" + operation for operation in (
            "listGroups", "createGroup", "getGroup", "batchGet",
            "batchCreateContacts", "updateContact", "deleteContact")}


@pytest.mark.integration
async def test_google_directory_matches_recorded_group_and_contact_shapes() -> None:
    settings = Settings(environment=Environment.PRODUCTION)
    capture = Capture(httpx.ASGITransport(app=Directory().app))
    async with httpx.AsyncClient(transport=capture, base_url=PEOPLE) as api:
        await reconcile(api, {"+641": "Jane Smith"}, apply=True)
        await reconcile(api, {"+641": "Jane Smith"}, apply=False)
    for exchange in capture.exchanges:
        responses = recorded(settings, exchange.name)
        assert responses, f"Missing recording for {exchange.name}"
        real = joined([shape_of(response) for response in responses])[0]
        simulated = httpx.Response(exchange.status, content=exchange.body).json()
        assert covers(real, shape_of(simulated)) == []
