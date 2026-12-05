"""TLDR (``news_get_tldr``): a run that reads nothing ends with an error and keeps the previous files (T-362 / T-363).

The module reads its three editions (Tech, AI, Data) and merges them into one file. A feed that fails is logged and
skipped as before; a run fails only when no feed gave an article. Until the change such a run logged a warning and
exited 0, and the cycle said SUCCESS.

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

from src.etl.news import news_get_tldr as etl
from src.utils import file_system

PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["tldr_news.csv", "tldr_news.json"]
ATTEMPTED = [url for url in etl.FEEDS.values() for _ in range(3)]  # every feed is tried three times when it gives nothing


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>TLDR</title><link>https://tldr.tech/</link><description>newsletter</description>' + "".join(items) + "</channel></rss>"
    ).encode("utf-8")


def _item(edition: str) -> str:
    link = f"https://tldr.tech/{edition}/a-story"
    return f"<item><title>A story of {edition}</title><link>{link}</link><guid>{link}</guid><pubDate>{PUBLISHED}</pubDate><description>A summary</description></item>"


def _answer(monkeypatch: pytest.MonkeyPatch, answers: dict[str, bytes | Exception]) -> list[str]:
    """Make ``feedparser.parse`` give each URL its answer, a feed in bytes or an error to raise. Returns what was asked, in order."""
    real_parse = feedparser.parse
    asked: list[str] = []

    def parse(source: str, *args: Any, **kwargs: Any) -> feedparser.FeedParserDict:
        asked.append(source)
        answer = answers[source]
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


def _healthy(overrides: dict[str, bytes | Exception]) -> dict[str, bytes | Exception]:
    """Every edition with one story of its own, except the ones in ``overrides``."""
    return {url: _rss(_item(edition)) for edition, url in etl.FEEDS.items()} | overrides


def _previous(root: Path) -> Path:
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root / "data" / "tldr"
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
        raise AssertionError("the TLDR tests never touch the network")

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
    """A dead feed as it really comes: urllib raises, and feedparser returns it as a feed with no entries, which the module tries three times."""
    folder = _previous(root)
    asked = _refuse_every_request(monkeypatch)

    with pytest.raises(RuntimeError, match="TLDR ETL read nothing"):
        etl.main()

    assert asked == ATTEMPTED
    assert sleeps == []  # a feed without entries is tried again at once; only a fetch that raises waits
    _assert_kept(folder)


def test_a_fetch_that_raises_is_tried_three_times_per_feed_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """A connection that drops while the feed is read makes ``feedparser.parse`` raise: each feed is tried three times, then the run fails."""
    folder = _previous(root)
    asked = _answer(monkeypatch, {url: ConnectionResetError("Connection reset by peer") for url in etl.FEEDS.values()})

    with pytest.raises(RuntimeError, match="TLDR ETL read nothing"):
        etl.main()

    assert asked == ATTEMPTED
    assert len(sleeps) == 3 * len(etl.FEEDS)  # one pause after every attempt, the last one included
    _assert_kept(folder)


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_failed_feed_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], broken: str) -> None:
    """The healthy editions are saved: one dead feed is not a dead source."""
    _previous(root)
    edition, dead_url = next(iter(etl.FEEDS.items()))
    _answer(monkeypatch, _healthy({dead_url: ConnectionResetError("Connection reset by peer") if broken == "raises" else _rss()}))

    etl.main()

    saved = json.loads((root / "data" / "tldr" / "tldr_news.json").read_text(encoding="utf-8"))
    assert [article["source"] for article in saved] == [name for name in etl.FEEDS if name != edition]


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    folder = _previous(root)
    asked = _answer(monkeypatch, {url: _rss() for url in etl.FEEDS.values()})

    with pytest.raises(RuntimeError, match="TLDR ETL read nothing"):
        etl.main()

    assert asked == ATTEMPTED
    _assert_kept(folder)


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    _answer(monkeypatch, _healthy({}))

    etl.main()

    folder = root / "data" / "tldr"
    latest = folder / "tldr_news.json"
    saved = json.loads(latest.read_text(encoding="utf-8"))
    (first, *_) = saved
    edition = next(iter(etl.FEEDS))
    assert len(saved) == len(etl.FEEDS) == 3  # one story per edition
    assert {key: value for key, value in first.items() if key != "metadata"} == {
        "title": f"A story of {edition}",
        "url": f"https://tldr.tech/{edition}/a-story",
        "published_at": PUBLISHED,
        "source": edition,
        "summary": "A summary",
    }
    assert set(first["metadata"]) == {"api_source", "processed_at"} and first["metadata"]["api_source"] == "tldr_rss"
    assert (folder / "tldr_news.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == NAMES
