"""KDnuggets (``news_get_kdnuggets``): the feed is asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

Until the change ``feedparser.parse`` made the request itself, and it raises for neither an HTTP error nor a connection never
made: a dead feed came back as a feed without entries, the loop of three attempts stopped at that first empty answer, and
nothing held a timeout on the socket. Now a failed request is logged with its cause (the HTTP status, or the class of the
exception: never the address) and ends the run, and the previous files are kept. A connection error, a timeout, a 429 and a
5xx are tried again; any other 4xx, and an answer that carries a challenge, are not. A run that reads nothing still ends
with an error (T-362 / T-363).

When the server answers the address with its check of the browser (T-500), the feed is read through the Chromium of the
image, as Uneed reads since T-362. The page of the check is a double: from the network of the developer the site answers
the feed.

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``. No test launches a browser: ``sync_playwright`` is faked.
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import feedparser
import feedparser.http
import pytest
import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_kdnuggets as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

HOST = "www.kdnuggets.com"
FEED = f"https://{HOST}/feed"
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
LINK = "https://www.kdnuggets.com/2026/12/a-story/"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["kdnuggets.csv", "kdnuggets.json"]  # and no dated copy: a run that fails writes none
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>KDnuggets</title><link>https://www.kdnuggets.com/</link><description>news</description>' + "".join(items) + "</channel></rss>"
    ).encode()


def _story(title: str = "A story", link: str = LINK, published: str = PUBLISHED, identifier: str = "kdn-story") -> str:
    return f'<item><title>{title}</title><link>{link}</link><guid isPermaLink="false">{identifier}</guid><pubDate>{published}</pubDate><category>AI</category><description>A summary</description></item>'


# The document of the golden test: three stories in a known order, dated three ways, and a fourth that repeats the title of
# the third under another id, which the module drops. It declares no encoding, so the character set comes from the answer's
# Content-Type; its first link is relative, so it is completed from where the document came from.
DOCUMENT = (
    '<?xml version="1.0"?>\n<rss version="2.0">\n<channel>\n  <title>KDnuggets</title>\n  <link>https://www.kdnuggets.com/</link>\n  <description>news</description>\n'
    '  <item><title>Third: café &amp; code</title><link>/2026/12/third/</link><guid isPermaLink="false">kdn-3</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><category>AI</category><category>Python</category><description>Body three</description></item>\n'
    '  <item><title>Second: una ni&#241;a</title><link>https://www.kdnuggets.com/2026/12/second/</link><guid isPermaLink="false">kdn-2</guid><pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate><category>LLM</category><description>Body two</description></item>\n'
    '  <item><title>First</title><link>https://www.kdnuggets.com/2026/12/first/</link><guid isPermaLink="false">kdn-1</guid><pubDate>Wed, 02 Dec 2026 23:15:00 +0100</pubDate><category>Data</category><description>Body one</description></item>\n'
    '  <item><title>First</title><link>https://www.kdnuggets.com/2026/12/first-again/</link><guid isPermaLink="false">kdn-1-again</guid><pubDate>Wed, 02 Dec 2026 22:00:00 +0100</pubDate><description>Body one, again</description></item>\n'
    "</channel>\n</rss>\n"
).encode()


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {FEED: _Answer(DOCUMENT)}  # for ``capture.py``: what the address answers
DEFAULT = _Answer(_rss(_story()))  # for ``capture.py``: what any other address answers


def records() -> list[list[Any]]:
    """The articles the fetch builds: title, link, date, tags and id, in the order the module keeps them."""
    return [[article["title"], article["url"], article["published_at"], article["tags"], article["kdnuggets_id"]] for article in etl.get_kdnuggets_data()]


GOLDEN = [
    ["Third: café & code", "https://www.kdnuggets.com/2026/12/third/", "Fri, 04 Dec 2026 17:30:00 +0000", ["AI", "Python"], "kdn-3"],
    ["Second: una niña", "https://www.kdnuggets.com/2026/12/second/", "Thu, 03 Dec 2026 09:00:00 GMT", ["LLM"], "kdn-2"],
    ["First", "https://www.kdnuggets.com/2026/12/first/", "Wed, 02 Dec 2026 23:15:00 +0100", ["Data"], "kdn-1"],
]  # captured on the unchanged module, through feedparser's own fetch, before T-374


def _serve(monkeypatch: pytest.MonkeyPatch, default: _Answer | Exception, **answers: Any) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer every address with ``default``, except the addresses in ``answers``.

    An answer is a status with its document (``_Answer``) or an exception to raise; a list of them is used one per call, the
    last one repeating. Returns the calls, in order: an address the retry loop tries again appears once per attempt.
    """
    calls: list[dict[str, Any]] = []

    def get(url: str, **kwargs: Any) -> _Answer:
        calls.append({"url": url, **kwargs})
        answer = answers.get(url, default)
        if isinstance(answer, list):
            answer = answer[min(len([call for call in calls if call["url"] == url]), len(answer)) - 1]
        if isinstance(answer, Exception):
            raise answer
        answer.url = url
        return answer

    monkeypatch.setattr(etl.requests, "get", get)
    return calls


