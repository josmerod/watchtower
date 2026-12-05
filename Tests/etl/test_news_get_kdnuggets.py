"""KDnuggets ETL: a run that reads nothing fails instead of ending with exit code 0.

Until now ``main()`` logged every error and ended with exit code 0: a feed that could not be read, a feed without entries, an error raised three times. So the cycle said ``SUCCESS`` while the previous file grew old. All three end the run with an error now, and the previous file is kept.

No test touches the network: ``feedparser.parse``, which makes the request, is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import time
import urllib.error
from pathlib import Path

import feedparser
import pytest

from src.etl.news import news_get_kdnuggets as etl
from src.utils import file_system

FEED = "https://www.kdnuggets.com/feed"
FOLDER = Path("data") / "kdnuggets"
_parse = feedparser.parse  # the real one, kept before a test replaces it
ONE_ITEM = '<item><title>One entry</title><link>https://example.com/one</link><guid isPermaLink="false">kdn-1</guid><pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate><category>AI</category><description>A summary</description></item>'


def _feed(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``; no item gives a feed without entries."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A feed for the tests</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(items)}</channel></rss>"
    ).encode()


def _refused() -> feedparser.FeedParserDict:
    """What feedparser answers when its own request fails (an unreachable host, a timeout): a bozo feed without an entry; it raises nothing."""
    feed = feedparser.FeedParserDict(bozo=True, entries=[], feed=feedparser.FeedParserDict(), headers={})
    feed.bozo_exception = urllib.error.URLError("[Errno 11001] getaddrinfo failed>")  # ``URLError`` prints its reason inside ``<urlopen error ...>``
    return feed


def _serve(monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception | feedparser.FeedParserDict) -> list[str]:
    """Make ``feedparser.parse`` answer with ``answer``; returns the addresses asked, in order."""
    calls: list[str] = []

    def fake_parse(url: str) -> feedparser.FeedParserDict:
        calls.append(url)
        if isinstance(answer, Exception):
            raise answer
        return _parse(answer) if isinstance(answer, bytes) else answer

    monkeypatch.setattr(etl.feedparser, "parse", fake_parse)
    return calls


@pytest.fixture(autouse=True)
def isolated_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path the script resolves lands under tmp_path, so nothing is read or written under the checkout."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)  # ensure_directories() resolves its relative path there too
    return tmp_path


@pytest.fixture
def no_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting; returns the seconds asked."""
    pauses: list[float] = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    return pauses


def _files(root: Path) -> dict[str, bytes]:
    """Every file under ``data/`` of ``root`` with its bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in (root / "data").rglob("*") if path.is_file()}


def _previous(root: Path) -> dict[str, bytes]:
    """The files of the last run that read something; returns what is under ``data/``."""
    folder = root / FOLDER
    folder.mkdir(parents=True)
    (folder / "kdnuggets.json").write_bytes(b'[{"title": "the article of yesterday"}]\r\n')
    (folder / "kdnuggets.csv").write_bytes(b"title,url,source,published_at,metadata\r\n")
    return _files(root)


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, _refused())

    with pytest.raises(RuntimeError, match="KDnuggets ETL read nothing"):
        etl.main()

    assert calls == [FEED] and no_waits == []  # one request: feedparser answers a failed request with an empty feed, and the ETL does not retry that
    assert _files(tmp_path) == previous  # no dated copy of a failure


def test_an_error_through_feedparser_is_tried_three_times_then_ends_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    """What feedparser lets through (a connection the server closes) goes through the ETL's own retry loop, and the last error ends the run."""
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, ConnectionResetError("Remote end closed connection without response"))

    with pytest.raises(ConnectionResetError):
        etl.main()

    assert calls == [FEED] * 3 and no_waits == [5.0, 5.0]  # the ETL's own loop: three attempts, five seconds apart
    assert _files(tmp_path) == previous


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, _feed())

    with pytest.raises(RuntimeError, match="KDnuggets ETL read nothing"):
        etl.main()

    assert calls == [FEED] and no_waits == []  # the feed answered: nothing to retry
    assert _files(tmp_path) == previous


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    _serve(monkeypatch, _feed(ONE_ITEM))

    etl.main()

    files = _files(tmp_path)
    (dated,) = [name for name in files if name.rsplit("/", 1)[-1].startswith("kdnuggets_2")]
    assert sorted(files) == sorted(["data/kdnuggets/kdnuggets.json", "data/kdnuggets/kdnuggets.csv", dated]) and files[dated] == files["data/kdnuggets/kdnuggets.json"]  # the dated copy of the run
    (article,) = json.loads(files["data/kdnuggets/kdnuggets.json"])
    assert {key: value for key, value in article.items() if key != "metadata"} == {
        "title": "One entry",
        "url": "https://example.com/one",
        "source": "kdnuggets.com",
        "published_at": "Sat, 05 Dec 2026 10:00:00 +0000",
    }
    assert {key: value for key, value in article["metadata"].items() if key != "processed_at"} == {"api_source": "kdnuggets_rss", "summary": "A summary", "tags": ["AI"]}
    assert files["data/kdnuggets/kdnuggets.csv"].decode("utf-8").startswith("title,url,source,published_at,metadata")
