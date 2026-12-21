"""Which Principle we are talking to, and where our own data lives.

Three environments, and the difference between them is the whole safety story:

    fake        the local simulation (tests/fake/), its own process on this machine
    staging     api.staging.principle.dental -- a migrated copy of the real practice
    production  api.principle.dental -- live patient records

`environment` is declared, not inferred, because the interesting mistake is config that
claims to be staging while addressing production. `Settings` cross-checks the declared
environment against the host actually configured and refuses a mismatch either way.

Principle credentials are scoped by environment. ADMIN_* controls this application;
Google sign-in and OpenAI configuration are independent of the Principle environment.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from shutil import which
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from starlette.requests import Request

PRODUCTION_API_URL = "https://api.principle.dental"
PRODUCTION_API_HOSTS = frozenset({urlsplit(PRODUCTION_API_URL).hostname, "app.principle.dental"})

STAGING_API_URL = "https://api.staging.principle.dental"

# The fake's address when none is running, such as a test that answers with a mock: nothing
# answers at it, and the host makes a stray real call obvious in a log or a traceback.
FAKE_API_URL = "https://fake.principle.invalid"
FAKE_API_KEY = "00000000-0000-4000-8000-000000000001"
FAKE_PRACTICE_ID = "fake-practice-0001"
# The fake's Firestore database, under the same organisation/brand layout as Principle's.
FAKE_FIREBASE_PROJECT = "fake-principle"
FAKE_FIRESTORE_ROOT = "organisations/fake-organisation/brands/fake-brand"

# Firebase's hosts. The fake serves these paths itself, at the API's base URL.
FIREBASE_HOSTS = {
    "firestore": "https://firestore.googleapis.com",
    "securetoken": "https://securetoken.googleapis.com",
    "identitytoolkit": "https://identitytoolkit.googleapis.com",
}


class Environment(StrEnum):
    """Which Principle a process is addressing."""

    FAKE = "fake"
    STAGING = "staging"
    PRODUCTION = "production"


# Principle's web origins; the fake uses an unroutable origin unless a test supplies one.
PRINCIPLE_WEB_URLS = {
    Environment.FAKE: "https://fake.principle.invalid",
    Environment.STAGING: "https://staging.principle.dental",
    Environment.PRODUCTION: "https://app.principle.dental",
}


def environment_suffix(environment: str) -> str:
    """The suffix identifying one Principle configuration section."""
    return "PROD" if environment == "production" else environment.upper()


class SignIn(StrEnum):
    """How a visitor becomes a staff member.

    Separate from `Environment` because they are different questions: which Principle holds the
    data, and who is allowed to see it. Welding them together meant Google sign-in could only be
    exercised with real patient records already behind it.
    """

    GOOGLE = "google"
    DEVELOPER = "developer"


def api_host(url: str) -> str:
    """The bare hostname of an API base URL, lowercased and without port."""
    return (urlsplit(url).hostname or "").lower()


def is_production_host(url: str) -> bool:
    """True when this URL addresses live patient records."""
    return api_host(url) in PRODUCTION_API_HOSTS


class ConfigurationError(Exception):
    """Configuration that would send a request somewhere it must not go."""


ENVIRONMENT_FIELDS = ("api_base_url", "api_key", "practice_id", "ui_email", "ui_password",
                      "firebase_key", "firebase_project", "firestore_root",
                      "workspace", "workspace_slug")


class Settings(BaseSettings):
    """Resolved runtime configuration for one process.

    No setting has a value written here: each comes from `.env`, the environment or the caller,
    so a missing one is refused rather than replaced by a guess. A field that defaults to
    empty is checked by the `require_*` method for the features that use it.
    """

    model_config = SettingsConfigDict(
        env_prefix="ADMIN_",
        # An aliased field is otherwise settable only by its alias, so Settings(api_base_url=...)
        # would be silently ignored and the production guard would never fire.
        populate_by_name=True,
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # A validation error otherwise quotes every setting it was given, keys and tokens
        # included, into whatever log records it.
        hide_input_in_errors=True,
    )

    environment: Environment = Field(validation_alias="PRINCIPLE_ENVIRONMENT")
    api_base_url: str = Field(default="", validation_alias="PRINCIPLE_API_BASE_URL")
    api_key: SecretStr = Field(default=SecretStr(""), validation_alias="PRINCIPLE_API_KEY")
    practice_id: str = Field(default="", validation_alias="PRINCIPLE_PRACTICE_ID")
    ui_email: str = Field(default="", validation_alias="PRINCIPLE_UI_EMAIL")
    ui_password: SecretStr = Field(default=SecretStr(""), validation_alias="PRINCIPLE_UI_PASSWORD")
    firebase_key: str = Field(default="", validation_alias="PRINCIPLE_FIREBASE_KEY")
    firebase_project: str = Field(default="", validation_alias="PRINCIPLE_FIREBASE_PROJECT")
    firestore_root: str = Field(default="", validation_alias="PRINCIPLE_FIRESTORE_ROOT")
    workspace: str = Field(default="", validation_alias="PRINCIPLE_WORKSPACE")
    workspace_slug: str = Field(default="", validation_alias="PRINCIPLE_WORKSPACE_SLUG")
    playwright_mcp_path: Path
    # Where reviewed tasks are exported for review (README, task review).
    task_repository: str = ""
    github_token: SecretStr = SecretStr("")
    # Looks up patient addresses with Google's Geocoding API, which the key needs enabled, for the
    # contact-details clean-up. Only the address string is sent to Google.
    google_maps_api_key: SecretStr = SecretStr("")
    google_contacts_user: str = ""

    # The owner's own mobile in international form (+6421...), and email. The recorder's
    # staging patient carries them, so a text or email its writes cause reaches the owner and
    # never a patient (ADR 0007).
    owner_mobile: str = ""
    owner_email: str = ""

    # Staff sign-in. Google holds the credentials; this application holds only the list of
    # people allowed in, so there is no password store to leak or reset.
    #
    # Developer identity requires an explicit opt-out and is forbidden against production.
    sign_in: SignIn
    session_secret: SecretStr = SecretStr("")
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")

    # Either mechanism admits a user: a named address, or any address at a Workspace domain.
    # Both empty means nobody, which is why production refuses to start that way.
    #
    # A plain comma-separated string, not a set. pydantic-settings JSON-decodes complex types from
    # environment and dotenv sources before any validator runs, so a `frozenset` field could only
    # ever be set from Python -- ADMIN_STAFF_EMAILS=someone@example.com failed to parse and the
    # application refused to start. Use `allowed_emails` to read it.
    staff_emails: str = ""
    staff_domain: str = ""

    # Read here rather than left to the OpenAI SDK's own environment lookup, so .env is the one
    # place configuration lives. Otherwise every launcher needs code to copy .env into the process
    # environment before the SDK will see it.
    #
    # Aliased to the names OpenAI documents, not ADMIN_OPENAI_*: anyone who has used the SDK
    # already knows them, and `env_prefix` would otherwise invent a second spelling that silently
    # reads as empty.
    openai_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias="OPENAI_API_KEY",
    )
    openai_base_url: str = Field(validation_alias="OPENAI_BASE_URL")
    # Read off /v1/models with the configured key. A retired model is a chat box that breaks
    # for staff on the day it is retired.
    agent_model: str

    # The practice's bank account, through an Akahu personal app (my.akahu.nz/developers).
    # There is one bank whichever Principle this checkout talks to, so no environment suffix.
    # The base URL is https://api.akahu.io/v1 except for the fake bank.
    akahu_app_token: SecretStr = Field(default=SecretStr(""), validation_alias="AKAHU_APP_TOKEN")
    akahu_user_token: SecretStr = Field(default=SecretStr(""),
                                        validation_alias="AKAHU_USER_TOKEN")
    akahu_base_url: str = Field(validation_alias="AKAHU_BASE_URL")

    # The practice's SMS bridge (github.com/corrin/SMS_Bridge), which sends Principle's texts
    # from the practice phone: its root, without /smsgateway, and its BRIDGE_API_KEY. Not
    # checked at startup: this app installs before the bridge, whose install adds itself to this
    # app's Caddy, so a new server has no bridge yet. The install copies the key in once the
    # bridge is there, and the text check refuses to run without both.
    sms_bridge_url: str = ""
    sms_bridge_api_key: SecretStr = SecretStr("")
    sms_review_key: SecretStr = SecretStr("")

    # Healthchecks.io's ping address for the practice's project, https://hc-ping.com/<ping key>.
    # Each scheduled run reports under its task's name and the launcher under `launcher`; the
    # service emails the owner when a check reports failure or stops reporting, which still
    # works when this server is down. A secret: anyone holding it can report a check healthy.
    healthchecks_ping_url: SecretStr = SecretStr("")

    # Registered with OpenAI for the domain the chat page is served from, and required by the
    # ChatKit component alongside the endpoint URL. Not a secret: it is rendered into the page.
    chatkit_domain_key: str

    # The origin staff reach, when it cannot be read from the request -- for example a scheduled
    # task building a link. Set it empty to take the origin from each request, which behind a
    # proxy carries it. Write empty in .env or a child's environment block: setting a variable
    # to empty from a Windows shell or os.environ deletes it instead.
    public_base_url: str

    # Runtime data sits outside the source checkout on a real host (ARCHITECTURE.md,
    # Storage and configuration). Production and staging must not share a database or a
    # browser session file, so the environment name is part of the path.
    data_root: Path

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[Any, ...]:
        def resolved() -> dict[str, Any]:
            initial = init_settings()
            sources = [dotenv_settings, env_settings]
            values: dict[str, Any] = {}
            for source in sources:
                values.update(source())
            values.update(initial)
            environment = values.get("environment", values.get("PRINCIPLE_ENVIRONMENT"))
            if environment is None:
                # Left unresolved, so validation names PRINCIPLE_ENVIRONMENT as missing.
                return values
            suffix = environment_suffix(environment)
            for field in ENVIRONMENT_FIELDS:
                alias = f"PRINCIPLE_{field.upper()}"
                values.pop(alias, None)
                for source in sources:
                    raw = getattr(source, "env_vars", {})
                    scoped = raw.get(f"{alias}_{suffix}".lower())
                    if scoped is not None:
                        values[alias] = scoped
                if field in initial or alias in initial:
                    values.pop(alias, None)
                    values[field] = initial.get(field, initial.get(alias))
            return values

        return (resolved,)

    def firebase_url(self, service: str) -> str:
        """Where one Firebase service is reached: Google's host, or the fake's."""
        if self.environment is Environment.FAKE:
            return self.api_base_url.rstrip("/")
        return FIREBASE_HOSTS[service]

    @property
    def data_dir(self) -> Path:
        """Per-environment directory for the database, logs and browser session state."""
        return self.data_root / self.environment.value

    def require_data_root(self) -> None:
        """Refuse a data folder that is not there: a mistyped one would start an empty database."""
        if not self.data_root.is_dir():
            raise ConfigurationError(f"ADMIN_DATA_ROOT {self.data_root} is not an existing folder")

    @property
    def database_path(self) -> Path:
        """SQLite file holding run history and conversations."""
        return self.data_dir / "dental_practice_admin.db"

    @property
    def allowed_emails(self) -> frozenset[str]:
        """The allowlist, lowercased.

        Google returns an address in whatever case the account was created with, so comparing raw
        would admit a capitalised address or refuse a legitimate one.
        """
        return frozenset(
            part.strip().lower() for part in self.staff_emails.split(",") if part.strip()
        )

    @field_validator("staff_domain", mode="before")
    @classmethod
    def _normalise_domain(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower().removeprefix("@")
        return value

    def admits(self, email: str, email_verified: bool) -> bool:
        """Whether this address may sign in.

        An unverified address is refused outright: Google will assert an `email` claim for an
        account that has not proven it owns the address, and matching that against the
        allowlist would let anyone who registers a lookalike address in.
        """
        if not email_verified:
            return False
        address = email.strip().lower()
        if address in self.allowed_emails:
            return True
        return bool(self.staff_domain) and address.endswith(f"@{self.staff_domain}")

    def public_origin(self, request: Request) -> str:
        """The scheme and host staff actually reach, with no trailing slash.

        `request.base_url` already reflects `X-Forwarded-Proto` and `X-Forwarded-Host` when uvicorn
        runs with `--proxy-headers`; without that flag it reports the socket, which is the bug this
        exists to make visible. An explicit `public_base_url` overrides both.
        """
        if self.public_base_url:
            return self.public_base_url.rstrip("/")
        return str(request.base_url).rstrip("/")

    def require_sign_in_configured(self) -> None:
        """Refuse a real deployment that nobody can sign in to, or that anybody can.

        An empty allowlist with no domain admits nobody, which is a broken deployment. A
        missing session secret means cookies are unsigned, which is worse than no sign-in at
        all: it looks protected and is not.
        """
        # Staging is a migrated copy of the real practice, so only the fake holds data that may be
        # served without sign-in.
        if self.environment is not Environment.FAKE and self.sign_in is not SignIn.GOOGLE:
            raise ConfigurationError(
                f"environment={self.environment.value} with sign_in={self.sign_in.value}: patient"
                " records would be served to anyone who found the address. Only the fake"
                " Principle may run without Google."
            )
        if self.sign_in is not SignIn.GOOGLE:
            return
        missing: list[str] = []
        if not self.session_secret.get_secret_value():
            missing.append("ADMIN_SESSION_SECRET")
        if not self.google_client_id:
            missing.append("ADMIN_GOOGLE_CLIENT_ID")
        if not self.google_client_secret.get_secret_value():
            missing.append("ADMIN_GOOGLE_CLIENT_SECRET")
        if not self.allowed_emails and not self.staff_domain:
            missing.append("ADMIN_STAFF_EMAILS or ADMIN_STAFF_DOMAIN")
        if missing:
            raise ConfigurationError(f"sign_in=google needs {', '.join(missing)}")

    @model_validator(mode="after")
    def _environment_matches_host(self) -> Settings:
        """Refuse config whose declared environment disagrees with its host."""
        if not self.api_base_url:
            raise ConfigurationError(
                f"PRINCIPLE_API_BASE_URL_{environment_suffix(self.environment)} is not set")
        host = api_host(self.api_base_url)
        production_host = is_production_host(self.api_base_url)
        if self.environment is Environment.PRODUCTION and not production_host:
            raise ConfigurationError(
                f"environment=production but api_base_url addresses {host!r}; "
                "a production run reads and writes live patient records and must say so"
            )
        if self.environment is not Environment.PRODUCTION and production_host:
            raise ConfigurationError(
                f"environment={self.environment.value} but api_base_url addresses {host!r}, "
                "which is production. Nothing but environment=production may reach it."
            )
        return self

    def require_credentials(self) -> None:
        """Refuse a real-Principle run with no key or practice configured.

        Refusing rather than skipping: an integration run that quietly does nothing is
        indistinguishable from a passing one in a summary line.
        """
        if self.environment is Environment.FAKE:
            return
        missing = [
            f"{name}_{environment_suffix(self.environment)}"
            for name, value in (
                ("PRINCIPLE_API_KEY", self.api_key.get_secret_value()),
                ("PRINCIPLE_PRACTICE_ID", self.practice_id),
            )
            if not value
        ]
        if missing:
            raise ConfigurationError(
                f"environment={self.environment.value} needs {', '.join(missing)}"
            )

    def require_owner_contact(self) -> None:
        """Refuse a staging write without the owner's phone and email to address it to."""
        import re
        if not re.fullmatch(r"\+\d{8,15}", self.owner_mobile):
            raise ConfigurationError("Writing to staging needs ADMIN_OWNER_MOBILE, the owner's"
                                     " mobile in international form, such as +6421...")
        if "@" not in self.owner_email:
            raise ConfigurationError("Writing to staging needs ADMIN_OWNER_EMAIL, the owner's"
                                     " email")

    def require_web_configured(self) -> None:
        """Validate the complete web configuration before accepting requests."""
        self.require_data_root()
        self.require_sign_in_configured()
        self.require_credentials()
        self.require_automation_configured()
        self.require_chat_configured()
        # Task review is part of the staff pages, so its settings are checked at startup with
        # the rest (ADR 0002).
        if not self.task_repository or not self.github_token.get_secret_value():
            raise ConfigurationError("Task review needs ADMIN_TASK_REPOSITORY and"
                                     " ADMIN_GITHUB_TOKEN")
        missing = [name for name, value in (
            ("AKAHU_APP_TOKEN", self.akahu_app_token.get_secret_value()),
            ("AKAHU_USER_TOKEN", self.akahu_user_token.get_secret_value())) if not value]
        if missing:
            raise ConfigurationError(f"Bank reconciliation needs {', '.join(missing)}")

    def require_sms_bridge(self) -> None:
        """Refuse to ask the SMS bridge anything without its address and key."""
        if not self.sms_bridge_url or not self.sms_bridge_api_key.get_secret_value():
            raise ConfigurationError("The SMS bridge needs ADMIN_SMS_BRIDGE_URL and"
                                     " ADMIN_SMS_BRIDGE_API_KEY; run the install again once"
                                     " SMS_Bridge is installed")

    def require_healthchecks(self) -> None:
        """Refuse automatic runs that nobody outside this server would hear had failed."""
        if not self.healthchecks_ping_url.get_secret_value().startswith("https://"):
            raise ConfigurationError("Automatic runs need ADMIN_HEALTHCHECKS_PING_URL, the"
                                     " Healthchecks.io ping address https://hc-ping.com/<ping key>")

    def require_chat_configured(self) -> None:
        """Refuse chat without the model's key and address."""
        if not self.openai_api_key.get_secret_value() or not self.openai_base_url:
            raise ConfigurationError("Chat needs OPENAI_API_KEY and OPENAI_BASE_URL")

    def as_environment(self) -> dict[str, str]:
        """These settings as the variables that would produce them, for a child process."""
        return {setting_name(name, self.environment): (
                    value.get_secret_value() if isinstance(value, SecretStr) else str(value))
                for name, value in ((name, getattr(self, name)) for name in Settings.model_fields)}

    def require_automation_configured(self) -> None:
        """Validate automation settings once before accepting real work."""
        if self.environment is Environment.FAKE:
            return
        missing = [setting_name(name, self.environment)
                   for name in ENVIRONMENT_FIELDS[3:] if not getattr(self, name)]
        if missing:
            raise ConfigurationError(f"Automation needs {', '.join(missing)}")
        if not self.google_maps_api_key.get_secret_value():
            raise ConfigurationError("Automation needs ADMIN_GOOGLE_MAPS_API_KEY")
        staging = self.environment is Environment.STAGING
        if (self.firebase_project == "principle-staging") != staging:
            raise ConfigurationError("Firebase project and environment disagree")
        import re
        root_pattern = r"organisations/[A-Za-z0-9_-]+/brands/[A-Za-z0-9_-]+"
        if not re.fullmatch(root_pattern, self.firestore_root):
            raise ConfigurationError("Firestore requires an organisation/brand root")
        if not re.fullmatch(r"[a-z0-9-]+", self.workspace_slug):
            raise ConfigurationError("Invalid workspace slug")
        if not self.playwright_mcp_path.is_file():
            raise ConfigurationError("Install the locked Playwright MCP package before startup")
        if which("node") is None:
            raise ConfigurationError("Install Node.js before startup")
        # GitPython raises ImportError at import without it, which breaks every chat tool call.
        if which("git") is None:
            raise ConfigurationError("Install Git before startup")


