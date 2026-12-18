"""Substack ETL: the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374), through the one helper of the family (T-392).

Until the change ``feedparser.parse`` made the request itself, and it raises for neither an HTTP error nor a connection never made: nothing held a timeout on the socket, and a request that failed could not be tried again on purpose. The rule of PR 113 stays as it was: a newsletter that cannot be read leaves ONE ERROR line with its cause (the HTTP status, or the class of the exception: never the address), the run goes on with the others, and when every feed failed the error reaches the base class, which records the failure in the circuit breaker and raises ``ETLError`` in that same cycle. Until T-397 it also tried ``extract`` four times on top of the helper's three attempts: up to twelve requests per feed and run, and some 1635 s for four silent newsletters; it asks ``extract`` once now. A feed that answers with no post is an empty run as before: that is the rule of T-214 and it is right.

What the change adds, under the retry policy of the family (T-375): every request carries a timeout and the headers feedparser sent while it fetched the feeds itself; a connection error, a timeout, a 429 and a 5xx are asked three times at most, with a pause between two; any other 4xx, and an answer that carries a challenge, once; and a feed that answered, with posts or without, is not asked again. ``requests`` follows a redirect itself, so the module reads the status of the final answer, where feedparser kept the one of the first hop.

Since T-392 the request, its retries and the refusal live in ``src/utils/feed_fetch.py`` (``Tests/unit/test_feed_fetch.py``), shared with RSS Feeds and the Scavenging aggregator; the module keeps its lines, its output and the rule that fails a run in which nothing could be read. The same change retires the rule of the titles: a challenge is a 4xx or a 5xx that carries Cloudflare's header, never a channel or a first post called «Just a moment», and a 200 that holds a page is a newsletter that answered nothing, like a feed without posts. Since T-396 every request carries the descriptive User-Agent of T-336 instead of feedparser's. Since T-397 a newsletter may give the full address of its feed in its configuration: the one on its own domain does, and the address built from the slug stays the default for the others. And no line of the module names a newsletter by the address of its feed: by its slug.

A newsletter that gives nothing, because its request failed or because it answered with no post, keeps in the file the posts the previous file holds of it, in its place among the newsletters, with one warning that names it by its slug and gives the count (T-519): until it, the run wrote what the other newsletters answered alone, ended well, and the posts of that one were gone until it gave some again; an answer with no post left not even a line.

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test reads or writes the real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py`` gives every ETL test.
"""

import json
import logging
import socket
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import feedparser
import pytest
import requests

import src.etl.substack.substack_etl as substack_etl
from src.etl.base import BaseETL, ETLError
from src.etl.substack.substack_etl import SubstackETL
from src.utils import feed_fetch

NEWSLETTERS = ["alpha", "beta"]  # two feeds, so one can fail while the other answers
# A newsletter on its own domain: its configuration gives the address of its feed (T-397)
OWN_DOMAIN = {"slug": "gamma", "url": "https://www.gamma.example/feed"}
LATEST = "latest.json"
PREVIOUS = b'[{"title": "the post of yesterday"}]'
MOVED = 301  # what alpha's address answers to MOVED_TO: a redirect requests follows itself
MOVED_TO = "https://alpha.example.com/feed"
RSS_HEADERS = {"Content-Type": "application/rss+xml; charset=utf-8"}
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address leads in circles, is not one, or the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]
# The request: the descriptive User-Agent of T-336 (T-396), and the three headers feedparser sent while it fetched the feeds itself.
USER_AGENT = "Watchtower/1.0 (https://github.com/josmerod/watchtower)"
HEADERS = {"User-Agent": USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}


def _url(slug: str) -> str:
    return f"https://{slug}.substack.com/feed"