def _previous(root: Path) -> Path:
    """The two files of the last good run. A failed run must leave every one as it is, and add no dated copy."""
    folder = root / "data" / "kdnuggets"
    folder.mkdir(parents=True)
    for name in NAMES:
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == NAMES
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


def _assert_no_address(records: list[logging.LogRecord]) -> None:
    """No warning and no error of the run names the address: the host and the cause, never more."""
    assert all("http" not in record.getMessage() for record in records if record.levelname in ("WARNING", "ERROR"))


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the KDnuggets tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every path the module resolves lands under ``tmp_path``: its own project root, and the one of ``ensure_directories``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting."""
    pauses: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def test_a_good_feed_gives_the_records_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same titles, links, dates, tags, ids and order as the module produced while feedparser fetched the feed itself (T-374)."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    assert records() == GOLDEN


def test_a_feed_with_three_entries_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    folder = root / "data" / "kdnuggets"
    saved = json.loads((folder / "kdnuggets.json").read_text(encoding="utf-8"))
    assert [[article["title"], article["url"], article["published_at"]] for article in saved] == [record[:3] for record in GOLDEN]
    assert all(article["source"] == "kdnuggets.com" for article in saved)
    assert all(set(article) == {"title", "url", "source", "published_at", "metadata"} for article in saved)
    assert [{key: value for key, value in article["metadata"].items() if key != "processed_at"} for article in saved] == [
        {"api_source": "kdnuggets_rss", "summary": record_summary, "tags": record[3]} for record, record_summary in zip(GOLDEN, ["Body three", "Body two", "Body one"], strict=True)
    ]
    dated = [path for path in folder.iterdir() if path.name not in NAMES]
    assert len(dated) == 1 and dated[0].name.startswith("kdnuggets_2") and dated[0].read_bytes() == (folder / "kdnuggets.json").read_bytes()  # the dated copy of the run
    assert (folder / "kdnuggets.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == sorted(NAMES + [dated[0].name])
    assert sleeps == []  # a healthy run never waits


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The name Watchtower asks under (T-336; T-396): this feed answered 403 to the agent of the scrapers on 2026-12-06, and 200 with 10
    entries under this one; the other headers as feedparser made them, and a timeout on the socket: there was none."""
    calls = _serve(monkeypatch, _Answer(_rss(_story())))

    etl.main()

    (call,) = calls
    assert call["url"] == FEED
    assert call["headers"] == {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
    assert call["timeout"] == 30


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_is_tried_three_times_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]) -> None:
    """Refused, cut or never answered: three attempts, the class of the failure in the log, and the run fails."""
    folder = _previous(root)
    calls = _serve(monkeypatch, error(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /feed"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=error.__name__) as failure:
        etl.main()

    assert [call["url"] for call in calls] == [FEED] * 3  # the module's own loop: three attempts
    assert sleeps == [5, 5]  # the pause before the second and the third attempt
    assert f"after 3 attempts: {error.__name__}" in caplog.text  # the cause: the class, never the message, which quotes the address
    _assert_no_address(caplog.records)
    assert HOST in str(failure.value) and "http" not in str(failure.value) and failure.value.__cause__ is None and failure.value.__context__ is None
    _assert_kept(folder)


def test_a_connection_failure_once_is_tried_again_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first attempt fails and the second gives the feed: one pause, the cause in the log, and the run saves the articles."""
    calls = _serve(monkeypatch, DEFAULT, **{FEED: [requests.exceptions.ConnectionError("the wire was cut"), _Answer(_rss(_story()))]})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [FEED] * 2 and sleeps == [5]
    assert "ConnectionError" in caplog.text and "Error" not in [record.levelname for record in caplog.records]
    (article, *_) = json.loads((root / "data" / "kdnuggets" / "kdnuggets.json").read_text(encoding="utf-8"))
    assert article["title"] == "A story"


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_is_asked_once_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """HTTP 403 or 404: one request, the cause in the log, the run ends with an error and the previous files are kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(b"<html><body>no</body></html>", status, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=f"HTTP {status}") as failure:
        etl.main()

    assert [call["url"] for call in calls] == [FEED]  # asked once: any other 4xx is not tried again
    assert sleeps == []
    assert f"after 1 attempt: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    assert HOST in str(failure.value) and "http" not in str(failure.value) and failure.value.__cause__ is None and failure.value.__context__ is None
    _assert_kept(folder)


@pytest.mark.parametrize("status", [500, 429])
def test_a_server_error_or_a_rate_limit_is_tried_three_times_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(b"<html><body>later</body></html>", status, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=f"HTTP {status}") as failure:
        etl.main()

    assert [call["url"] for call in calls] == [FEED] * 3  # a 5xx and a 429 are tried again
    assert sleeps == [5, 5]
    assert f"after 3 attempts: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    assert "http" not in str(failure.value)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [429, 503])
def test_a_rate_limit_or_an_error_behind_a_challenge_is_not_tried_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    _previous(root)  # the previous files must survive this too
    calls = _serve(monkeypatch, _Answer(b"", status, CHALLENGE_HEADERS))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=f"HTTP {status}, Cloudflare challenge"):
        etl.main()

    assert [call["url"] for call in calls] == [FEED] and sleeps == []


def test_a_challenge_page_with_status_200_ends_the_run_and_names_the_cause(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Until the change such a page was a feed without entries: "the ETL read nothing" said nothing of the challenge."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match="HTTP 200, Cloudflare challenge"):
        etl.main()

    assert [call["url"] for call in calls] == [FEED] and sleeps == []
    assert "Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, error("the address leads in circles"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=error.__name__):
        etl.main()

    assert [call["url"] for call in calls] == [FEED] and sleeps == []
    assert f"after 1 attempt: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The feed answered, with nothing in it: there is nothing to try again, and a run that reads nothing is no success."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(_rss()))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="KDnuggets ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [FEED] and sleeps == []
    _assert_kept(folder)


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    saved = json.loads((root / "data" / "kdnuggets" / "kdnuggets.json").read_text(encoding="utf-8"))
    assert [article["metadata"]["processed_at"] for article in saved] == ["2026-12-05T12:00:00+00:00"] * len(GOLDEN)


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial."""
    _serve(monkeypatch, _Answer(_rss(_story("Just a moment of quiet among the headlines", identifier="kdn-1"), _story("A story", identifier="kdn-2"))))

    assert [record[:3] for record in records()] == [["Just a moment of quiet among the headlines", LINK, PUBLISHED], ["A story", LINK, PUBLISHED]]


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e!s}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in KDnuggets ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in KDnuggets ETL process: OSError"


class _Unreadable:
    """An entry no reader can look at: every lookup raises, with the address in the message."""

    def __getattr__(self, name: str) -> Any:
        raise TypeError(MARK)

    def get(self, key: str, default: Any = None) -> Any:
        raise TypeError(MARK)


def test_the_line_of_an_entry_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An entry the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    feed = feedparser.parse(_rss(_story()))
    feed.entries = [_Unreadable()]
    monkeypatch.setattr(etl, "_fetch_feed", lambda *args, **kwargs: feed)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.get_kdnuggets_data() == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error parsing RSS entry: TypeError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)


def test_the_line_of_an_article_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """An article the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.process_kdnuggets_articles([_Unreadable()]) == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error processing article: TypeError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)

