"""Kagi (``news_get_kagi``): the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

Six feeds go into six files. Until the change ``feedparser.parse`` made the request itself, and it raises for neither an
HTTP error nor a connection never made: a dead feed came back as ``bozo``, which cost the feed at once, or as a feed
without entries, and nothing held a timeout on the socket. Now a failed request is logged with its cause (the HTTP
status, or the class of the exception: never the address) and is worth another attempt when it is a connection error, a
timeout, a 429 or a 5xx; any other 4xx, and an answer that carries a challenge, are not. An empty feed is an answer, not
a failure: it is asked for once. A feed that stays unread costs that feed alone: its files stay as they were. A run fails
only when no feed gave an article, and then every previous file is kept (T-362 / T-363). The second of pause after each
feed, read or not, is kept.

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import feedparser
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_kagi as etl
from src.utils import file_system

FEEDS = dict(etl.KAGI_RSS_FEEDS)  # what the module asks, in its order
URLS = list(FEEDS.values())
PUBLISHED = "Sat, 05 Dec 2026 10:00:00 +0000"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NOTHING = "Kagi ETL read nothing"
PAUSES_PER_DEAD_FEED = [5, 5]  # the pause before the second and the third attempt
PAUSES_AROUND = [1.0]  # and the second of pause after each feed, read or not
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def label(url: str) -> str:
    """What names the feed in the log of the module: its category."""
    return f"Kagi {next(name for name, address in FEEDS.items() if address == url)}"


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Kagi</title><link>https://kite.kagi.com/</link><description>news</description>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def _item(title: str, link: str, published: str = PUBLISHED, description: str = "A summary", author: str = "", tags: tuple[str, ...] = ()) -> str:
    creator = f"<dc:creator>{author}</dc:creator>" if author else ""
    categories = "".join(f"<category>{tag}</category>" for tag in tags)
    return f'<item><title>{title}</title><link>{link}</link><guid isPermaLink="false">{link}</guid><pubDate>{published}</pubDate><description>{description}</description>{creator}{categories}</item>'


# Six feeds in a known order. The first declares no encoding, so the character set comes from the answer's Content-Type, and
# its first link is relative, so it is completed from where the document came from; its description is HTML, which the
# module turns into plain text. The second story has an author and a tag. The four others hold one story each.
BUSINESS_TEXT = (
    '<?xml version="1.0"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Kite - business</title>\n  <link>https://kite.kagi.com/</link>\n  <description>news</description>\n'
    '  <item><title>Third: café &amp; code</title><link>/link/third</link><guid isPermaLink="false">https://kite.kagi.com/link/third</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><description>&lt;p&gt;Body &lt;b&gt;three&lt;/b&gt;&lt;/p&gt;</description></item>\n'
    '  <item><title>Second: una ni&#241;a</title><link>https://kite.kagi.com/link/second</link><guid isPermaLink="false">https://kite.kagi.com/link/second</guid><pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate><description>Body two</description></item>\n'
    "</channel>\n</rss>\n"
)
SCIENCE_TEXT = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Kite - science</title>\n  <link>https://kite.kagi.com/</link>\n  <description>news</description>\n'
    '  <item><title>A finding</title><link>https://kite.kagi.com/link/science</link><guid isPermaLink="false">https://kite.kagi.com/link/science</guid><pubDate>Wed, 02 Dec 2026 23:15:00 +0100</pubDate><description>A summary</description><dc:creator>Ada Lovelace</dc:creator><category>physics</category></item>\n'
    "</channel>\n</rss>\n"
)


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {url: _Answer(_rss(_item("One entry", f"https://kite.kagi.com/link/{label(url)[5:]}"))) for url in URLS}  # what each feed answers
DOCUMENTS.update(zip(URLS, [_Answer(BUSINESS_TEXT.encode()), _Answer(SCIENCE_TEXT.encode())], strict=False))  # the first two: the documents above
DEFAULT = _Answer(_rss())  # a feed without entries
DEAD: set[str] = set()  # for ``capture.py``: the addresses its fake server refuses


def records(root: Path) -> dict[str, list[list[Any]]]:
    """What a run saves for the documents above, per category, in the shape of ``saved``."""
    etl.main()
    return saved(root)


def records_first_feed_dead(root: Path) -> dict[str, list[list[Any]]]:
    """What a run saves while its first feed is dead (``capture.py`` refuses the addresses in ``DEAD``)."""
    return records(root)


GOLDEN = {
    "business": [
        [
            "Third: café & code",
            "https://kite.kagi.com/link/third",
            "Fri, 04 Dec 2026 17:30:00 +0000",
            "kagi_business",
            "business",
            "Body three",
            {"api_source": "kagi_rss", "feed_category": "business", "author": "", "tags": []},
        ],
        [
            "Second: una niña",
            "https://kite.kagi.com/link/second",
            "Thu, 03 Dec 2026 09:00:00 GMT",
            "kagi_business",
            "business",
            "Body two",
            {"api_source": "kagi_rss", "feed_category": "business", "author": "", "tags": []},
        ],
    ],
    "science": [
        [
            "A finding",
            "https://kite.kagi.com/link/science",
            "Wed, 02 Dec 2026 23:15:00 +0100",
            "kagi_science",
            "science",
            "A summary",
            {"api_source": "kagi_rss", "feed_category": "science", "author": "Ada Lovelace", "tags": ["physics"]},
        ],
    ],
    "gaming": [
        [
            "One entry",
            "https://kite.kagi.com/link/gaming",
            "Sat, 05 Dec 2026 10:00:00 +0000",
            "kagi_gaming",
            "gaming",
            "A summary",
            {"api_source": "kagi_rss", "feed_category": "gaming", "author": "", "tags": []},
        ],
    ],
    "ai": [
        ["One entry", "https://kite.kagi.com/link/ai", "Sat, 05 Dec 2026 10:00:00 +0000", "kagi_ai", "ai", "A summary", {"api_source": "kagi_rss", "feed_category": "ai", "author": "", "tags": []}],
    ],
    "europe": [
        [
            "One entry",
            "https://kite.kagi.com/link/europe",
            "Sat, 05 Dec 2026 10:00:00 +0000",
            "kagi_europe",
            "europe",
            "A summary",
            {"api_source": "kagi_rss", "feed_category": "europe", "author": "", "tags": []},
        ],
    ],
    "spain": [
        ["One entry", "https://kite.kagi.com/link/spain", "Sat, 05 Dec 2026 10:00:00 +0000", "kagi_spain", "spain", "A summary", {"api_source": "kagi_rss", "feed_category": "spain", "author": "", "tags": []}],
    ],
}  # captured on the unchanged module, through feedparser's own fetch, before T-374

GOLDEN_FIRST_FEED_DEAD = {
    "science": [
        [
            "A finding",
            "https://kite.kagi.com/link/science",
            "Wed, 02 Dec 2026 23:15:00 +0100",
            "kagi_science",
            "science",
            "A summary",
            {"api_source": "kagi_rss", "feed_category": "science", "author": "Ada Lovelace", "tags": ["physics"]},
        ],
    ],
    "gaming": [
        [
            "One entry",
            "https://kite.kagi.com/link/gaming",
            "Sat, 05 Dec 2026 10:00:00 +0000",
            "kagi_gaming",
            "gaming",
            "A summary",
            {"api_source": "kagi_rss", "feed_category": "gaming", "author": "", "tags": []},
        ],
    ],
    "ai": [
        ["One entry", "https://kite.kagi.com/link/ai", "Sat, 05 Dec 2026 10:00:00 +0000", "kagi_ai", "ai", "A summary", {"api_source": "kagi_rss", "feed_category": "ai", "author": "", "tags": []}],
    ],
    "europe": [
        [
            "One entry",
            "https://kite.kagi.com/link/europe",
            "Sat, 05 Dec 2026 10:00:00 +0000",
            "kagi_europe",
            "europe",
            "A summary",
            {"api_source": "kagi_rss", "feed_category": "europe", "author": "", "tags": []},
        ],
    ],
    "spain": [
        ["One entry", "https://kite.kagi.com/link/spain", "Sat, 05 Dec 2026 10:00:00 +0000", "kagi_spain", "spain", "A summary", {"api_source": "kagi_rss", "feed_category": "spain", "author": "", "tags": []}],
    ],
}  # captured the same way: the first feed dead, the others read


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


def _assert_no_address(records: list[logging.LogRecord]) -> None:
    """No warning and no error of the run names the address: the host and the cause, never more."""
    assert all("http" not in record.getMessage() for record in records if record.levelname in ("WARNING", "ERROR"))


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the Kagi tests never touch the network")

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


def _previous(root: Path) -> Path:
    """The twelve files of the last good run, one JSON and one CSV per category. A failed run must leave every one as it is; returns ``data/``."""
    for category in FEEDS:
        folder = root / "data" / f"kagi_{category}"
        folder.mkdir(parents=True)
        for suffix in ("json", "csv"):
            (folder / f"kagi_{category}.{suffix}").write_bytes(PREVIOUS)
    return root / "data"


def _files(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder`` with its bytes, by name relative to it."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _assert_kept(folder: Path) -> None:
    assert _files(folder) == {f"kagi_{category}/kagi_{category}.{suffix}": PREVIOUS for category in FEEDS for suffix in ("json", "csv")}  # nothing else was written


def saved(root: Path) -> dict[str, list[list[Any]]]:
    """The articles of the run, per category, in the order of the feeds. A category the run did not write is left out: its file is still the previous one."""
    written: dict[str, list[list[Any]]] = {}
    for category in FEEDS:
        path = root / "data" / f"kagi_{category}" / f"kagi_{category}.json"
        if path.exists() and path.read_bytes() != PREVIOUS:
            articles = json.loads(path.read_text(encoding="utf-8"))
            written[category] = [
                [
                    article["title"],
                    article["url"],
                    article["published_at"],
                    article["source"],
                    article["category"],
                    article["description"],
                    {key: value for key, value in article["metadata"].items() if key != "processed_at"},
                ]
                for article in articles
            ]
    return written


def test_good_feeds_are_saved_as_the_records_of_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Same titles, links, dates, descriptions and order in the files as while feedparser fetched the feeds itself (T-374)."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    assert saved(root) == GOLDEN
    for category in FEEDS:
        articles = json.loads((root / "data" / f"kagi_{category}" / f"kagi_{category}.json").read_text(encoding="utf-8"))
        assert all(set(article) == {"title", "url", "source", "published_at", "category", "description", "metadata"} and article["metadata"]["api_source"] == "kagi_rss" for article in articles)
        assert (root / "data" / f"kagi_{category}" / f"kagi_{category}.csv").read_bytes() != PREVIOUS
    assert sleeps == [1.0] * len(URLS)  # the pause after each feed, and nothing else


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The name Watchtower asks under (T-336; T-396), the other headers as feedparser made them, and a timeout on the socket: there was none."""
    calls = _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    assert [call["url"] for call in calls] == URLS
    for call in calls:
        assert call["headers"] == {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
        assert call["timeout"] == 30


DEAD_MESSAGE = "HTTPSConnectionPool(host='feeds.example', port=443): Max retries exceeded with url: /feed"  # what a failure of the library quotes: the address, in full


def _dead(status: int) -> _Answer:
    """An answer that refuses the feed with ``status``."""
    return _Answer(b"<html><body>no</body></html>", status, {"Content-Type": "text/html"})


def _every_failure(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of the run that name a failed feed."""
    return [record.getMessage() for record in caplog.records if "Error fetching" in record.getMessage()]


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_on_every_feed_is_tried_three_times_each_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]
) -> None:
    """Refused, cut or never answered on every feed: three attempts each, the class of the failure in the log, and the run fails."""
    folder = _previous(root)
    calls = _serve(monkeypatch, error(DEAD_MESSAGE))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == [url for url in URLS for _ in range(3)]  # three attempts per feed, each feed in its turn
    assert sleeps == (PAUSES_PER_DEAD_FEED + PAUSES_AROUND) * len(URLS)
    for url in URLS:  # the cause of every feed: the class, never the message, which quotes the address
        assert f"Error fetching {label(url)} after 3 attempts: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_connection_failure_on_one_feed_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first feed fails three times and the others are read: the cause is in the log, and the run saves the rest."""
    dead, *rest = URLS
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {dead: requests.exceptions.ConnectionError("the wire was cut")}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [dead] * 3 + rest
    assert sleeps == PAUSES_PER_DEAD_FEED + PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == [f"Error fetching {label(dead)} after 3 attempts: ConnectionError"]  # the dead feed alone
    _assert_no_address(caplog.records)
    assert saved(root) == GOLDEN_FIRST_FEED_DEAD


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_on_every_feed_ends_the_run_with_the_causes_in_the_log(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """HTTP 403 or 404 on every feed: each address once, every cause in the log, the run ends with an error and the previous files are kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS  # each address once: any other 4xx is not tried again
    assert sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_on_one_feed_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The first feed refuses and the others are read: the cause is in the log, and the run saves the rest."""
    dead, *rest = URLS
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {dead: _dead(status)}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [dead, *rest]  # asked once, then on to the next feed
    assert sleeps == PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == [f"Error fetching {label(dead)} after 1 attempt: HTTP {status}"]
    _assert_no_address(caplog.records)
    assert saved(root) == GOLDEN_FIRST_FEED_DEAD


@pytest.mark.parametrize("status", [500, 429])
def test_a_server_error_or_a_rate_limit_on_every_feed_is_tried_three_times_each_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int
) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == [url for url in URLS for _ in range(3)]  # a 5xx and a 429 are tried again
    assert sleeps == (PAUSES_PER_DEAD_FEED + PAUSES_AROUND) * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 3 attempts: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [429, 503])
def test_a_rate_limit_or_an_error_behind_a_challenge_is_not_tried_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(b"", status, CHALLENGE_HEADERS))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: HTTP {status}, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_challenge_page_with_status_200_on_every_feed_ends_the_run_and_names_the_cause(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Until the change such a page was a feed without entries: "the ETL read nothing" said nothing of the challenge."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: HTTP 200, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once_on_every_feed_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]
) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, error("the address leads in circles"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_feeds_without_entries_fail_the_run_and_keep_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Every feed answered, with nothing in it: an empty answer is not tried again, and a run that reads nothing is no success."""
    folder = _previous(root)
    calls = _serve(monkeypatch, DEFAULT)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)  # one request per feed: nothing to try again
    _assert_kept(folder)


def test_a_feed_without_entries_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first feed is empty: asked once, with no pause of a retry, and the run saves the rest."""
    empty, *_ = URLS
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {empty: DEFAULT}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == URLS  # the empty feed too is asked once, like the others
    assert sleeps == PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == []  # an empty feed is not a failed request
    assert saved(root) == GOLDEN_FIRST_FEED_DEAD


def _one_entry(url: str) -> _Answer:
    """The one story every feed held in the tests of the module before T-374."""
    return _Answer(_rss(_item("One entry", "https://example.com/one")))


def test_one_feed_that_cannot_be_read_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """The other feeds are saved and the run ends well; the two files of the one that cannot be read stay as they were."""
    folder = _previous(root)
    dead = FEEDS["ai"]
    _serve(monkeypatch, _one_entry(URLS[0]), **({url: _one_entry(url) for url in URLS} | {dead: requests.exceptions.ConnectionError("the wire was cut")}))

    etl.main()

    files = _files(folder)
    assert len(files) == 2 * len(FEEDS)  # nothing else was written
    for suffix in ("json", "csv"):
        assert files[f"kagi_ai/kagi_ai.{suffix}"] == PREVIOUS
    assert set(saved(root)) == set(FEEDS) - {"ai"}


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _serve(monkeypatch, _one_entry(URLS[0]))

    etl.main()

    folder = root / "data" / "kagi_ai"
    (article,) = json.loads((folder / "kagi_ai.json").read_text(encoding="utf-8"))
    assert {key: value for key, value in article.items() if key != "metadata"} == {
        "title": "One entry",
        "url": "https://example.com/one",
        "source": "kagi_ai",
        "published_at": PUBLISHED,
        "category": "ai",
        "description": "A summary",
    }
    assert {key: value for key, value in article["metadata"].items() if key != "processed_at"} == {"api_source": "kagi_rss", "feed_category": "ai", "author": "", "tags": []}
    assert (folder / "kagi_ai.csv").read_text(encoding="utf-8").startswith("title,url,source,published_at,category,description,metadata")
    assert sorted(_files(root / "data")) == sorted(f"kagi_{category}/kagi_{category}.{suffix}" for category in FEEDS for suffix in ("json", "csv"))


def test_a_json_file_that_cannot_be_written_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The JSON file is the one every reader opens. Until PR 108 a write that failed was logged and the run went on: exit code 0, the previous file in place and older each cycle."""
    folder = _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    real_open = open

    def refusing_open(file, *args, **kwargs):
        if str(file).endswith(".json.tmp"):  # the file the module opens now: the temporary one beside the JSON file
            raise OSError("disk full")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(etl, "open", refusing_open, raising=False)  # the ``open`` the module calls is the builtin
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="disk full"):
        etl.main()

    assert "Error saving Kagi business articles to JSON: OSError" in caplog.text  # the line that names the file is kept, with the type of the error alone (T-397)
    _assert_kept(folder)  # nothing was written: the run stopped at its first file


def test_a_csv_file_that_cannot_be_written_ends_the_run_after_the_json_was_saved(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """Nothing in the repository reads the CSV copy, but its JSON is written by then: a run that leaves it unwritten is half done and ends with the cause (T-381). Until now the failure was logged and the run ended well."""
    import pandas as pd

    def refusing_to_csv(self, *args, **kwargs):
        raise OSError("disk full")

    folder = _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    monkeypatch.setattr(pd.DataFrame, "to_csv", refusing_to_csv)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="disk full"):
        etl.main()

    assert [record.getMessage() for record in caplog.records if "articles to CSV" in record.getMessage()] == [
        "Error saving Kagi business articles to CSV: OSError"
    ]  # the first category that cannot be saved ends the run, with the type of the error alone (T-397)
    files = _files(folder)
    assert json.loads(files["kagi_business/kagi_business.json"])[0]["title"] == "One entry"  # the JSON of that category is saved
    assert all(content == PREVIOUS for name, content in files.items() if name != "kagi_business/kagi_business.json")  # its CSV, and every file of the other categories, stay as they were


def test_a_json_write_that_fails_midway_keeps_the_previous_file_and_leaves_no_temporary_file(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """Written in place until now (T-381): a write that failed after its first bytes left a file no reader could open."""
    folder = _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))

    def dump_cut_short(articles: Any, handle: Any, **kwargs: Any) -> None:
        handle.write("[\n  {")  # the document has begun to reach the disk when it is full
        raise OSError("disk full")

    monkeypatch.setattr(etl.json, "dump", dump_cut_short)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="disk full"):
        etl.main()

    assert "Error saving Kagi business articles to JSON: OSError" in caplog.text  # the type of the error alone (T-397)
    _assert_kept(folder)  # the previous file as it was, and no temporary file left beside it


def test_the_json_file_is_written_beside_itself_and_moved_over_it(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """As the courses catalog is since PR 109: no reader sees half of a Kagi file."""
    _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    moved: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def recording_replace(source: Any, destination: Any) -> None:
        moved.append((Path(source), Path(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(etl.os, "replace", recording_replace)

    etl.main()

    assert sorted((source.name, destination.name) for source, destination in moved) == sorted((f"kagi_{category}.json.tmp", f"kagi_{category}.json") for category in FEEDS)
    assert all(source.parent == destination.parent for source, destination in moved)  # the same folder: the move is one rename
    assert not list((root / "data").rglob("*.tmp"))  # nothing is left beside the files
    for category in FEEDS:  # and every file says what the run read
        (article,) = json.loads((root / "data" / f"kagi_{category}" / f"kagi_{category}.json").read_text(encoding="utf-8"))
        assert article["title"] == "One entry"


def test_a_reader_holding_the_json_file_makes_the_move_wait_and_try_again(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """The temporary file is moved with ``replace_file`` (T-397). Windows refuses the rename while a reader has the JSON file open, and a
    reader holds it for milliseconds: the helper tries again. Until the change the module's own ``os.replace`` failed the run at the first
    refusal, and the file stayed the previous one."""
    _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    real_replace = os.replace
    refusals: list[int] = []

    def refused_once(source: Any, destination: Any) -> None:
        if not refusals:  # the first move finds a reader with the file open
            refusals.append(1)
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        real_replace(source, destination)

    monkeypatch.setattr(etl.os, "replace", refused_once)

    etl.main()

    assert refusals == [1]  # one refusal, and the move went through at the next attempt
    assert sleeps == [1.0] * len(URLS) + [0.05]  # the pause after each feed, and the pause of the helper before it tries again
    assert not list((root / "data").rglob("*.tmp"))  # nothing is left beside the files
    (article,) = json.loads((root / "data" / "kagi_business" / "kagi_business.json").read_text(encoding="utf-8"))
    assert article["title"] == "One entry"


def test_processed_at_is_a_stamp_in_utc(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Until now the local time of the server, without its zone (T-381): an aware stamp says when the article was processed, whatever the clock says."""
    _serve(monkeypatch, _one_entry(URLS[0]))

    etl.main()

    for category in FEEDS:
        (article,) = json.loads((root / "data" / f"kagi_{category}" / f"kagi_{category}.json").read_text(encoding="utf-8"))
        moment = datetime.fromisoformat(article["metadata"]["processed_at"])
        assert moment.utcoffset() == timedelta(0), f"{category}: {article['metadata']['processed_at']}"


def test_a_csv_copy_that_cannot_be_written_because_pandas_is_missing_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """pandas is a declared dependency: without it the environment is broken. Until now a warning said so and the run ended well, its JSON written and its copies not."""
    folder = _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    monkeypatch.setitem(sys.modules, "pandas", None)  # from now on ``import pandas`` raises ImportError
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(ImportError):
        etl.main()

    assert "Error saving Kagi business articles to CSV: ModuleNotFoundError" in caplog.text  # the type of the error alone (T-397): what the import raises
    files = _files(folder)
    assert files["kagi_business/kagi_business.json"] != PREVIOUS  # the JSON of that category is saved
    assert all(content == PREVIOUS for name, content in files.items() if name != "kagi_business/kagi_business.json")  # and nothing else is written


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial: every feed was, and the run read nothing."""
    _serve(monkeypatch, _Answer(_rss(_item("Just a moment of quiet among the headlines", "https://www.example.com/a/quiet-moment"), _item("A story", "https://www.example.com/a/story"))))

    etl.main()

    assert {record[0] for records in saved(root).values() for record in records} == {"Just a moment of quiet among the headlines", "A story"}
    assert sleeps == PAUSES_AROUND * len(URLS)  # the pause after each feed, and nothing to try again


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Kagi RSS ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Kagi RSS ETL process: OSError"


def _error_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the module wrote at ERROR level, one string per record."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "ERROR"]


def test_the_line_of_a_json_file_that_cannot_be_written_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the write. It names its type: the message quotes the path of the file (T-397)."""
    _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    real_open = open

    def refusing_open(file: Any, *args: Any, **kwargs: Any):
        if str(file).endswith(".json.tmp"):  # the temporary file beside the JSON file
            raise OSError(MARK)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(etl, "open", refusing_open, raising=False)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError):
        etl.main()

    assert _error_lines(caplog) == ["Error saving Kagi business articles to JSON: OSError", "Error in Kagi RSS ETL process: OSError"]
    assert not any(MARK in record.getMessage() for record in caplog.records)


