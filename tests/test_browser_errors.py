from unittest.mock import Mock

from tests.smoke.test_pages_actually_launch import PageProblems


def test_only_log_beacon_dns_failures_are_third_party() -> None:
    watched = PageProblems()
    logs = "https://browser-intake-datadoghq.com/api/v2/logs?ddsource=browser"
    dns = "net::ERR_NAME_NOT_RESOLVED"
    watched.request_failed(Mock(url=logs, failure=dns))
    watched.console(
        Mock(type="error", location={"url": logs}, text=f"Failed to load resource: {dns}")
    )
    watched.assert_clean("blocked telemetry")
    assert len(watched.third_party) == 2

    watched.request_failed(Mock(url=logs, failure="net::ERR_FAILED"))
    watched.request_failed(Mock(url=f"https://example.org/?target={logs}", failure=dns))
    watched.console(Mock(type="error", location={"url": "/chatkit"}, text=dns))
    watched.page_error(RuntimeError(logs))
    assert len(watched.problems) == 4
