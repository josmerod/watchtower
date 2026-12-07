"""The policy of the shared retry decorator (``src/utils/retry.py``).

A connection error, a timeout, a 429 and a 5xx are asked again, four attempts in all. Any other 4xx is a refusal: the
error leaves the function at the first attempt, as an exception outside the set does, and the caller logs it once.
No network: the functions decorated here raise what ``requests`` or ``urllib`` raise, and ``urlopen`` is replaced for
``fetch_with_retry``.
"""

import io
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
import requests

from src.utils import retry
from src.utils.retry import fetch_with_retry, with_retry

URL = "https://example.invalid/feed"
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the host is: nothing real is written in this file


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """The attempts are counted here, not waited for."""
    monkeypatch.setattr(retry, "_TENACITY_KW", {**retry._TENACITY_KW, "sleep": lambda seconds: None})


def _answer(status: int) -> requests.Response:
    """What ``requests.get`` returns for ``status``: its ``raise_for_status`` raises an ``HTTPError`` that carries it."""
    response = requests.Response()
    response.status_code = status
    response.reason = "refused"
    response.url = URL
    return response


def _refused(status: int) -> Callable[[], None]:
    """A call that answers ``status`` and does with it what the ETLs do."""

    def call() -> None:
        _answer(status).raise_for_status()

    return call


def _always(error: BaseException) -> Callable[[], None]:
    """A call that raises that error."""

    def call() -> None:
        raise error

    return call


def _urllib_refused(status: int) -> Callable[[], None]:
    """A call that raises what ``urlopen`` raises for ``status``."""
    return _always(urllib.error.HTTPError(URL, status, "refused", None, None))


def _attempts(raise_on_every_call: Callable[[], Any], error_type: type[Exception]) -> int:
    """Calls of a decorated function that raises on each of them, before the decorator lets the error out."""
    calls = 0

    @with_retry
    def fetch() -> None:
        """Raise on every call."""
        nonlocal calls
        calls += 1
        raise_on_every_call()

    with pytest.raises(error_type):
        fetch()
    return calls


# --- with_retry ---


@pytest.mark.parametrize(("status", "attempts"), [(500, 4), (429, 4), (403, 1), (404, 1), (400, 1), (499, 1), (502, 4)])
def test_a_request_answered_with_status_is_asked_attempts_times(status: int, attempts: int) -> None:
    """A 5xx and a 429 get the three retries; any other 4xx is final at the first attempt."""
    assert _attempts(_refused(status), requests.HTTPError) == attempts


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ConnectionError("name or service not known"),
        requests.exceptions.Timeout("read timed out"),
        requests.exceptions.RequestException("no answer came"),
        requests.HTTPError("403 Client Error"),  # raised by hand: without a response nothing says 403
        urllib.error.URLError("connection reset"),
        TimeoutError("timed out"),
        ConnectionError("connection reset by peer"),
    ],
    ids=["requests-connection", "requests-timeout", "requests-no-response", "requests-http-without-response", "urlerror", "timeout", "connection"],
)
def test_an_error_that_carries_no_4xx_status_is_asked_four_times(error: Exception) -> None:
    """Nothing else changes: these were retried before and still are, and the error raised is of the same class."""
    assert _attempts(_always(error), type(error)) == 4


def test_an_exception_outside_the_set_is_not_retried() -> None:
    assert _attempts(_always(ValueError("not a network error")), ValueError) == 1


@pytest.mark.parametrize(("status", "attempts"), [(500, 4), (429, 4), (403, 1), (404, 1)])
def test_the_status_of_a_urllib_error_is_read_the_same_way(status: int, attempts: int) -> None:
    assert _attempts(_urllib_refused(status), urllib.error.HTTPError) == attempts


@pytest.mark.parametrize(("status", "attempts"), [(404, 1), (429, 4)])
def test_what_says_4xx_is_the_response_an_error_carries(status: int, attempts: int) -> None:
    """Any ``RequestException`` whose response was answered a 4xx is a refusal, 429 aside, whatever its class."""
    refused = requests.exceptions.RequestException("refused", response=_answer(status))

    assert _attempts(_always(refused), requests.exceptions.RequestException) == attempts