def test_the_line_of_a_csv_file_that_cannot_be_written_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the write. It names its type: the message quotes the path of the file (T-397)."""
    import pandas as pd

    def refusing_to_csv(self: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError(MARK)

    _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]))
    monkeypatch.setattr(pd.DataFrame, "to_csv", refusing_to_csv)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError):
        etl.main()

    assert _error_lines(caplog) == ["Error saving Kagi business articles to CSV: OSError", "Error in Kagi RSS ETL process: OSError"]
    assert not any(MARK in record.getMessage() for record in caplog.records)


class _Unreadable:
    """An entry no reader can look at: every lookup raises, with the address in the message."""

    def get(self, name: str, default: Any = None) -> Any:
        raise TypeError(MARK)


def test_the_line_of_an_entry_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the entry. It names its type: the message quotes what the feed carries (T-397)."""
    monkeypatch.setattr(etl, "_fetch_feed", lambda *_: SimpleNamespace(bozo=False, entries=[_Unreadable()]))
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    articles = etl.get_kagi_rss_data()

    assert {category: len(entries) for category, entries in articles.items()} == dict.fromkeys(FEEDS, 0)  # the entry is left out
    assert _error_lines(caplog) == [f"Error parsing Kagi {category} RSS entry: TypeError" for category in FEEDS]
    assert not any(MARK in record.getMessage() for record in caplog.records)


