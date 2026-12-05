"""Good Devs: a run that reads nothing ends with an error and keeps the previous files (the rule of T-362 and T-363).

The thirty-three author feeds are combined into one output, so a failed request of ONE feed is logged as before and the
others are saved. Until now a run in which every feed failed, or gave no entry, saved nothing and exited 0: the cycle
said ``SUCCESS``, and nothing said the source was dead until its file was days old.

No test reaches the network: ``feedparser.parse`` is replaced at the module's namespace. No test reads or writes a real
``data/``: the project root is ``tmp_path``, and the directory the run ensures is created under it, not under the checkout.
"""

from __future__ import annotations

import json
import logging
import urllib.error
from pathlib import Path

import feedparser
import pytest

from src.etl.news import news_get_gooddevs as etl

N_FEEDS = 33
FIRST_FEED = "https://krebsonsecurity.com/feed/"
SCHNEIER_FEED = "https://www.schneier.com/feed/atom/"
TITLE = "A breach at a data broker"
LINK = "https://krebsonsecurity.com/2026/08/a-breach-at-a-data-broker/"
PUBLISHED = "Thu, 27 Aug 2026 03:37:19 -0500"
GUID = "https://krebsonsecurity.com/?p=123456"
ONE_ENTRY = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel>
  <title>Krebs on Security</title>
  <item>
    <title>{TITLE}</title>
    <link>{LINK}</link>
    <guid isPermaLink="false">{GUID}</guid>
    <category>breach</category>
    <dc:creator>Brian Krebs</dc:creator>
    <pubDate>{PUBLISHED}</pubDate>
  </item>
</channel>
</rss>
""".encode()
OTHER_TITLE = "On Security Keys"
OTHER_LINK = "https://www.schneier.com/blog/archives/2026/08/on-security-keys.html"
OTHER_GUID = "https://www.schneier.com/?p=1"
ONE_ENTRY_NO_AUTHOR = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Schneier on Security</title>
  <item>
    <title>{OTHER_TITLE}</title>
    <link>{OTHER_LINK}</link>
    <guid isPermaLink="false">{OTHER_GUID}</guid>
    <category>privacy</category>
    <pubDate>{PUBLISHED}</pubDate>
  </item>
</channel>
</rss>
""".encode()
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Nothing published</title>
</channel>
</rss>
"""
PREVIOUS_JSON = b'[{"title": "yesterday"}]'
PREVIOUS_CSV = b"title,url,source,published_at,metadata\r\n"

_parse_a_feed = feedparser.parse  # taken once: the tests replace etl.feedparser.parse, which is this same attribute


def _refused() -> feedparser.FeedParserDict:
    """What ``feedparser.parse`` hands back for a connection that is refused: no exception, ``bozo`` set and no entry."""
    result = feedparser.FeedParserDict(bozo=False, entries=[], feed=feedparser.FeedParserDict(), headers={})
    result.update({"bozo": True, "bozo_exception": urllib.error.URLError("<urlopen error [Errno 111] Connection refused>")})
    return result


def _serve(monkeypatch: pytest.MonkeyPatch, default=NO_ENTRIES, **answers) -> list[str]:
    """Make ``feedparser.parse`` answer every author feed with ``default``, except the addresses in ``answers``.

    An answer is feed bytes, a parsed result or an error to raise. Returns the addresses asked, in order: a feed the
    fetch's retry loop tries again appears once per attempt.
    """
    asked: list[str] = []

    def parse(url: str) -> feedparser.FeedParserDict:
        asked.append(url)
        answer = answers.get(url, default)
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

    def ensure(directories: list[str]) -> None:
        # The real one resolves its relative paths against the checkout's root: here they hang off tmp_path
        for directory in directories:
            (tmp_path / directory).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(etl, "ensure_directories", ensure)
    return tmp_path


@pytest.fixture
def previous(root: Path) -> Path:
    """The files of the last good run, under the project root the tests use."""
    directory = root / "data" / "gooddevs"
    directory.mkdir(parents=True)
    (directory / "gooddevs_latest.csv").write_bytes(PREVIOUS_CSV)
    path = directory / "gooddevs_latest.json"
    path.write_bytes(PREVIOUS_JSON)
    return path


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The seconds the fetch's retry loop asks to wait: no test waits for real."""
    asked: list[int] = []
    monkeypatch.setattr(etl.time, "sleep", asked.append)
    return asked


