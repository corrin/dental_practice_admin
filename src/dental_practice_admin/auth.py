"""Who is asking. Google holds the credentials; this application holds the guest list.

There is no password store here, which is the point: nothing to leak, nothing to reset, and
staff use the account they already sign in to every morning. Authorisation is an allowlist of
addresses plus an optional Workspace domain, both in `Settings`.

The identity a request carries is the trusted scope for everything downstream — a chat thread
belongs to an address, and the ChatKit store checks it on every operation. It never comes from
a request body or a model argument.

Two providers behind one dependency, chosen by `ADMIN_SIGN_IN`:

  google      the real flow, via authlib
  developer   a fixed local user, so the test suite and a local run need no OAuth round-trip

The choice is deliberately independent of which Principle is configured: otherwise the only way to
exercise Google sign-in is with real patient records already behind it. `Settings` refuses
`developer` against production.

Deployment note: Google refuses a redirect URI that is neither HTTPS nor `localhost`. Staff
sign-in therefore requires a stable internal hostname with a certificate, which settles the
HTTPS question in ARCHITECTURE.md rather than leaving it open.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, cast

from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dental_practice_admin.config import Settings, SignIn, current_settings
from dental_practice_admin.storage import Storage

GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"

# A signed-in session lasts a working day. Long enough that nobody signs in twice during a shift,
# short enough that a laptop left at home is not signed in next week.
SESSION_MAX_AGE_SECONDS = 12 * 60 * 60


def now() -> float:
    """Seconds since the epoch: when a sign-in began, and how long ago that was."""
    return time.time()

# The explicit developer identity. The address is in a reserved TLD so it can
# never collide with a real account, and its presence in a production database would be
# obvious rather than plausible.
FAKE_STAFF = "dev@fake.invalid"

SESSION_USER_KEY = "staff"


@dataclass(frozen=True)
class StaffUser:
    """An authenticated member of practice staff.

    `email` is the durable identity: it scopes conversations and is recorded as the initiator
    of anything the user causes. `name` is for display only and may change.
    """

    email: str
    name: str

    @property
    def is_fake(self) -> bool:
        return self.email == FAKE_STAFF


def build_oauth(settings: Settings) -> OAuth:
    """Google, configured from settings. Discovery gives us the endpoints and the JWKS."""
    oauth = OAuth()
    oauth.register(
        name="google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        server_metadata_url=GOOGLE_METADATA_URL,
        client_kwargs={"scope": "openid email profile"},
    )
    return oauth


def staff_from_session(request: Request, settings: Settings) -> StaffUser | None:
    """The signed-in user, or the explicitly enabled developer identity."""
    if settings.sign_in is not SignIn.GOOGLE:
        return StaffUser(email=FAKE_STAFF, name="Development user")
    stored = _session(request).get(SESSION_USER_KEY)
    if not isinstance(stored, dict):
        return None
    email, name = stored.get("email"), stored.get("name")
    if not isinstance(email, str) or not isinstance(name, str):
        return None
    # Starlette signs the cookie afresh on every response, so its own expiry slides with use and
    # an open page polling for banners would never reach it. The sign-in time does not slide.
    signed_in_at = stored.get("signed_in_at")
    if not isinstance(signed_in_at, int | float) or now() - signed_in_at > SESSION_MAX_AGE_SECONDS:
        return None
    # A retained cookie must also satisfy the allowlist loaded at application startup.
    if not settings.admits(email, email_verified=True):
        return None
    return StaffUser(email=email, name=name)


# PUBLIC WITHOUT GOOGLE: login establishes identity; health contains readiness metadata only.
PUBLIC_REQUESTS = frozenset({("GET", "/auth/login"), ("GET", "/auth/callback"), ("GET", "/health")})


def _audit(scope: Scope, reason: str, status: int, **details: str) -> None:
    """One JSON line per decision in the rotating service log, alongside Caddy's access log."""
    logging.getLogger(__name__).warning("security %s", json.dumps({
        "utc": datetime.now(UTC).isoformat(), "reason": reason, "status": status,
        "ip": scope["client"][0] if scope.get("client") else None,
        "method": scope.get("method", "WS"),
        "path": getattr(scope.get("route"), "path", scope["path"][:256]), **details,
    }))


