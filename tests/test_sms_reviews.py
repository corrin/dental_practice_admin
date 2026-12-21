"""Reception can decide on contact without claiming that the gateway sent a text."""
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Page, Route, expect
from pydantic import SecretStr

from dental_practice_admin import sms_bridge
from dental_practice_admin.app import create_app
from dental_practice_admin.config import Settings
from tests.fake_sms_bridge import FakeSmsBridge, transport
from tests.test_auth_boundary import configured

ORIGIN = "https://testserver"
ID = str(uuid4())
URL = "/sms-reviews/" + ID
FORM = {"attempt": "0", "reason": "contacted_separately", "reviewer": "forged@example.invalid"}


@pytest.fixture
def bridge() -> FakeSmsBridge:
    phone = FakeSmsBridge()
    when = "2026-12-20T23:30:00Z"
    phone.reviews[ID] = {
        "item": {"bridgeId": ID, "attempt": 0, "principleMessageId": "fake-message",
                 "phoneNumber": "fake-destination", "receivedAt": when,
                 "status": "unconfirmed", "review": None},
        "body": "<b>original</b>", "relatedAvailable": True, "historyAvailable": True,
        "later": [{"body": "later", "status": "sent", "receivedAt": when}],
        "timeline": [{"at": when, "event": name} for name in
                     ("submitted", "sending_held", "phone_timeout", "phone_refused",
                      "sending_resumed", "phone_ok", "incoming")]}
    return phone


@pytest.fixture
def setup(tmp_path: Path) -> Settings:
    return configured(tmp_path).model_copy(
        update={"sms_review_key": SecretStr("fake-local-review")})


