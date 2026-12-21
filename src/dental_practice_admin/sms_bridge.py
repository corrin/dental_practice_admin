"""The practice's SMS bridge (github.com/corrin/SMS_Bridge), which sends Principle's texts.

Principle hands each outbound text to the bridge, which sends it from the practice phone. It
retries a text that fails, and keeps one it has given up on until a later text to the same
number goes through. Bridge calls need the bridge's `BRIDGE_API_KEY` as `X-API-Key`.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from types import TracebackType
from typing import Literal
from uuid import UUID

import httpx2 as httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from dental_practice_admin.audit import observed
from dental_practice_admin.config import Settings

PHONE_INTERVAL = 60


class FailedText(BaseModel):
    """A text to a patient the bridge gave up sending."""

    model_config = ConfigDict(alias_generator=to_camel, frozen=True)

    principle_message_id: str
    # None when no Principle patient has the number.
    patient_id: str | None
    patient_phone_number: str
    received_at: AwareDatetime
    failed_at: AwareDatetime
    attempts: int
    reason: str


class _FailedTexts(BaseModel):
    failed: list[FailedText]


class PhoneStatus(BaseModel):
    """Whether texts can go out now: the phone, Call Centre, and the bridge not stuck."""

    model_config = ConfigDict(frozen=True)

    up: bool
    detail: str
    review_count: int = Field(default=0, ge=0)


class _Status(PhoneStatus):
    operational_up: bool | None = Field(default=None, alias="operationalUp")
    operational_detail: str | None = Field(default=None, alias="operationalDetail")
    pending: int | None = Field(default=None, alias="reviewCount", ge=0)


Reason = Literal["no_further_contact", "contacted_separately"]


class Decision(BaseModel):
    """A staff decision, independent of handset status."""

    at: AwareDatetime
    reviewer: str
    reason: Reason


class ReviewItem(BaseModel):
    """A single gateway attempt and its review, if recorded."""

    model_config = ConfigDict(alias_generator=to_camel)
    bridge_id: UUID
    attempt: int = Field(ge=0)
    principle_message_id: str
    phone_number: str
    received_at: AwareDatetime
    status: str
    review: Decision | None


class ReviewList(BaseModel):
    """Open and reviewed attempts retained by the bridge."""

    items: list[ReviewItem]


class LaterText(BaseModel):
    """Later outbound text matched by the bridge on patient and number."""

    received_at: AwareDatetime = Field(alias="receivedAt")
    body: str
    status: str


class Incident(BaseModel):
    """A timestamped event without raw phone logs."""

    at: AwareDatetime
    event: str


class ReviewDetail(BaseModel):
    """One text with the available evidence for reception."""

    model_config = ConfigDict(alias_generator=to_camel)
    item: ReviewItem
    body: str
    later: list[LaterText]
    timeline: list[Incident]
    history_available: bool
    related_available: bool


class SmsBridge:
    """Client for phone checks."""

    def __init__(self, settings: Settings,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.client = httpx.AsyncClient(
            base_url=settings.sms_bridge_url, transport=transport, timeout=60,
            headers={"X-API-Key": settings.sms_bridge_api_key.get_secret_value()})

    @observed("sms_bridge.failed_texts")
    async def failed_texts(self) -> list[FailedText]:
        """Every text given up on that no later text to the same number has made up for."""
        self.settings.require_sms_bridge()
        response = (await self.client.get("/smsgateway/failed-sms")).raise_for_status()
        return _FailedTexts.model_validate_json(response.content).failed

    @observed("sms_bridge.phone_status")
    async def phone_status(self) -> PhoneStatus:
        """The phone's state, read live by the bridge."""
        self.settings.require_sms_bridge()
        response = (await self.client.get("/smsgateway/phone-status")).raise_for_status()
        status = _Status.model_validate_json(response.content)
        if (self.settings.sms_review_key.get_secret_value() and status.operational_up is not None
                and status.operational_detail is not None and status.pending is not None):
            return PhoneStatus(up=status.operational_up, detail=status.operational_detail,
                               review_count=status.pending)
        return PhoneStatus(up=status.up, detail=status.detail)

    async def phone_warnings(self) -> AsyncGenerator[PhoneStatus | None]:
        """Keep the last scheduled result until a success or two consecutive misses."""
        misses = 0
        while True:
            try:
                async with asyncio.timeout(10):
                    status = await self.phone_status()
            except (TimeoutError, httpx.HTTPError, ValueError):
                status = None
            misses = 0 if status and status.up else misses + 1
            if misses != 1:
                yield status
            await asyncio.sleep(PHONE_INTERVAL)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def __aenter__(self) -> SmsBridge:
        return self

    async def __aexit__(self, kind: type[BaseException] | None, error: BaseException | None,
                        traceback: TracebackType | None) -> None:
        await self.aclose()



def review_client(settings: Settings,
                  transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """Only send the review credential directly to the local listener."""
    settings.require_sms_bridge()
    return httpx.AsyncClient(
        base_url="http://127.0.0.1:5171/smsgateway/reviews/", trust_env=False, timeout=10,
        transport=transport,
        headers={"X-API-Key": settings.sms_bridge_api_key.get_secret_value(),
                 "X-Review-Key": settings.sms_review_key.get_secret_value()})
