"""A fake SMS bridge: the texts it gave up on, and the phone, reached through the real transport.

One implementation, two ways in, like `tests/fake_akahu/`:

    transport()                               an httpx transport for in-process tests
    uvicorn tests.fake_sms_bridge.server:app  a real HTTP server, for a process pointed at it
                                              by ADMIN_SMS_BRIDGE_URL

Shapes are SMS_Bridge's (github.com/corrin/SMS_Bridge): `/smsgateway/failed-sms` answers
`{"failed": [...]}` with only the failures no later text to the same number has cleared, and
`/smsgateway/phone-status` answers `{"up": bool, "detail": str}`. Both need `X-API-Key`.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2 as httpx

FAKE_SMS_BRIDGE_API_KEY = "sms_bridge_key_fake"


class FakeSmsBridgeUnhandledRequestError(NotImplementedError):
    """A call the fake bridge has no answer for: add it, rather than guessing."""


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def failure(message_id: str, patient_id: str | None, phone: str, hours_ago: float,
            reason: str = "phone Unknown for 4h") -> dict[str, Any]:
    """One text the bridge gave up on, in its shape; received an hour before it failed."""
    failed = datetime.now(UTC) - timedelta(hours=hours_ago)
    return {"principleMessageId": message_id, "patientId": patient_id,
            "patientPhoneNumber": phone, "receivedAt": _stamp(failed - timedelta(hours=1)),
            "failedAt": _stamp(failed), "attempts": 3, "reason": reason}


def seed() -> list[dict[str, Any]]:
    """A failure for a patient of the fake Principle.

    The bridge sends a null `patientId` when no patient has the number, but production has not
    been recorded sending one, so tests that need it build it with `failure`.
    """
    return [failure("fake-sms-001", "fake-patient-001", "+64210000001", 2)]


class FakeSmsBridge:
    """ASGI application over a mutable list of failures and the phone's state."""

    def __init__(self, failed: list[dict[str, Any]] | None = None, up: bool = True,
                 detail: str = "Call Centre: Connected, phone: Connected") -> None:
        self.failed = seed() if failed is None else failed
        self.up = up
        self.detail = detail
        self.reviews: dict[str, dict[str, Any]] = {}

    def review(self, path: str, headers: dict[str, str],
               decision: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        """Store one decision per open attempt. Never modify the send result."""
        if (headers.get("x-review-key") != "fake-local-review" or
                headers.get("x-api-key") != FAKE_SMS_BRIDGE_API_KEY):
            return 403, {}
        if path.rstrip("/") == "/smsgateway/reviews" and decision is None:
            return 200, {"items": [r["item"] for r in self.reviews.values()]}
        detail = self.reviews.get(path.split("/")[-1])
        if detail is None:
            return 404, {}
        if decision is None:
            return 200, detail
        item = detail["item"]
        if item["attempt"] != decision["attempt"] or item["status"] != "unconfirmed":
            return 409, {}
        if item["review"] is None:
            item["review"] = {"at": _stamp(datetime.now(UTC)), "reviewer": decision["reviewer"],
                              "reason": decision["reason"]}
        return 200, item["review"]

    def answer(self, path: str, headers: dict[str, str]) -> tuple[int, Any]:
        if headers.get("x-api-key") != FAKE_SMS_BRIDGE_API_KEY:
            return 401, {"title": "Unauthorized"}
        if path == "/smsgateway/failed-sms":
            return 200, {"failed": self.failed}
        if path == "/smsgateway/phone-status":
            if self.reviews:
                count = sum(r["item"]["review"] is None for r in self.reviews.values())
                return 200, {"up": self.up and not count, "detail": self.detail,
                             "operationalUp": self.up, "operationalDetail": self.detail,
                             "reviewCount": count}
            return 200, {"up": self.up, "detail": self.detail}
        raise FakeSmsBridgeUnhandledRequestError(f"no answer for {path}")

    async def __call__(self, scope: MutableMapping[str, Any],
                       receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
                       send: Callable[[MutableMapping[str, Any]], Awaitable[None]]) -> None:
        if scope["type"] != "http":
            raise FakeSmsBridgeUnhandledRequestError(f"serves http, not {scope['type']!r}")
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        if scope["path"].startswith("/smsgateway/reviews"):
            body = b""
            if scope["method"] == "POST":
                while True:
                    event = await receive()
                    body += event["body"]
                    if not event.get("more_body"):
                        break
            decision = json.loads(body) if body else None
            status, document = self.review(scope["path"], headers, decision)
        else:
            status, document = self.answer(scope["path"], headers)
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(document).encode()})


def transport(bridge: FakeSmsBridge | None = None) -> httpx.ASGITransport:
    """The fake bridge installed where the socket would be."""
    return httpx.ASGITransport(app=bridge if bridge is not None else FakeSmsBridge())


app = FakeSmsBridge()
