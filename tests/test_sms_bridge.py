"""The SMS bridge tells a task which patients' texts never went, and whether the phone is up."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import SecretStr

from dental_practice_admin.config import ConfigurationError, Settings
from dental_practice_admin.sms_bridge import SmsBridge
from tests.fake_sms_bridge import FakeSmsBridge, failure, transport
from tests.settings import fake_settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return fake_settings(tmp_path)


async def test_every_text_the_bridge_gave_up_on_is_listed_with_its_patient(
        settings: Settings) -> None:
    bridge = FakeSmsBridge([failure("message-a", "patient-a", "+64210000001", 2,
                                    reason="phone Unknown for 4h"),
                            failure("message-b", None, "+64210000002", 1)])
    async with SmsBridge(settings, transport(bridge)) as client:
        failed = await client.failed_texts()
    assert [(f.principle_message_id, f.patient_id, f.patient_phone_number) for f in failed] == [
        ("message-a", "patient-a", "+64210000001"), ("message-b", None, "+64210000002")]
    first = failed[0]
    assert (first.attempts, first.reason) == (3, "phone Unknown for 4h")
    assert first.received_at < first.failed_at < datetime.now(UTC)


async def test_no_failures_is_an_empty_list(settings: Settings) -> None:
    async with SmsBridge(settings, transport(FakeSmsBridge([]))) as client:
        assert await client.failed_texts() == []


async def test_only_consecutive_misses_warn_and_a_reply_clears_the_warning(
    settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("dental_practice_admin.sms_bridge.PHONE_INTERVAL", 0)
    replies = iter([True, False, True, False, None, True])

    async def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/smsgateway/phone-status"
        up = next(replies)
        if up is None:
            raise httpx.ConnectError("bridge unavailable")
        return httpx.Response(200, json={"up": up, "detail": "Synthetic"})

    async with SmsBridge(settings, httpx.MockTransport(answer)) as client:
        warnings = client.phone_warnings()
        async with asyncio.timeout(3):
            states = [await anext(warnings) for _ in range(4)]
            assert [s.up if s else None for s in states] == [True, True, None, True]
        await warnings.aclose()


async def test_production_pages_share_one_monitor_and_stop_it_on_shutdown(
    settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dental_practice_admin.app import _lifespan, create_app
    from dental_practice_admin.config import Environment

    app = create_app(settings)
    app.state.settings = settings.model_copy(update={"environment": Environment.PRODUCTION})
    monkeypatch.setattr("dental_practice_admin.principle.check_web_build", lambda _: None)
    phone = FakeSmsBridge(up=False)
    client = SmsBridge(settings, transport(phone))
    monkeypatch.setattr("dental_practice_admin.app.SmsBridge", lambda _: client)
    monkeypatch.setattr("dental_practice_admin.sms_bridge.PHONE_INTERVAL", 0)
    async with asyncio.timeout(3), _lifespan(app):
        while app.state.phone_warning is not True:
            await asyncio.sleep(0)
        phone.up = True
        while app.state.phone_warning is not False:
            await asyncio.sleep(0)
    assert client.client.is_closed


async def test_a_phone_that_is_down_says_so_and_why(settings: Settings) -> None:
    bridge = FakeSmsBridge(up=False, detail="Call Centre: Connected, phone: Unknown")
    async with SmsBridge(settings, transport(bridge)) as client:
        status = await client.phone_status()
    assert (status.up, status.detail) == (False, "Call Centre: Connected, phone: Unknown")


@pytest.mark.parametrize("missing", ["sms_bridge_url", "sms_bridge_api_key"])
async def test_without_the_bridges_settings_it_is_not_asked_and_the_refusal_names_them(
        settings: Settings, missing: str) -> None:
    unset = settings.model_copy(update={
        missing: SecretStr("") if missing == "sms_bridge_api_key" else ""})
    asked: list[str] = []

    async def record(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(500)

    async with SmsBridge(unset, httpx.MockTransport(record)) as client:
        with pytest.raises(ConfigurationError, match="ADMIN_SMS_BRIDGE_API_KEY"):
            await client.failed_texts()
        with pytest.raises(ConfigurationError, match="ADMIN_SMS_BRIDGE_URL"):
            await client.phone_status()
    assert asked == []


async def test_a_refused_key_raises(settings: Settings) -> None:
    wrong = settings.model_copy(update={"sms_bridge_api_key": SecretStr("revoked")})
    async with SmsBridge(wrong, transport()) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await client.failed_texts()


async def test_status_keeps_absolute_phone_times(settings: Settings) -> None:
    settings = settings.model_copy(update={"sms_review_key": SecretStr("fake-local-review")})

    async def answer(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "up": False, "detail": "Last ping 186s ago", "operationalUp": True,
            "operationalDetail": "Connected", "reviewCount": 1,
            "observedAt": "2026-12-20T23:03:06Z", "lastPingAt": "2026-12-20T23:00:00Z",
            "lastIncomingAt": None})

    async with SmsBridge(settings, httpx.MockTransport(answer)) as client:
        status = await client.phone_status()
    assert status.detail == "Connected"
    assert status.last_ping_at == datetime(2026, 12, 20, 23, tzinfo=UTC)
    assert status.observed_at == datetime(2026, 12, 20, 23, 3, 6, tzinfo=UTC)
    assert status.last_incoming_at is None
