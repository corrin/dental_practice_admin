"""Staff are warned when Principle's web app is a build nobody here has checked."""

from __future__ import annotations

from pathlib import Path

import httpx2 as httpx
import pytest

from dental_practice_admin.config import Environment, Settings
from dental_practice_admin.principle import ACCEPTED_WEB_BUILDS, check_web_build
from dental_practice_admin.storage import Storage
from tests.settings import API_URLS, fake_settings

ACCEPTED = sorted(ACCEPTED_WEB_BUILDS)[0]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return fake_settings(tmp_path, environment=Environment.STAGING,
                         api_base_url=API_URLS[Environment.STAGING])


def serving(body: str, status: int = 200) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, text=body))


def page(main_script: str) -> str:
    return f'<script src="runtime.1c01822b33c09bb3.js"></script><script src="{main_script}">'


def warnings(settings: Settings) -> list[dict[str, str]]:
    store = Storage(settings.database_path)
    try:
        return store.interface_warnings()
    finally:
        store.close()


def test_an_unchecked_build_warns_staff(settings: Settings) -> None:
    check_web_build(settings, serving(page("main.0123456789abcdef.js")))
    [warning] = warnings(settings)
    assert warning["reason"] == "new_web_build main.0123456789abcdef.js"


@pytest.mark.parametrize("build", sorted(ACCEPTED_WEB_BUILDS))
def test_an_accepted_build_clears_the_prior_release_warning(settings: Settings, build: str) -> None:
    store = Storage(settings.database_path)
    try:
        store.interface_warning("principleWebBuild", "prior", f"new_web_build {build}")
    finally:
        store.close()
    assert check_web_build(settings, serving(page(build))) == build
    assert check_web_build(settings, serving(page(build))) == build
    assert warnings(settings) == []


def test_an_unchecked_build_stays_warned_until_a_release_accepts_it(settings: Settings) -> None:
    """A later accepted read must not hide that an unchecked build was served."""
    check_web_build(settings, serving(page("main.0123456789abcdef.js")))
    check_web_build(settings, serving(page(ACCEPTED)))
    assert len(warnings(settings)) == 1


@pytest.mark.parametrize(
    "transport",
    [
        serving("<html>maintenance</html>"),
        serving(page(ACCEPTED), status=503),
        serving(page(ACCEPTED) + page("main.0123456789abcdef.js")),
    ],
    ids=["no main script", "server error", "two main scripts"],
)
def test_an_unreadable_page_warns_rather_than_passing(
    settings: Settings, transport: httpx.MockTransport
) -> None:
    assert check_web_build(settings, transport) is None
    [warning] = warnings(settings)
    assert warning["reason"] == "web_build_unreadable"


def test_an_unreadable_warning_clears_once_the_page_reads(settings: Settings) -> None:
    check_web_build(settings, serving("<html>maintenance</html>"))
    check_web_build(settings, serving(page(ACCEPTED)))
    assert warnings(settings) == []


@pytest.mark.integration
def test_release_accepts_live_build(production_settings: Settings, tmp_path: Path) -> None:
    isolated = production_settings.model_copy(update={"data_root": tmp_path})
    assert check_web_build(isolated) in ACCEPTED_WEB_BUILDS


@pytest.mark.parametrize("environment", list(Environment))
async def test_startup_checks_once_only_in_production_without_sms(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, environment: Environment,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from dental_practice_admin.app import _lifespan, create_app

    app = create_app(fake_settings(settings.data_root))
    app.state.settings = settings.model_copy(update={"environment": environment,
                                                      "sms_bridge_url": ""})
    calls: list[Environment] = []

    def unavailable(config: Settings) -> str:
        calls.append(config.environment)
        raise RuntimeError("unavailable")

    monkeypatch.setattr("dental_practice_admin.principle.check_web_build", unavailable)
    async with _lifespan(app):
        assert app.state.phone_warning is None
    production = environment is Environment.PRODUCTION
    assert calls == ([environment] if production else [])
    assert ("Principle web build check failed" in caplog.text) is production
