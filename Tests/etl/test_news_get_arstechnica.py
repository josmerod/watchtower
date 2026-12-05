"""Ars Technica: a run that reads nothing ends with an error and keeps the previous file (the rule of T-362 and T-363).

Until now an error that escaped the fetch was logged inside it, which answered an empty list, and an address that gave
nothing came out the same way: the run saved nothing and exited 0, so the cycle said ``SUCCESS``, and nothing said the
source was dead until its file was a day old.

No test reaches the network: ``feedparser.parse`` is replaced at the module's namespace. No test reads or writes a real
``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import feedparser
import pytest

from src.etl.news import news_get_arstechnica as etl

TITLE = "Hands on with the new Ryzen AI chips"
LINK = "https://arstechnica.com/gadgets/2026/08/hands-on-with-the-new-ryzen-ai-chips/"
PUBLISHED = "2026-08-27T03:37:19-05:00"
ONE_ENTRY = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Ars Technica</title>
  <item>
    <title>{TITLE}</title>
    <link>{LINK}</link>
    <guid isPermaLink="false">https://arstechnica.com/?p=123456</guid>
    <pubDate>Thu, 27 Aug 2026 03:37:19 -0500</pubDate>
    <description>&lt;p&gt;What the benches say, in plain words.&lt;/p&gt;</description>
    <category>tech</category>
  </item>
</channel>
</rss>
""".encode()
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Ars Technica</title>
</channel>
</rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'

_parse_a_feed = feedparser.parse  # taken once: the tests replace etl.feedparser.parse, which is this same attribute


def _refused() -> feedparser.FeedParserDict:
    """What ``feedparser.parse`` hands back for a connection that is refused: no exception, ``bozo`` set and no entry."""
    result = feedparser.FeedParserDict(bozo=False, entries=[], feed=feedparser.FeedParserDict(), headers={})
    result.update({"bozo": True, "bozo_exception": urllib.error.URLError("<urlopen error [Errno 111] Connection refused>")})
    return result


def _parse(monkeypatch: pytest.MonkeyPatch, answer) -> list[str]:
    """Make ``feedparser.parse`` answer ``answer``: feed bytes, a parsed result or an error to raise.

    Returns the addresses asked, in order.
    """
    asked: list[str] = []

    def parse(url: str) -> feedparser.FeedParserDict:
        asked.append(url)
        if isinstance(answer, bytes):
            return _parse_a_feed(answer)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(etl.feedparser, "parse", parse)
    return asked


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def previous(root: Path) -> Path:
    """The file of the last good run, under the project root the tests use."""
    path = root / "data" / "news" / "arstechnica_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _kept(previous: Path) -> None:
    """The previous file is as it was, and no dated copy of the failed run was written next to it."""
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [previous.name]


def _saved(root: Path) -> list[dict]:
    return json.loads((root / "data" / "news" / "arstechnica_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    """An error that escapes feedparser (a connection the host closes, a timeout) is logged and ends the run."""
    asked = _parse(monkeypatch, ConnectionError("Remote end closed connection without response"))

    with pytest.raises(ConnectionError):
        etl.main()

    assert asked == [etl.FEED_URL]  # once: the fetch has no retry
    _kept(previous)


def test_a_refused_connection_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    """A dead address usually raises nothing: feedparser hands back ``bozo`` and no entry, which reads as nothing."""
    asked = _parse(monkeypatch, _refused())

    with pytest.raises(RuntimeError, match="Ars Technica ETL read nothing"):
        etl.main()

    assert asked == [etl.FEED_URL]
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    asked = _parse(monkeypatch, NO_ENTRIES)

    with pytest.raises(RuntimeError, match="Ars Technica ETL read nothing"):
        etl.main()

    assert asked == [etl.FEED_URL]
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _parse(monkeypatch, ONE_ENTRY)

    etl.main()

    assert asked == [etl.FEED_URL]
    saved = _saved(root)
    assert [(item["title"], item["link"], item["published"]) for item in saved] == [(TITLE, LINK, PUBLISHED)]
    assert saved[0]["source"] == "arstechnica" and saved[0]["source_category"] == "tech_news" and saved[0]["platform"] == "arstechnica"
    assert saved[0]["summary"] == "What the benches say, in plain words." and saved[0]["categories"] == ["tech"]
    dated = list((root / "data" / "news").glob("arstechnica_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved
    assert (root / "data" / "news" / "arstechnica_latest.csv").is_file()
