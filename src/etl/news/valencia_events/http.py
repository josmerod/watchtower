"""One plain HTTP GET per page, shared by the Valencia event sources.

Nothing here keeps a session or rotates proxies: a source is a public page read
once per run under the project's own User-Agent (``WATCHTOWER_USER_AGENT``
since T-418: the seventeen sources read the same records under it and under
the agent they had on 2026-12-06). A 403 or 429 is not retried and does not
trip a retry loop: it means the host does not want the traffic, so the rest of
the run leaves that host alone and the composer reports it.

A page that answers but no longer shows its listing is reported too
(:class:`PageChangedError`): "the page changed" and "no events published" are
not the same health.
"""

import time
from urllib.parse import urlsplit

import requests

from src.constants.etl import WATCHTOWER_USER_AGENT

REQUEST_TIMEOUT_SECONDS = 30
PAUSE_BETWEEN_REQUESTS_SECONDS = 1.0
_BLOCKED_STATUSES = (403, 429)
# Why a 200 with no listing is a failure; the composer logs it as the reason of the source.
PAGE_CHANGED_REASON = "the page changed, or lists nothing"

_blocked_hosts: set[str] = set()


class SourceBlockedError(RuntimeError):
    """The host answered 403 or 429 (or already had during this run): stop asking it."""

    def __init__(self, url: str, status_code: int, retry_after: str = ""):
        self.url = url
        self.host = urlsplit(url).netloc
        self.status_code = status_code
        self.retry_after = retry_after
        detail = f" (Retry-After: {retry_after})" if retry_after else ""
        super().__init__(f"HTTP {status_code} from {self.host}{detail}: {url}")


class PageChangedError(RuntimeError):
    """The page answered 200 but showed nothing the parser knows: the listing is gone, or it is empty.

    A source raises it where it cannot tell the two apart (a card listing with no card), so the
    composer reports "failed" and not "empty": "no events published" is said only by a source
    that can see its listing empty (an embedded array, a structured-data block).
    """

    def __init__(self, url: str, what: str):
        self.url = url
        self.what = what
        super().__init__(f"{url} answered but showed no {what}: {PAGE_CHANGED_REASON}")


def or_page_changed(records: list[dict], url: str, what: str) -> list[dict]:
    """``records`` when there are some; otherwise the page is reported as changed.

    For a source whose listing is a set of cards: it cannot tell "no event this
    month" from "the cards are gone" (a new template, a maintenance page, a
    consent wall), so it says the page changed and the composer reports the
    source failed. A false alarm in a genuinely empty month is worth it: the
    day the page changes, a silent "empty" would let the agenda go stale.

    Args:
        records: What the parser read.
        url: The page they came from.
        what: What the parser looks for, for the message ("``div.minificha``").

    Returns:
        ``records`` unchanged.

    Raises:
        PageChangedError: ``records`` is empty.
    """
    if not records:
        raise PageChangedError(url, what)
    return records


def blocked_hosts() -> set[str]:
    """Hosts that answered 403 or 429 earlier in this run."""
    return set(_blocked_hosts)


def reset_blocked_hosts() -> None:
    """Forget the blocked hosts. Only tests call it: a run is a process of its own in production, and a retry inside a run must keep leaving the host alone."""
    _blocked_hosts.clear()


def pause() -> None:
    """Wait between two requests, so a run never hits a host back to back."""
    time.sleep(PAUSE_BETWEEN_REQUESTS_SECONDS)


def fetch_page(url: str, *, user_agent: str = WATCHTOWER_USER_AGENT) -> bytes:
    """GET ``url`` once and return the raw body.

    ``requests.get`` is looked up on the module when the call is made, not
    imported by name, so a test that patches ``requests.get`` anywhere is seen
    by every source.

    Args:
        url: Public page to read.
        user_agent: Value of the User-Agent header.

    Returns:
        The response body as bytes.

    Raises:
        SourceBlockedError: The host answered 403 or 429, or had already done so
            during this run; no request is made in the second case.
        requests.HTTPError: Any other 4xx/5xx answer.
    """
    host = urlsplit(url).netloc
    if host in _blocked_hosts:
        raise SourceBlockedError(url, 0)
    response = requests.get(url, headers={"User-Agent": user_agent}, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code in _BLOCKED_STATUSES:
        _blocked_hosts.add(host)
        raise SourceBlockedError(url, response.status_code, str(response.headers.get("Retry-After") or ""))
    response.raise_for_status()
    return response.content
