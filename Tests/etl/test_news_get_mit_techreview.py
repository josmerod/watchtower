"""MIT Technology Review ETL: a run that reads nothing fails instead of ending with exit code 0.

A request that failed was logged and replaced by an empty list, and a feed without entries ended the run with exit code 0, so the cycle said ``SUCCESS`` while the previous file grew old. Both end the run with an error now, and the previous file is kept.

No test touches the network: ``requests.get`` is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import pytest
import requests
import tenacity

from src.etl.news import news_get_mit_techreview as etl
from src.services import content_search
from src.services.content_search import ContentSearchIndex
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock
from src.constants.etl import WATCHTOWER_USER_AGENT

FOLDER = Path("data") / "news"
LATEST = "mit_techreview_latest.json"
PREVIOUS = b'[{"title": "the article of yesterday"}]\r\n'
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def _dated(title: str, pubdate: str) -> str:
    """One entry with the ``pubDate`` given."""
    return f"<item><title>{title}</title><link>https://example.com/{title.replace(' ', '-')}</link><guid>https://example.com/{title.replace(' ', '-')}</guid><pubDate>{pubdate}</pubDate></item>"


def _feed(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``; no item gives a feed without entries."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>A feed for the tests</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(items)}</channel></rss>"
    ).encode()


ONE_ITEM = "<item><title>One entry</title><link>https://example.com/one</link><guid>https://example.com/one</guid><pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate><dc:creator>Ada Lovelace</dc:creator><category>AI</category><description>A summary</description></item>"


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, body: bytes) -> None:
        self.content = body

    def raise_for_status(self) -> None:
        return None


def _serve(monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer with ``answer``; returns the addresses asked."""
    calls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        calls.append(url)
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


