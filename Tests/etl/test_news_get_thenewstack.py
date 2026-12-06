"""The New Stack (``news_get_thenewstack``): the feed is asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

Until the change ``feedparser.parse`` made the request itself, and it raises for neither an HTTP error nor a connection never
made: a dead feed came back as a feed without entries, the loop of three attempts stopped at that first empty answer, and
nothing held a timeout on the socket. Now a failed request is logged with its cause (the HTTP status, or the class of the
exception: never the address) and ends the run, and the previous files are kept. A connection error, a timeout, a 429 and a
5xx are tried again; any other 4xx, and an answer that carries a challenge, are not. A run that reads nothing still ends
with an error (T-362 / T-363).

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import feedparser.http
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_thenewstack as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

HOST = "thenewstack.io"
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
LINK = "https://thenewstack.io/2026/12/a-story/"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["thenewstack_news.csv", "thenewstack_news.json"]
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>The New Stack</title><link>https://thenewstack.io/</link><description>articles</description>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def _story(title: str = "A story", link: str = LINK, published: str = PUBLISHED) -> str:
    return f"<item><title>{title}</title><link>{link}</link><guid>{link}</guid><pubDate>{published}</pubDate><description>A summary</description></item>"


# The document of the golden test: three stories in a known order, dated three ways. It declares no encoding, so the character
# set comes from the answer's Content-Type; its first link is relative, so it is completed from where the document came from.
DOCUMENT = (
    '<?xml version="1.0"?>\n<rss version="2.0">\n<channel>\n  <title>The New Stack</title>\n  <link>https://thenewstack.io/</link>\n  <description>articles</description>\n'
    '  <item><title>Third: café &amp; code</title><link>/2026/12/third/</link><guid isPermaLink="false">tns-3</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><description>Body three</description></item>\n'
    '  <item><title>Second: una ni&#241;a</title><link>https://thenewstack.io/2026/12/second/</link><guid isPermaLink="false">tns-2</guid><pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate><description>Body two</description></item>\n'
    '  <item><title>First</title><link>https://thenewstack.io/2026/12/first/</link><guid isPermaLink="false">tns-1</guid><pubDate>Wed, 02 Dec 2026 23:15:00 +0100</pubDate><description>Body one</description></item>\n'
    "</channel>\n</rss>\n"
).encode()


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {etl.RSS_URL: _Answer(DOCUMENT)}  # for ``capture.py``: what the address answers
DEFAULT = _Answer(_rss())  # for ``capture.py``: what any other address answers


def records() -> list[list[str]]:
    """The articles the fetch builds: title, link and date, in the order of the feed."""
    return [[article["title"], article["url"], article["published_at"]] for article in etl.get_thenewstack_articles()]


GOLDEN = [
    ["Third: café & code", "https://thenewstack.io/2026/12/third/", "Fri, 04 Dec 2026 17:30:00 +0000"],
    ["Second: una niña", "https://thenewstack.io/2026/12/second/", "Thu, 03 Dec 2026 09:00:00 GMT"],
    ["First", "https://thenewstack.io/2026/12/first/", "Wed, 02 Dec 2026 23:15:00 +0100"],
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
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root / "data" / "thenewstack"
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
        raise AssertionError("The New Stack tests never touch the network")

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
    """Same titles, links, dates and order as the module produced while feedparser fetched the feed itself (T-374)."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    assert records() == GOLDEN