# --- The check of the browser (T-500) ---------------------------------------------------------------------------------
#
# From the cycle of 15:25 CET of 2026-12-08 to the one of 22:09, the server answered the address of production with an HTTP 403 whose page
# asks for a proof of work in JavaScript, while the same request from the network of the developer was answered the feed. A plain client
# never answers it: the feed is read through the Chromium of the image, which does. The page is the double here, written after the first
# words the container read on 2026-12-08 at 22:17 CET; nothing reproduces it for real. No test launches a browser: ``sync_playwright`` is
# faked.
#
# What the browser is answered ends the reading as the answer of the plain client does: the feed, or a cause for the one line of error that
# closes every failed run ("Error fetching <host> after 1 attempt: <cause>"). For one cause the browser is never asked twice. When the budget
# of the wait runs out with the check still on the page, the page itself is kept as evidence under a fixed name, as Pluralsight keeps a page
# it could not read (T-477); one line of warning names the file and the milliseconds the wait really took.

CHECK_PAGE = (
    b'<!doctype html><html><head><title>Checking your browser...</title></head><body>Checking your browser... Javascript required'
    b' <script>window.HASHCASH_CONFIG={prefix:"0000",minTime:1500,headline:"Checking your browser"};</script></body></html>'
)
CHECK_ANSWER = _Answer(CHECK_PAGE, 403, {"Content-Type": "text/html"})  # what the plain client is answered
SAYS_THE_CHECK = f"{HOST} answers with its check of the browser: reading the feed through the browser"
KEPT_PAGE = "data/kdnuggets/kdnuggets_check_timeout.html"  # the fixed name the page of a check the budget did not answer is kept under (T-477)
NOT_PASSED = "the browser did not pass the check of the server"
NOT_LAUNCHED = "the browser of the image could not be launched"
NOT_READ = "the browser could not read the feed"