@pytest.fixture(autouse=True)
def isolated_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path the script resolves lands under tmp_path, so nothing is read or written under the checkout."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _previous(root: Path) -> Path:
    """The file of the last run that read something."""
    path = root / FOLDER / LATEST
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, requests.ConnectionError(MARK))
    monkeypatch.setattr(etl.fetch_mit_techreview.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here

    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(requests.ConnectionError):
        etl.main()

    assert len(calls) == 4  # 1 request + 3 retries, from src/utils/retry.py
    records = [record for record in caplog.records if record.name == etl.logger.name]  # the lines of the retry policy are src/utils/retry.py's
    assert [record.getMessage() for record in records] == ["Could not fetch the MIT Tech Review feed: ConnectionError"] * 4 + ["MIT Tech Review ETL failed: ConnectionError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in record.getMessage() for record in records)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]  # no dated copy of a failure


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, _feed())

    with pytest.raises(RuntimeError, match="MIT Tech Review ETL read nothing"):
        etl.main()

    assert len(calls) == 1  # the feed answered: nothing to retry
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _serve(monkeypatch, _feed(ONE_ITEM))

    etl.main()

    folder = tmp_path / FOLDER
    (entry,) = json.loads((folder / LATEST).read_text(encoding="utf-8"))
    assert {key: value for key, value in entry.items() if key != "fetched_at"} == {
        "source": "mit_techreview",
        "source_category": "emerging_tech",
        "title": "One entry",
        "link": "https://example.com/one",
        "published": "2026-12-05T10:00:00+00:00",
        "summary": "A summary",
        "author": "Ada Lovelace",
        "categories": ["AI"],
        "guid": "https://example.com/one",
        "platform": "technologyreview",
        "content_type": "news_article",
        "language": "en",
        "region": "global",
    }
    dated = [path for path in folder.iterdir() if path.name != LATEST]
    assert len(dated) == 1 and dated[0].name.startswith("mit_techreview_2") and json.loads(dated[0].read_text(encoding="utf-8")) == [entry]  # the dated copy of the run


SHAPES = [  # (the pubDate on the wire, the "published" it gives)
    ("Sat, 05 Dec 2026 10:00:00 +0000", "2026-12-05T10:00:00+00:00"),  # a numeric offset: kept
    ("Sat, 05 Dec 2026 10:00:00 GMT", "2026-12-05T10:00:00+00:00"),  # a named zone: kept, as the offset it names
    ("Sat, 05 Dec 2026 10:00:00 UT", "2026-12-05T10:00:00+00:00"),  # a zone strptime does not know: UTC all the same
    ("2026-12-05T10:00:00Z", "2026-12-05T10:00:00+00:00"),  # ISO 8601
    ("Sat, 05 Dec 2026 10:00:00 XX", "Sat, 05 Dec 2026 10:00:00 XX"),  # a zone nobody reads: the raw value
]


def test_the_date_shapes_give_their_stamps_with_their_zone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The five shapes of ``pubDate`` and the ``published`` each gives (T-381, T-390).

    A date with a numeric offset keeps it. A date that names UTC (``GMT``, ``UT``) leaves with the ``+00:00`` it means:
    ``strptime`` read ``GMT`` through ``%Z``, which drops the zone, and did not know ``UT``, which stayed raw. Every
    reader takes a stamp without a zone as UTC, so no entry moved: only the text says the zone now.
    """
    _serve(monkeypatch, _feed(*[f"<item><title>Entry {index}</title><link>https://example.com/{index}</link><guid>https://example.com/{index}</guid><pubDate>{pubdate}</pubDate></item>" for index, (pubdate, _) in enumerate(SHAPES)]))

    etl.main()

    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert {entry["title"]: entry["published"] for entry in saved} == {f"Entry {index}": stamp for index, (_, stamp) in enumerate(SHAPES)}


TEN_GMT, HALF_PAST_NINE = "Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 09:30:00 +0000"


def test_an_entry_dated_gmt_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """An entry the feed dated ``GMT`` at ten is newer than one dated with an offset at half past nine, in its stamp and in a search (T-390).

    The search service used to read the stamp of the first one, ``10:00:00`` without a zone, as the local time of the
    process: in the container it was the entry of nine, and ranked after the other.
    """
    _serve(monkeypatch, _feed(_dated("Dated half past nine", HALF_PAST_NINE), _dated("Dated ten", TEN_GMT)))

    etl.main()

    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert [(entry["title"], entry["published"]) for entry in saved] == [("Dated half past nine", "2026-12-05T09:30:00+00:00"), ("Dated ten", "2026-12-05T10:00:00+00:00")]

    monkeypatch.setattr(datetime_utils, "datetime", madrid_clock(datetime(2026, 12, 6, 12, 0, tzinfo=UTC)))
    results = ContentSearchIndex(data_dir=tmp_path / "data").search("dated")

    assert [result["title"] for result in results] == ["Dated ten", "Dated half past nine"]


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """T-396: the feed is asked under the name of Watchtower, the descriptive agent of T-336, as the readers of the family."""
    _serve(monkeypatch, _feed(ONE_ITEM))
    served = etl.requests.get
    seen: list[object] = []

    def spy(url: str, **kwargs: Any) -> _Response:
        seen.append(kwargs["headers"])
        return served(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", spy)

    etl.main()

    assert seen == [{"User-Agent": WATCHTOWER_USER_AGENT}]


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The line named no feed, and the run ends as it ended.
MADE_UP = "https://example.invalid/feeds/mit-technology-review/feed.xml"  # made up: the address the error of the parser quotes below; no site answers it
TRUNCATED = _feed(ONE_ITEM).partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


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


def test_the_line_of_a_feed_that_did_not_parse_says_the_class_of_an_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """T-465: the line interpolated the exception of the parser as text. It says the error the way T-410 says one: its class, and its message
    only when it quotes no address. The entry is returned, as before."""
    _serve(monkeypatch, _feed(ONE_ITEM))
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert [entry["title"] for entry in etl.fetch_mit_techreview()] == ["One entry"]  # the entry is returned, as before

    assert _lines(caplog) == ["Feed parse warning: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    _serve(monkeypatch, TRUNCATED)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.fetch_mit_techreview() == []  # no entry in it, as before

    (line, *others) = _lines(caplog)
    assert not others and line.startswith("Feed parse warning: SAXParseException: ")
    assert "example.invalid" not in caplog.text
