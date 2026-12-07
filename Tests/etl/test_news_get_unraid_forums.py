"""Unraid Forums: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one feed failing still saves the other.

The announcements feed is read first; when it fails or comes back empty the ETL falls back to the all-topics feed. Until then the
fetch returned an empty list when that one failed too, so the retries of its ``@with_retry`` never happened, and ``main()`` logged
a warning and returned when nothing came: the cycle printed ``SUCCESS`` while nothing was written.

Now the run fails only when both feeds could not be read: a failed request of the second feed propagates after the retries, and
two feeds without entries end the run with a ``RuntimeError``. An announcements feed that fails or comes back empty still costs
only that feed: the all-topics feed is saved, as before.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import feedparser
import pytest
import requests
import tenacity

from src.etl.news import news_get_unraid_forums as etl
from src.services.content_search import ContentSearchIndex
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock, utc_clock

REFUSED = requests.ConnectionError("the Unraid feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Unraid Forum</title><link>https://example.test</link><description>Forum topics</description></channel></rss>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Unraid Forum</title><link>https://example.test</link><description>Forum topics</description>
<item>
    <title>Unraid 7 released</title>
    <link>https://example.test/unraid-7-released</link>
    <guid isPermaLink="false">https://example.test/unraid-7-released</guid>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>Release notes of the new version on &lt;b&gt;the blog&lt;/b&gt;.</description>
    <dc:creator>Admin</dc:creator>
</item>
</channel></rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'
# The two ways the announcements feed is not read, each of which sends the ETL to the all-topics feed.
UNREACHABLE_OR_EMPTY = [pytest.param(REFUSED, id="unreachable"), pytest.param(EMPTY_FEED, id="empty")]


class _Response:
    """What ``requests.get`` answers: the bytes of one feed."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The retries of the fetch do not wait: the shared policy pauses about 1, 2 and 4 s between attempts."""
    monkeypatch.setattr(etl.fetch_unraid_forums.retry, "wait", tenacity.wait_none())


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _answer(monkeypatch: pytest.MonkeyPatch, announcements: bytes | Exception, all_topics: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer each feed as given (the bytes of a feed, or the error to raise); return the URLs asked, in order."""
    by_url = {etl.NEWS_FEED_URL: announcements, etl.ALL_TOPICS_FEED_URL: all_topics}
    calls: list[str] = []

    def fake_get(url: str, **kwargs: object) -> _Response:
        calls.append(url)
        answer = by_url[url]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


def _previous(root: Path) -> Path:
    """The file of the last good run, as production has it before a failed one."""
    path = root / "data" / "news" / "unraid_forums_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _saved(root: Path) -> list[dict[str, object]]:
    return json.loads((root / "data" / "news" / "unraid_forums_latest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("announcements", UNREACHABLE_OR_EMPTY)
def test_a_failed_request_of_the_last_feed_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, announcements: bytes | Exception) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, announcements, REFUSED)

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert calls == [etl.NEWS_FEED_URL, etl.ALL_TOPICS_FEED_URL] * 4  # @with_retry: both feeds asked on each of the four attempts
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["unraid_forums_latest.json"]  # no timestamped copy of a failure


def test_the_error_lines_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _previous(root)
    _answer(monkeypatch, requests.ConnectionError(MARK), requests.ConnectionError(MARK))
    caplog.set_level(logging.WARNING, logger="UnraidForumsETL")

    with pytest.raises(requests.ConnectionError):
        etl.main()

    lines = [record.getMessage() for record in caplog.records if record.name == "UnraidForumsETL"]
    assert lines == ["Could not fetch the Unraid announcements feed: ConnectionError", "Announcements feed empty or unreachable — falling back to the all-topics feed.", "Could not fetch the Unraid all-topics feed either: ConnectionError"] * 4 + ["Unraid forums ETL failed: ConnectionError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in line for line in lines)


@pytest.mark.parametrize("announcements", UNREACHABLE_OR_EMPTY)
def test_two_feeds_without_entries_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, announcements: bytes | Exception) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, announcements, EMPTY_FEED)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == [etl.NEWS_FEED_URL, etl.ALL_TOPICS_FEED_URL]  # both requests succeeded: nothing to retry
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["unraid_forums_latest.json"]


@pytest.mark.parametrize("announcements", UNREACHABLE_OR_EMPTY)
def test_an_announcements_feed_that_is_not_read_still_saves_the_fallback(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, announcements: bytes | Exception) -> None:
    calls = _answer(monkeypatch, announcements, ONE_ENTRY_FEED)

    etl.main()

    assert calls == [etl.NEWS_FEED_URL, etl.ALL_TOPICS_FEED_URL]  # the fallback, asked once: nothing propagated, nothing to retry
    assert [(entry["title"], entry["feed"]) for entry in _saved(root)] == [("Unraid 7 released", "all_topics")]
    lines = [record.getMessage() for record in caplog.records if record.name == "UnraidForumsETL"]
    assert "Announcements feed empty or unreachable — falling back to the all-topics feed." in lines
    errors = [line for line in lines if line.startswith("Could not fetch the Unraid announcements feed: ")]
    assert len(errors) == (1 if isinstance(announcements, Exception) else 0)  # a failed request is logged as before; an empty feed is not an error


def test_the_announcements_feed_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    calls = _answer(monkeypatch, ONE_ENTRY_FEED, REFUSED)  # the all-topics feed refuses, but it is never asked

    etl.main()

    assert calls == [etl.NEWS_FEED_URL]  # a feed with entries: the fallback is not read
    (entry,) = _saved(root)
    assert (entry["title"], entry["link"], entry["source"], entry["feed"]) == ("Unraid 7 released", "https://example.test/unraid-7-released", "unraid_forums", "announcements")
    assert entry["published"] == "2026-12-05T10:00:00+00:00" and entry["summary"] == "Release notes of the new version on the blog."
    dated = list((root / "data" / "news").glob("unraid_forums_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == _saved(root)


# --- The zone of a date that names UTC (T-390) ---

# How the feed dates ten o'clock in UTC by the name of the zone. ``strptime`` read ``GMT`` through ``%Z``, which drops the zone, and did not know ``UT``.
TEN_UTC = [pytest.param("Sat, 05 Dec 2026 10:00:00 GMT", id="GMT"), pytest.param("Sat, 05 Dec 2026 10:00:00 UT", id="UT")]
CLOCKS = [pytest.param(madrid_clock, id="madrid"), pytest.param(utc_clock, id="utc")]  # the zone of the machine: the container's, and the runner of CI's
THE_DAY_AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _dated_feed(dated_ten: str) -> bytes:
    """The feed with two entries: one dated half past nine by its offset, and one dated ten as ``dated_ten`` writes the zone."""
    items = ""
    for title, slug, pubdate in (("Dated half past nine", "half-past-nine", "Sat, 05 Dec 2026 09:30:00 +0000"), ("Dated ten", "ten", dated_ten)):
        items += f'<item><title>{title}</title><link>https://example.test/{slug}</link><guid isPermaLink="false">https://example.test/{slug}</guid><pubDate>{pubdate}</pubDate></item>'
    head, _, rest = ONE_ENTRY_FEED.partition(b"<item>")
    _, _, tail = rest.partition(b"</item>")
    return head + items.encode("ascii") + tail


@pytest.mark.parametrize("clock", CLOCKS)
@pytest.mark.parametrize("dated_ten", TEN_UTC)
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, clock: Callable[[datetime], type[datetime]], dated_ten: str) -> None:
    """An entry the feed dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and in a search (T-390).

    ``GMT`` gave a stamp without its zone, and ``UT`` stayed as the feed wrote it. The search service takes a stamp without a zone as UTC (T-390), and cannot
    read the other one at all: that entry ranked last.
    """
    _answer(monkeypatch, _dated_feed(dated_ten), REFUSED)  # the announcements feed has entries: the all-topics feed is never asked
    monkeypatch.setattr(etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the run

    etl.main()

    saved = _saved(root)
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the search service
    assert [result["title"] for result in ContentSearchIndex(data_dir=root / "data").search("dated")] == ["Dated ten", "Dated half past nine"]
    assert [(entry["title"], entry["published"]) for entry in saved] == [("Dated half past nine", "2026-12-05T09:30:00+00:00"), ("Dated ten", "2026-12-05T10:00:00+00:00")]


# --- A feed is named by its name, never by its address (T-446) ---

MADE_UP = {"announcements": "https://example.invalid/forum/7-announcements.xml", "all-topics": "https://example.invalid/rss/1-all-unraid-topics.xml"}  # made up: the two feeds are put under them below; no site answers them
TRUNCATED = ONE_ENTRY_FEED.partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it
FALLBACK = "Announcements feed empty or unreachable — falling back to the all-topics feed."
THE_FALLBACK_SAVED = [("Unraid 7 released", "all_topics")]  # what the run saves when the announcements feed gives nothing and the all-topics feed answers


def _warnings_of_a_run_where_a_feed_did_not_parse(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, feed: str, body: bytes, lost: Exception | None) -> tuple[list[tuple[str, str]], list[str]]:
    """Both feeds under made-up addresses: ``feed`` answers ``body``, and the other one what lets the run go on.

    ``lost`` stands in for the error of the parser when it is given. Run the fetch; return what it saved and what the logger of the module wrote at WARNING.
    """
    monkeypatch.setattr(etl, "NEWS_FEED_URL", MADE_UP["announcements"])
    monkeypatch.setattr(etl, "ALL_TOPICS_FEED_URL", MADE_UP["all-topics"])
    other = EMPTY_FEED if feed == "all-topics" else ONE_ENTRY_FEED
    announcements, all_topics = (body, other) if feed == "announcements" else (other, body)
    calls = _answer(monkeypatch, announcements, all_topics)
    real_parse = feedparser.parse

    def parse(document: bytes) -> Any:
        if lost is not None and document == body:
            return SimpleNamespace(bozo=1, bozo_exception=lost, entries=[])
        return real_parse(document)

    monkeypatch.setattr(etl.feedparser, "parse", parse)
    caplog.set_level(logging.WARNING, logger="UnraidForumsETL")

    entries = etl.fetch_unraid_forums()
    assert calls == [MADE_UP["announcements"], MADE_UP["all-topics"]]  # each feed once, under its made-up address
    return [(entry["title"], entry["feed"]) for entry in entries], [record.getMessage() for record in caplog.records if record.name == "UnraidForumsETL" and record.levelno == logging.WARNING]


@pytest.mark.parametrize("feed", list(MADE_UP))
def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_and_the_class_of_an_error_whose_message_quotes_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, feed: str) -> None:
    """T-446: the line interpolated the address of the feed and the exception of the parser as text. It names the feed as the lines of a failed request do,
    and says the error the way T-410 says a local one: its class, and its message only when it quotes no address."""
    saved, lines = _warnings_of_a_run_where_a_feed_did_not_parse(monkeypatch, caplog, feed, b"<rss", ValueError(f"could not parse {MADE_UP[feed]}"))

    assert [line for line in lines if line.startswith("Feed parse warning")] == [f"Feed parse warning for the Unraid {feed} feed: ValueError"]
    assert FALLBACK in lines and saved == (THE_FALLBACK_SAVED if feed == "announcements" else [])  # the run goes on to the other feed, as before
    assert "example.invalid" not in caplog.text


@pytest.mark.parametrize("feed", list(MADE_UP))
def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, feed: str) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    saved, lines = _warnings_of_a_run_where_a_feed_did_not_parse(monkeypatch, caplog, feed, TRUNCATED, None)

    (line, *_) = [line for line in lines if line.startswith("Feed parse warning")]
    assert line.startswith(f"Feed parse warning for the Unraid {feed} feed: SAXParseException: ")
    assert saved == (THE_FALLBACK_SAVED if feed == "announcements" else [])
    assert "example.invalid" not in caplog.text