class _Navigation:
    """What ``page.goto`` hands back: the status, the headers and the bytes of what the page was answered."""

    def __init__(self, status: int = 200, body: bytes = _rss(_story()), content_type: str = "application/rss+xml; charset=UTF-8") -> None:
        self.status, self.headers, self._body = status, {"content-type": content_type}, body

    def body(self) -> bytes:
        return self._body


THE_CHECK = _Navigation(403, CHECK_PAGE, "text/html")  # what the browser is answered first


class _FakePage:
    """A page of the browser: every navigation is answered with the next of ``answers`` (the last one repeats), and the check of the
    browser is answered once the reading waited, unless ``answered`` is False; ``clears_after_ms`` answers it only when the budget of
    the wait reaches that far. ``navigation_error`` fails every navigation; ``content_error`` fails the reading of the page."""

    def __init__(
        self,
        *answers: _Navigation,
        answered: bool = True,
        clears_after_ms: int | None = None,
        navigation_error: Exception | None = None,
        content_error: Exception | None = None,
    ) -> None:
        self.answers = list(answers) or [_Navigation()]
        self.answered, self.clears_after_ms = answered, clears_after_ms
        self.navigation_error, self.content_error = navigation_error, content_error
        self.opened: list[tuple[str, int | None]] = []
        self.waits: list[tuple[str, int | None]] = []

    def goto(self, url: str, timeout: int | None = None) -> _Navigation:
        self.opened.append((url, timeout))
        if self.navigation_error is not None:
            raise self.navigation_error
        return self.answers[min(len(self.opened), len(self.answers)) - 1]

    def wait_for_function(self, script: str, timeout: int | None = None) -> None:
        self.waits.append((script, timeout))
        if self.clears_after_ms is not None:
            if timeout is None or timeout < self.clears_after_ms:
                raise PlaywrightTimeoutError(f"wait_for_function: Timeout {timeout}ms exceeded.")
            return
        if not self.answered:
            raise PlaywrightTimeoutError("wait_for_function: Timeout 30000ms exceeded.")

    def content(self) -> str:
        if self.content_error is not None:
            raise self.content_error
        return CHECK_PAGE.decode("utf-8")


