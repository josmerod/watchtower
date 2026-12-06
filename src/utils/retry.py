"""Common retry utilities for Watchtower ETL scripts.

Provides:
  - ``with_retry``: Decorator to retry any function on transient network errors.
  - ``fetch_with_retry``: One-liner to fetch a URL (urllib) with retry logic.

Retry policy
------------
- 3 retries (4 total attempts: 1 initial + 3 retries)
- Exponential backoff: ~1 s, 2 s, 4 s
- Retried: a connection error, a timeout, a 429 and a 5xx. The errors looked at are
    ``urllib.error.URLError``, ``urllib.error.HTTPError``,
    ``TimeoutError``, ``ConnectionError``,
    and (when *requests* is available) ``requests.exceptions.RequestException``.
- Not retried: an HTTP 4xx other than 429, the refusal of a request that was
  understood. Its status is read from the ``code`` of a ``urllib`` ``HTTPError``
  or from the ``response`` that a ``requests`` error carries (one raised without
  a response is retried). Such an error leaves the function at the first
  attempt, as an exception outside the set does: nothing is logged here, and
  the caller logs it once.
- Anything else (``ValueError``, a parsing error, ...) is not retried either.
- Before each retry goes one WARNING line: the function asked again, the
  attempt, the seconds waited and the class of the error with its HTTP status
  (``Retrying fetch (attempt 1), waiting 1.0s: HTTPError 503``). Never the
  message of the error: it repeats the address that was asked for, with its
  query string, and an address can carry a key (T-410). A local error keeps its
  message there.

Usage
-----
Decorator::

    from src.utils.retry import with_retry

    @with_retry
    def fetch_data():
        ...

Function::

    from src.utils.retry import fetch_with_retry

    content = fetch_with_retry("https://example.com/feed.xml", timeout=60)
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from tenacity import RetryCallState, retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.exceptions.base import error_text
from src.utils.logging import get_logger

logger = get_logger("watchtower.retry")

# ---------------------------------------------------------------------------
# Retryable exception set
# ---------------------------------------------------------------------------
# The errors the policy looks at. Membership is necessary, not sufficient: an HTTP 4xx other than 429 among
# them is a refusal, and ``_is_retryable`` lets it out at once.
_RETRY_BASE: tuple[type[BaseException], ...] = (
    urllib.error.URLError,
    urllib.error.HTTPError,
    TimeoutError,
    ConnectionError,
)
_REQUESTS_ERRORS: tuple[type[BaseException], ...] = ()

try:
    from requests.exceptions import RequestException as _RequestsRequestException

    _REQUESTS_ERRORS = (_RequestsRequestException,)
    RETRYABLE_ERRORS: tuple[type[BaseException], ...] = (
        *_RETRY_BASE,
        _RequestsRequestException,
    )
except ImportError:  # pragma: no cover - requests not installed
    RETRYABLE_ERRORS = _RETRY_BASE


def _refusal_status(error: BaseException) -> int | None:
    """The HTTP status an error carries, or None when it carries none.

    ``urlopen`` raises an ``HTTPError`` whose ``code`` is the status of the answer. ``requests`` attaches the
    response to the ``HTTPError`` that ``raise_for_status`` raises, and to the errors it raises once an answer
    came; an error raised by hand, without a response, carries none.
    """
    if isinstance(error, urllib.error.HTTPError):
        return error.code
    if isinstance(error, _REQUESTS_ERRORS):
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        return status if isinstance(status, int) else None
    return None


def _is_retryable(error: BaseException) -> bool:
    """Whether the policy asks again after ``error``.

    Retried: one of ``RETRYABLE_ERRORS`` that carries no refusal. A refusal is an HTTP status of 400 to 499
    other than 429; a 429, a 5xx and an error with no status (connection error, timeout) are asked again.
    """
    if not isinstance(error, RETRYABLE_ERRORS):
        return False
    status = _refusal_status(error)
    return status is None or not 400 <= status < 500 or status == 429


def _before_sleep(retry_state: RetryCallState) -> None:
    """Log the retry that is about to happen: one WARNING line before each.

    The line names the function asked again, the attempt, the seconds waited and what :func:`error_text` says of the error,
    its class and its HTTP status. Never the message, which repeats the address that was asked for, with its query string, and
    an address can carry a key (T-410); and no traceback, which would quote it. tenacity calls this once the attempt has
    failed and the policy has decided to ask again, so the error is there.
    """
    failure = retry_state.outcome.exception() if retry_state.outcome is not None else None
    waited = retry_state.next_action.sleep if retry_state.next_action is not None else 0.0
    logger.warning("Retrying %s (attempt %d), waiting %.1fs: %s", getattr(retry_state.fn, "__name__", "the call"), retry_state.attempt_number, waited, error_text(failure) if failure is not None else "no error")


# ---------------------------------------------------------------------------
# Shared tenacity configuration
# ---------------------------------------------------------------------------
_TENACITY_KW: dict[str, Any] = {
    "stop": stop_after_attempt(4),  # 1 initial + 3 retries
    "wait": wait_exponential(multiplier=1, min=1, max=4),  # ~1s, 2s, 4s
    "retry": retry_if_exception(_is_retryable),
    "before_sleep": _before_sleep,
    "reraise": True,
}

F = TypeVar("F", bound=Callable[..., Any])


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def with_retry(func: F | None = None, *, max_retries: int = 3) -> F:
    """Decorator that retries *func* on transient network / HTTP errors.

    Retried: a connection error, a timeout, a 429 and a 5xx. Not retried: an
    HTTP 4xx other than 429 (the ``code`` of a ``urllib`` ``HTTPError``, or the
    status of the ``response`` a ``requests`` error carries), which is raised at
    the first attempt, as is any exception outside the set. The last error is
    raised as it is, never wrapped in a ``RetryError``.

    Parameters
    ----------
    func:
        The function to wrap.  May be ``None`` when the decorator is used
        with arguments (``@with_retry(max_retries=5)``).
    max_retries:
        Number of retry attempts (default 3 → 4 total calls).

    Example
    -------
    ::

        @with_retry
        def fetch():
            return requests.get(...)

        @with_retry(max_retries=5)
        def fetch():
            ...
    """
    kw = {**_TENACITY_KW, "stop": stop_after_attempt(max_retries + 1)}

    def _decorator(fn: F) -> F:
        return retry(**kw)(fn)

    if func is not None:
        return _decorator(func)
    return _decorator  # type: ignore[return-value]


def fetch_with_retry(
    url: str,
    *,
    timeout: int = 30,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Fetch *url* via ``urllib.request`` and return the response **bytes**.

    Retries automatically on transient errors, under the policy of the module
    docstring: a 4xx answer other than 429 raises at the first attempt, a 429
    and a 5xx are asked again.

    Parameters
    ----------
    url:
        The URL to fetch.
    timeout:
        Socket timeout in seconds (default 30).
    headers:
        Optional HTTP headers merged into the request.

    Returns
    -------
    bytes
        The full response body.

    Raises
    -------
    Exception
        The last exception encountered, raised as it is once no retry is left
        or the first one is a refusal.
    """
    req = urllib.request.Request(url, headers=headers or {})

    @retry(**_TENACITY_KW)
    def _do_fetch() -> bytes:
        logger.info("Fetching %s (timeout=%ds)", url, timeout)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    return _do_fetch()
