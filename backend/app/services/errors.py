"""Turns whatever a model library raises into one question: is another try worth it?

LangChain's provider packages raise subclasses of langchain_core's ModelError, which say
whether a retry may help. The OpenAI, Anthropic, Groq and Google libraries also raise
their own errors, some with an HTTP status and some without, so the status code is read
first and the error type second. Anything that is not recognised is not retried.
"""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from langchain_core.exceptions import ModelError, ModelTimeoutError

TEMPORARY_STATUSES = {408, 409, 429}
# Matched by class name, so that no optional package has to be imported here.
TIMEOUT_NAMES = {"APITimeoutError", "TimeoutException"}
CONNECTION_NAMES = {
    "APIConnectionError",  # openai, anthropic, groq
    "NetworkError",  # httpx and httpx2
    "RemoteProtocolError",
}


def chain(error: BaseException) -> list[BaseException]:
    """The error and the errors it was raised from or during."""
    found: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in found:
        found.append(current)
        current = current.__cause__ or current.__context__
    return found


def status_of(error: BaseException) -> int | None:
    """The HTTP status carried by the error or its cause, if any."""
    for item in chain(error):
        # openai, anthropic and groq use status_code; google-genai uses code.
        for name in ("status_code", "code"):
            value = getattr(item, name, None)
            if isinstance(value, int) and 100 <= value <= 599:
                return value
    return None


def _header_wait(error: BaseException) -> float:
    """The Retry-After header, in seconds or as an HTTP date."""
    headers = getattr(getattr(error, "response", None), "headers", None)
    value = headers.get("retry-after") if headers is not None else None
    if not value:
        return 0
    try:
        return float(value)
    except ValueError:
        try:
            return (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError):
            return 0


def _body_wait(error: BaseException) -> float:
    """Google puts the wait in the error body, as {"retryDelay": "30s"}, not in a header."""
    body = getattr(error, "details", None)
    if not isinstance(body, dict):
        return 0
    inner = body.get("error", body)
    details = inner.get("details") if isinstance(inner, dict) else None
    for item in details if isinstance(details, list) else []:
        value = item.get("retryDelay") if isinstance(item, dict) else None
        if isinstance(value, str):
            try:
                return float(value.removesuffix("s"))
            except ValueError:
                return 0
    return 0


def retry_after_seconds(error: BaseException) -> float:
    """How long the provider asked us to wait. 0 when it did not say."""
    for item in chain(error):
        seconds = _header_wait(item) or _body_wait(item)
        if 0 < seconds < float("inf"):
            return seconds
    return 0


def _is_timeout(error: BaseException) -> bool:
    return any(
        isinstance(item, TimeoutError | ModelTimeoutError)
        or any(cls.__name__ in TIMEOUT_NAMES for cls in type(item).__mro__)
        for item in chain(error)
    )


def _is_connection_problem(error: BaseException) -> bool:
    return any(
        isinstance(item, ConnectionError)
        or any(cls.__name__ in CONNECTION_NAMES for cls in type(item).__mro__)
        for item in chain(error)
    )


def is_temporary(error: BaseException) -> bool:
    status = status_of(error)
    if status is not None:
        return status in TEMPORARY_STATUSES or status >= 500
    if _is_timeout(error) or _is_connection_problem(error):
        return True
    return any(isinstance(item, ModelError) and item.is_retryable for item in chain(error))


def describe(error: BaseException) -> str:
    """A sentence for the client. Never the provider's own text."""
    status = status_of(error)
    if status == 429:
        return "The provider is limiting requests (429)."
    if status in (401, 403):
        return f"The provider refused the API key ({status})."
    if status == 400:  # Google answers a wrong key this way
        return "The provider refused the request (400). Check the API key and model name."
    if status == 404:
        return "The provider does not know this model (404)."
    if status is not None:
        return f"The provider answered with status {status}."
    if _is_timeout(error):
        return "The provider did not answer in time."
    if _is_connection_problem(error):
        return "The provider could not be reached."
    return "The model call failed."