class _FakeBrowser:
    """``p.chromium``: it launches unless ``launch_error`` is set, and gives the one page of the test."""

    def __init__(self, page: _FakePage, launch_error: Exception | None = None) -> None:
        self.page, self.launch_error, self.closed = page, launch_error, False

    def launch(self, headless: bool = False) -> _FakeBrowser:
        if self.launch_error is not None:
            raise self.launch_error
        return self

    def new_context(self) -> SimpleNamespace:
        return SimpleNamespace(new_page=lambda: self.page)

    def close(self) -> None:
        self.closed = True


class _FakePlaywright:
    def __init__(self, browser: _FakeBrowser) -> None:
        self.chromium = browser

    def __enter__(self) -> _FakePlaywright:
        return self

    def __exit__(self, *exc_info: Any) -> bool:
        return False


def _browser(monkeypatch: pytest.MonkeyPatch, *answers: _Navigation, launch_error: Exception | None = None, **page: Any) -> _FakeBrowser:
    """Make ``sync_playwright()`` answer a fake browser whose page is answered ``answers`` in order (the feed when there is none)."""
    browser = _FakeBrowser(_FakePage(*answers, **page), launch_error)
    monkeypatch.setattr(etl, "sync_playwright", lambda: _FakePlaywright(browser))
    return browser


def _said(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the ETL's logger said at WARNING or ERROR, in order."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname in ("WARNING", "ERROR")]


def _failed_by(cause: str) -> list[str]:
    """The two lines that close a run failed by ``cause``: the line of the fetch, and the one of the wrapper, which names the type (T-397)."""
    return [f"Error fetching {HOST} after 1 attempt: {cause}", "Error in KDnuggets ETL process: KDnuggetsFeedUnavailable"]


def test_the_check_of_the_browser_is_answered_by_the_browser_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The plain client is answered the page of the check: the browser opens the same address, waits until the page of the check is gone,
    and opens it again; the feed of that second answer is the feed of the run."""
    calls = _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, _Navigation())
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [FEED] and sleeps == []  # the plain client asked once: that answer is not tried again
    assert browser.page.opened == [(FEED, 60000)] * 2
    assert browser.page.waits == [(etl.CHECK_ANSWERED, etl.CHECK_TIMEOUT_MS)]
    assert browser.closed
    saved = json.loads((root / "data" / "kdnuggets" / "kdnuggets.json").read_text(encoding="utf-8"))
    assert [article["title"] for article in saved] == ["A story"]
    assert _said(caplog) == [SAYS_THE_CHECK]


def test_a_browser_that_is_answered_the_feed_at_once_reads_it_and_waits_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server may not ask the browser what it asked the plain client: the first answer is the feed, and there is nothing to wait for."""
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, _Navigation())

    assert [record[0] for record in records()] == ["A story"]
    assert browser.page.opened == [(FEED, 60000)] and browser.page.waits == [] and browser.closed


@pytest.mark.parametrize(
    "answer",
    [_Answer(_rss(_story())), _Answer(b"<html><body>no</body></html>", 403, {"Content-Type": "text/html"}), _Answer(b"<html><body>later</body></html>", 503, {"Content-Type": "text/html"})],
    ids=["the feed", "a 403 that is not the check", "a 503"],
)
def test_the_browser_is_never_started_unless_the_server_answers_its_check(monkeypatch: pytest.MonkeyPatch, sleeps: list[float], answer: _Answer) -> None:
    def never() -> None:
        raise AssertionError("no browser is needed to read this answer")

    monkeypatch.setattr(etl, "sync_playwright", never)
    _serve(monkeypatch, answer)

    if answer.status_code == 200:
        etl.main()
    else:
        with pytest.raises(etl.KDnuggetsFeedUnavailable, match=f"HTTP {answer.status_code}"):
            etl.main()


