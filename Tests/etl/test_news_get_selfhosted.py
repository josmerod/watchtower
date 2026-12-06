"""Self-Hosted News ETL: a run that could read no feed fails instead of ending with exit code 0.

A feed that could not be read was logged and replaced by nothing, and a run that read nothing at all ended with exit code 0, so the cycle said ``SUCCESS`` while the previous file grew old. Two feeds go into one file: one feed that cannot be read costs that feed alone, and only a run that reads nothing at all is a failed one.

No test touches the network: ``requests.get`` is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_selfhosted as etl
from src.services import content_search
from src.services.content_search import ContentSearchIndex
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock
from src.constants.etl import WATCHTOWER_USER_AGENT

SELFHST, LINUXSERVER = (feed["url"] for feed in etl.RSS_FEEDS)
FOLDER = Path("data") / "selfhosted"
LATEST = "selfhosted_latest.json"
PREVIOUS = b'[{"title": "the post of yesterday"}]\r\n'
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``; an empty string gives a feed without entries."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A feed for the tests</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(items)}</channel></rss>"
    ).encode()


def _item(title: str, second: int) -> str:
    """One entry, published at 10:00:0``second`` UTC so two feeds can be told apart by their date."""
    return f"<item><title>{title}</title><link>https://example.com/{second}</link><guid>https://example.com/{second}</guid><pubDate>Sat, 05 Dec 2026 10:00:0{second} +0000</pubDate><description>A summary</description></item>"


def _dated(title: str, pubdate: str) -> str:
    """One entry with the ``pubDate`` given."""
    return f"<item><title>{title}</title><link>https://example.com/{title.replace(' ', '-')}</link><guid>https://example.com/{title.replace(' ', '-')}</guid><pubDate>{pubdate}</pubDate></item>"


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, body: bytes) -> None:
        self.content = body

    def raise_for_status(self) -> None:
        return None


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, bytes | Exception]) -> list[str]:
    """Make ``requests.get`` answer each feed address with ``answers[address]``; returns the addresses asked, in order."""
    calls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        calls.append(url)
        answer = answers[url]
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


@pytest.fixture
def no_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting; returns the seconds asked."""
    pauses: list[float] = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    return pauses


def _previous(root: Path) -> Path:
    """The file of the last run that read something."""
    path = root / FOLDER / LATEST
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def test_a_failed_request_of_every_feed_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, {url: requests.ConnectionError(MARK) for url in (SELFHST, LINUXSERVER)})

    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(RuntimeError, match="Self-Hosted ETL read nothing"):
        etl.main()

    assert calls.count(SELFHST) == 4 and calls.count(LINUXSERVER) == 4  # 1 request + 3 retries per feed, from src/utils/retry.py
    assert len(no_waits) == 6
    records = [record for record in caplog.records if record.name == etl.logger.name]  # the lines of the retry policy are src/utils/retry.py's
    assert [record.getMessage() for record in records] == [f"Could not fetch {feed['platform']} feed: ConnectionError" for feed in etl.RSS_FEEDS for _ in range(4)] + ["Selfh.st ETL failed: RuntimeError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in record.getMessage() for record in records)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]  # no dated copy of a failure


def test_feeds_without_entries_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, {url: _rss() for url in (SELFHST, LINUXSERVER)})

    with pytest.raises(RuntimeError, match="Self-Hosted ETL read nothing"):
        etl.main()

    assert calls == [SELFHST, LINUXSERVER]  # the feeds answered: nothing to retry
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]


def test_one_feed_that_cannot_be_read_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    """The other feed is saved and the run ends well: only a run that reads nothing at all is a failed one."""
    calls = _serve(monkeypatch, {SELFHST: requests.ConnectionError("Name or service not known"), LINUXSERVER: _rss(_item("A LinuxServer image", 1))})

    etl.main()

    assert calls.count(SELFHST) == 4 and calls.count(LINUXSERVER) == 1
    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert [entry["title"] for entry in saved] == ["A LinuxServer image"]


def test_the_feeds_are_merged_newest_first_and_saved_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _serve(monkeypatch, {SELFHST: _rss(_item("A self-hosted app", 0)), LINUXSERVER: _rss(_item("A LinuxServer image", 1))})

    etl.main()

    folder = tmp_path / FOLDER
    saved = json.loads((folder / LATEST).read_text(encoding="utf-8"))
    assert [(entry["title"], entry["link"]) for entry in saved] == [("A LinuxServer image", "https://example.com/1"), ("A self-hosted app", "https://example.com/0")]
    (entry,) = [entry for entry in saved if entry["source"] == "selfhosted"]
    assert {key: value for key, value in entry.items() if key != "fetched_at"} == {
        "source": "selfhosted",
        "source_category": "self_hosting",
        "title": "A self-hosted app",
        "link": "https://example.com/0",
        "published": "2026-12-05T10:00:00+00:00",
        "summary": "A summary",
        "author": "",
        "categories": [],
        "guid": "https://example.com/0",
        "platform": "selfh.st",
        "content_type": "news_article",
        "language": "en",
        "region": "global",
    }
    dated = [path for path in folder.iterdir() if path.name != LATEST]
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved  # the dated copy of the run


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
    items = "".join(f"<item><title>Entry {index}</title><link>https://example.com/{index}</link><guid>https://example.com/{index}</guid><pubDate>{pubdate}</pubDate></item>" for index, (pubdate, _) in enumerate(SHAPES))
    _serve(monkeypatch, {SELFHST: _rss(items), LINUXSERVER: _rss()})

    etl.main()

    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert {entry["title"]: entry["published"] for entry in saved} == {f"Entry {index}": stamp for index, (_, stamp) in enumerate(SHAPES)}


TEN_GMT, HALF_PAST_NINE = "Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 09:30:00 +0000"


def test_an_entry_dated_gmt_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """An entry the feed dated ``GMT`` at ten is newer than one dated with an offset at half past nine, in the file and in a search (T-390).

    The search service used to read the stamp of the first one, ``10:00:00`` without a zone, as the local time of the
    process: in the container it was the entry of nine, and ranked after the other.
    """
    _serve(monkeypatch, {SELFHST: _rss(_dated("Dated ten", TEN_GMT)), LINUXSERVER: _rss(_dated("Dated half past nine", HALF_PAST_NINE))})

    etl.main()

    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert [entry["title"] for entry in saved] == ["Dated ten", "Dated half past nine"]  # newest first in the file

    monkeypatch.setattr(datetime_utils, "datetime", madrid_clock(datetime(2026, 12, 6, 12, 0, tzinfo=UTC)))
    results = ContentSearchIndex(data_dir=tmp_path / "data").search("dated")

    assert [result["title"] for result in results] == ["Dated ten", "Dated half past nine"]


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """T-396: both feeds are asked under the name of Watchtower, the descriptive agent of T-336, as the readers of the family."""
    _serve(monkeypatch, {url: _rss(_item("An image", 1)) for url in (SELFHST, LINUXSERVER)})
    served = etl.requests.get
    seen: list[object] = []

    def spy(url: str, **kwargs: Any) -> _Response:
        seen.append(kwargs["headers"])
        return served(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", spy)

    etl.main()

    assert seen == [{"User-Agent": WATCHTOWER_USER_AGENT}] * 2
