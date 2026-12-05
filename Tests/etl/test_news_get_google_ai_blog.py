"""Google AI Blog: a run that reads nothing ends with an error and keeps the previous file (the rule of T-362 and T-363).

Until now a run whose two addresses gave nothing went on and exited 0, so the cycle said ``SUCCESS``, and nothing said the
source was dead until its file was a day old. One address failing is not such a run: the other is read, as before.

No test reaches the network: ``feedparser.parse`` is replaced at the module's namespace. No test reads or writes a real
``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import feedparser
import pytest

from src.etl.news import news_get_google_ai_blog as etl

TITLE = "A model for everything, announced at IO"
LINK = "https://blog.google/technology/ai/a-model-for-everything/"
PUBLISHED = "2026-08-27T03:37:19-05:00"
ONE_ENTRY = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Google AI Blog</title>
  <item>
    <title>{TITLE}</title>
    <link>{LINK}</link>
    <guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-456</guid>
    <pubDate>Thu, 27 Aug 2026 03:37:19 -0500</pubDate>
    <description>&lt;p&gt;What the model can do, in plain words.&lt;/p&gt;</description>
    <category>ai</category>
  </item>
</channel>
</rss>
""".encode()
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Google AI Blog</title>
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


def _parse(monkeypatch: pytest.MonkeyPatch, primary, fallback) -> list[str]:
    """Answer the two addresses of the blog with ``primary`` and ``fallback``: feed bytes, a parsed result or an error to raise.

    Returns the addresses asked, in order.
    """
    answers = {etl.FEED_URL: primary, etl.FALLBACK_FEED_URL: fallback}
    asked: list[str] = []

    def parse(url: str) -> feedparser.FeedParserDict:
        asked.append(url)
        answer = answers[url]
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
    path = root / "data" / "news" / "google_ai_blog_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _kept(previous: Path) -> None:
    """The previous file is as it was, and no dated copy of the failed run was written next to it."""
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [previous.name]


def _saved(root: Path) -> list[dict]:
    return json.loads((root / "data" / "news" / "google_ai_blog_latest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("failure", ["refused", "raises"])
def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path, failure: str) -> None:
    """Both addresses fail: refused (what feedparser hands back without raising) or an error that escapes feedparser."""
    dead = _refused() if failure == "refused" else ConnectionError("Remote end closed connection without response")
    asked = _parse(monkeypatch, dead, dead)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert asked == [etl.FEED_URL, etl.FALLBACK_FEED_URL]  # both addresses, once each: the fallback is still tried and nothing retries
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    asked = _parse(monkeypatch, NO_ENTRIES, NO_ENTRIES)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert asked == [etl.FEED_URL, etl.FALLBACK_FEED_URL]
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _parse(monkeypatch, ONE_ENTRY, NO_ENTRIES)

    etl.main()

    assert asked == [etl.FEED_URL]  # the fallback is not asked once the primary feed has entries
    saved = _saved(root)
    assert [(post["title"], post["link"], post["published"]) for post in saved] == [(TITLE, LINK, PUBLISHED)]
    assert saved[0]["source"] == "google_ai_blog" and saved[0]["summary"] == "What the model can do, in plain words." and saved[0]["categories"] == ["ai"]
    dated = list((root / "data" / "news").glob("google_ai_blog_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved
    assert (root / "data" / "news" / "google_ai_blog_latest.csv").is_file()


def test_the_fallback_feed_is_read_when_the_primary_one_fails(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One address failing is logged and the other is read, as before: the run fails only when neither has an entry."""
    asked = _parse(monkeypatch, _refused(), ONE_ENTRY)

    etl.main()

    assert asked == [etl.FEED_URL, etl.FALLBACK_FEED_URL]
    assert [post["title"] for post in _saved(root)] == [TITLE]