def _kept(previous: Path) -> None:
    """The previous files are as they were, and no dated copy of the failed run was written next to them."""
    assert previous.read_bytes() == PREVIOUS_JSON and previous.with_name("gooddevs_latest.csv").read_bytes() == PREVIOUS_CSV
    assert sorted(path.name for path in previous.parent.iterdir()) == ["gooddevs_latest.csv", "gooddevs_latest.json"]


def _saved(root: Path) -> list[dict]:
    return json.loads((root / "data" / "gooddevs" / "gooddevs_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sleeps: list[int], previous: Path) -> None:
    """An error that escapes feedparser on every feed: three attempts each, as before, and nothing was read."""
    asked = _serve(monkeypatch, ConnectionError("Remote end closed connection without response"))
    caplog.set_level(logging.WARNING, logger="GoodDevsETL")

    with pytest.raises(RuntimeError, match="Good Devs ETL read nothing"):
        etl.main()

    assert len(asked) == 3 * N_FEEDS and len(set(asked)) == N_FEEDS and asked[:3] == [FIRST_FEED] * 3  # the fetch's own retry loop: three attempts per feed, as before
    assert sleeps == [5] * (2 * N_FEEDS)
    assert caplog.text.count("after 3 attempts") == N_FEEDS  # said for each feed, as before
    assert "Error in Good Devs ETL process: Good Devs ETL read nothing" in caplog.text
    _kept(previous)


def test_a_refused_connection_fails_the_run_and_keeps_the_previous_files(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sleeps: list[int], previous: Path) -> None:
    """A dead address usually raises nothing: feedparser hands back ``bozo`` and no entry, which reads as nothing."""
    asked = _serve(monkeypatch, _refused())
    caplog.set_level(logging.WARNING, logger="GoodDevsETL")

    with pytest.raises(RuntimeError, match="Good Devs ETL read nothing"):
        etl.main()

    assert len(asked) == N_FEEDS == len(set(asked)) and asked[0] == FIRST_FEED  # every feed once: no entry is not retried, as before
    assert sleeps == []
    assert caplog.text.count("No entries found in RSS feed from") == N_FEEDS  # said for each feed, as before
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    asked = _serve(monkeypatch)

    with pytest.raises(RuntimeError, match="Good Devs ETL read nothing"):
        etl.main()

    assert len(asked) == N_FEEDS == len(set(asked))
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first feed gives one article, the other thirty-two nothing: the article is saved as before."""
    asked = _serve(monkeypatch, **{FIRST_FEED: ONE_ENTRY})

    etl.main()

    assert len(asked) == N_FEEDS == len(set(asked))
    saved = _saved(root)
    (article,) = saved
    assert article["title"] == TITLE and article["url"] == LINK
    assert article["source"] == "krebsonsecurity.com" and article["published_at"] == PUBLISHED
    metadata = {key: value for key, value in article["metadata"].items() if key != "processed_at"}
    assert metadata == {"api_source": "rss", "article_id": GUID, "author": "Brian Krebs", "tags": ["breach"], "feed_source": FIRST_FEED}
    directory = root / "data" / "gooddevs"
    dated_json = list(directory.glob("gooddevs_2*.json"))
    assert len(dated_json) == 1 and json.loads(dated_json[0].read_text(encoding="utf-8")) == saved
    assert len(list(directory.glob("gooddevs_2*.csv"))) == 1
    csv_text = (directory / "gooddevs_latest.csv").read_text(encoding="utf-8")
    assert csv_text.startswith("title,url,source,published_at,metadata") and TITLE in csv_text


def test_one_feed_failing_is_logged_and_the_others_are_saved(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """One feed dead, another read: a run that reads something is saved and ends well, as before."""
    asked = _serve(monkeypatch, **{FIRST_FEED: _refused(), SCHNEIER_FEED: ONE_ENTRY_NO_AUTHOR})
    caplog.set_level(logging.WARNING, logger="GoodDevsETL")

    etl.main()

    assert len(asked) == N_FEEDS == len(set(asked))
    assert f"No entries found in RSS feed from {FIRST_FEED}" in caplog.text
    (article,) = _saved(root)
    assert article["title"] == OTHER_TITLE and article["source"] == "schneier.com"  # the domain of its feed, without the www
    metadata = {key: value for key, value in article["metadata"].items() if key != "processed_at"}
    assert metadata == {"api_source": "rss", "article_id": OTHER_GUID, "author": "schneier.com", "tags": ["privacy"], "feed_source": SCHNEIER_FEED}  # no author in the feed: the domain stands in