@pytest.mark.parametrize("status", [403, 200], ids=["a 403", "a 200"])
def test_a_check_page_answered_again_ends_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, status: int) -> None:
    """The page of the check again after a wait that saw it answered, whatever its status: the run ends with that cause, and nothing
    of what the browser said is chained to the error (its message quotes the address). No budget ran out, so nothing is kept."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, _Navigation(status, CHECK_PAGE, "text/html"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=NOT_PASSED) as failure:
        etl.main()

    assert str(failure.value) == f"{HOST}: {NOT_PASSED}"
    assert failure.value.__cause__ is None and failure.value.__context__ is None
    assert browser.closed and len(browser.page.opened) == 2
    assert _said(caplog) == [SAYS_THE_CHECK, *_failed_by(NOT_PASSED)]
    assert not (root / KEPT_PAGE).exists()  # the wait saw the check answered: no evidence is written
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_check_the_budget_cannot_answer_keeps_the_page_and_fails_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The budget for the check runs out with the check still on the page: the page is kept under its fixed name, as Pluralsight
    keeps a page it could not read (T-477), and one line of warning names the file and the milliseconds the wait really took —
    never a value of the page. The run fails with its one line of error as before, and the previous files are kept."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, _Navigation(403, CHECK_PAGE, "text/html"), answered=False)
    monkeypatch.setattr(etl.time, "monotonic", iter([100.0, 130.123456]).__next__)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=NOT_PASSED) as failure:
        etl.main()

    kept = root / KEPT_PAGE
    assert kept.exists()  # the page of the check, under the fixed name, overwrites the evidence of the run before it
    assert kept.read_text(encoding="utf-8") == CHECK_PAGE.decode("utf-8")
    assert _said(caplog) == [
        SAYS_THE_CHECK,
        f"{HOST}: the check of the browser was not answered in 30123 ms; the page it held is kept as {KEPT_PAGE}",
        *_failed_by(NOT_PASSED),
    ]
    assert browser.closed and browser.page.waits == [(etl.CHECK_ANSWERED, etl.CHECK_TIMEOUT_MS)]
    _assert_no_address(caplog.records)
    assert sorted(path.name for path in folder.iterdir()) == sorted(NAMES + [kept.name])  # the evidence joins the folder of the run
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


def test_a_check_that_needs_more_than_the_budget_keeps_the_page_and_fails_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A check that would clear, but not within the budget: the wait runs out all the same, and the same evidence and the same
    failure follow."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, _Navigation(403, CHECK_PAGE, "text/html"), clears_after_ms=etl.CHECK_TIMEOUT_MS + 1000)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=NOT_PASSED):
        etl.main()

    assert browser.page.waits == [(etl.CHECK_ANSWERED, etl.CHECK_TIMEOUT_MS)]
    assert (root / KEPT_PAGE).read_text(encoding="utf-8") == CHECK_PAGE.decode("utf-8")
    (timeout_line,) = [line for line in _said(caplog) if "not answered in" in line]
    assert timeout_line.endswith(f"kept as {KEPT_PAGE}") and " ms;" in timeout_line
    assert sorted(path.name for path in folder.iterdir()) == sorted(NAMES + [KEPT_PAGE.rpartition("/")[2]])
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


def test_a_check_answered_within_the_budget_reads_the_feed(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The check clears at 80% of the budget: the wait ends, the address is opened again and the feed is read; nothing is kept."""
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, _Navigation(), clears_after_ms=int(etl.CHECK_TIMEOUT_MS * 0.8))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = json.loads((root / "data" / "kdnuggets" / "kdnuggets.json").read_text(encoding="utf-8"))
    assert [article["title"] for article in saved] == ["A story"]
    assert browser.page.waits == [(etl.CHECK_ANSWERED, etl.CHECK_TIMEOUT_MS)] and browser.closed
    assert len(browser.page.opened) == 2 and sleeps == []
    assert not (root / KEPT_PAGE).exists()
    assert _said(caplog) == [SAYS_THE_CHECK]


