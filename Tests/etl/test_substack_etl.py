"""Substack ETL: the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

Until the change ``feedparser.parse`` made the request itself, and it raises for neither an HTTP error nor a connection never made: nothing held a timeout on the socket, and a request that failed could not be tried again on purpose. The rule of PR 113 stays as it was: a newsletter that cannot be read leaves ONE ERROR line with its cause (the HTTP status, or the class of the exception: never the address), the run goes on with the others, and when every feed failed the error reaches the base class, which tries ``extract`` four times, records the failure in the circuit breaker and raises ``ETLError`` in that same cycle. A feed that answers with no post is an empty run as before: that is the rule of T-214 and it is right.

What the change adds, under the retry policy of the family (T-375): every request carries a timeout and the headers feedparser sent while it fetched the feeds itself; a connection error, a timeout, a 429 and a 5xx are asked three times at most, with a pause between two; any other 4xx, and an answer that carries a challenge, once; and a feed that answered, with posts or without, is not asked again. ``requests`` follows a redirect itself, so the module reads the status of the final answer, where feedparser kept the one of the first hop.

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test reads or writes the real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py`` gives every ETL test.
"""

import json
import logging
import socket
from types import SimpleNamespace
from typing import Any

import feedparser
import pytest
import requests

from src.etl.base import ETLError
from src.etl.substack import substack_etl
from src.etl.substack.substack_etl import SubstackETL

NEWSLETTERS = ["alpha", "beta"]  # two feeds, so one can fail while the other answers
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
# The request as feedparser made it while it fetched the feeds itself: its user agent and its four headers.
FEEDPARSER_HEADERS = {"User-Agent": feedparser.USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}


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
        "published_at": "2026-12-04T17:30:00",
        "source": "Substack (alpha)",
        "author": "N. N.",
        "newsletter": "alpha",
    },
    {
        "title": "Second: una niña",
        "url": "https://alpha.example.com/2026/12/second/",
        "description": "Body two & more",
        "published_at": "2026-12-03T09:00:00",
        "source": "Substack (alpha)",
        "author": "alpha",
        "newsletter": "alpha",
    },
    {
        "title": "First",
        "url": "https://alpha.example.com/2026/12/first/",
        "description": "Body one & more",
        "published_at": "2026-12-02T22:15:00",
        "source": "Substack (alpha)",
        "author": "alpha",
        "newsletter": "alpha",
    },
    {
        "title": "Čtvrtý příspěvek",
        "url": "https://beta.substack.com/p/fourth/",
        "description": "Tělo čtyři & more",
        "published_at": "2026-12-01T08:00:00",
        "source": "Substack (beta)",
        "author": "someone",
        "newsletter": "beta",
    },
    {
        "title": "Pátý",
        "url": "https://beta.substack.com/p/fifth/",
        "description": "Body five & more",
        "published_at": "2026-12-01T03:45:00",
        "source": "Substack (beta)",
        "author": "beta",
        "newsletter": "beta",
    },
]  # captured on the unchanged module (4f48ad2b), through feedparser's own fetch, before T-374: every field of every post of latest.json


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


def _etl() -> SubstackETL:
    """An instance on the isolated root over two feeds, with no pause between the retries of the class."""
    etl = SubstackETL(newsletters=NEWSLETTERS)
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
    """Collect every pause of the module instead of waiting. The class waits nothing here: ``retry_delay`` is 0."""
    waited: list[float] = []
    monkeypatch.setattr(substack_etl, "time", SimpleNamespace(sleep=waited.append), raising=False)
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


def test_every_request_carries_the_timeout_and_the_headers_feedparser_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same user agent and the same headers as until now (so that the answer does not change), and 30 seconds on the socket: there were none."""
    etl = _etl()
    calls = _serve(monkeypatch, GOOD, **DOCUMENTS)

    etl.run()

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")]  # one request each: a feed that answered is not asked again
    for call in calls:
        assert call["headers"] == FEEDPARSER_HEADERS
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


@pytest.mark.parametrize(
    ("answer", "status"),
    [(_Answer(b"", 503, CHALLENGE_HEADERS), 503), (_Answer(b"", 429, CHALLENGE_HEADERS), 429), (_Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}), 200)],
    ids=["header with a 503", "header with a 429", "page with a 200"],
)
def test_a_challenge_is_asked_once_even_behind_a_status_worth_another_attempt(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], answer: _Answer, status: int) -> None:
    """The status alone would be tried again; Cloudflare's header, or its page, says a plain client will never pass."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, GOOD, **{_url("alpha"): answer})

    assert etl.run().is_successful is True

    assert [call["url"] for call in calls] == [_url("alpha"), _url("beta")] and pauses == []
    assert _errors(caplog) == [f"  → Error fetching 'alpha' after 1 attempt: HTTP {status}, Cloudflare challenge"]
    assert [post["newsletter"] for post in _saved(etl)] == ["beta"]
    _assert_no_address(caplog.records)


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
    """Every feed failed its request: the run fails in this cycle, each failed feed says why in the log, and nothing is written."""
    etl = _etl()
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    calls = _serve(monkeypatch, failed())

    with pytest.raises(ETLError, match="none of the 2 feeds asked could be read"):
        etl.run()

    assert len(calls) == 2 * 4 * attempts  # 2 feeds, 4 attempts of extract by the class (1 + max_retries), `attempts` of the module
    plural = "s" if attempts > 1 else ""
    assert _errors(caplog) == [f"  → Error fetching '{slug}' after {attempts} attempt{plural}: {cause}" for _ in range(4) for slug in NEWSLETTERS]  # one line per feed and per attempt of the class
    assert pauses == ([5, 5] * (2 * 4) if attempts == 3 else [])  # the module's own pauses: two per feed and per attempt of the class, when it asks again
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

    monkeypatch.setattr(substack_etl.feedparser, "parse", raising)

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
        "published_at": "2026-12-04T10:00:00",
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


@pytest.mark.parametrize(
    ("answer", "refusal"),
    [
        (_Answer(_feed(ONE_POST)), None),
        (_Answer(_feed()), None),
        (_Answer(b"not a feed at all"), None),  # answered, whatever the body held: today's warning says the body is no feed
        (_Answer(b""), None),
        (_Answer(_feed(ONE_POST), 204), None),
        (_Answer(b"", 304), ("HTTP 304", False)),  # a 3xx that is still the final answer led nowhere: never retried
        (_Answer(b"", 400), ("HTTP 400", False)),
        (_Answer(b"", 403), ("HTTP 403", False)),
        (_Answer(b"", 404), ("HTTP 404", False)),
        (_Answer(b"", 429), ("HTTP 429, rate limited", True)),
        (_Answer(b"", 500), ("HTTP 500", True)),
        (_Answer(b"", 503), ("HTTP 503", True)),
        (_Answer(b"", 429, CHALLENGE_HEADERS), ("HTTP 429, Cloudflare challenge", False)),  # the status alone would be tried again
        (_Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}), ("HTTP 200, Cloudflare challenge", False)),
    ],
    ids=["200 with posts", "200 without posts", "200 malformed", "200 empty", "204", "304", "400", "403", "404", "429", "500", "503", "429 with the header", "200 with the page"],
)
def test_what_counts_as_a_refusal(answer: _Answer, refusal: tuple[str, bool] | None) -> None:
    assert substack_etl._refusal(answer) == refusal
