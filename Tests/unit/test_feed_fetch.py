"""``src/utils/feed_fetch.py``: the one way the feed modules of the base-class family read a feed (T-392).

Substack, RSS Feeds and the Scavenging aggregator ask for their feeds with ``requests`` and hand the bytes to
``feedparser`` through this helper. Until PR 121 ``feedparser.parse`` made the request itself, and it raises for neither
an HTTP error nor a connection never made; until T-392 the Scavenging aggregator still read that way, with no timeout on
the socket.

The retry policy of the family (T-375): a connection error, a timeout, a 429 and a 5xx are asked three times at most,
with a pause between two; any other 4xx, and an answer that carries a challenge, once; and a feed that answered is not
asked again. ``requests`` follows a redirect itself, so the status read is the one of the final answer, where feedparser
kept the one of the first hop.

The bytes are given to ``feedparser`` with the headers of the answer, as when feedparser made the request itself: they
settle the character set, and where the document came from completes a relative link.

A challenge is recognised by the status and the headers, never by a title (T-392): a 4xx or a 5xx that carries
Cloudflare's header of a challenge is asked no more, and a feed whose channel, or whose first entry, is called «Just a
moment» is a feed. Until then the first 4000 bytes were searched for Cloudflare's title, and such a feed was refused. A
200 is an answer whatever its body holds: a page there is a feed that answered nothing, which feedparser marks ``bozo``
and the module reports in its warning of a feed without entries.

Every request carries the descriptive User-Agent of T-336 since T-396: the tool, its version and where its code is.
Until then the three modules sent feedparser's, which names a library and says nothing about who asks. The other three
headers stay feedparser's, so that the answer does not change.

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake.
"""

from __future__ import annotations

import ast
import logging
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import feedparser
import pytest
import requests

import src.etl.goldigging.goldigging_scavenging_etl as scavenging_etl
import src.etl.rss_feeds.rss_feed_etl as rss_feed_etl
import src.etl.substack.substack_etl as substack_etl
from src.utils import feed_fetch
from src.utils.feed_fetch import FeedUnavailable, fetch_feed