def _feed(*posts: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``posts``; no post gives a feed without them."""
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A newsletter</title><link>https://example.com</link><description>Not read</description>{"".join(posts)}</channel></rss>'
    ).encode()


ONE_POST = (
    "<item><title>One post</title><link>https://example.com/one</link><guid>https://example.com/one</guid><pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate><description><p>A summary</p></description></item>"
)
JUST_A_MOMENT_POST = "<item><title>Just a moment, please</title><link>https://example.com/wait</link><guid>https://example.com/wait</guid><pubDate>Fri, 04 Dec 2026 09:00:00 +0000</pubDate><description><p>A post about waiting</p></description></item>"
# Two newsletters nobody would refuse: their first post, or their channel, is called the way Cloudflare calls its challenge page.
JUST_A_MOMENT_FIRST_POST = _feed(JUST_A_MOMENT_POST, ONE_POST)
JUST_A_MOMENT_CHANNEL = _feed(ONE_POST).replace(b"<title>A newsletter</title>", b"<title>Just a moment: notes on waiting</title>")


def _post(title: str, link: str, published: str, author: str = "", body: str = "Body") -> str:
    """One ``<item>`` of the golden documents: no ``author`` leaves it out, and the description carries HTML."""
    creator = f"<dc:creator>{author}</dc:creator>" if author else ""
    return (
        f'<item><title>{title}</title><link>{link}</link><guid isPermaLink="false">{link}</guid><pubDate>{published}</pubDate>{creator}<description>&lt;p&gt;{body} &amp;amp; more&lt;/p&gt;</description></item>'
    )


# The documents of the golden test. ALPHA declares no encoding, so the character set comes from the answer's Content-Type; it comes from behind a
# redirect, and its first link is relative, so it is completed from where the document came from. BETA is written in ISO-8859-2 and says so in its
# Content-Type alone: read as anything else (feedparser then guesses windows-1252), the title of its first post changes.
DOCUMENT_ALPHA = (
    '<?xml version="1.0"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Alpha</title>\n  <link>https://alpha.example.com/</link>\n  <description>posts</description>\n'
    + _post("Third: café &amp; code", "2026/12/third/", "Fri, 04 Dec 2026 17:30:00 +0000", "N. N.", "Body three")
    + _post("Second: una niña", "https://alpha.example.com/2026/12/second/", "Thu, 03 Dec 2026 09:00:00 GMT", body="Body two")
    + _post("First", "https://alpha.example.com/2026/12/first/", "Wed, 02 Dec 2026 23:15:00 +0100", body="Body one")
    + "\n</channel>\n</rss>\n"
).encode()
DOCUMENT_BETA = (
    '<?xml version="1.0"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Beta</title>\n  <link>https://beta.substack.com/</link>\n  <description>posts</description>\n'
    + _post("Čtvrtý příspěvek", "https://beta.substack.com/p/fourth/", "Tue, 01 Dec 2026 08:00:00 +0000", "someone", "Tělo čtyři")
    + _post("Pátý", "https://beta.substack.com/p/fifth/", "Mon, 30 Nov 2026 22:45:00 -0500", body="Body five")
    + "\n</channel>\n</rss>\n"
).encode("iso-8859-2")


class _Answer:
    """What ``requests.get`` hands back: the status of the final answer, the document decoded, and the headers of that answer.

    ``url`` is where the document came from: the address asked, or the one a redirect led to.
    """

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None, url: str = "") -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = url


GOOD = _Answer(_feed(ONE_POST))  # what a healthy feed answers: one post
DOCUMENTS = {_url("alpha"): _Answer(DOCUMENT_ALPHA, 200, RSS_HEADERS, url=MOVED_TO), _url("beta"): _Answer(DOCUMENT_BETA, 200, {"Content-Type": "application/rss+xml; charset=iso-8859-2"})}

GOLDEN = [
    {
        "title": "Third: café & code",
        "url": "https://alpha.example.com/2026/12/third/",
        "description": "Body three & more",
        "published_at": "2026-12-04T17:30:00+00:00",
        "source": "Substack (alpha)",
        "author": "N. N.",
        "newsletter": "alpha",
    },
    {
        "title": "Second: una niña",
        "url": "https://alpha.example.com/2026/12/second/",
        "description": "Body two & more",
        "published_at": "2026-12-03T09:00:00+00:00",
        "source": "Substack (alpha)",
        "author": "alpha",
        "newsletter": "alpha",
    },
    {
        "title": "First",
        "url": "https://alpha.example.com/2026/12/first/",
        "description": "Body one & more",
        "published_at": "2026-12-02T22:15:00+00:00",
        "source": "Substack (alpha)",
        "author": "alpha",
        "newsletter": "alpha",
    },
    {
        "title": "Čtvrtý příspěvek",
        "url": "https://beta.substack.com/p/fourth/",
        "description": "Tělo čtyři & more",
        "published_at": "2026-12-01T08:00:00+00:00",
        "source": "Substack (beta)",
        "author": "someone",
        "newsletter": "beta",
    },
    {
        "title": "Pátý",
        "url": "https://beta.substack.com/p/fifth/",
        "description": "Body five & more",
        "published_at": "2026-12-01T03:45:00+00:00",
        "source": "Substack (beta)",
        "author": "beta",
        "newsletter": "beta",
    },
]  # captured on the unchanged module (4f48ad2b), through feedparser's own fetch, before T-374: every field of every post of latest.json, but published_at: it said 2026-12-04T17:30:00, the wall clock alone, and it names its zone since T-426. The instant is the same: feedparser hands the date over in UTC, and the post written 2 Dec 23:15 +0100 is 22:15 here


def _serve(monkeypatch: pytest.MonkeyPatch, default: _Answer | Exception, **answers: Any) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer every address with ``default``, except the addresses in ``answers``.

    An answer is a status with its document (``_Answer``) or an exception to raise; a list of them is used one per call, the
    last one repeating. Returns the calls, in order: an address the module tries again appears once per attempt.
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


def _etl(newsletters: list[str | dict[str, str]] | None = None) -> SubstackETL:
    """An instance on the isolated root over the two feeds, with no pause between the retries of the class."""
    etl = SubstackETL(newsletters=newsletters or NEWSLETTERS)
    etl.retry_delay = 0  # the class waits 5, 10 and 20 s between its attempts in production; nothing here
    return etl


def _summary(etl: SubstackETL) -> dict:
    """The summary of the last run, where the base class writes it."""
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


def _saved(etl: SubstackETL) -> list[dict]:
    return json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The ERROR lines about a feed, in order: the base class has ERROR lines of its own in a run that fails."""
    return [record.getMessage() for record in caplog.records if record.levelname == "ERROR" and "Error fetching" in record.getMessage()]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]


