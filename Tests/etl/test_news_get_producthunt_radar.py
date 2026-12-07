"""Product Hunt radar: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule).

Until then ``fetch_producthunt`` caught the network error and returned an empty list, so the retries of its ``@with_retry`` never
happened, and ``main()`` logged a warning and returned when nothing came: the cycle printed ``SUCCESS`` while nothing was
written, and nothing said the feed was dead until its file was a day old. Now a failed request propagates, after its three
retries, and a feed without entries ends the run with a ``RuntimeError``; in both cases nothing is written.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import feedparser
import pytest
import requests
import tenacity

from src.etl.news import news_get_producthunt_radar as etl
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock, utc_clock

REFUSED = requests.ConnectionError("the Product Hunt feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Product Hunt</title><link rel="alternate" type="text/html" href="https://example.test"/><updated>2026-12-05T10:00:00Z</updated><id>tag:example.test,2026:feed</id></feed>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Product Hunt</title><link rel="alternate" type="text/html" href="https://example.test"/><updated>2026-12-05T10:00:00Z</updated><id>tag:example.test,2026:feed</id>
<entry>
    <title>A launch</title>
    <link rel="alternate" href="https://example.test/posts/a-launch"/>
    <id>tag:example.test,2026:post/1</id>
    <published>2026-12-05T10:00:00Z</published>
    <updated>2026-12-05T10:00:00Z</updated>
    <author><name>Ada Lovelace</name></author>
    <summary>A tool to try. &lt;a href="https://example.test/posts/a-launch"&gt;Check it out&lt;/a&gt;</summary>
</entry>
</feed>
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
    monkeypatch.setattr(etl.fetch_producthunt.retry, "wait", tenacity.wait_none())


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _answer(monkeypatch: pytest.MonkeyPatch, *answers: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer ``answers`` in order, the last one repeating; return the URLs asked, in order."""
    calls: list[str] = []

    def fake_get(url: str, **kwargs: object) -> _Response:
        calls.append(url)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


def _previous(root: Path) -> Path:
    """The file of the last good run, as production has it before a failed one."""
    path = root / "data" / "news" / "producthunt_radar_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, REFUSED)

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert calls == [etl.ATOM_FEED] * 4  # @with_retry: the first attempt and three retries, real now that the error propagates
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["producthunt_radar_latest.json"]  # no timestamped copy of a failure


def test_the_error_lines_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _answer(monkeypatch, requests.ConnectionError(MARK))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(requests.ConnectionError):
        etl.main()

    records = [record for record in caplog.records if record.name == etl.logger.name]  # the lines of the retry policy are src/utils/retry.py's
    assert [record.getMessage() for record in records if record.levelname == "ERROR"] == ["Could not fetch the Product Hunt feed: ConnectionError"] * 4 + ["Product Hunt radar ETL failed: ConnectionError"]
    assert not any(MARK in record.getMessage() for record in records)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, EMPTY_FEED)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == [etl.ATOM_FEED]  # the request succeeded: nothing to retry
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["producthunt_radar_latest.json"]


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    _answer(monkeypatch, ONE_ENTRY_FEED)

    etl.main()

    saved = json.loads((root / "data" / "news" / "producthunt_radar_latest.json").read_text(encoding="utf-8"))
    (entry,) = saved
    assert (entry["title"], entry["link"], entry["source"], entry["published"]) == (
        "A launch",
        "https://example.test/posts/a-launch",
        "producthunt",
        "2026-12-05T10:00:00+00:00",
    )
    assert entry["summary"] == "A tool to try." and entry["author"] == "Ada Lovelace"  # the promo link of the summary is dropped
    assert entry["content_type"] == "product_launch" and entry["platform"] == "product_hunt"
    dated = list((root / "data" / "news").glob("producthunt_radar_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved


# --- The zone of a date that names UTC (T-390) ---

# How an entry dates ten o'clock in UTC by the name of the zone. ``strptime`` read ``GMT`` through ``%Z``, which drops the zone, and did not know ``UT``.
TEN_UTC = [pytest.param("Sat, 05 Dec 2026 10:00:00 GMT", id="GMT"), pytest.param("Sat, 05 Dec 2026 10:00:00 UT", id="UT")]
CLOCKS = [pytest.param(madrid_clock, id="madrid"), pytest.param(utc_clock, id="utc")]  # the zone of the machine: the container's, and the runner of CI's
THE_DAY_AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _dated_feed(dated_ten: str) -> bytes:
    """The feed with two entries: one dated half past nine by its offset, and one dated ten as ``dated_ten`` writes the zone."""
    entries = ""
    for title, slug, published in (("Dated half past nine", "half-past-nine", "Sat, 05 Dec 2026 09:30:00 +0000"), ("Dated ten", "ten", dated_ten)):
        entries += f'<entry><title>{title}</title><link rel="alternate" href="https://example.test/posts/{slug}"/><id>tag:example.test,2026:post/{slug}</id><published>{published}</published></entry>'
    head, _, rest = ONE_ENTRY_FEED.partition(b"<entry>")
    _, _, tail = rest.partition(b"</entry>")
    return head + entries.encode("ascii") + tail


@pytest.mark.parametrize("clock", CLOCKS)
@pytest.mark.parametrize("dated_ten", TEN_UTC)
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, clock: Callable[[datetime], type[datetime]], dated_ten: str) -> None:
    """An entry dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and for a reader (T-390).

    ``GMT`` gave a stamp without its zone, and ``UT`` stayed as the feed wrote it. The API and the radar tab read a stamp without a zone as UTC (T-390), and
    cannot read the other one at all: that entry sorted last.
    """
    _answer(monkeypatch, _dated_feed(dated_ten))
    monkeypatch.setattr(etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the run

    etl.main()

    saved = json.loads((root / "data" / "news" / "producthunt_radar_latest.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the reader
    assert [entry["title"] for entry in sorted(saved, key=lambda entry: datetime_utils.sortable_date(entry["published"]), reverse=True)] == ["Dated ten", "Dated half past nine"]
    assert [(entry["title"], entry["published"]) for entry in saved] == [("Dated half past nine", "2026-12-05T09:30:00+00:00"), ("Dated ten", "2026-12-05T10:00:00+00:00")]


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The line named no feed, and the run ends as it ended.
MADE_UP = "https://example.invalid/feeds/product-hunt/front-page"  # made up: the address the error of the parser quotes below; no site answers it
TRUNCATED = ONE_ENTRY_FEED.partition(b"<entry>")[0]  # a feed that is never closed: the strict parser stops on it


def _parser_that_stops_with(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    """The parser reads the feed for real and hands it back as one it stopped on, with ``lost`` as its error, as feedparser does when its strict
    parser gives up."""
    real_parse = feedparser.parse

    def parse(body: bytes) -> feedparser.FeedParserDict:
        parsed = real_parse(body)
        parsed["bozo"] = 1
        parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the module's logger wrote."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name]


def test_the_line_of_a_feed_that_did_not_parse_says_the_class_of_an_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-465: the line interpolated the exception of the parser as text. It says the error the way T-410 says one: its class, and its message
    only when it quotes no address. The entry is returned, as before."""
    _answer(monkeypatch, ONE_ENTRY_FEED)
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert [entry["title"] for entry in etl.fetch_producthunt()] == ["A launch"]  # the entry is returned, as before

    assert _lines(caplog) == ["Feed parse warning: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    _answer(monkeypatch, TRUNCATED)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.fetch_producthunt() == []  # no entry in it, as before

    (line, *others) = _lines(caplog)
    assert not others and line.startswith("Feed parse warning: SAXParseException: ")
    assert "example.invalid" not in caplog.text
