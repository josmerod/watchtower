"""Meneame (``news_get_meneame``): the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

The module reads two feeds, ``general`` and ``tecnologia``, and writes a pair of files for each. Until the change
``feedparser.parse`` made the request itself, and it raises for neither an HTTP error nor a connection never made: a dead
feed came back as a feed without entries, and nothing held a timeout on the socket. Now a failed request is logged with its
cause (the HTTP status, or the class of the exception: never the address) and is worth another attempt when it is a
connection error, a timeout, a 429 or a 5xx; any other 4xx, and an answer that carries a challenge, are not. An empty feed
is an answer, not a failure: it is asked for once. A feed that stays unread costs that feed alone: its files stay as they
were. A run fails only when neither feed gave an article, and then every previous file is kept (T-362 / T-363).

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import os
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_meneame as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

FEEDS = {"general": "https://www.meneame.net/rss", "tecnologia": "https://www.meneame.net/m/tecnologia/rss"}  # what the module asks, in its order
URLS = list(FEEDS.values())
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["meneame_general_latest.csv", "meneame_general_latest.json", "meneame_tecnologia_latest.csv", "meneame_tecnologia_latest.json"]
NOTHING = "Meneame ETL read nothing"
PAUSES_PER_DEAD_FEED = [5, 5]  # the pause before the second and the third attempt
PAUSES_AROUND: list[float] = []  # and nothing between two feeds
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def label(url: str) -> str:
    """What names the feed in the log of the module: its section."""
    return f"Meneame {next(name for name, address in FEEDS.items() if address == url)}"


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Men&#233;ame</title><link>https://www.meneame.net/</link><description>links</description>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def _item(title: str, link: str, published: str = PUBLISHED, author: str = "", tags: tuple[str, ...] = ()) -> str:
    creator = f"<dc:creator>{author}</dc:creator>" if author else ""
    categories = "".join(f"<category>{tag}</category>" for tag in tags)
    return f"<item><title>{title}</title><link>{link}</link><guid>{link}</guid><pubDate>{published}</pubDate>{creator}{categories}</item>"


# Two feeds in a known order. The first declares no encoding, so the character set comes from the answer's Content-Type, and its
# first link is relative, so it is completed from where the document came from; its first story has an author and a tag, its
# second neither. The second repeats a title under another link: the module keeps a story once, under its first title.
DOCUMENTS_TEXT = (
    (
        '<?xml version="1.0"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Menéame</title>\n  <link>https://www.meneame.net/</link>\n  <description>links</description>\n'
        "  <item><title>Third: café &amp; code</title><link>/story/third</link><guid>https://www.meneame.net/story/third</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><dc:creator>Ada Lovelace</dc:creator><category>tech</category></item>\n"
        "  <item><title>Second: una ni&#241;a</title><link>https://www.meneame.net/story/second</link><guid>https://www.meneame.net/story/second</guid><pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate></item>\n"
        "</channel>\n</rss>\n"
    ),
    (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Menéame - tecnología</title>\n  <link>https://www.meneame.net/m/tecnologia/</link>\n  <description>links</description>\n'
        "  <item><title>A link of tecnologia</title><link>https://www.meneame.net/story/tec-1</link><guid>https://www.meneame.net/story/tec-1</guid><pubDate>Wed, 02 Dec 2026 23:15:00 +0100</pubDate><dc:creator>Grace Hopper</dc:creator><category>ai</category><category>tools</category></item>\n"
        "  <item><title>A link of tecnologia</title><link>https://www.meneame.net/story/tec-2</link><guid>https://www.meneame.net/story/tec-2</guid><pubDate>Tue, 01 Dec 2026 08:00:00 -0500</pubDate></item>\n"
        "</channel>\n</rss>\n"
    ),
)


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {url: _Answer(text.encode()) for url, text in zip(URLS, DOCUMENTS_TEXT, strict=True)}  # what each feed answers
DEFAULT = _Answer(_rss())  # a feed without entries
DEAD: set[str] = set()  # for ``capture.py``: the addresses its fake server refuses


def records(root: Path) -> dict[str, list[list[Any]]]:
    """What a run saves for the documents above, per feed, in the shape of ``saved``."""
    etl.main()
    return saved(root)


def records_first_feed_dead(root: Path) -> dict[str, list[list[Any]]]:
    """What a run saves while its first feed is dead (``capture.py`` refuses the addresses in ``DEAD``)."""
    return records(root)


GOLDEN = {
    "general": [
        [
            "Third: café & code",
            "https://www.meneame.net/story/third",
            "Fri, 04 Dec 2026 17:30:00 +0000",
            "general",
            {"api_source": "rss", "article_id": "https://www.meneame.net/story/third", "author": "Ada Lovelace", "tags": ["tech"], "feed_source": "https://www.meneame.net/rss"},
        ],
        [
            "Second: una niña",
            "https://www.meneame.net/story/second",
            "Thu, 03 Dec 2026 09:00:00 GMT",
            "general",
            {"api_source": "rss", "article_id": "https://www.meneame.net/story/second", "author": "general", "tags": [], "feed_source": "https://www.meneame.net/rss"},
        ],
    ],
    "tecnologia": [
        [
            "A link of tecnologia",
            "https://www.meneame.net/story/tec-1",
            "Wed, 02 Dec 2026 23:15:00 +0100",
            "tecnologia",
            {"api_source": "rss", "article_id": "https://www.meneame.net/story/tec-1", "author": "Grace Hopper", "tags": ["ai", "tools"], "feed_source": "https://www.meneame.net/m/tecnologia/rss"},
        ],
    ],
}  # captured on the unchanged module, through feedparser's own fetch, before T-374

GOLDEN_FIRST_FEED_DEAD = {
    "tecnologia": [
        [
            "A link of tecnologia",
            "https://www.meneame.net/story/tec-1",
            "Wed, 02 Dec 2026 23:15:00 +0100",
            "tecnologia",
            {"api_source": "rss", "article_id": "https://www.meneame.net/story/tec-1", "author": "Grace Hopper", "tags": ["ai", "tools"], "feed_source": "https://www.meneame.net/m/tecnologia/rss"},
        ],
    ],
}  # captured the same way: the first feed dead, the other read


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
        raise AssertionError("the Meneame tests never touch the network")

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
    """The four files of the last good run, two per feed. A failed run must leave every one as it is."""
    folder = root / "data" / "meneame"
    folder.mkdir(parents=True)
    for name in NAMES:
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == NAMES  # no timestamped copy of a failed run
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


def saved(root: Path) -> dict[str, list[list[Any]]]:
    """The articles of the run, per feed, in the order of the feeds. A feed the run did not write is left out: its file is still the previous one."""
    folder = root / "data" / "meneame"
    written: dict[str, list[list[Any]]] = {}
    for feed in FEEDS:
        path = folder / f"meneame_{feed}_latest.json"
        if path.exists() and path.read_bytes() != PREVIOUS:
            articles = json.loads(path.read_text(encoding="utf-8"))
            written[feed] = [
                [article["title"], article["url"], article["published_at"], article["source"], {key: value for key, value in article["metadata"].items() if key != "processed_at"}] for article in articles
            ]
    return written


def test_good_feeds_are_saved_as_the_records_of_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Same titles, links, dates, authors, tags and order in the files as while feedparser fetched the feeds itself (T-374)."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    assert saved(root) == GOLDEN
    for feed in FEEDS:
        latest = root / "data" / "meneame" / f"meneame_{feed}_latest.json"
        articles = json.loads(latest.read_text(encoding="utf-8"))
        assert all(set(article) == {"title", "url", "source", "published_at", "metadata"} and article["metadata"]["api_source"] == "rss" for article in articles)
        (dated,) = list(latest.parent.glob(f"meneame_{feed}_2*.json"))  # the dated copy says the same as the latest one
        assert dated.read_text(encoding="utf-8") == latest.read_text(encoding="utf-8") and dated.with_suffix(".csv").exists()
    assert sleeps == []  # a healthy run never waits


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
    _assert_no_address(caplog.records)  # the warning of the empty feed names its section, never its address (T-418)


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_failed_feed_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture, broken: str) -> None:
    """The healthy feed is saved and the failed one keeps its files: one dead feed is not a dead source.

    The feed that gave nothing is named in the warning as in the line of a failed request: by its section, never by its
    address (T-418). Until the change the warning of an empty feed printed the address.
    """
    folder = _previous(root)
    general, tecnologia = URLS
    answers: dict[str, Any] = {
        general: _Answer(_rss(_item("A link", "https://www.meneame.net/story/a"))),
        tecnologia: requests.exceptions.ConnectionError("the wire was cut") if broken == "raises" else _Answer(_rss()),
    }
    _serve(monkeypatch, DEFAULT, **answers)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    empties = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith("No entries found")]
    assert empties == ([] if broken == "raises" else ["No entries found in RSS feed from Meneame tecnologia"])
    _assert_no_address(caplog.records)

    assert [(record[0], record[1], record[3]) for record in saved(root)["general"]] == [("A link", "https://www.meneame.net/story/a", "general")]
    (dated,) = [path for path in folder.glob("meneame_general_2*") if path.suffix == ".json"]
    assert dated.name != "meneame_general_latest.json" and dated.read_text(encoding="utf-8") == (folder / "meneame_general_latest.json").read_text(encoding="utf-8")
    assert (folder / "meneame_tecnologia_latest.json").read_bytes() == PREVIOUS and (folder / "meneame_tecnologia_latest.csv").read_bytes() == PREVIOUS
    assert not list(folder.glob("meneame_tecnologia_2*"))


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    links = {feed: f"https://www.meneame.net/story/{feed}" for feed in FEEDS}
    _serve(monkeypatch, DEFAULT, **{url: _Answer(_rss(_item(f"Link of {feed}", links[feed]))) for feed, url in FEEDS.items()})

    etl.main()

    folder = root / "data" / "meneame"
    for feed, url in FEEDS.items():
        latest = folder / f"meneame_{feed}_latest.json"
        (article,) = json.loads(latest.read_text(encoding="utf-8"))
        assert article["title"] == f"Link of {feed}" and article["url"] == links[feed] and article["published_at"] == PUBLISHED
        assert article["source"] == feed
        assert {key: value for key, value in article["metadata"].items() if key != "processed_at"} == {
            "api_source": "rss",
            "article_id": links[feed],
            "author": feed,
            "tags": [],
            "feed_source": url,
        }
        (dated,) = list(folder.glob(f"meneame_{feed}_2*.json"))
        assert dated.read_text(encoding="utf-8") == latest.read_text(encoding="utf-8")
        assert len(list(folder.glob(f"meneame_{feed}_*"))) == 4  # the dated and the latest file, in JSON and in CSV


def test_the_json_files_are_written_as_utf8(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Until now the encoding was the default of the machine (T-381): on a Windows server without UTF-8 as its default these files were written in another character set.

    Since T-391 the module opens no file itself: the dated file and the latest one, per feed, go through ``write_json_whole``, in UTF-8, with the
    characters outside ASCII kept as they are (``json.dump`` escaped them: the title below came out with ``\\u00f1``).
    """
    title = "Una niña diseña — café"
    links = {feed: f"https://www.meneame.net/story/{feed}" for feed in FEEDS}
    _serve(monkeypatch, DEFAULT, **{url: _Answer(_rss(_item(title, links[feed]))) for feed, url in FEEDS.items()})
    opened: list[tuple[str, str | None]] = []
    real_open = open

    def recording_open(file: Any, *args: Any, encoding: str | None = None, **kwargs: Any) -> Any:
        opened.append((os.path.basename(str(file)), encoding))
        return real_open(file, *args, encoding=encoding, **kwargs)

    monkeypatch.setattr(etl, "open", recording_open, raising=False)  # the ``open`` the module would call were it the builtin

    etl.main()

    assert opened == []  # nothing is opened by the module: write_json_whole writes each file, and names the encoding itself
    for feed in FEEDS:
        latest = root / "data" / "meneame" / f"meneame_{feed}_latest.json"
        assert title.encode("utf-8") in latest.read_bytes() and "\\u" not in latest.read_text(encoding="utf-8")
        (dated,) = [path for path in latest.parent.glob(f"meneame_{feed}_2*.json") if path.suffix == ".json"]
        assert dated.read_bytes() == latest.read_bytes()


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _serve(monkeypatch, DEFAULT, **{url: _Answer(_rss(_item(f"Link of {feed}", f"https://www.meneame.net/story/{feed}"))) for feed, url in FEEDS.items()})
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    for feed in FEEDS:
        (article,) = json.loads((root / "data" / "meneame" / f"meneame_{feed}_latest.json").read_text(encoding="utf-8"))
        assert article["metadata"]["processed_at"] == "2026-12-05T12:00:00+00:00", feed


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial: every feed was, and the run read nothing."""
    _serve(monkeypatch, _Answer(_rss(_item("Just a moment of quiet among the headlines", "https://www.example.com/a/quiet-moment"), _item("A story", "https://www.example.com/a/story"))))

    etl.main()

    assert {record[0] for records in saved(root).values() for record in records} == {"Just a moment of quiet among the headlines", "A story"}
    assert sleeps == []  # nothing to try again: every feed was read at the first attempt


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

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Meneame ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Meneame ETL process: OSError"


class _Unreadable:
    """An entry no reader can look at: every lookup raises, with the address in the message."""

    def __getattr__(self, name: str) -> Any:
        raise TypeError(MARK)

    def get(self, key: str, default: Any = None) -> Any:
        raise TypeError(MARK)


def test_the_line_of_an_entry_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An entry the reader cannot look at costs its feed alone, as before. The line that says so interpolated the error."""
    feed = feedparser.parse(_rss(_item("A story", "https://example.test/story/1")))
    feed.entries = [_Unreadable()]
    monkeypatch.setattr(etl, "_fetch_feed", lambda *args, **kwargs: feed)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.get_meneame_articles() == dict.fromkeys(FEEDS, [])

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error parsing RSS entry: TypeError"] * len(FEEDS)  # once per feed: each one gave that entry
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)


def test_the_line_of_an_article_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """An article the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.process_meneame_articles([_Unreadable()]) == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error processing article: TypeError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)