def _assert_no_address(records: list[logging.LogRecord]) -> None:
    """No warning and no error of the run names the address: the slug and the cause, never more."""
    lines = [record.getMessage() for record in records if record.levelname in ("WARNING", "ERROR")]
    assert lines and all("http" not in line and ".substack.com" not in line for line in lines), lines


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the Substack tests never touch the network: requests.get is faked in the test")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause of the helper instead of waiting. The class waits nothing here: ``retry_delay`` is 0."""
    waited: list[float] = []
    monkeypatch.setattr(feed_fetch, "time", SimpleNamespace(sleep=waited.append))
    return waited


def test_the_output_is_the_one_of_the_unchanged_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same posts, in the same order and with every field, as while feedparser fetched the feeds itself (T-374)."""
    etl = _etl()
    _serve(monkeypatch, GOOD, **DOCUMENTS)

    assert etl.run().is_successful is True

    saved = _saved(etl)
    assert saved == GOLDEN
    dated = list(etl.output_dir.glob("substack_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved  # the dated copy of the run


def test_every_request_carries_the_timeout_and_names_the_tool_in_its_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Since T-396 the descriptive User-Agent of T-336 (feedparser's until then); feedparser's three other headers, so that the answer does not change; and 30 seconds on the socket: there were none."""
    etl = _etl()
    calls = _serve(monkeypatch, GOOD, **DOCUMENTS)

    etl.run()

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")]  # one request each: a feed that answered is not asked again
    for call in calls:
        assert call["headers"] == HEADERS
        assert call["timeout"] == 30


def test_a_404_is_asked_once_leaves_one_error_line_and_the_run_goes_on(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """The dead newsletter of production (PR 113): asked once, ONE ERROR line with the cause, and the others are saved."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(b"<html><body>no</body></html>", 404, {"Content-Type": "text/html"})})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")]  # asked once: a 404 is a refusal the module understands
    assert pauses == []
    assert _errors(caplog) == ["  → Error fetching 'alpha' after 1 attempt: HTTP 404"]
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    assert _summary(etl)["status"] == "ok"
    _assert_no_address(caplog.records)


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_a_rate_limit_or_a_server_error_is_asked_three_times(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], status: int) -> None:
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(b"", status)})
    cause = "HTTP 429, rate limited" if status == 429 else f"HTTP {status}"

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha")] * 3 + [_url("beta")]  # a 429 and a 5xx are worth two more attempts
    assert pauses == [5, 5]  # the pause before the second and the third attempt
    assert _errors(caplog) == [f"  → Error fetching 'alpha' after 3 attempts: {cause}"]
    assert [record.getMessage() for record in caplog.records if record.levelname == "WARNING" and "trying again" in record.getMessage()] == [
        f"  → Attempt {attempt}/3 for 'alpha' failed: {cause}; trying again in 5 seconds" for attempt in (1, 2)
    ]
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    _assert_no_address(caplog.records)


def test_a_transient_failure_once_is_asked_again_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """The first two attempts fail and the third gives the feed: two pauses, the cause in the log as warnings, and the run saves both feeds."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): [_Answer(b"", 503), requests.exceptions.ConnectionError("the wire was cut"), GOOD]})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha")] * 3 + [_url("beta")] and pauses == [5, 5]
    assert _errors(caplog) == []
    assert "Attempt 1/3 for 'alpha' failed: HTTP 503;" in caplog.text and "Attempt 2/3 for 'alpha' failed: ConnectionError;" in caplog.text
    assert [post["newsletter"] for post in _saved(etl)] == ["alpha", "beta"]
    _assert_no_address(caplog.records)


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_is_asked_three_times(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], error: type[Exception]) -> None:
    """Refused, cut or never answered: three attempts, the class of the failure in the log, and the run goes on with the other feed."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): error("HTTPSConnectionPool(host='alpha.substack.com', port=443): Max retries exceeded with url: /feed")})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha")] * 3 + [_url("beta")] and pauses == [5, 5]
    assert _errors(caplog) == [f"  → Error fetching 'alpha' after 3 attempts: {error.__name__}"]  # the cause: the class, never the message, which quotes the address
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    _assert_no_address(caplog.records)


@pytest.mark.parametrize(("answer", "status"), [(_Answer(b"", 503, CHALLENGE_HEADERS), 503), (_Answer(b"", 429, CHALLENGE_HEADERS), 429)], ids=["header with a 503", "header with a 429"])
def test_a_challenge_is_asked_once_even_behind_a_status_worth_another_attempt(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], answer: _Answer, status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): answer})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")] and pauses == []
    assert _errors(caplog) == [f"  → Error fetching 'alpha' after 1 attempt: HTTP {status}, Cloudflare challenge"]
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    _assert_no_address(caplog.records)


def test_a_page_answered_with_a_200_is_a_newsletter_that_answered_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """Its title used to make it a challenge: an ERROR line that counted as a failure. A 200 is an answer whatever its body holds (T-392): the
    warning of a feed without posts, the newsletter is not counted as failed, and the others are saved."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"})})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")] and pauses == []  # answered: not asked again
    assert _errors(caplog) == []
    assert _returned_errors(caplog) == ["Feed for 'alpha' returned errors: NonXMLContentType: text/html is not an XML media type"]  # the class of the parser's error, and its message: it quotes no address (T-465)
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    assert _summary(etl)["status"] == "ok"
    _assert_no_address(caplog.records)