URL = "https://alpha.example.com/feed"
LABEL = "Alpha"
MOVED_TO = "https://blog.alpha.example.com/posts/atom.xml"  # where the document came from: a redirect led there
RSS_HEADERS = {"Content-Type": "application/rss+xml; charset=utf-8"}
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}  # what Cloudflare answers a challenge with
HTML_HEADERS = {"Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address leads in circles, is not one, or the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]
# The request: the descriptive User-Agent of T-336, and the three headers feedparser sent while it fetched the feeds itself.
USER_AGENT = "Watchtower/1.0 (https://github.com/josmerod/watchtower)"
HEADERS = {"User-Agent": USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}


def _feed(*entries: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``entries``; no entry gives a feed without them."""
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A blog</title><link>https://example.com</link><description>Not read</description>{"".join(entries)}</channel></rss>'.encode()
    )


ONE_ENTRY = (
    "<item><title>One entry</title><link>https://example.com/one</link><guid>https://example.com/one</guid><pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate><description><p>A summary</p></description></item>"
)
# Two feeds nobody would refuse: their first entry, or their channel, is called the way Cloudflare calls its page.
JUST_A_MOMENT_FIRST_ENTRY = _feed("<item><title>Just a moment, please</title><link>https://example.com/wait</link></item>", ONE_ENTRY)
JUST_A_MOMENT_CHANNEL = _feed(ONE_ENTRY).replace(b"<title>A blog</title>", b"<title>Just a moment: notes on waiting</title>")

# A document written in ISO-8859-2 that says so nowhere but the Content-Type of its answer (read as anything else, feedparser
# guesses windows-1252 and the title changes), in a channel that declares no address of its own and whose entry link is relative
# to the feed (feedparser would take the channel's link as the base otherwise).
DOCUMENT = (
    '<?xml version="1.0"?>\n<rss version="2.0">\n<channel>\n  <title>Beta</title>\n  <description>posts</description>\n'
    '<item><title>Čtvrtý příspěvek</title><link>fourth/</link><guid isPermaLink="false">fourth</guid><pubDate>Tue, 01 Dec 2026 08:00:00 +0000</pubDate><description>Body</description></item>\n'
    "</channel>\n</rss>\n"
).encode("iso-8859-2")
DOCUMENT_AT = "https://beta.example.com/2026/12/feed"  # where that document came from


class _Answer:
    """What ``requests.get`` hands back: the status of the final answer, the document decoded, and the headers of that answer.

    ``url`` is where the document came from: the address asked, or the one a redirect led to.
    """

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None, url: str = "") -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else dict(RSS_HEADERS)
        self.url = url


GOOD = _Answer(_feed(ONE_ENTRY))  # what a healthy feed answers: one entry


def _serve(monkeypatch: pytest.MonkeyPatch, default: _Answer | Exception, **answers: Any) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer every address with ``default``, except the addresses in ``answers``.

    An answer is a status with its document (``_Answer``) or an exception to raise; a list of them is used one per call, the
    last one repeating. Returns the calls, in order: an address tried again appears once per attempt.
    """
    calls: list[dict[str, Any]] = []

    def get(url: str, **kwargs: Any) -> _Answer:
        calls.append({"url": url, **kwargs})
        answer = answers.get(url, default)
        if isinstance(answer, list):
            answer = answer[min(sum(call["url"] == url for call in calls), len(answer)) - 1]
        if isinstance(answer, Exception):
            raise answer
        answer.url = answer.url or url  # where the document came from: the address asked, unless a redirect led elsewhere
        return answer

    monkeypatch.setattr(requests, "get", get)
    return calls


def _logger() -> logging.Logger:
    """The logger a module hands the helper: its lines are the module's."""
    return logging.getLogger("feed-fetch-test")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]


def _assert_no_address(caplog: pytest.LogCaptureFixture) -> None:
    """No warning and no error of the helper names the address: the label and the cause, never more."""
    lines = [record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR")]
    assert all("http" not in line and ".example.com" not in line for line in lines), lines


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the feed helper tests never touch the network: requests.get is faked in the test")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause of the helper instead of waiting: it sleeps 5 s between two attempts in production."""
    waited: list[float] = []
    monkeypatch.setattr(feed_fetch, "time", SimpleNamespace(sleep=waited.append))
    return waited


# --- The family reads through the helper ---

FAMILY = (substack_etl, rss_feed_etl, scavenging_etl)  # the modules the helper was made for
ROOT = Path(__file__).resolve().parents[2]
OWN_REQUESTS = {("requests", "get"), ("feedparser", "parse")}


def test_the_three_modules_keep_no_request_of_their_own() -> None:
    """Substack, RSS Feeds and the Scavenging aggregator read through ``fetch_feed``: none asks or parses by itself (T-392).

    Their helpers were copies, module to module; Scavenging still handed an address to ``feedparser``. The source of each
    module is read as text and its calls are looked for by name, so the guard fails at the next copy.
    """
    own: list[str] = []
    for module in FAMILY:
        path = Path(module.__file__ or "")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            call = node.func if isinstance(node, ast.Call) else None
            if isinstance(call, ast.Attribute) and isinstance(call.value, ast.Name) and (call.value.id, call.attr) in OWN_REQUESTS:
                own.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}: {call.value.id}.{call.attr}")
    assert own == [], "\n".join(own)


# --- The request ---


def test_every_request_carries_the_timeout_and_the_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The three headers feedparser sent while it fetched the feeds itself (so that the answer does not change), a User-Agent that names the tool, and 30 seconds on the socket: there were none."""
    calls = _serve(monkeypatch, GOOD)

    feed = fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL]  # one request: a feed that answered is not asked again
    assert calls[0]["headers"] == HEADERS and calls[0]["timeout"] == 30
    assert feed.version.startswith("rss") and [entry.title for entry in feed.entries] == ["One entry"]


def test_every_request_names_the_tool_in_its_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-396: the descriptive User-Agent of T-336, the one the arXiv watcher, the games trackers and the price watchers send. Each attempt
    carries it, and feedparser's is gone from the request."""
    calls = _serve(monkeypatch, [_Answer(b"", 503), GOOD])  # asked twice: the header is on every attempt

    fetch_feed(URL, LABEL, _logger())

    agents = [call["headers"]["User-Agent"] for call in calls]
    assert agents == [USER_AGENT] * 2
    assert USER_AGENT.startswith("Watchtower/") and "(https://github.com/josmerod/watchtower)" in USER_AGENT  # the tool, and where its code is
    assert feedparser.USER_AGENT not in agents and feedparser.USER_AGENT != USER_AGENT


# --- The bytes given to feedparser ---


def test_the_bytes_are_given_to_feedparser_with_the_headers_of_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The document as bytes (never the address), and the headers of the answer in lower case with where the document came from."""
    seen: dict[str, Any] = {}
    parse = feedparser.parse

    def spy(source: Any, **kwargs: Any) -> feedparser.FeedParserDict:
        seen.update(source=source, kwargs=kwargs)
        return parse(source, **kwargs)

    monkeypatch.setattr(feedparser, "parse", spy)
    _serve(monkeypatch, _Answer(GOOD.content, 200, {"Content-Type": RSS_HEADERS["Content-Type"], "Last-Modified": "Fri, 04 Dec 2026 10:00:00 GMT"}, url=MOVED_TO))

    fetch_feed(URL, LABEL, _logger())

    assert seen["source"] == GOOD.content
    assert seen["kwargs"] == {"response_headers": {"content-type": RSS_HEADERS["Content-Type"], "last-modified": "Fri, 04 Dec 2026 10:00:00 GMT", "content-location": MOVED_TO}}


def test_the_headers_of_the_answer_settle_the_character_set_and_complete_a_relative_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """Given the bytes alone, feedparser reads the document in another encoding and leaves a relative link as it is."""
    _serve(monkeypatch, _Answer(DOCUMENT, 200, {"Content-Type": "application/rss+xml; charset=iso-8859-2"}, url=DOCUMENT_AT))

    (entry,) = fetch_feed(URL, LABEL, _logger()).entries

    assert (entry.title, entry.link) == ("Čtvrtý příspěvek", "https://beta.example.com/2026/12/fourth/")
    (alone,) = feedparser.parse(DOCUMENT).entries
    assert alone.title != "Čtvrtý příspěvek" and alone.link == "fourth/"  # what the same bytes give without the headers of the answer


# --- The retry policy of the family ---


def test_a_404_is_asked_once_and_raises_its_status(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """A 404 is a refusal the helper understands: one request, no pause, and the status as the cause of the typed error. The module
    that called names the feed in its own line: the helper leaves none for an answer that was not tried again."""
    calls = _serve(monkeypatch, _Answer(b"<html><body>no</body></html>", 404, {"Content-Type": "text/html"}))

    with pytest.raises(FeedUnavailable, match=r"^HTTP 404$") as caught:
        fetch_feed(URL, LABEL, _logger())

    assert len(calls) == 1 and pauses == []
    assert (caught.value.cause, caught.value.attempts) == ("HTTP 404", 1)
    assert caught.value.__cause__ is None and caught.value.__context__ is None  # chained to nothing: the library's error quotes the address
    assert [record.getMessage() for record in caplog.records] == []
    _assert_no_address(caplog)


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_a_rate_limit_or_a_server_error_is_asked_three_times(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], status: int) -> None:
    calls = _serve(monkeypatch, _Answer(b"", status))
    cause = "HTTP 429, rate limited" if status == 429 else f"HTTP {status}"

    with pytest.raises(FeedUnavailable, match=f"^{cause}$") as caught:
        fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL] * 3  # a 429 and a 5xx are worth two more attempts
    assert pauses == [5, 5]  # the pause before the second and the third attempt
    assert caught.value.attempts == 3
    assert _warnings(caplog) == [f"  → Attempt {attempt}/3 for '{LABEL}' failed: {cause}; trying again in 5 seconds" for attempt in (1, 2)]
    _assert_no_address(caplog)


def test_a_transient_failure_once_is_asked_again_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """The first two attempts fail and the third gives the feed: two pauses, and the cause of each in the log as a warning."""
    calls = _serve(monkeypatch, GOOD, **{URL: [_Answer(b"", 503), requests.exceptions.ConnectionError("the wire was cut"), GOOD]})

    feed = fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL] * 3 and pauses == [5, 5]
    assert [entry.title for entry in feed.entries] == ["One entry"]
    assert _warnings(caplog) == ["  → Attempt 1/3 for 'Alpha' failed: HTTP 503; trying again in 5 seconds", "  → Attempt 2/3 for 'Alpha' failed: ConnectionError; trying again in 5 seconds"]
    assert _errors(caplog) == []
    _assert_no_address(caplog)


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_is_asked_three_times(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], error: type[Exception]) -> None:
    """Refused, cut or never answered: three attempts, and the class of the failure as the cause: never its message, which quotes the address."""
    calls = _serve(monkeypatch, error("HTTPSConnectionPool(host='alpha.example.com', port=443): Max retries exceeded with url: /feed"))

    with pytest.raises(FeedUnavailable, match=f"^{error.__name__}$") as caught:
        fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL] * 3 and pauses == [5, 5]
    assert caught.value.cause == error.__name__ and caught.value.attempts == 3
    assert "alpha.example.com" not in str(caught.value) and caught.value.__cause__ is None and caught.value.__context__ is None
    _assert_no_address(caplog)


@pytest.mark.parametrize(("answer", "status"), [(_Answer(b"", 503, CHALLENGE_HEADERS), 503), (_Answer(b"", 429, CHALLENGE_HEADERS), 429)], ids=["header with a 503", "header with a 429"])
def test_a_challenge_is_asked_once_even_behind_a_status_worth_another_attempt(monkeypatch: pytest.MonkeyPatch, pauses: list[float], answer: _Answer, status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    calls = _serve(monkeypatch, answer)

    with pytest.raises(FeedUnavailable, match=f"^HTTP {status}, Cloudflare challenge$"):
        fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL] and pauses == []


def test_a_page_answered_with_a_200_is_a_feed_that_answered_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """Its title used to make it a challenge, refused after one request. A 200 is an answer whatever its body holds (T-392): the feed comes
    back bozo and without entries, and the module that asked says so in its own warning. The helper writes no line."""
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, HTML_HEADERS))

    feed = fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL] and pauses == []
    assert feed.bozo and feed.entries == []
    assert caplog.records == []


@pytest.mark.parametrize(
    ("document", "channel", "titles"),
    [(JUST_A_MOMENT_FIRST_ENTRY, "A blog", ["Just a moment, please", "One entry"]), (JUST_A_MOMENT_CHANNEL, "Just a moment: notes on waiting", ["One entry"])],
    ids=["first entry", "channel"],
)
def test_a_feed_called_just_a_moment_is_a_feed_and_is_read(monkeypatch: pytest.MonkeyPatch, document: bytes, channel: str, titles: list[str]) -> None:
    """The title rule of T-375 refused this feed as Cloudflare's page (T-392). A challenge is an answer with its header, never a title."""
    calls = _serve(monkeypatch, _Answer(document))

    feed = fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL]  # asked once, like any feed that answered
    assert feed.bozo is False and feed.feed.title == channel
    assert [entry.title for entry in feed.entries] == titles


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], error: type[Exception]) -> None:
    calls = _serve(monkeypatch, error("the address leads in circles"))

    with pytest.raises(FeedUnavailable, match=f"^{error.__name__}$"):
        fetch_feed(URL, LABEL, _logger())

    assert [call["url"] for call in calls] == [URL] and pauses == []
    assert _warnings(caplog) == []
    _assert_no_address(caplog)