@pytest.fixture
def client(setup: Settings, bridge: FakeSmsBridge,
           monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    app = create_app(setup)
    original = sms_bridge.review_client
    monkeypatch.setattr(sms_bridge, "review_client", lambda s: original(s, transport(bridge)))
    google = app.state.oauth.google
    google.load_server_metadata = AsyncMock(
        return_value={"authorization_endpoint": "https://accounts.fake.invalid/authorize"})
    google.fetch_access_token = AsyncMock(return_value={"userinfo": {
        "email": "staff@fake.invalid", "email_verified": True, "name": "Fake staff"}})
    with TestClient(app, base_url=ORIGIN) as browser:
        assert browser.get(URL).status_code == browser.post(URL, data=FORM).status_code == 401
        login = browser.get("/auth/login", follow_redirects=False)
        state, = parse_qs(urlsplit(login.headers["location"]).query)["state"]
        browser.get("/auth/callback", params={"state": state, "code": "synthetic"})
        yield browser


def test_decision_records_staff_and_preserves_evidence(client: TestClient,
                                                       bridge: FakeSmsBridge) -> None:
    assert "fake-destination" in client.get("/sms-reviews").text
    banner = client.get("/banners").text
    assert "1 text needs checking" in banner and "fake-destination" not in banner
    assert "Check the practice phone" not in banner
    page = client.get(URL)
    assert "no-store" in page.headers["cache-control"]
    assert "&lt;b&gt;original" in page.text and "later" in page.text
    assert "Phone timed out" in page.text and "Incoming text recorded" in page.text
    assert "Mon 21 Dec, 12:30 PM" in page.text
    assert "will not retry" in page.text
    assert bridge.reviews[ID]["item"]["review"] is None
    for _ in range(2):
        result = client.post(URL, data=FORM, headers={"Origin": ORIGIN})
        assert "staff@fake.invalid" in result.text and "forged" not in result.text
        assert "Contacted separately" in result.text and "Mark reviewed" not in result.text
        assert "Sending unconfirmed" in result.text
    assert "Contacted separately" in client.get("/sms-reviews").text
    assert "text needs checking" not in client.get("/banners").text


def test_rejects_forged_and_stale_reviews(client: TestClient, bridge: FakeSmsBridge) -> None:
    assert client.post(URL, data=FORM).status_code == 403
    foreign = {"Origin": "https://other.invalid"}
    assert client.post(URL, data=FORM, headers=foreign).status_code == 403
    client.headers["Origin"] = ORIGIN
    assert client.post(URL, data={"attempt": "0"}).status_code == 422
    assert client.post(URL, data={**FORM, "reason": "sent"}).status_code == 422
    assert "record changed" in client.post(URL, data={**FORM, "attempt": "1"}).text
    assert bridge.reviews[ID]["item"]["review"] is None


def test_missing_evidence_is_explicit(client: TestClient, bridge: FakeSmsBridge) -> None:
    bridge.reviews[ID].update(relatedAvailable=False, historyAvailable=False)
    page = client.get(URL)
    assert "Later texts are hidden" in page.text and ">later<" not in page.text
    assert "historical evidence is unavailable" in page.text
    bridge.reviews.clear()
    assert client.get(URL).status_code == 404


async def test_legacy_and_simultaneous_outage(setup: Settings, bridge: FakeSmsBridge) -> None:
    legacy = setup.model_copy(update={"sms_review_key": SecretStr("")})
    async with sms_bridge.SmsBridge(legacy, transport(bridge)) as old:
        assert not (await old.phone_status()).up
    async with sms_bridge.SmsBridge(setup, transport(bridge)) as new:
        for up in (True, False):
            bridge.up = up
            status = await new.phone_status()
            assert status.up is up and status.review_count == 1


def test_simultaneous_fault_and_two_reviews(client: TestClient, bridge: FakeSmsBridge) -> None:
    second = str(uuid4())
    bridge.reviews[second] = {"item": {**bridge.reviews[ID]["item"], "bridgeId": second}}
    client.app.state.phone_warning = True  # type: ignore[attr-defined]
    page = client.get("/sms-reviews").text
    assert "2 texts need checking" in page and "Check the practice phone" in page
    page = client.post(URL, data=FORM, headers={"Origin": ORIGIN}).text
    assert "1 text needs checking" in page and "Check the practice phone" in page
    assert bridge.reviews[second]["item"]["review"] is None


@pytest.mark.e2e
def test_banner_refresh_preserves_review_selection(page: Page, client: TestClient) -> None:
    def serve(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path == "/banners":
            route.fulfill(content_type="text/html", body='<div id="staff-banners">Update</div>')
            return
        response = client.get(path)
        route.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers["content-type"])

    page.route("**/*", serve)
    page.clock.install()
    page.goto(ORIGIN + URL)
    page.get_by_text("Show timeline").click()
    choice = page.get_by_label("No further contact needed")
    choice.check()
    page.clock.fast_forward(61_000)
    expect(page.locator("#staff-banners")).to_have_text("Update")
    expect(choice).to_be_checked()
    expect(page.get_by_text("Phone timed out", exact=False)).to_be_visible()


def test_unavailable_bridge_never_reports_success(client: TestClient, bridge: FakeSmsBridge,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    def offline(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(sms_bridge, "review_client", lambda _: httpx.AsyncClient(
        base_url=ORIGIN, transport=httpx.MockTransport(offline)))
    assert client.get(URL).status_code == client.get("/sms-reviews").status_code == 503
    result = client.post(URL, data=FORM, headers={"Origin": ORIGIN})
    assert result.status_code == 503 and "Reopen the review" in result.text
    assert bridge.reviews[ID]["item"]["review"] is None
    client.app.state.phone_unavailable = True  # type: ignore[attr-defined]
    assert "status unavailable" in client.get("/banners").text


def test_developer_identity_cannot_open_or_review(tmp_path: Path) -> None:
    from tests.settings import fake_settings

    config = fake_settings(tmp_path, sms_review_key=SecretStr("fake-local-review"))
    with TestClient(create_app(config)) as browser:
        assert browser.get(URL).status_code == 403
        browser.headers["Origin"] = "http://testserver"
        assert browser.post(URL, data=FORM).status_code == 403