@pytest.mark.parametrize(
    ("document", "titles"),
    [(JUST_A_MOMENT_FIRST_POST, ["Just a moment, please", "One post"]), (JUST_A_MOMENT_CHANNEL, ["One post"])],
    ids=["first post", "channel"],
)
def test_a_newsletter_called_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], document: bytes, titles: list[str]) -> None:
    """The title rule of T-375 took this newsletter for Cloudflare's page and refused it (T-392). Its posts are saved, and it is asked once."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(document)})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")] and pauses == []
    assert _errors(caplog) == [] and _warnings(caplog) == []
    assert [(post["title"], post["newsletter"]) for post in _saved(etl)] == [(title, "alpha") for title in titles] + [("One post", "beta")]
    assert _summary(etl)["status"] == "ok"


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], error: type[Exception]) -> None:
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): error("the address leads in circles")})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")] and pauses == []
    assert _errors(caplog) == [f"  → Error fetching 'alpha' after 1 attempt: {error.__name__}"]
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]


FAILED_RUNS = [  # every feed fails the same way: how many attempts that failure is worth, and the cause it leaves
    (lambda: _Answer(b"", 404), 1, "HTTP 404"),
    (lambda: _Answer(b"", 429), 3, "HTTP 429, rate limited"),
    (lambda: _Answer(b"", 503), 3, "HTTP 503"),
    (lambda: requests.exceptions.ConnectionError("the connection was refused"), 3, "ConnectionError"),
    (lambda: _Answer(b"", 503, CHALLENGE_HEADERS), 1, "HTTP 503, Cloudflare challenge"),
]
FAILED_RUN_IDS = ["HTTP 404", "HTTP 429", "HTTP 503", "connection error", "challenge"]


@pytest.mark.parametrize(("failed", "attempts", "cause"), FAILED_RUNS, ids=FAILED_RUN_IDS)
def test_a_run_whose_every_feed_failed_fails_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], failed, attempts: int, cause: str) -> None:
    """Every feed failed its request: the run fails in this cycle, each failed feed says why in the log once, and nothing is written."""
    etl = _etl()
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, failed())

    with pytest.raises(ETLError, match="none of the 2 feeds asked could be read"):
        etl.run()

    assert len(calls) == 2 * attempts  # 2 feeds, ONE attempt of extract by the class (T-397), `attempts` of the helper
    plural = "s" if attempts > 1 else ""
    assert _errors(caplog) == [f"  → Error fetching '{slug}' after {attempts} attempt{plural}: {cause}" for slug in NEWSLETTERS]  # one line per feed: extract is asked once
    assert pauses == ([5, 5] * 2 if attempts == 3 else [])  # the helper's own pauses: two per feed, when it asks again
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("failed", False, 1)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in etl.output_dir.glob("substack_2*.json")] == []  # no dated copy of a failure
    assert etl.circuit_breaker.state.failure_count == 1
    _assert_no_address(caplog.records)


def test_what_the_reading_of_the_document_raises_leaves_one_error_line_with_its_class(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Outside the request (feedparser is built not to raise over bytes; a bug of the module can): one ERROR line with the class, and the run goes on."""
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("beta"): _Answer(_feed(ONE_POST, ONE_POST))})  # another document: beta is read through the real parser
    parse = feedparser.parse

    def raising(source: Any, **kwargs: Any) -> feedparser.FeedParserDict:
        if source == GOOD.content:
            raise ValueError("the document broke the parser")
        return parse(source, **kwargs)

    monkeypatch.setattr(feedparser, "parse", raising)

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")]
    assert _errors(caplog) == ["  → Error fetching 'alpha': ValueError"]  # the class, never the message
    assert [post["newsletter"] for post in _saved(etl)] == ["beta", "beta"]  # beta's document has two posts: it is saved, both of them


def test_feeds_without_posts_are_an_empty_run_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    etl = _etl()
    calls = _serve(monkeypatch, _Answer(_feed()))

    metrics = etl.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    assert len(calls) == 2  # both feeds answered: nothing to retry
    assert metrics.is_successful is False
    summary = _summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)
    assert etl.circuit_breaker.state.failure_count == 0


