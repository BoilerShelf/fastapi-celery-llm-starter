from types import SimpleNamespace

import pytest

from app.services.errors import describe, is_temporary, retry_after_seconds
from app.worker import retry_delay


class StatusError(Exception):
    def __init__(self, status: int, headers: dict | None = None) -> None:
        super().__init__("secret provider text")
        self.status_code = status
        self.response = SimpleNamespace(headers=headers or {})


class GoogleError(Exception):
    code = 429
    details = {"error": {"details": [{"retryDelay": "30s"}]}}


@pytest.mark.parametrize("status", [408, 409, 429, 500, 503])
def test_temporary(status):
    assert is_temporary(StatusError(status))


@pytest.mark.parametrize("error", [StatusError(400), StatusError(401), ValueError("x")])
def test_permanent(error):
    assert not is_temporary(error)


def test_connection_and_timeout_are_temporary():
    assert is_temporary(ConnectionError())
    assert is_temporary(TimeoutError())


def test_wait_from_header_and_from_google_body():
    assert retry_after_seconds(StatusError(429, {"retry-after": "7"})) == 7
    assert retry_after_seconds(GoogleError()) == 30


def test_long_wait_is_capped():
    assert retry_delay(1, StatusError(429, {"retry-after": "9999"})) == 60


def test_description_never_quotes_the_provider():
    assert "secret" not in describe(StatusError(429))
    assert "API key" in describe(StatusError(400))