@pytest.mark.parametrize(("status", "attempts"), [(503, 6), (403, 1)])
def test_max_retries_counts_attempts_the_same_way(status: int, attempts: int) -> None:
    """The count given to the decorator is of attempts, and the policy applies to each of them."""
    calls = 0

    @with_retry(max_retries=5)
    def fetch() -> None:
        """Raise on every call."""
        nonlocal calls
        calls += 1
        _refused(status)()

    with pytest.raises(requests.HTTPError):
        fetch()

    assert calls == attempts


def test_the_error_the_caller_gets_is_the_last_one_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not a ``RetryError`` around it: the exception itself. The tests of the ETLs do not wait for the retries by replacing ``retry.sleep``."""
    errors: list[requests.HTTPError] = []

    @with_retry
    def fetch() -> None:
        """Raise a new error on every call."""
        errors.append(requests.HTTPError("503 Server Error", response=_answer(503)))
        raise errors[-1]

    monkeypatch.setattr(fetch.retry, "sleep", lambda seconds: None)

    with pytest.raises(requests.HTTPError) as raised:
        fetch()

    assert raised.value is errors[-1] and len(errors) == 4


def test_a_refusal_logs_no_retry_line(caplog: pytest.LogCaptureFixture) -> None:
    """As today: every retry logs one line, and an error that is not retried logs none, so the caller logs it once."""
    with caplog.at_level(logging.WARNING, logger=retry.logger.name):
        _attempts(_refused(503), requests.HTTPError)
        _attempts(_refused(403), requests.HTTPError)

    retry_lines = [record.getMessage() for record in caplog.records if record.name == retry.logger.name and record.getMessage().startswith("Retrying")]

    assert len(retry_lines) == 3  # the three retries of the 503


# --- what the notice of a retry says (T-410) ---


def _connection_refused() -> requests.exceptions.ConnectionError:
    """What ``requests`` raises when nobody answers: the message repeats the address asked for, the key of its query string included."""
    return requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /v1/items?key={KEY} (Caused by NewConnectionError('refused'))")


def test_the_notice_of_a_retry_names_the_function_the_attempt_and_the_type_of_the_error_and_never_the_address(caplog: pytest.LogCaptureFixture) -> None:
    """One WARNING line before each retry. Until T-410 it was tenacity's ``before_sleep_log``, which quotes the message of the error."""
    calls = 0

    @with_retry
    def fetch() -> str:
        """Refuse the first call as a connection does, then answer."""
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _connection_refused()
        return "answer"

    with caplog.at_level(logging.WARNING, logger=retry.logger.name):
        assert fetch() == "answer"

    assert calls == 2
    notices = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(notices) == 1 and not notices[0].exc_info  # no traceback either: it would quote the message
    said = notices[0].getMessage()
    assert HOST not in said and KEY not in said, said
    assert said == "Retrying fetch (attempt 1), waiting 1.0s: ConnectionError"


def test_a_local_error_keeps_its_message_in_the_notice(caplog: pytest.LogCaptureFixture) -> None:
    """The rule is about addresses: a built-in connection error, which the policy asks again, names none. One notice before each of the three retries."""
    with caplog.at_level(logging.WARNING, logger=retry.logger.name):
        assert _attempts(_always(ConnectionError("connection reset by peer")), ConnectionError) == 4

    notices = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert notices == ["Retrying fetch (attempt 1), waiting 1.0s: ConnectionError: connection reset by peer", "Retrying fetch (attempt 2), waiting 2.0s: ConnectionError: connection reset by peer", "Retrying fetch (attempt 3), waiting 4.0s: ConnectionError: connection reset by peer"]


# --- fetch_with_retry ---


def _http_error(status: int) -> urllib.error.HTTPError:
    """What ``urlopen`` raises for ``status``."""
    return urllib.error.HTTPError(URL, status, "refused", None, None)