def test_feeds_that_answer_with_a_malformed_body_keep_todays_warning_and_are_an_empty_run(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A 2xx is a request that was answered, whatever the body held: it is not a failed request, and the run stays an empty one."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, _Answer(b"not a feed at all"))

    metrics = etl.run()

    assert metrics.is_successful is False
    assert len(calls) == 2  # answered, with a body that is no feed: not asked again either
    assert caplog.text.count("returned errors:") == 2 and "Error fetching" not in caplog.text
    assert (_summary(etl)["status"], _summary(etl)["empty_streak"]) == ("empty", 1)


def test_feeds_with_posts_are_saved_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    etl = _etl()
    _serve(monkeypatch, _Answer(_feed(ONE_POST)))

    metrics = etl.run()

    assert metrics.is_successful is True
    summary = _summary(etl)
    assert (summary["status"], summary["records_extracted"], summary["records_transformed"], summary["records_loaded"]) == ("ok", 2, 2, 2)
    saved = _saved(etl)
    assert [post["newsletter"] for post in saved] == ["alpha", "beta"]
    assert saved[0] == {
        "title": "One post",
        "url": "https://example.com/one",
        "description": "A summary",
        "published_at": "2026-12-04T10:00:00+00:00",  # with its zone since T-426: the instant did not change
        "source": "Substack (alpha)",
        "author": "alpha",
        "newsletter": "alpha",
    }
    dated = list(etl.output_dir.glob("substack_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved  # the dated copy of the run


def test_a_failed_feed_is_skipped_and_the_other_one_is_loaded(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """One feed fails and another answers with posts: the run goes on, as before, and the failure is an ERROR now."""
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(b"", 403)})

    metrics = etl.run()

    assert metrics.is_successful is True
    assert len(calls) == 2  # the run succeeded on its first attempt
    assert caplog.text.count("Error fetching 'alpha'") == 1 and "HTTP 403" in caplog.text
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    assert _summary(etl)["status"] == "ok"


def test_a_feed_behind_a_redirect_is_read_and_a_redirect_to_a_404_names_the_404(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """requests follows a redirect itself: the document is read from where it came, and the status is the one of the final answer."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(_feed(ONE_POST), url=MOVED_TO), _url("beta"): _Answer(b"", 404, {"Content-Type": "text/html"}, url="https://beta.example.com/feed")})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")]  # one request each: following the redirect is not the module's doing
    assert _errors(caplog) == ["  → Error fetching 'beta' after 1 attempt: HTTP 404"]  # the 301 feedparser used to keep is not what the target answered
    assert [post["newsletter"] for post in _saved(etl)] == ["alpha"]


# --- A newsletter on its own domain (T-397) ---


def test_a_newsletter_on_its_own_domain_is_read_at_the_address_of_its_configuration(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """The module built {slug}.substack.com/feed for every newsletter, and the one on its own domain answered 404 at every cycle. Its
    configuration gives the address of its feed now: one request, like the others, and its posts saved under its slug."""
    etl = _etl([NEWSLETTERS[0], OWN_DOMAIN])
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD)

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), OWN_DOMAIN["url"]] and pauses == []  # one request each; the address built from the slug is not asked
    assert _errors(caplog) == [] and _warnings(caplog) == []
    assert [(post["title"], post["newsletter"], post["source"]) for post in _saved(etl)] == [("One post", "alpha", "Substack (alpha)"), ("One post", "gamma", "Substack (gamma)")]
    assert _summary(etl)["status"] == "ok"


def test_a_newsletter_configured_as_a_dict_without_an_address_keeps_the_address_of_its_slug(monkeypatch: pytest.MonkeyPatch) -> None:
    """The address built from the slug stays the default when the configuration gives none."""
    etl = _etl([{"slug": "gamma"}])
    calls = _serve(monkeypatch, GOOD)

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("gamma")]


def test_the_default_configuration_gives_the_newsletter_on_its_own_domain_the_address_of_its_feed() -> None:
    """The four newsletters of production: three on Substack, and one on its own domain. Nothing is asked here."""
    addresses = [substack_etl._feed_address(newsletter) for newsletter in substack_etl.DEFAULT_NEWSLETTERS]

    assert addresses == [
        ("aimadesimple0", "https://aimadesimple0.substack.com/feed"),
        ("adhdweasel", "https://adhdweasel.substack.com/feed"),
        ("interconnects", "https://www.interconnects.ai/feed"),
        ("thepragmaticengineer", "https://thepragmaticengineer.substack.com/feed"),
    ]


def test_a_newsletter_configured_without_a_slug_fails_the_run_before_any_request_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A configuration that names no newsletter is not read as one: the run fails with its message, nothing is asked, and the previous file stays."""
    etl = _etl([NEWSLETTERS[0], {"url": OWN_DOMAIN["url"]}])
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    calls = _serve(monkeypatch, GOOD)

    with pytest.raises(ETLError, match="needs a slug"):
        etl.run()

    assert calls == [] and previous.read_bytes() == PREVIOUS


# --- Names, not addresses (T-397) ---


def _info(caplog: pytest.LogCaptureFixture, logger: str) -> list[str]:
    """The INFO lines of ``logger``, in order."""
    return [record.getMessage() for record in caplog.records if record.levelname == "INFO" and record.name == logger]


def test_no_line_names_a_newsletter_by_its_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: the line that said a newsletter was being fetched named it by the address of its feed. Every line names it by its slug now, be the
    newsletter on Substack or on its own domain."""
    etl = _etl([NEWSLETTERS[0], OWN_DOMAIN])
    caplog.set_level(logging.INFO, logger=etl.logger.name)
    _serve(monkeypatch, GOOD)

    assert etl.run().is_successful is True

    lines = _info(caplog, etl.logger.name)
    assert [line for line in lines if "Fetching RSS feed" in line] == ["Fetching RSS feed: alpha", "Fetching RSS feed: gamma"]
    assert all("http" not in line and ".substack.com" not in line and ".example.com" not in line for line in lines), lines


# --- One level of retries (T-397) ---


class _OtherETL(BaseETL):
    """Any other ETL of the project: the base class keeps its own retries for them."""

    def extract(self) -> list:
        return []

    def transform(self, data: list) -> list:
        return data

    def load(self, data: list) -> None:
        return None


def test_the_class_asks_extract_once_by_default_and_the_other_etls_keep_their_retries() -> None:
    """T-397: the helper asks a feed that failed three times, 5 s apart; the base class asked ``extract`` four times on top, which made up
    to twelve requests per feed and run. The class asks it once now. A caller may still ask for more."""
    assert SubstackETL().max_retries == 0 and SubstackETL(max_retries=2).max_retries == 2
    assert _OtherETL(name="other").max_retries == 3


def test_a_silent_feed_is_asked_three_times_in_a_run_never_twelve(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """The four newsletters of production, none answering: twelve requests in all, where there were forty-eight. The run still fails as a
    failed run must: the error reaches the base class, which counts it once in the circuit breaker and says so in the summary."""
    etl = SubstackETL()  # the default configuration: four newsletters
    etl.retry_delay = 0
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, requests.exceptions.ReadTimeout("no answer in time"))

    with pytest.raises(ETLError, match="none of the 4 feeds asked could be read"):
        etl.run()

    newsletters = [substack_etl._feed_address(newsletter) for newsletter in substack_etl.DEFAULT_NEWSLETTERS]
    assert len(newsletters) == 4
    assert [call["url"] for call in calls] == [address for _, address in newsletters for _ in range(3)]  # each feed three times, in turn: three, never twelve
    assert pauses == [5, 5] * 4  # the helper's pauses, and none of the class
    assert _errors(caplog) == [f"  → Error fetching '{slug}' after 3 attempts: ReadTimeout" for slug, _ in newsletters]  # one line per feed, not four
    class_errors = [record.getMessage() for record in caplog.records if record.levelname == "ERROR" and record.getMessage().startswith("extract failed")]
    assert len(class_errors) == 1 and class_errors[0].startswith("extract failed after 1 attempt: RuntimeError: Substack ETL read nothing")
    assert [line for line in _warnings(caplog) if "Retrying in" in line] == []  # the class does not ask extract again
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("failed", False, 1)
    assert etl.circuit_breaker.state.failure_count == 1
    _assert_no_address(caplog.records)


# What counts as a refusal is the helper's rule, pinned once for the three modules in ``Tests/unit/test_feed_fetch.py``; the runs above
# are the same rule seen from this module: a 404 and a 403 once, a 429, a 5xx and a connection failure three times, a challenge once.

# --- The stamp of a post names its zone (T-426) ---


def test_published_at_names_its_zone_and_the_instant_of_the_feed() -> None:
    """T-426: ``published_parsed`` is the date of the feed, in UTC, taken to pieces by feedparser. The module built a ``datetime`` from
    the pieces without a zone and wrote it as it was (``2026-12-04T10:00:00``): whoever read it gave it a zone of their own. It names its
    zone now, and the instant is the one the feed gave."""
    pieces = time.struct_time((2026, 12, 4, 10, 0, 0, 4, 338, 0))  # what feedparser hands over for the 4th of December of 2026, 10:00, in UTC
    etl = _etl()
    post = {"title": "One post", "link": "https://example.invalid/one", "published_parsed": pieces, "_newsletter_slug": "alpha"}  # the address is made up

    (article,) = etl.transform([post])

    assert article["published_at"] == "2026-12-04T10:00:00+00:00"
    assert datetime.fromisoformat(article["published_at"]) == datetime(*pieces[:6], tzinfo=UTC)  # the same instant, with its zone


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a newsletter feed that returned errors interpolated the exception of the feed parser as text. Its message can carry the address of
# the feed, and with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it
# quotes no address. The newsletter keeps being named as before, by its slug, and the run ends as it ended: the feed is skipped and not counted as failed.
MADE_UP = "https://example.invalid/feeds/newsletters/alpha/feed"  # made up: the address the error of the parser quotes below; no site answers it
TRUNCATED = _feed(ONE_POST).partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _parser_that_stops_with(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    """The helper reads every document for real and hands it back as one the parser stopped on, with ``lost`` as its error, as feedparser does
    when its strict parser gives up. The module says the warning only of a feed without posts, so the document has none."""
    real_parse = feedparser.parse

    def parse(document: bytes, *args: Any, **options: Any) -> feedparser.FeedParserDict:
        parsed = real_parse(document, *args, **options)
        parsed["bozo"] = 1
        parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(feedparser, "parse", parse)


def _returned_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The warnings that say a newsletter feed returned errors."""
    return [line for line in _warnings(caplog) if "returned errors" in line]


def test_the_warning_of_a_feed_that_did_not_parse_names_the_newsletter_and_the_class_of_an_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """T-465: the warning interpolated the exception of the parser as text. It names the newsletter, as before, by its slug, and says the error the
    way T-410 says one: its class, and its message only when it quotes no address. The feed is skipped and not counted as failed, as before."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(_feed())})  # a document without posts: the warning is said of it alone
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))

    assert etl.run().is_successful is True

    assert _returned_errors(caplog) == ["Feed for 'alpha' returned errors: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"] and _summary(etl)["status"] == "ok"


def test_the_warning_of_a_feed_that_is_not_well_formed_names_the_newsletter_and_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said, and the newsletter is named as before, by its slug."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, GOOD, **{_url("alpha"): _Answer(TRUNCATED)})

    assert etl.run().is_successful is True

    (line, *others) = _returned_errors(caplog)
    assert not others and line.startswith("Feed for 'alpha' returned errors: SAXParseException: ")
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    _assert_no_address(caplog.records)


# --- T-483: the line of a post the transform skips names the class of its error ---
# The warning interpolated the exception of the transform as text. What the block catches is local, but an error raised
# while a post is read can quote an address. The line says now what error_text keeps of the error: its class, and its
# message only when it quotes no address. The post is skipped, as before.


def test_the_line_of_a_post_the_transform_skips_names_the_class_of_an_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-483: the warning carried the message of the exception."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    def raising(html: str) -> str:
        raise ValueError(f"could not read {MADE_UP}")

    monkeypatch.setattr(substack_etl, "html_to_text", raising)

    assert etl.transform([{"title": "One post", "link": "https://example.com/one"}]) == []

    assert [line for line in _warnings(caplog) if line.startswith("Skipping post")] == ["Skipping post due to transform error: ValueError"]
    assert "example.invalid" not in caplog.text and "could not read" not in caplog.text  # neither the address nor the message


# --- The posts of a newsletter that gave nothing stay in the file (T-519) ---

DEAD = _url("alpha")  # what the newsletter that gives nothing in these runs is asked by
REFUSES = _Answer(b"", 404)  # what a newsletter answers when its request fails in these runs
GIVES_NOTHING = [  # the two ways a newsletter gives nothing in a run, and the words that end its warning
    pytest.param(REFUSES, substack_etl.COULD_NOT_BE_READ, id="refuses"),
    pytest.param(_Answer(_feed()), substack_etl.GAVE_NO_POST, id="answers-with-no-post"),
]
ONE_SAVED = [{"title": "One post", "url": "https://example.com/one", "description": "A summary", "published_at": "2026-12-04T10:00:00+00:00", "source": f"Substack ({slug})", "author": slug, "newsletter": slug} for slug in NEWSLETTERS]  # what the two answer with ``GOOD``


def _good_run_before(monkeypatch: pytest.MonkeyPatch, etl: SubstackETL) -> bytes:
    """The file a run leaves where both newsletters answered ``DOCUMENTS``: what the next run keeps of a newsletter that gives nothing. Returns its bytes."""
    _serve(monkeypatch, GOOD, **DOCUMENTS)
    assert etl.run().is_successful is True
    return (etl.output_dir / LATEST).read_bytes()


def _kept(caplog: pytest.LogCaptureFixture, etl: SubstackETL) -> list[str]:
    """The lines of the ETL's logger that say what was kept of a newsletter that gave nothing."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith("Kept ")]


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING)
def test_a_newsletter_that_gives_nothing_keeps_its_posts_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, gives: _Answer, ending: str) -> None:
    """T-519. Until it, the run wrote what the other newsletter answered alone, ended well, and the posts of that one were gone from the file until it
    gave some again; an answer with no post left not even a line. They are kept now, as the previous file holds them, in the place of their
    newsletter, and what the other one answered replaces its own. One warning names the newsletter and the count; no line names an address."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    calls = _serve(monkeypatch, GOOD, **(DOCUMENTS | {DEAD: gives}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    saved = _saved(etl)
    assert saved == GOLDEN  # the posts alpha had in the previous file, every field as it was, in their place, then what beta answered
    assert json.loads(sorted(etl.output_dir.glob("substack_2*.json"))[-1].read_text(encoding="utf-8")) == saved  # the dated copy of the run holds them too
    assert _kept(caplog, etl) == [f"Kept 3 posts of alpha from the previous file: {ending}"]
    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")]
    assert _summary(etl)["status"] == "ok"
    _assert_no_address(caplog.records)


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING)
def test_a_first_run_with_a_newsletter_that_gives_nothing_saves_the_others_and_says_that_nothing_was_kept(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, gives: _Answer, ending: str) -> None:
    """No previous file: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the
    newsletter gave nothing, and that the previous file held none of its posts (T-438)."""
    etl = _etl()
    _serve(monkeypatch, GOOD, **(DOCUMENTS | {DEAD: gives}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    assert _saved(etl) == GOLDEN[3:]
    assert _kept(caplog, etl) == [f"Kept nothing of alpha from the previous file: {ending}, and the file held none of its posts"]


def test_a_newsletter_on_its_own_domain_keeps_its_posts_under_its_slug(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """That newsletter is configured as a dict: what names it in the file, in the warning and in the order of the file is its slug, as for the others."""
    etl = _etl([NEWSLETTERS[0], OWN_DOMAIN])
    (etl.output_dir / LATEST).write_text(json.dumps([ONE_SAVED[0], {"title": "Of the run before", "newsletter": "gamma"}]), encoding="utf-8")
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, GOOD, **{OWN_DOMAIN["url"]: REFUSES})

    assert etl.run().is_successful is True

    assert [(post["title"], post["newsletter"]) for post in _saved(etl)] == [("One post", "alpha"), ("Of the run before", "gamma")]  # in the order of the newsletters
    assert _kept(caplog, etl) == [f"Kept 1 post of gamma from the previous file: {substack_etl.COULD_NOT_BE_READ}"]
    _assert_no_address(caplog.records)


def test_a_run_where_every_newsletter_answers_saves_what_it_read_and_carries_nothing_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The previous file holds posts the run does not get again: they are not carried into the file of the run, which holds what the newsletters
    answered, each post once, and no line speaks of kept posts."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    _serve(monkeypatch, GOOD)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    assert _saved(etl) == ONE_SAVED
    assert _kept(caplog, etl) == []


def test_the_posts_kept_by_a_run_are_in_the_next_one_once_while_the_newsletter_stays_down(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Run after run while a newsletter gives nothing: its kept posts are in every file once, as they were in the file of the good run."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    for _ in range(2):
        _serve(monkeypatch, GOOD, **(DOCUMENTS | {DEAD: REFUSES}))

        assert etl.run().is_successful is True

        assert _saved(etl) == GOLDEN

    assert _kept(caplog, etl) == [f"Kept 3 posts of alpha from the previous file: {substack_etl.COULD_NOT_BE_READ}"] * 2  # one line per run


def test_a_run_where_every_newsletter_fails_fails_and_the_file_of_the_last_good_run_stays(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """What was read alone decides whether the run fails. The previous file holds posts of both newsletters, enough to write a file from: they are
    not written as a run of their own, and no line says that posts were kept."""
    etl = _etl()
    before = _good_run_before(monkeypatch, etl)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, REFUSES)

    with pytest.raises(ETLError, match="none of the 2 feeds asked could be read"):
        etl.run()

    assert (etl.output_dir / LATEST).read_bytes() == before
    assert _kept(caplog, etl) == []


def test_a_run_where_every_newsletter_answers_with_no_post_is_an_empty_run_and_the_file_of_the_last_good_run_stays(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Every newsletter answered, with nothing in it (T-214): the run is an empty one, ``load`` is not reached, and the file stays as it is."""
    etl = _etl()
    before = _good_run_before(monkeypatch, etl)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, _Answer(_feed()))

    assert etl.run().is_successful is False

    assert _summary(etl)["status"] == "empty"
    assert (etl.output_dir / LATEST).read_bytes() == before
    assert _kept(caplog, etl) == []