def test_a_page_that_cannot_be_kept_says_so_and_the_run_ends_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Reading the page for the evidence fails: one line says the page could not be kept (the class of the error alone, and the
    milliseconds still), and the run ends with its one line of error as it would have without the evidence."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, _Navigation(403, CHECK_PAGE, "text/html"), answered=False, content_error=PlaywrightError(f"Page.content: the page was closed at {FEED}"))
    monkeypatch.setattr(etl.time, "monotonic", iter([2000.0, 2030.0]).__next__)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable, match=NOT_PASSED):
        etl.main()

    assert _said(caplog) == [
        SAYS_THE_CHECK,
        f"{HOST}: the check of the browser was not answered in 30000 ms and its page could not be kept (Error)",
        *_failed_by(NOT_PASSED),
    ]
    assert not (root / KEPT_PAGE).exists()
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_browser_that_cannot_be_launched_ends_the_run_and_says_why_on_its_first_line(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What a failed launch says can only name an executable of this machine: the first line of it is said, and the rest is not."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    _browser(monkeypatch, launch_error=PlaywrightError("Executable doesn't exist at /nowhere/chrome\nLooks like Playwright was installed incorrectly"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable) as failure:
        etl.main()

    assert str(failure.value) == f"{HOST}: {NOT_LAUNCHED} (Error)"
    assert failure.value.__cause__ is None and failure.value.__context__ is None
    assert _said(caplog) == [SAYS_THE_CHECK, "Could not launch the browser of the image (Error: Executable doesn't exist at /nowhere/chrome)", *_failed_by(f"{NOT_LAUNCHED} (Error)")]
    _assert_kept(folder)


def test_a_page_the_browser_cannot_open_ends_the_run_and_never_names_the_address(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What the browser says of a page it could not open quotes the address: the run ends with the class of its error alone."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, navigation_error=PlaywrightError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {FEED}\nCall log:\n  - navigating to \"{FEED}\""))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable) as failure:
        etl.main()

    assert str(failure.value) == f"{HOST}: {NOT_READ} (Error)"
    assert failure.value.__cause__ is None and failure.value.__context__ is None
    assert browser.closed and len(browser.page.opened) == 1 and browser.page.waits == []
    assert _said(caplog) == [SAYS_THE_CHECK, *_failed_by(f"{NOT_READ} (Error)")]
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_the_feed_the_browser_brings_is_read_as_the_plain_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the browser as through the plain client: the content type settles the character set, and where the document came from
    completes a relative link (the document of the golden test declares no encoding, and its first link is relative)."""
    _serve(monkeypatch, CHECK_ANSWER)
    _browser(monkeypatch, THE_CHECK, _Navigation(200, DOCUMENT))

    assert records() == GOLDEN


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        (_Navigation(429, b"", "text/html"), "HTTP 429, rate limited"),
        (_Navigation(403, b"<html><body>no</body></html>", "text/html"), "HTTP 403"),
        (_Navigation(500, b"<html><body>later</body></html>", "text/html"), "HTTP 500"),
        (_Navigation(200, b"<html><body>a page that is no feed</body></html>", "text/html"), "HTTP 200, Cloudflare challenge"),
    ],
    ids=["429", "403", "500", "a page that is no feed"],
)
def test_what_refuses_the_browser_ends_the_run_as_it_does_the_plain_client_and_is_never_tried_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], answer: _Navigation, cause: str) -> None:
    """The same rules decide what the browser is answered; and the browser gets no second chance, not for a 429 nor a 5xx."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    browser = _browser(monkeypatch, THE_CHECK, answer)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.KDnuggetsFeedUnavailable) as failure:
        etl.main()

    assert str(failure.value) == f"{HOST}: the browser was answered {cause}"
    assert browser.closed and len(browser.page.opened) == 2 and sleeps == []
    assert _said(caplog) == [SAYS_THE_CHECK, *_failed_by(f"the browser was answered {cause}")]
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_feed_without_entries_through_the_browser_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """As the plain client's: a feed that answered with nothing leaves nothing to try again, and a run that reads nothing is no success."""
    folder = _previous(root)
    _serve(monkeypatch, CHECK_ANSWER)
    _browser(monkeypatch, THE_CHECK, _Navigation(200, _rss()))

    with pytest.raises(RuntimeError, match="KDnuggets ETL read nothing"):
        etl.main()

    _assert_kept(folder)