class _Server:
    """A double of ``urllib.request.urlopen``: it answers in turn what it was told (the bytes of a 200, or an error to raise), the last of them for
    every call after; ``asked`` holds the requests made, with their timeout."""

    def __init__(self, *answers: bytes | BaseException) -> None:
        self.answers: list[bytes | BaseException] = list(answers)
        self.asked: list[tuple[urllib.request.Request, int | None]] = []

    def __call__(self, request: urllib.request.Request, timeout: int | None = None) -> io.BytesIO:
        self.asked.append((request, timeout))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return io.BytesIO(answer)


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        (_http_error(500), 4),
        (_http_error(429), 4),
        (_http_error(403), 1),
        (_http_error(404), 1),
        (urllib.error.URLError("name or service not known"), 4),
        (TimeoutError("timed out"), 4),
    ],
    ids=["500", "429", "403", "404", "connection", "timeout"],
)
def test_a_refused_fetch_is_asked_attempts_times_and_then_raises(monkeypatch: pytest.MonkeyPatch, error: Exception, attempts: int) -> None:
    """The same policy for the one-liner: the status of the ``HTTPError`` ``urlopen`` raises says whether to ask again."""
    server = _Server(error)
    monkeypatch.setattr(urllib.request, "urlopen", server)

    with pytest.raises(type(error)):
        fetch_with_retry(URL)

    assert len(server.asked) == attempts


def test_a_fetch_that_succeeds_on_the_third_attempt_returns_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server(_http_error(503), _http_error(503), b"<feed/>")
    monkeypatch.setattr(urllib.request, "urlopen", server)

    assert fetch_with_retry(URL) == b"<feed/>"
    assert len(server.asked) == 3


def test_the_fetch_passes_its_headers_and_timeout_to_urlopen(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server(b"body")
    monkeypatch.setattr(urllib.request, "urlopen", server)

    fetch_with_retry(URL, timeout=17, headers={"Accept": "application/atom+xml"})

    assert len(server.asked) == 1
    request, timeout = server.asked[0]
    assert request.full_url == URL and timeout == 17 and request.get_header("Accept") == "application/atom+xml"


def test_the_one_liner_says_the_same_notice_of_its_own_request(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """``fetch_with_retry`` asks through ``_do_fetch``: its INFO line may still name the address, the notice of a retry may not."""
    server = _Server(_http_error(503), b"<feed/>")
    monkeypatch.setattr(urllib.request, "urlopen", server)
    with caplog.at_level(logging.INFO, logger=retry.logger.name):
        assert fetch_with_retry(URL) == b"<feed/>"

    assert URL in caplog.text  # the INFO line, as before
    notices = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert notices == ["Retrying _do_fetch (attempt 1), waiting 1.0s: HTTPError 503"]


# --- the wait a ``Retry-After`` header names (T-416, the rule of the aid portals; T-431, Stack Exchange) ---

NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "wait"),
    [
        pytest.param("7", 7, id="a number of seconds"),
        pytest.param("0", 0, id="none: come back at once"),
        pytest.param("Wed, 02 Dec 2026 09:30:05 GMT", 5, id="an HTTP-date"),
        pytest.param(None, None, id="no header"),
        pytest.param("soon", None, id="a text that cannot be read"),
        pytest.param("-5", None, id="a negative number"),
        pytest.param("Wed, 02 Dec 2026 09:30:00 GMT", None, id="the moment itself"),
    ],
)
def test_retry_after_seconds_reads_the_wait_a_header_names(value: str | None, wait: int | None) -> None:
    """The reader of the header, the one the aid portals have had since T-416: the seconds to wait as a whole number, or None when no wait is named."""
    assert retry.retry_after_seconds(value, NOW) == wait


def test_the_seconds_until_a_date_are_counted_up_never_down() -> None:
    """Four point eight seconds until the date: five, so that the site is never asked before it said."""
    assert retry.retry_after_seconds("Wed, 02 Dec 2026 09:30:05 GMT", NOW.replace(microsecond=200_000)) == 5


def test_the_rule_of_a_wait_on_a_429() -> None:
    """By number: the longest wait made on a 429, and what the waits of a run add up to at most, across its requests."""
    assert (retry.RETRY_AFTER_MAX_SECONDS, retry.WAIT_BUDGET_SECONDS) == (60, 300)