def test_what_reading_the_document_raises_leaves_the_helper_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """feedparser is built not to raise over bytes; a bug of the parser can. It reaches the module as it is: not a failed request, and not wrapped."""

    def raising(source: Any, **kwargs: Any) -> feedparser.FeedParserDict:
        raise ValueError("the document broke the parser")

    monkeypatch.setattr(feedparser, "parse", raising)
    _serve(monkeypatch, _Answer(b"not a feed at all"))

    with pytest.raises(ValueError, match="broke the parser"):
        fetch_feed(URL, LABEL, _logger())


@pytest.mark.parametrize(
    ("answer", "refusal"),
    [
        (_Answer(_feed(ONE_ENTRY)), None),
        (_Answer(_feed()), None),
        (_Answer(b"not a feed at all"), None),  # answered, whatever the body held: the module's warning says the body is no feed
        (_Answer(b""), None),
        (_Answer(_feed(ONE_ENTRY), 204), None),
        (_Answer(b"", 304), ("HTTP 304", False)),  # a 3xx that is still the final answer led nowhere: never retried
        (_Answer(b"", 400), ("HTTP 400", False)),
        (_Answer(b"", 403), ("HTTP 403", False)),
        (_Answer(b"", 404), ("HTTP 404", False)),
        (_Answer(b"", 429), ("HTTP 429, rate limited", True)),
        (_Answer(b"", 500), ("HTTP 500", True)),
        (_Answer(b"", 503), ("HTTP 503", True)),
        (_Answer(b"", 429, CHALLENGE_HEADERS), ("HTTP 429, Cloudflare challenge", False)),  # the status alone would be tried again
        (_Answer(b"", 503, CHALLENGE_HEADERS), ("HTTP 503, Cloudflare challenge", False)),
        (_Answer(b"", 404, CHALLENGE_HEADERS), ("HTTP 404, Cloudflare challenge", False)),
        (_Answer(CHALLENGE_PAGE, 200, HTML_HEADERS), None),  # answered, with a page: a feed that answered nothing, whatever its title says
        (_Answer(CHALLENGE_PAGE, 200, CHALLENGE_HEADERS), None),  # the status decides: the header on a 200 does not make a challenge
        (_Answer(CHALLENGE_PAGE, 404, HTML_HEADERS), ("HTTP 404", False)),  # a page of error is a 4xx, not a challenge
        (_Answer(b"", 429, HTML_HEADERS), ("HTTP 429, rate limited", True)),  # a 429 that comes as HTML is still a rate limit: worth another attempt
        (_Answer(b"", 503, HTML_HEADERS), ("HTTP 503", True)),  # and a 5xx that comes as HTML a server error
    ],
    ids=[
        "200 with entries",
        "200 without entries",
        "200 malformed",
        "200 empty",
        "204",
        "304",
        "400",
        "403",
        "404",
        "429",
        "500",
        "503",
        "429 with the header",
        "503 with the header",
        "404 with the header",
        "200 with the page",
        "200 with the page and the header",
        "404 with the page",
        "429 in HTML",
        "503 in HTML",
    ],
)
def test_what_counts_as_a_refusal(answer: _Answer, refusal: tuple[str, bool] | None) -> None:
    """The rule every feed of the family follows: why an answer is not the feed asked for, and whether another attempt may get it."""
    assert feed_fetch._refusal(answer) == refusal
