"""The New Stack (``news_get_thenewstack``): a run that reads nothing ends with an error and keeps the previous files (T-362 / T-363).

The module reads one feed with ``feedparser.parse``, in a loop of three attempts. Until the change a fetch that raised
was logged and turned into an empty list, and a feed without entries ended the run with a warning: both exited 0 and
the cycle said SUCCESS.

A dead feed mostly comes as a feed with no entries: feedparser catches the error of the request and does not raise.

No test touches the network: ``feedparser.parse`` is faked, or the real one runs against an opener that refuses every
request. No test reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import feedparser
import pytest

from src.etl.news import news_get_thenewstack as etl
from src.utils import file_system

PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
LINK = "https://thenewstack.io/2026/12/a-story/"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["thenewstack_news.csv", "thenewstack_news.json"]


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>The New Stack</title><link>https://thenewstack.io/</link><description>articles</description>'
        + "".join(items)
        + "</channel></rss>"
    ).encode("utf-8")


def _story() -> str:
    return f"<item><title>A story</title><link>{LINK}</link><guid>{LINK}</guid><pubDate>{PUBLISHED}</pubDate><description>A summary</description></item>"


def _answer(monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception) -> list[str]:
    """Make ``feedparser.parse`` give its answer, a feed in bytes or an error to raise. Returns what was asked, in order."""
    real_parse = feedparser.parse
    asked: list[str] = []

    def parse(source: str, *args: Any, **kwargs: Any) -> feedparser.FeedParserDict:
        asked.append(source)
        if isinstance(answer, Exception):
            raise answer
        return real_parse(answer)

    monkeypatch.setattr(etl.feedparser, "parse", parse)
    return asked


def _refuse_every_request(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What urllib does when nothing answers. The real ``feedparser.parse`` then hands back a feed with no entries instead of raising."""
    asked: list[str] = []

    def refused(self: Any, fullurl: Any, data: Any = None, timeout: Any = None) -> None:
        asked.append(fullurl.full_url)
        raise urllib.error.URLError("<urlopen error [Errno 111] Connection refused>")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", refused)
    return asked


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


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The New Stack tests never touch the network")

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


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """A dead feed as it really comes: urllib raises, feedparser returns a feed with no entries, and the module does not retry that."""
    folder = _previous(root)
    asked = _refuse_every_request(monkeypatch)

    with pytest.raises(RuntimeError, match="The New Stack ETL read nothing"):
        etl.main()

    assert asked == [etl.RSS_URL]  # one request: a feed without entries is not retried
    assert sleeps == []
    _assert_kept(folder)


def test_a_fetch_that_raises_is_tried_three_times_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """A connection that drops while the feed is read makes ``feedparser.parse`` raise. Until the change the loop logged the third failure and went on with no entry."""
    folder = _previous(root)
    asked = _answer(monkeypatch, ConnectionResetError("Connection reset by peer"))

    with pytest.raises(ConnectionResetError):
        etl.main()

    assert asked == [etl.RSS_URL] * 3  # the module's own loop: three attempts
    assert sleeps == [5, 5]  # the pause before the second and the third attempt
    _assert_kept(folder)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    folder = _previous(root)
    asked = _answer(monkeypatch, _rss())

    with pytest.raises(RuntimeError, match="The New Stack ETL read nothing"):
        etl.main()

    assert asked == [etl.RSS_URL]
    _assert_kept(folder)


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _answer(monkeypatch, _rss(_story()))

    etl.main()

    folder = root / "data" / "thenewstack"
    (article, *_) = json.loads((folder / "thenewstack_news.json").read_text(encoding="utf-8"))
    assert {key: value for key, value in article.items() if key != "metadata"} == {
        "title": "A story",
        "url": LINK,
        "published_at": PUBLISHED,
        "source": "thenewstack.io",
        "summary": "A summary",
    }
    assert set(article["metadata"]) == {"api_source", "processed_at"} and article["metadata"]["api_source"] == "thenewstack_rss"
    assert sleeps == []  # a healthy run never waits
    assert (folder / "thenewstack_news.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == NAMES
