"""Healthchecks.io, which emails the owner when a check fails or stops reporting healthy.

It answers what this server cannot say for itself: that it is off, or that the launcher has
stopped. A check is addressed by name under the project's ping URL; `?create=1` creates it on
first report with a one-day period and one hour's grace, which the owner shortens in its
dashboard for checks that run more often.
"""
from __future__ import annotations

import httpx2 as httpx

from dental_practice_admin.audit import Audit
from dental_practice_admin.config import Settings


async def report(settings: Settings, check: str, healthy: bool,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Tell Healthchecks how a check went. Nothing else is sent: run details can name patients.

    A report that doesn't arrive is recorded and never changes the run: the missing report is
    itself what makes Healthchecks email the owner.
    """
    url = f"{settings.healthchecks_ping_url.get_secret_value().rstrip('/')}/{check}"
    try:
        async with httpx.AsyncClient(transport=transport, timeout=10) as client:
            (await client.post(url + ("" if healthy else "/fail"),
                               params={"create": "1"})).raise_for_status()
    except httpx.HTTPError as error:
        # The type only: an error's text can quote the URL, and the URL holds the ping key.
        Audit(settings, "healthchecks-failed").write("failed", check=check,
                                                     error=type(error).__name__)