def test_a_feed_with_three_entries_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    folder = root / "data" / "thenewstack"
    saved = json.loads((folder / "thenewstack_news.json").read_text(encoding="utf-8"))
    assert [[article["title"], article["url"], article["published_at"]] for article in saved] == GOLDEN
    assert all(article["source"] == "thenewstack.io" and article["summary"].startswith("Body") for article in saved)
    assert all(set(article) == {"title", "url", "published_at", "source", "summary", "metadata"} for article in saved)
    assert all(set(article["metadata"]) == {"api_source", "processed_at"} and article["metadata"]["api_source"] == "thenewstack_rss" for article in saved)
    assert sleeps == []  # a healthy run never waits
    assert (folder / "thenewstack_news.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == NAMES


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The name Watchtower asks under (T-336; T-396): this feed answered 403 to the agent of the scrapers on 2026-12-06, and 200 with 26
    entries under this one; the other headers as feedparser made them, and a timeout on the socket: there was none."""
    calls = _serve(monkeypatch, _Answer(_rss(_story())))

    etl.main()

    (call,) = calls
    assert call["headers"] == {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
    assert call["timeout"] == 30


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_is_tried_three_times_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]) -> None:
    """Refused, cut or never answered: three attempts, the class of the failure in the log, and the run fails."""
    folder = _previous(root)
    calls = _serve(monkeypatch, error(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /feed"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.TheNewStackFeedUnavailable, match=error.__name__) as failure:
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] * 3  # the module's own loop: three attempts
    assert sleeps == [5, 5]  # the pause before the second and the third attempt
    assert f"after 3 attempts: {error.__name__}" in caplog.text  # the cause: the class, never the message, which quotes the address
    _assert_no_address(caplog.records)
    assert HOST in str(failure.value) and "http" not in str(failure.value) and failure.value.__cause__ is None and failure.value.__context__ is None
    _assert_kept(folder)


def test_a_connection_failure_once_is_tried_again_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first attempt fails and the second gives the feed: one pause, the cause in the log, and the run saves the articles."""
    calls = _serve(monkeypatch, DEFAULT, **{etl.RSS_URL: [requests.exceptions.ConnectionError("the wire was cut"), _Answer(_rss(_story()))]})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] * 2 and sleeps == [5]
    assert "ConnectionError" in caplog.text and "Error" not in [record.levelname for record in caplog.records]
    (article, *_) = json.loads((root / "data" / "thenewstack" / "thenewstack_news.json").read_text(encoding="utf-8"))
    assert article["title"] == "A story"


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_is_asked_once_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """HTTP 403 or 404: one request, the cause in the log, the run ends with an error and the previous files are kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(b"<html><body>no</body></html>", status, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.TheNewStackFeedUnavailable, match=f"HTTP {status}") as failure:
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL]  # asked once: any other 4xx is not tried again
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

    with pytest.raises(etl.TheNewStackFeedUnavailable, match=f"HTTP {status}") as failure:
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] * 3  # a 5xx and a 429 are tried again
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

    with pytest.raises(etl.TheNewStackFeedUnavailable, match=f"HTTP {status}, Cloudflare challenge"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] and sleeps == []


def test_a_challenge_page_with_status_200_ends_the_run_and_names_the_cause(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Until the change such a page was a feed without entries: "the ETL read nothing" said nothing of the challenge."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.TheNewStackFeedUnavailable, match="HTTP 200, Cloudflare challenge"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] and sleeps == []
    assert "Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, error("the address leads in circles"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(etl.TheNewStackFeedUnavailable, match=error.__name__):
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] and sleeps == []
    assert f"after 1 attempt: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The feed answered, with nothing in it: there is nothing to try again, and a run that reads nothing is no success."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(_rss()))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="The New Stack ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.RSS_URL] and sleeps == []
    _assert_kept(folder)


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    saved = json.loads((root / "data" / "thenewstack" / "thenewstack_news.json").read_text(encoding="utf-8"))
    assert [article["metadata"]["processed_at"] for article in saved] == ["2026-12-05T12:00:00+00:00"] * len(GOLDEN)


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial."""
    _serve(monkeypatch, _Answer(_rss(_story("Just a moment of quiet among the headlines"), _story("A story", f"{LINK}/again"))))

    assert [record[:2] for record in records()] == [["Just a moment of quiet among the headlines", LINK], ["A story", f"{LINK}/again"]]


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

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in The New Stack ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in The New Stack ETL process: OSError"


class _Unreadable:
    """An entry no reader can look at: every lookup raises, with the address in the message."""

    def __getattr__(self, name: str) -> Any:
        raise TypeError(MARK)


def test_the_line_of_an_entry_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An entry the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    feed = feedparser.parse(_rss(_story()))
    feed.entries = [_Unreadable()]
    monkeypatch.setattr(etl, "_fetch_feed", lambda *args, **kwargs: feed)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.get_thenewstack_articles() == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error parsing The New Stack entry: TypeError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)
