"""Meneame: a run that reads nothing ends with an error and keeps the previous files (the T-362 / T-363 rule).

The module reads two feeds, ``general`` and ``tecnologia``, and writes a pair of files for each. A feed that fails is
logged and skipped as before; a run fails only when neither feed gave an article. Until the change such a run logged
two warnings and exited 0, and the cycle said SUCCESS.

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

from src.etl.news import news_get_meneame as etl
from src.utils import file_system

FEEDS = {"general": "https://www.meneame.net/rss", "tecnologia": "https://www.meneame.net/m/tecnologia/rss"}
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
PREVIOUS = b'[{"title": "yesterday"}]\n'


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Men&#233;ame</title><link>https://www.meneame.net/</link><description>links</description>' + "".join(items) + "</channel></rss>"
    ).encode("utf-8")


def _item(title: str, link: str) -> str:
    return f"<item><title>{title}</title><link>{link}</link><guid>{link}</guid><pubDate>{PUBLISHED}</pubDate></item>"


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


def _names() -> list[str]:
    return sorted(f"meneame_{feed}_latest.{suffix}" for feed in FEEDS for suffix in ("json", "csv"))


def _previous(root: Path) -> Path:
    """The four files of the last good run, two per feed. A failed run must leave every one as it is."""
    folder = root / "data" / "meneame"
    folder.mkdir(parents=True)
    for name in _names():
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == _names()  # no timestamped copy of a failed run
    for name in _names():
        assert (folder / name).read_bytes() == PREVIOUS


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the Meneame tests never touch the network")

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


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """A dead feed as it really comes: urllib raises, and feedparser returns it as a feed with no entries."""
    folder = _previous(root)
    asked = _refuse_every_request(monkeypatch)

    with pytest.raises(RuntimeError, match="Meneame ETL read nothing"):
        etl.main()

    assert asked == list(FEEDS.values())  # one request per feed: a feed without entries is not retried
    _assert_kept(folder)


def test_a_fetch_that_raises_is_tried_three_times_per_feed_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """A connection that drops while the feed is read makes ``feedparser.parse`` raise: each feed is tried three times, then the run fails."""
    folder = _previous(root)
    asked = _answer(monkeypatch, {url: ConnectionResetError("Connection reset by peer") for url in FEEDS.values()})

    with pytest.raises(RuntimeError, match="Meneame ETL read nothing"):
        etl.main()

    assert asked == [url for url in FEEDS.values() for _ in range(3)]
    assert sleeps == [5, 5, 5, 5]  # the pause before the second and the third attempt, for each feed
    _assert_kept(folder)


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_failed_feed_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], broken: str) -> None:
    """The healthy feed is saved and the failed one keeps its files: one dead feed is not a dead source."""
    folder = _previous(root)
    general, tecnologia = FEEDS.values()
    failure = ConnectionResetError("Connection reset by peer") if broken == "raises" else _rss()
    _answer(monkeypatch, {general: _rss(_item("A link", "https://www.meneame.net/story/a")), tecnologia: failure})

    etl.main()

    saved = json.loads((folder / "meneame_general_latest.json").read_text(encoding="utf-8"))
    assert [(article["title"], article["url"], article["source"]) for article in saved] == [("A link", "https://www.meneame.net/story/a", "general")]
    (dated,) = [path for path in folder.glob("meneame_general_2*") if path.suffix == ".json"]
    assert dated.name != "meneame_general_latest.json" and dated.read_text(encoding="utf-8") == (folder / "meneame_general_latest.json").read_text(encoding="utf-8")
    assert (folder / "meneame_tecnologia_latest.json").read_bytes() == PREVIOUS and (folder / "meneame_tecnologia_latest.csv").read_bytes() == PREVIOUS
    assert not list(folder.glob("meneame_tecnologia_2*"))


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    folder = _previous(root)
    asked = _answer(monkeypatch, {url: _rss() for url in FEEDS.values()})

    with pytest.raises(RuntimeError, match="Meneame ETL read nothing"):
        etl.main()

    assert asked == list(FEEDS.values())
    _assert_kept(folder)


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    links = {feed: f"https://www.meneame.net/story/{feed}" for feed in FEEDS}
    _answer(monkeypatch, {url: _rss(_item(f"Link of {feed}", links[feed])) for feed, url in FEEDS.items()})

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