DAMAGED = [  # a file of the run before that cannot be read whole, and how the line of the reading says it
    pytest.param(b'[{"title": "half of a post"', "JSONDecodeError:", id="not-JSON"),  # the file of a write that failed, or of a restore cut short
    pytest.param(b'{"posts": []}', "ValueError: the file holds no list of posts", id="not-a-list"),  # JSON, and not the shape of the file
    pytest.param(b'[{"newsletter": "alpha", "title": "Kept"}, "a line of text"]', "ValueError: the file holds no list of posts", id="a-record-of-another-kind"),
]


@pytest.mark.parametrize(("previous", "how"), DAMAGED)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, previous: bytes, how: str) -> None:
    """T-496. The previous file is read to keep posts from it: one that is there and cannot be read whole ends the load with ``ETLError`` before
    anything is written, and the class ends the run with it: one failure in the circuit breaker, and ``failed`` in its summary. The helper says how
    in one line at ERROR, no line says that posts were kept, and the file stays as it is."""
    etl = _etl()
    (etl.output_dir / LATEST).write_bytes(previous)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, GOOD, **{DEAD: REFUSES})

    with pytest.raises(ETLError):
        etl.run()

    (said, *again) = [record.getMessage() for record in caplog.records if record.getMessage().startswith("The file of the run before could not be read whole")]
    assert said.startswith(f"The file of the run before could not be read whole ({how}") and said.endswith("): the run ends here and leaves the file as it is")
    assert all(line == said for line in again)  # the class asks the load again, and every reading says the same
    assert _kept(caplog, etl) == []
    assert (etl.output_dir / LATEST).read_bytes() == previous
    assert [path.name for path in etl.output_dir.glob("substack_2*.json")] == []  # no dated copy of a failure
    assert _summary(etl)["status"] == "failed"
    assert etl.circuit_breaker.state.failure_count == 1