class AccessControl:
    """Deny anonymous access to every route, including routes added by a future feature.

    Pure ASGI middleware preserves streamed responses. SessionMiddleware must wrap this layer.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        user = None
        if scope["type"] in {"http", "websocket"}:
            public = (scope.get("method"), scope["path"]) in PUBLIC_REQUESTS
            if not public:
                if scope["type"] == "websocket":
                    _audit(scope, "websocket_denied", 1008)
                    await send({"type": "websocket.close", "code": 1008})
                    return
                request = Request(scope)
                user = staff_from_session(request, self.settings)
                if user is None:
                    response: Response = JSONResponse(
                        {"detail": "Sign in with an approved Google account."}, status_code=401
                    )
                    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                        response = RedirectResponse("/auth/login", status_code=303)
                    if "session" in request.cookies:
                        _audit(scope, "session_rejected", response.status_code)
                    elif response.status_code == 401:
                        _audit(scope, "sign_in_required", 401)
                    await response(scope, receive, send)
                    return
                send = _not_stored(send, scope, user)
        try:
            await self.app(scope, receive, send)
        except Exception as error:
            if scope["type"] == "http":
                _audit(scope, "request_failed", 500, error=type(error).__name__,
                       account=user.email if user else "")
            raise


def _not_stored(send: Send, scope: Scope, user: StaffUser) -> Send:
    """Tell the browser not to keep the response.

    A kept page shows staff a stale list, and leaves patient details on a shared computer.
    """
    async def sending(message: Message) -> None:
        if message["type"] == "http.response.start":
            if message["status"] >= 400:
                _audit(scope, "authenticated_request_failed", message["status"], account=user.email)
            headers = MutableHeaders(scope=message)
            # The chat stream's own no-transform must survive: Caddy would buffer without it.
            kept = headers.get("cache-control")
            headers["cache-control"] = f"{kept}, no-store" if kept else "no-store"
        await send(message)
    return sending


def require_staff(
    request: Request, settings: Annotated[Settings, Depends(current_settings)]
) -> StaffUser:
    """The staff identity for handlers that need it; AccessControl protects every route."""
    user = staff_from_session(request, settings)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in with an approved Google account.",
            headers={"Location": "/auth/login"},
        )
    return user


CurrentStaff = Annotated[StaffUser, Depends(require_staff)]


router = APIRouter(prefix="/auth", tags=["auth"])


def _session(request: Request) -> dict[str, Any]:
    """The signed cookie session.

    Refuses clearly when `SessionMiddleware` is absent. Without this the framework's own assertion
    surfaces as a request that never completes, and the caller sees a hang rather than a cause.
    """
    if "session" not in request.scope:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SessionMiddleware is not installed; sign-in cannot work",
        )
    session: dict[str, Any] = request.session
    return session


@router.get("/login")
async def login(
    request: Request, settings: Annotated[Settings, Depends(current_settings)]
) -> Response:
    """Start Google sign-in, or use the explicitly configured developer identity."""
    if settings.sign_in is not SignIn.GOOGLE:
        return RedirectResponse("/")
    oauth: OAuth = request.app.state.oauth
    # Built from the public origin, not from `url_for` alone: behind Caddy the latter names the
    # internal host and port, and Google matches the registered redirect URI exactly.
    callback = f"{settings.public_origin(request)}{request.url_for('callback').path}"
    redirect = await oauth.google.authorize_redirect(request, callback)
    return cast("Response", redirect)


@router.get("/callback", name="callback")
async def callback(
    request: Request, settings: Annotated[Settings, Depends(current_settings)]
) -> Response:
    """Complete the flow, check the guest list, and start a session.

    A Google account that is not on the list gets 403, not a redirect back to the login page: a
    loop would leave the person guessing, and the refusal is deliberate rather than transient.
    """
    oauth: OAuth = request.app.state.oauth
    try:
        token: dict[str, Any] = await oauth.google.authorize_access_token(request)
    except OAuthError as error:
        _audit(request.scope, "google_sign_in_failed", 400, error=type(error).__name__)
        raise HTTPException(status_code=400, detail="Please start Google sign-in again.") from error
    claims = token.get("userinfo") or {}
    email = str(claims.get("email") or "")
    verified = bool(claims.get("email_verified"))

    if not settings.admits(email, verified):
        _audit(request.scope, "account_not_allowed" if verified else "email_unverified", 403,
               claimed_email=email[:254])
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"{email or 'that account'} is not approved for this practice. "
                "Ask whoever administers dental_practice_admin to add it."
            ),
        )
    address = email.strip().lower()
    request.session[SESSION_USER_KEY] = {
        "email": address,
        "name": str(claims.get("name") or email),
        "signed_in_at": now(),
    }

    storage = Storage(settings.database_path)
    try:
        storage.record_sign_in(address, request.client.host if request.client else None)
    finally:
        storage.close()
    return RedirectResponse("/")


@router.get("/logout")
async def logout(
    request: Request, settings: Annotated[Settings, Depends(current_settings)]
) -> Response:
    """End this application's session; Google's own session is untouched."""
    if settings.sign_in is SignIn.GOOGLE:
        _session(request).pop(SESSION_USER_KEY, None)
    return RedirectResponse("/")
