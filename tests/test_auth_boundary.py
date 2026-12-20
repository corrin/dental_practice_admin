"""Authentication protects every route, independently of the data and model providers."""

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dental_practice_admin import auth
from dental_practice_admin.app import create_app
from dental_practice_admin.config import ConfigurationError, Environment, Settings, SignIn
from dental_practice_admin.storage import Coverage, Outcome, Storage
from tests.settings import API_URLS, fake_settings


def configured(tmp_path: Path, environment: Environment = Environment.FAKE) -> Settings:
    return fake_settings(
        tmp_path,
        environment=environment,
        api_base_url=API_URLS[environment],
        api_key=SecretStr("fake-review-key"),
        practice_id="fake-review-practice",
        sign_in=SignIn.GOOGLE,
        session_secret=SecretStr("fake-session-secret"),
        google_client_id="fake-google-client",
        google_client_secret=SecretStr("fake-secret"),
        staff_emails="staff@fake.invalid",
        openai_api_key=SecretStr("fake-ai-key"),
        ui_email="fake@fake.invalid",
        ui_password=SecretStr("fake-password"),
        firebase_key="fake-key",
        firebase_project="principle-staging" if environment is Environment.STAGING else "principle",
        firestore_root="organisations/fake/brands/fake",
        workspace="Synthetic workspace",
        workspace_slug="fake",
        google_maps_api_key=SecretStr("fake-maps-key"),
    )