def setting_name(field: str, environment: Environment | None = None) -> str:
    """The name `.env` gives a Settings field, with its suffix when scoped to an environment.

    A name that is not a field is returned as it is: pydantic reports an aliased field by alias.
    """
    if field not in Settings.model_fields:
        return field
    name = str(Settings.model_fields[field].validation_alias or f"ADMIN_{field.upper()}")
    if field in ENVIRONMENT_FIELDS and environment is not None:
        return f"{name}_{environment_suffix(environment)}"
    return name


def current_settings(request: Request) -> Settings:
    """The configuration captured when this application starts; restart to change it."""
    configured: Settings = request.app.state.settings
    return configured


if __name__ == "__main__":
    # python -m dental_practice_admin.config, from a release directory: refuse, naming the
    # setting, if this host's .env lacks one the release needs; otherwise say which Principle
    # and which data folder it will use, so a wrong but complete .env is seen too.
    try:
        checked = Settings()
        checked.require_web_configured()
        print(f"Ready: {checked.environment.value} {checked.data_dir}")
    except ConfigurationError as error:
        raise SystemExit(f"Not ready: {error}") from None
    except ValidationError as error:
        problems = "; ".join(f"{setting_name(str(e['loc'][0]))} {e['msg'].lower()}"
                             for e in error.errors())
        raise SystemExit(f"Not ready: {problems}") from None
