"""Lemmy: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed community still saves the other.

Two community feeds are merged into one file. A failed community was logged and skipped, as it still is; but when every community
had failed or come back empty, ``main()`` logged a warning and returned: the cycle printed ``SUCCESS`` while nothing was written,
and nothing said the source was dead until its file was a day old.

Now the run fails only when no community could be read: with nothing to save it ends with a ``RuntimeError``. One failed
community is still only logged, and the other is saved, as before.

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

from src.etl.news import news_get_lemmy as etl
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock, utc_clock

REFUSED = requests.ConnectionError("the Lemmy feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A community</title><link>https://example.test</link><description>Posts of the community</description></channel></rss>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A community</title><link>https://example.test</link><description>Posts of the community</description>
<item>
    <title>A post of COMMUNITY</title>
    <link>https://example.test/COMMUNITY/1</link>
    <guid>https://example.test/COMMUNITY/1</guid>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>A self-hosted wiki to try this week.</description>
</item>
</channel></rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'


class _Response:
    """What ``requests.get`` answers: the bytes of one feed."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The retries of the fetch do not wait: the shared policy pauses about 1, 2 and 4 s between attempts."""
    monkeypatch.setattr(etl.fetch_lemmy.retry, "wait", tenacity.wait_none())


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _answer(monkeypatch: pytest.MonkeyPatch, **answers: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer each community as given by its name (the bytes of a feed, or the error to raise); return the URLs asked, in order."""
    by_url = {etl.FEEDS[community]: answer for community, answer in answers.items()}
    calls: list[str] = []

    def fake_get(url: str, **kwargs: object) -> _Response:
        calls.append(url)
        answer = by_url[url]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


def _one_entry(community: str) -> bytes:
    return ONE_ENTRY_FEED.replace(b"COMMUNITY", community.encode("ascii"))


def _previous(root: Path) -> Path:
    """The file of the last good run, as production has it before a failed one."""
    path = root / "data" / "news" / "lemmy_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _saved(root: Path) -> list[dict[str, object]]:
    return json.loads((root / "data" / "news" / "lemmy_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_of_every_community_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, requests.ConnectionError(MARK)))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())  # each community once: the failures are logged inside the fetch, so nothing propagates to retry
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == [f"Could not fetch the Lemmy {community} feed: ConnectionError" for community in etl.FEEDS] + ["Lemmy ETL failed: RuntimeError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == etl.logger.name)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["lemmy_latest.json"]  # no timestamped copy of a failure


def test_feeds_without_entries_in_every_community_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, EMPTY_FEED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["lemmy_latest.json"]


def test_one_failed_community_costs_only_that_community(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    failed, *others = etl.FEEDS
    calls = _answer(monkeypatch, **{community: _one_entry(community) for community in others}, **{failed: requests.ConnectionError(MARK)})

    etl.main()

    assert calls == list(etl.FEEDS.values())  # the failed community is asked once: the error is logged, not propagated
    assert [(entry["community"], entry["title"]) for entry in _saved(root)] == [(community, f"A post of {community}") for community in others]
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert f"Could not fetch the Lemmy {failed} feed: ConnectionError" in lines  # the type of the error, never its message (T-397); the other community is saved, as before


def test_a_feed_with_one_entry_in_every_community_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    calls = _answer(monkeypatch, **{community: _one_entry(community) for community in etl.FEEDS})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    saved = _saved(root)
    assert [(entry["community"], entry["link"], entry["source"]) for entry in saved] == [(community, f"https://example.test/{community}/1", "lemmy") for community in etl.FEEDS]
    assert [entry["summary"] for entry in saved] == ["A self-hosted wiki to try this week."] * len(etl.FEEDS)
    assert {entry["published"] for entry in saved} == {"2026-12-05T10:00:00+00:00"}
    dated = list((root / "data" / "news").glob("lemmy_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved


# --- The zone of a date that names UTC (T-390) ---

# How a community dates ten o'clock in UTC by the name of the zone. ``strptime`` read ``GMT`` through ``%Z``, which drops the zone, and did not know ``UT``.
TEN_UTC = [pytest.param("Sat, 05 Dec 2026 10:00:00 GMT", id="GMT"), pytest.param("Sat, 05 Dec 2026 10:00:00 UT", id="UT")]
CLOCKS = [pytest.param(madrid_clock, id="madrid"), pytest.param(utc_clock, id="utc")]  # the zone of the machine: the container's, and the runner of CI's
THE_DAY_AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _dated_feed(community: str, dated_ten: str) -> bytes:
    """The feed of ``community`` with two posts: one dated half past nine by its offset, and one dated ten as ``dated_ten`` writes the zone."""
    items = ""
    for title, number, pubdate in (("Dated half past nine", 1, "Sat, 05 Dec 2026 09:30:00 +0000"), ("Dated ten", 2, dated_ten)):
        items += f"<item><title>{title}</title><link>https://example.test/{community}/{number}</link><guid>https://example.test/{community}/{number}</guid><pubDate>{pubdate}</pubDate></item>"
    head, _, rest = _one_entry(community).partition(b"<item>")
    _, _, tail = rest.partition(b"</item>")
    return head + items.encode("ascii") + tail


@pytest.mark.parametrize("clock", CLOCKS)
@pytest.mark.parametrize("dated_ten", TEN_UTC)
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, clock: Callable[[datetime], type[datetime]], dated_ten: str) -> None:
    """A post the feed dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and for a reader (T-390).

    ``GMT`` gave a stamp without its zone, and ``UT`` stayed as the feed wrote it. The API and the radar tab read a stamp without a zone as UTC (T-390), and
    cannot read the other one at all: that post sorted last. The file keeps the order of the module, which is the one of the dates feedparser read itself.
    """
    community, *others = etl.FEEDS
    _answer(monkeypatch, **{community: _dated_feed(community, dated_ten)}, **dict.fromkeys(others, EMPTY_FEED))
    monkeypatch.setattr(etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the run

    etl.main()

    saved = _saved(root)
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the reader
    assert [entry["title"] for entry in sorted(saved, key=lambda entry: datetime_utils.sortable_date(entry["published"]), reverse=True)] == ["Dated ten", "Dated half past nine"]
    assert [(entry["title"], entry["published"]) for entry in saved] == [("Dated ten", "2026-12-05T10:00:00+00:00"), ("Dated half past nine", "2026-12-05T09:30:00+00:00")]


# --- A feed is named by its community, never by its address (T-446) ---

MADE_UP = "https://example.invalid/feeds/{community}.xml"  # made up: the two feeds are put under it below; no site answers it
TRUNCATED = ONE_ENTRY_FEED.partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _warnings_of_a_feed_that_did_not_parse(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, body: bytes, lost: Exception | None) -> str:
    """Both feeds under made-up addresses, the first one answering ``body``; ``lost`` stands in for the error of the parser when it is given.

    Return what the logger of the module wrote at WARNING.
    """
    community, *others = etl.FEEDS
    for name in etl.FEEDS:
        monkeypatch.setitem(etl.FEEDS, name, MADE_UP.format(community=name))
    _answer(monkeypatch, **{name: _one_entry(name) for name in others}, **{community: body})
    real_parse = feedparser.parse

    def parse(document: bytes) -> Any:
        if lost is not None and document == body:
            return SimpleNamespace(bozo=1, bozo_exception=lost, entries=[])
        return real_parse(document)

    monkeypatch.setattr(etl.feedparser, "parse", parse)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert [(entry["community"], entry["title"]) for entry in etl.fetch_lemmy()] == [(name, f"A post of {name}") for name in others]  # the other community is read, as before
    return "\n".join(record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.WARNING)


def test_the_line_of_a_feed_that_did_not_parse_names_the_community_and_the_class_of_an_error_whose_message_quotes_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-446: the line interpolated the address of the feed and the exception of the parser as text. It names the community, as the lines beside it do, and
    says the error the way T-410 says a local one: its class, and its message only when it quotes no address."""
    community, *_ = etl.FEEDS
    address = MADE_UP.format(community=community)

    written = _warnings_of_a_feed_that_did_not_parse(monkeypatch, caplog, b"<rss", ValueError(f"could not parse {address}"))

    assert written == f"Feed parse warning for the Lemmy {community} feed: ValueError"
    assert "example.invalid" not in caplog.text


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    community, *_ = etl.FEEDS

    written = _warnings_of_a_feed_that_did_not_parse(monkeypatch, caplog, TRUNCATED, None)

    assert written.startswith(f"Feed parse warning for the Lemmy {community} feed: SAXParseException: ")
    assert "example.invalid" not in caplog.text