def test_the_line_of_an_article_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the article. It names its type: the message quotes what the feed carries (T-397)."""

    def unreadable(*_: object) -> str:
        raise ValueError(MARK)

    monkeypatch.setattr(etl, "html_to_text", unreadable)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    processed = etl.process_kagi_articles({"business": [{"title": "One entry"}]})

    assert processed == {"business": []}  # the article is left out
    assert _error_lines(caplog) == ["Error processing Kagi business article: ValueError"]
    assert not any(MARK in record.getMessage() for record in caplog.records)


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The feed is named as before, by its category, and the run ends as it ended: a feed that did not parse costs that feed alone.
MADE_UP = "https://example.invalid/feeds/kagi/{}/feed.xml"  # made up: the address the error of the parser quotes below; no site answers it
STUCK = "science"  # the category of the feed the tests below make the parser stop on
TRUNCATED = _rss(_item("Cut short", "https://kite.kagi.com/link/cut")).partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _parser_that_stops_on(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    """The parser reads every feed for real and hands the feed of ``STUCK`` back as one it stopped on, with ``lost`` as its error, as feedparser
    does when its strict parser gives up."""
    real_parse = etl.parse

    def parse(response: Any) -> feedparser.FeedParserDict:
        parsed = real_parse(response)
        if response.url == FEEDS[STUCK]:
            parsed["bozo"] = 1
            parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl, "parse", parse)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the module's logger wrote at WARNING."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "WARNING"]


def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_by_its_category_and_the_class_of_an_error_whose_message_quotes_the_address(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """T-465: the line interpolated the exception of the parser as text. It names the feed by its category, as before, and says the error the way
    T-410 says one: its class, and its message only when it quotes no address. A feed that did not parse costs that feed alone, as before."""
    _previous(root)
    _parser_that_stops_on(monkeypatch, ValueError(f"could not parse {MADE_UP.format(STUCK)}"))
    _serve(monkeypatch, _one_entry(URLS[0]), **{url: _one_entry(url) for url in URLS})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()  # exit 0: five feeds of six were read

    assert _warnings(caplog) == [f"Error parsing feed from Kagi {STUCK}: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message
    assert set(saved(root)) == set(FEEDS) - {STUCK}  # that feed alone is lost, as before: its two files stay as they were
    assert sleeps == PAUSES_AROUND * len(URLS)  # the request succeeded: nothing to try again


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    _previous(root)
    _serve(monkeypatch, _one_entry(URLS[0]), **({url: _one_entry(url) for url in URLS} | {FEEDS[STUCK]: _Answer(TRUNCATED)}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()  # exit 0: five feeds of six were read

    (line, *others) = _warnings(caplog)
    assert not others and line.startswith(f"Error parsing feed from Kagi {STUCK}: SAXParseException: ")
    assert "example.invalid" not in caplog.text
    assert set(saved(root)) == set(FEEDS) - {STUCK}  # as before: nothing of that feed was read, and its files stay as they were
