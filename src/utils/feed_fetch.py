"""One way to read a feed for the modules of the base-class family: asked for with ``requests``, given to ``feedparser`` as bytes (T-392).

Substack (``substack_etl.py``), RSS Feeds (``rss_feed_etl.py``) and the Scavenging aggregator
(``goldigging_scavenging_etl.py``) read their feeds through :func:`fetch_feed`. Until PR 121 the first two let
``feedparser.parse`` make the request itself, and the third did until T-392: feedparser raises for neither an HTTP
error nor a connection never made, and nothing holds a timeout on the socket.

The retry policy of the family (T-375): a connection error, a timeout, a 429 and a 5xx are asked again,
``MAX_ATTEMPTS`` in all with ``RETRY_DELAY`` seconds between two; any other 4xx, and a challenge, once; and a feed
that answered is not asked again. The status read is the one of the final answer: ``requests`` follows a redirect
itself, where feedparser kept the status of the first hop. A 3xx that is still the final answer therefore led
nowhere, and is a failed request like a 4xx.

A challenge is a 4xx or a 5xx that carries Cloudflare's header of one (T-392): no title is read for it, so a feed
called «Just a moment» is a feed, and a 200 that holds a page is a feed that answered nothing.

Every request carries the descriptive User-Agent of T-336 (T-396): the tool, its version and where its code is. The
other headers are the ones feedparser sent while it fetched the feeds itself, so that the answer does not change.

The bytes are given to ``feedparser`` with the headers of the answer, as when feedparser made the request itself:
they settle the character set, and where the document came from completes a relative link.

Nothing this helper logs names an address: a line carries the ``label`` the module gives (a slug, a name, a host) and
the cause, an HTTP status or the class of an exception. It logs the attempts worth another; the failure it hands to
the module: :class:`FeedUnavailable` carries the cause and the number of attempts, and the module writes its own line.
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urljoin

import feedparser
import feedparser.http
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT

# The descriptive User-Agent of T-336, on every request since T-396: the tool, its version and where its code is. Until T-396 the
# three modules sent feedparser's, which names a library and says nothing about who asks.
USER_AGENT = WATCHTOWER_USER_AGENT
# The headers feedparser sent while it fetched the feeds itself, so that the answer does not change (``Accept`` is its own), but for the user agent.
HEADERS = {"User-Agent": USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
REQUEST_TIMEOUT = 30  # seconds for one request: a feed that hangs no longer holds the script until the orchestrator's limit
MAX_ATTEMPTS = 3  # a connection error, a timeout, a 429 and a 5xx are worth another attempt: three at most
RETRY_DELAY = 5  # seconds between two attempts
# Worth another attempt: the connection fails, the answer does not come in time, or it is cut while it is read.
TRANSIENT_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError)
# Cloudflare's interstitial: the header it answers a challenge with. A plain client never passes it, so such an answer is never tried again.
CHALLENGE_HEADER = "cf-mitigated"
CHALLENGE_VALUE = "challenge"


class FeedUnavailable(RuntimeError):
    """A feed could not be read: no attempt gave it.

    The message is the cause, an HTTP status or the class of the exception: never the address, which the message of the
    library's error quotes. The module that asked names the feed in its own line.

    Attributes:
        cause: The HTTP status, or the class of the exception, that ended the last attempt.
        attempts: How many times the feed was asked before giving up.
    """

    def __init__(self, cause: str, attempts: int) -> None:
        super().__init__(cause)
        self.cause = cause
        self.attempts = attempts


def _refusal(response: requests.Response) -> tuple[str, bool] | None:
    """Why an answer is not the feed asked for, and whether another attempt may get it; ``None`` when it may be the feed.

    The retry policy of the family (T-375): a 429 and a 5xx are tried again; any other 4xx is not, nor is a challenge.
    The status is the one of the final answer: ``requests`` follows a redirect itself, where feedparser kept the status of
    the first hop. A 3xx that is still the final answer therefore led nowhere, and is a failed request like a 4xx.

    A challenge is read in the status and the headers alone (T-392): a 4xx or a 5xx that carries Cloudflare's header of one.
    The body is never read for it. Until T-392 its first 4000 bytes were searched for Cloudflare's title, «Just a moment»,
    and a feed whose channel, or whose first entry, is called that way was refused. A 200 is an answer whatever its body
    holds: a page there is a feed that answered nothing, ``bozo`` and without entries, and the module says so.
    """
    status = response.status_code
    if status >= 400 and response.headers.get(CHALLENGE_HEADER, "").lower() == CHALLENGE_VALUE:
        return f"HTTP {status}, Cloudflare challenge", False
    if status == 429:
        return "HTTP 429, rate limited", True
    if status >= 500:
        return f"HTTP {status}", True
    if status >= 300:
        return f"HTTP {status}", False
    return None


def _parse(response: requests.Response) -> feedparser.FeedParserDict:
    """The document of ``response`` as a feed, with what feedparser keeps when it makes the request itself.

    The headers of the answer settle the character set, and where the document came from completes a relative link.
    Given the bytes alone, feedparser leaves a relative link as it is and may read the document in another encoding.
    """
    headers = {name.lower(): value for name, value in response.headers.items()}
    return feedparser.parse(response.content, response_headers=headers | {"content-location": urljoin(response.url, headers.get("content-location", ""))})


def fetch_feed(url: str, label: str, logger: logging.Logger) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``RETRY_DELAY`` seconds between two, ``MAX_ATTEMPTS`` at most.

    Args:
        url: The address of the feed. It is asked for, and never named in the lines this helper logs.
        label: What names the feed in those lines: its slug, its name, its host.
        logger: Where the attempts worth another are logged: the logger of the module that asks.

    Returns:
        The feed, parsed. A document that is no feed comes back ``bozo``, with entries or without: a 2xx is a request
        that was answered, whatever the body held.

    Raises:
        FeedUnavailable: When no attempt gave the feed: the cause and the number of attempts. Nothing is logged for it
            here; the module writes its own line. Whatever ``feedparser.parse`` raises over the bytes comes out as it is.
    """
    cause, again, attempt = "", False, 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except TRANSIENT_ERRORS as exc:
            cause, again = type(exc).__name__, True
        except requests.RequestException as exc:
            cause, again = type(exc).__name__, False
        else:
            refusal = _refusal(response)
            if refusal is None:
                return _parse(response)
            cause, again = refusal
        if not again:
            break
        if attempt < MAX_ATTEMPTS:
            logger.warning(f"  → Attempt {attempt}/{MAX_ATTEMPTS} for '{label}' failed: {cause}; trying again in {RETRY_DELAY} seconds")
            time.sleep(RETRY_DELAY)
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise FeedUnavailable(cause, attempt)