def decisions(log: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [json.loads(line.removeprefix("security ")) for line in log.messages
            if line.startswith("security ")]


def test_every_route_requires_identity_including_new_routes(tmp_path: Path) -> None:
    settings = configured(tmp_path)
    store = Storage(settings.database_path)
    run = store.start_run("daily_diary", "fake-test", "fake")
    store.finish_run(run, Outcome.SUCCEEDED, Coverage.COMPLETE, "fake-private-report")
    store.close()
    app = create_app(settings)

    writes = []

    @app.post("/future-feature", include_in_schema=False)
    def future_feature(payload: dict[str, str]) -> None:
        writes.append(payload)

    with TestClient(app) as client:
        public_gets = {"/health", "/auth/login", "/auth/callback"}
        for template, operations in app.openapi()["paths"].items():
            path = re.sub(r"\{[^}]+\}", "1", template)
            for method in operations:
                if method == "get" and template in public_gets:
                    continue
                response = client.request(method, path, follow_redirects=False)
                assert response.status_code == 401, (method, template)
        for path in ["/", "/chat", f"/runs/{run}", "/docs", "/openapi.json", "/redoc"]:
            assert client.get(path).status_code == 401
        assert client.post("/future-feature", json={"note": "synthetic"}).status_code == 401
        assert client.post("/future-feature", content=b"invalid json").status_code == 401
        assert not writes
        assert client.post("/chatkit", json={}).status_code == 401
        assert client.post("/health").status_code == 401
        assert client.get("/auth/logout").status_code == 401
        health = client.get("/health")
        assert health.status_code == 200
        assert set(health.json()) == {"status", "principle", "baseUrl"}
        assert (
            client.get("/", headers={"Accept": "text/html"}, follow_redirects=False).headers[
                "location"
            ]
            == "/auth/login"
        )


@pytest.mark.parametrize("environment", list(Environment))
def test_google_login_works_independently_of_principle(
    tmp_path: Path, environment: Environment, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(configured(tmp_path, environment))
    google = app.state.oauth.google
    google.load_server_metadata = AsyncMock(
        return_value={"authorization_endpoint": "https://accounts.fake.invalid/authorize"}
    )
    google.fetch_access_token = AsyncMock(
        return_value={
            "userinfo": {
                "email": "staff@fake.invalid",
                "email_verified": True,
                "name": "Fake staff",
            }
        }
    )
    with TestClient(app, base_url="https://testserver") as client:
        login = client.get("/auth/login", follow_redirects=False)
        state, = parse_qs(urlsplit(login.headers["location"]).query)["state"]
        params = {"state": state, "code": "synthetic"}
        with TestClient(app, base_url="https://testserver") as other:
            assert other.get("/auth/callback", params=params).status_code == 400
            event, = decisions(caplog)
            assert event["reason"] == "google_sign_in_failed"
            assert event["error"] == "MismatchingStateError"
            assert state not in str(event) and "synthetic" not in str(event)
            google.fetch_access_token.assert_not_awaited()
            assert other.get("/").status_code == 401
        callback = client.get("/auth/callback", params=params, follow_redirects=False)
        assert callback.status_code == 307
        assert client.get("/").status_code == 200
        assert client.get("/auth/logout", follow_redirects=False).status_code == 307
        assert client.get("/").status_code == 401


def test_a_sign_in_ends_a_working_day_after_it_began_however_often_an_open_page_polls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1_800_000_000.0]
    monkeypatch.setattr(auth, "now", lambda: clock[0])
    app = create_app(configured(tmp_path))
    app.state.oauth.google.authorize_access_token = AsyncMock(return_value={"userinfo": {
        "email": "staff@fake.invalid", "email_verified": True, "name": "Fake staff"}})
    with TestClient(app, base_url="https://testserver") as client:
        client.get("/auth/callback", follow_redirects=False)
        while clock[0] < 1_800_000_000.0 + auth.SESSION_MAX_AGE_SECONDS - 300:
            assert client.get("/banners").status_code == 200
            clock[0] += 300
        clock[0] += 600
        assert client.get("/banners").status_code == 401


def test_developer_identity_is_explicit_visible_and_forbidden_in_production(tmp_path: Path) -> None:
    settings = configured(tmp_path).model_copy(update={"sign_in": SignIn.DEVELOPER})
    with TestClient(create_app(settings)) as client:
        for path in ["/", "/chat"]:
            page = client.get(path)
            assert "GOOGLE LOGIN DISABLED" in page.text
            assert "Sign out" not in page.text
    settings = configured(tmp_path, Environment.PRODUCTION).model_copy(
        update={"sign_in": SignIn.DEVELOPER}
    )
    with pytest.raises(ConfigurationError):
        create_app(settings)


def test_settings_do_not_change_until_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_SIGN_IN", "google")
    app = create_app(configured(tmp_path))
    with TestClient(app) as client:
        monkeypatch.setenv("ADMIN_SIGN_IN", "developer")
        assert client.get("/").status_code == 401


@pytest.mark.parametrize(
    "email,verified", [("outsider@fake.invalid", True), ("staff@fake.invalid", False)]
)
def test_google_identity_must_be_verified_and_allowed(
    tmp_path: Path, email: str, verified: bool, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(configured(tmp_path))
    app.state.oauth.google.authorize_access_token = AsyncMock(
        return_value={
            "userinfo": {"email": email, "email_verified": verified, "name": "Fake staff"}
        }
    )
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/auth/callback").status_code == 403
        assert client.get("/").status_code == 401
        refusal, anonymous = decisions(caplog)
        assert refusal["reason"] == ("account_not_allowed" if verified else "email_unverified")
        assert refusal["claimed_email"] == email
        assert anonymous["reason"] == "sign_in_required"


def test_audit_distinguishes_session_and_handler_failures(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(configured(tmp_path))
    app.state.oauth.google.authorize_access_token = AsyncMock(return_value={"userinfo": {
        "email": "staff@fake.invalid", "email_verified": True}})

    @app.get("/example/{item}")
    def broken(item: str) -> None:
        raise RuntimeError(item)

    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
        client.cookies.set("session", "invalid-cookie")
        assert client.get("/").status_code == 401
        client.cookies.clear()
        assert client.get("/auth/callback", follow_redirects=False).status_code == 307
        assert client.get("/unknown").status_code == 404
        assert client.get("/example/private-value").status_code == 500
    session, missing, failed = decisions(caplog)
    assert session["reason"] == "session_rejected" and session["ip"] == "testclient"
    assert missing["reason"] == "authenticated_request_failed" and missing["status"] == 404
    assert failed["account"] == "staff@fake.invalid" and failed["path"] == "/example/{item}"
    assert failed["error"] == "RuntimeError"
    assert "private-value" not in str(failed) and "invalid-cookie" not in str(session)


def test_staff_pages_are_never_kept_by_the_browser(tmp_path: Path) -> None:
    """A kept page shows a stale list, and leaves patient details on a shared computer."""
    settings = configured(tmp_path).model_copy(update={"sign_in": SignIn.DEVELOPER})
    with TestClient(create_app(settings)) as client:
        for path in ["/", "/chat"]:
            assert "no-store" in client.get(path).headers.get("cache-control", "")
