"""Self-Hosted News ETL: a run that could read no feed fails instead of ending with exit code 0.

A feed that could not be read was logged and replaced by nothing, and a run that read nothing at all ended with exit code 0, so the cycle said ``SUCCESS`` while the previous file grew old. Two feeds go into one file: one feed that cannot be read costs that feed alone, and only a run that reads nothing at all is a failed one.

Since T-413 the file of a run where a feed could not be read, or that answered with no entry, keeps the entries that feed had in the previous file, with their dates as they were, and a warning says so and which of the two it was: until then the run ended well with the entries of that feed gone from the file until it gave entries again.

No test touches the network: ``requests.get`` is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import pytest
import requests

from src.etl.news import news_get_selfhosted as etl
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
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


# ---- T-413: the entries of a feed that gave nothing stay in the file, whether it could not be read or answered with no entry ----

SELFHST_PLATFORM, LINUXSERVER_PLATFORM = (feed["platform"] for feed in etl.RSS_FEEDS)  # how an entry names its feed
KEPT_DAY, READ_DAY, OLDER_KEPT_DAY = "2026-12-05T10:00:00+00:00", "2026-12-04T10:00:00+00:00", "2026-11-01T10:00:00+00:00"


def _entry(platform: str, title: str, published: str) -> dict[str, Any]:
    """An entry as the module writes it (``test_the_feeds_are_merged_newest_first_and_saved_as_before`` pins the whole shape)."""
    link = f"https://example.invalid/{title.replace(' ', '-')}"  # a made-up address: nothing is asked for it
    return {
        "source": next(feed["source"] for feed in etl.RSS_FEEDS if feed["platform"] == platform),
        "source_category": "self_hosting",
        "title": title,
        "link": link,
        "published": published,
        "summary": "A summary",
        "author": "",
        "categories": [],
        "guid": link,
        "fetched_at": "2026-12-05T18:06:00+00:00",  # the time of the run that read it
        "platform": platform,
        "content_type": "news_article",
        "language": "en",
        "region": "global",
    }


# What the run before left: three entries of selfh.st (the newest of the file, an older one, one without a date) and one of LinuxServer.io.
BOTH_FEEDS = [_entry(SELFHST_PLATFORM, "Kept, the newest", KEPT_DAY), _entry(LINUXSERVER_PLATFORM, "An image of the run before", READ_DAY), _entry(SELFHST_PLATFORM, "Kept, older", OLDER_KEPT_DAY), _entry(SELFHST_PLATFORM, "Kept, without a date", "")]
DOWN = requests.ConnectionError("the wire was cut")
EMPTY = _rss()  # a feed that answers with a well-formed document and no entry
GIVES_NOTHING = [(DOWN, "the feed could not be read in this run"), (EMPTY, "the feed gave no entry in this run")]  # the two ways a feed gives nothing, and the words that end its warning


def _write_previous(root: Path, entries: list[dict[str, Any]] | bytes) -> bytes:
    """The ``latest`` file of the run before. Returns its bytes: a run that fails must leave them as they are."""
    path = root / FOLDER / LATEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(entries if isinstance(entries, bytes) else json.dumps(entries, indent=2, ensure_ascii=False).encode("utf-8"))
    return path.read_bytes()


def _saved(root: Path) -> list[dict[str, Any]]:
    return json.loads((root / FOLDER / LATEST).read_text(encoding="utf-8"))


def _lines(caplog: pytest.LogCaptureFixture, level: str, start: str = "") -> list[str]:
    """The lines of the module's logger at ``level`` that begin with ``start``."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == level and record.getMessage().startswith(start)]


def _kept_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return _lines(caplog, "WARNING", "Kept ")


def test_a_feed_that_cannot_be_read_keeps_its_entries_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """T-413, as seen in production on 2026-12-06: selfh.st was down, the run wrote the ten entries of LinuxServer.io alone, ended well, and the
    25 of selfh.st were gone from the file until the feed answered again. They are kept now, as the previous file holds them, among the entries
    that were read; the entries of the feed that answered are replaced by what it answered.

    The order is that of every run: newest first by the date of the entry, an entry without a date last. The dated copy and the latest file are
    the same bytes. One warning names the feed and the count; no warning and no error names an address.
    """
    previous = _write_previous(tmp_path, BOTH_FEEDS)
    _serve(monkeypatch, {SELFHST: DOWN, LINUXSERVER: _rss(_dated("A LinuxServer image", "Fri, 04 Dec 2026 10:00:00 +0000"))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = _saved(tmp_path)
    assert [entry["title"] for entry in saved] == ["Kept, the newest", "A LinuxServer image", "Kept, older", "Kept, without a date"]
    assert [entry for entry in saved if entry["platform"] == SELFHST_PLATFORM] == [entry for entry in BOTH_FEEDS if entry["platform"] == SELFHST_PLATFORM]  # as they were, dates and all
    latest = tmp_path / FOLDER / LATEST
    assert latest.read_bytes() != previous
    (dated,) = [path for path in latest.parent.iterdir() if path.name != LATEST]
    assert dated.read_bytes() == latest.read_bytes()
    assert _kept_lines(caplog) == [f"Kept 3 entries of {SELFHST_PLATFORM} from the previous file: the feed could not be read in this run"]
    assert _lines(caplog, "ERROR") == [f"Could not fetch {SELFHST_PLATFORM} feed: ConnectionError"] * 4  # the line that says the feed failed, as it was
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


@pytest.mark.parametrize(
    ("answers", "asked"),
    [
        ({url: DOWN for url in (SELFHST, LINUXSERVER)}, (4, 4)),  # no feed can be read: a request and three retries each
        ({url: EMPTY for url in (SELFHST, LINUXSERVER)}, (1, 1)),  # no feed gives an entry: an answer, nothing to retry
        ({SELFHST: DOWN, LINUXSERVER: EMPTY}, (4, 1)),  # one of each
    ],
    ids=["no feed can be read", "no feed gives an entry", "one cannot be read, the other answers with nothing"],
)
def test_a_run_where_no_feed_gives_an_entry_fails_and_the_previous_file_stays_however_much_it_could_give(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture, answers: dict[str, Any], asked: tuple[int, int]):
    """A run that reads no entry is a failed one, as before (T-362 / T-363), however the feeds gave nothing: they could not be read, they
    answered with nothing, or one of each. The previous file holds entries of both feeds here, enough to write a file from: they are not
    written as a run of their own. The run ends with an error, the previous file stays as it was, there is no dated copy, and no line says
    that entries were kept."""
    previous = _write_previous(tmp_path, BOTH_FEEDS)
    calls = _serve(monkeypatch, answers)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Self-Hosted ETL read nothing"):
        etl.main()

    assert (calls.count(SELFHST), calls.count(LINUXSERVER)) == asked
    assert (tmp_path / FOLDER / LATEST).read_bytes() == previous
    assert [path.name for path in (tmp_path / FOLDER).iterdir()] == [LATEST]
    assert _kept_lines(caplog) == []


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING, ids=["cannot be read", "answers with no entry"])
def test_a_first_run_with_a_feed_that_gives_nothing_writes_what_it_read_and_says_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture, gives: Any, ending: str):
    """No previous file: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the feed gave nothing, and
    that the previous file held none of its entries (T-438)."""
    _serve(monkeypatch, {SELFHST: gives, LINUXSERVER: _rss(_item("A LinuxServer image", 1))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [entry["title"] for entry in _saved(tmp_path)] == ["A LinuxServer image"]
    assert _kept_lines(caplog) == [f"Kept nothing of {SELFHST_PLATFORM} from the previous file: {ending}, and the file held none of its entries"]


def test_a_run_where_every_feed_answers_writes_what_it_read_without_a_line_of_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
    """The previous file holds entries of both feeds, older ones among them: the file of this run is what the feeds answered, each entry once."""
    _write_previous(tmp_path, BOTH_FEEDS)
    _serve(monkeypatch, {SELFHST: _rss(_item("A self-hosted app", 0)), LINUXSERVER: _rss(_item("A LinuxServer image", 1))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [entry["title"] for entry in _saved(tmp_path)] == ["A LinuxServer image", "A self-hosted app"]
    assert _lines(caplog, "WARNING") == []


def test_a_feed_that_answers_with_no_entry_keeps_its_entries_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """A feed that answers with no entry gives none either, and what it had in the previous file is kept, as for a feed that cannot be read.
    Until T-413 did it for this cause too, such a run ended well with the entries of the feed gone from the file, and only a line of INFO
    said how many the feed gave.

    The feed is asked once (an answer: nothing to retry). The warning ends with the words that say it was an answer with no entry, not a
    request that failed. The line of INFO that counts what the feed gave stays, and there is no line of ERROR.
    """
    previous = _write_previous(tmp_path, BOTH_FEEDS)
    calls = _serve(monkeypatch, {SELFHST: EMPTY, LINUXSERVER: _rss(_dated("A LinuxServer image", "Fri, 04 Dec 2026 10:00:00 +0000"))})
    caplog.set_level(logging.INFO, logger=etl.logger.name)

    etl.main()

    assert calls.count(SELFHST) == 1 and calls.count(LINUXSERVER) == 1
    saved = _saved(tmp_path)
    assert [entry["title"] for entry in saved] == ["Kept, the newest", "A LinuxServer image", "Kept, older", "Kept, without a date"]
    assert [entry for entry in saved if entry["platform"] == SELFHST_PLATFORM] == [entry for entry in BOTH_FEEDS if entry["platform"] == SELFHST_PLATFORM]  # as they were, dates and all
    latest = tmp_path / FOLDER / LATEST
    assert latest.read_bytes() != previous
    (dated,) = [path for path in latest.parent.iterdir() if path.name != LATEST]
    assert dated.read_bytes() == latest.read_bytes()
    assert _kept_lines(caplog) == [f"Kept 3 entries of {SELFHST_PLATFORM} from the previous file: the feed gave no entry in this run"]
    assert _lines(caplog, "ERROR") == []  # the request did not fail
    assert _lines(caplog, "INFO", "Retrieved 0 items") == [f"Retrieved 0 items from {SELFHST_PLATFORM} RSS feed"]  # the line that counts what the feed gave, as it was
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING, ids=["cannot be read", "answers with no entry"])
def test_the_entries_kept_by_a_run_are_in_the_next_one_once_and_are_gone_when_the_feed_gives_entries_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture, gives: Any, ending: str):
    """Run after run while a feed gives nothing, and the run when it gives entries again. Its entries are in every file once, with the dates
    they had: nothing is carried from a file into the next one twice, and what the feed gives replaces what was kept for it."""
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, {SELFHST: _rss(_item("Kept one", 3), _item("Kept two", 2)), LINUXSERVER: _rss(_item("Linux one", 1))})
    etl.main()
    its_entries = [entry for entry in _saved(tmp_path) if entry["platform"] == SELFHST_PLATFORM]

    for _ in range(2):  # selfh.st gives nothing in two runs one after the other
        _serve(monkeypatch, {SELFHST: gives, LINUXSERVER: _rss(_item("Linux two", 1))})
        etl.main()
        saved = _saved(tmp_path)
        assert [entry["title"] for entry in saved] == ["Kept one", "Kept two", "Linux two"]
        assert [entry for entry in saved if entry["platform"] == SELFHST_PLATFORM] == its_entries

    assert _kept_lines(caplog) == [f"Kept 2 entries of {SELFHST_PLATFORM} from the previous file: {ending}"] * 2  # one line per run
    _serve(monkeypatch, {SELFHST: _rss(_item("Back", 4)), LINUXSERVER: _rss(_item("Linux three", 1))})
    etl.main()
    assert [entry["title"] for entry in _saved(tmp_path)] == ["Back", "Linux three"]  # what selfh.st gives replaces what was kept for it
    assert len(_kept_lines(caplog)) == 2  # the run where every feed gives entries says nothing of kept entries


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as refused:
        json.loads(text)
    return str(refused.value)


@pytest.mark.parametrize(
    ("previous", "way"),
    [
        (b'[{"title": "half of an entry"', "cut"),  # the file of a write that failed before T-391, or of a restore cut short
        (b'{"entries": []}', "shape"),  # JSON, and not the shape of the file
        (json.dumps([_entry(SELFHST_PLATFORM, "Kept, alone", KEPT_DAY), "a line of text", None, 3]).encode("utf-8"), "record"),  # a list with a record of another kind among the rest
    ],
    ids=["not JSON", "not a list", "a record of another kind"],
)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture, previous: bytes, way: str):
    """T-496. The previous file is read to keep entries from it. Until 2026-12-09 one that could not be read gave none, a warning said so, and the run went on with
    what it read: the entries of a feed that is down went out of the file until it gave entries again, and an entry that was no entry among the others was passed
    over. The reading ends with ``ETLError`` before anything is written: the helper says how in one line at ERROR, the wrapper of the script says the type and
    raises it, and the file stays as it is."""
    was = _write_previous(tmp_path, previous)
    folder = tmp_path / FOLDER
    names = sorted(path.name for path in folder.iterdir())
    _serve(monkeypatch, {SELFHST: DOWN, LINUXSERVER: _rss(_item("A LinuxServer image", 1))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(ETLError) as caught:
        etl.main()

    how = f"JSONDecodeError: {_what_the_decoder_says(previous.decode('utf-8'))}" if way == "cut" else "ValueError: the file holds no list of entries"
    reason = f"The file of the run before could not be read whole ({how}): the run ends here and leaves the file as it is"
    assert error_text(caught.value) == f"ETLError: {reason}"
    assert _kept_lines(caplog) == []  # no feed says that nothing was kept: the reading ended first
    assert _lines(caplog, "ERROR")[-2:] == [reason, "Selfh.st ETL failed: ETLError"]  # after the lines of the feed that is down
    assert (folder / LATEST).read_bytes() == was == previous
    assert sorted(path.name for path in folder.iterdir()) == names


# ---- T-438: a feed of which the previous file holds nothing keeps nothing, and the line says that there was nothing to keep ----

NOTHING_KEPT = "Kept nothing of {} from the previous file: {}, and the file held none of its entries"


def test_a_feed_of_which_the_previous_file_holds_nothing_keeps_nothing_and_says_that_there_was_nothing_to_keep(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """A feed of which the previous file holds no entry: one added to the list after that file was written. Nothing is kept, and the warning says so.
    Until T-438 it said that zero entries were kept, as it does for a first run, where there is no file at all: it did not say that there was nothing to keep."""
    _write_previous(tmp_path, [_entry(LINUXSERVER_PLATFORM, "An image of the run before", READ_DAY)])
    _serve(monkeypatch, {SELFHST: DOWN, LINUXSERVER: _rss(_item("A LinuxServer image", 1))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [entry["title"] for entry in _saved(tmp_path)] == ["A LinuxServer image"]  # what LinuxServer.io answered replaces its entry of the run before
    assert _kept_lines(caplog) == [NOTHING_KEPT.format(SELFHST_PLATFORM, "the feed could not be read in this run")]
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


def test_two_feeds_that_gave_nothing_say_each_its_own_line_when_the_previous_file_knows_one_and_not_the_other(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    """One warning per feed, in the order of the feeds, and each says its own thing (T-438): the feed the previous file knows says how many entries were kept, and the
    other says that none were, because the file held none of it.

    ``main()`` cannot get here with both feeds missing and an entry read: the module has two, and a run where both give nothing reads nothing and fails
    first (T-413). The step is called as ``main()`` calls it, with the two feeds missing and the entries they gave: none.
    """
    _write_previous(tmp_path, [_entry(SELFHST_PLATFORM, "Kept, alone", KEPT_DAY)])
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    entries = etl.keep_missing_feeds([], {SELFHST_PLATFORM: etl.GAVE_NO_ENTRY, LINUXSERVER_PLATFORM: etl.COULD_NOT_BE_READ})

    assert [entry["title"] for entry in entries] == ["Kept, alone"]
    assert _kept_lines(caplog) == [
        f"Kept 1 entry of {SELFHST_PLATFORM} from the previous file: the feed gave no entry in this run",
        NOTHING_KEPT.format(LINUXSERVER_PLATFORM, "the feed could not be read in this run"),
    ]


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


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The feed keeps being named by its platform, as before, and the run ends as it ended.
MADE_UP = "https://example.invalid/feeds/self-hosted/{}.xml"  # made up: the address the error of the parser quotes below, by platform; no site answers it
TRUNCATED = _rss(_item("Cut short", 1)).partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it
PLATFORMS = [feed["platform"] for feed in etl.RSS_FEEDS]  # how a line names a feed


def _parser_that_stops_on(monkeypatch: pytest.MonkeyPatch, stopped: dict[bytes, Exception]) -> None:
    """The parser reads every feed for real and hands back as one it stopped on each feed whose bytes are in ``stopped``, with the exception as
    its error, as feedparser does when its strict parser gives up."""
    real_parse = feedparser.parse

    def parse(document: bytes, *args: Any, **options: Any) -> feedparser.FeedParserDict:
        parsed = real_parse(document, *args, **options)
        if document in stopped:
            parsed["bozo"] = 1
            parsed["bozo_exception"] = stopped[document]
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_by_its_platform_and_the_class_of_an_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """T-465: the line interpolated the exception of the parser as text. It names the feed, as before, by its platform, and says the error the
    way T-410 says one: its class, and its message only when it quotes no address. The entries are returned, as before, and the run ends well."""
    bodies = {url: _rss(_item(f"An entry of {feed['platform']}", second)) for (url, second), feed in zip(zip((SELFHST, LINUXSERVER), (0, 1), strict=True), etl.RSS_FEEDS, strict=True)}
    _serve(monkeypatch, bodies)
    _parser_that_stops_on(monkeypatch, {bodies[url]: ValueError(f"could not parse {MADE_UP.format(feed['platform'])}") for url, feed in zip((SELFHST, LINUXSERVER), etl.RSS_FEEDS, strict=True)})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()  # ends well: both feeds were read, each with its entry

    assert _lines(caplog, "WARNING") == [f"{platform} feed parse warning: ValueError" for platform in PLATFORMS]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message
    assert [entry["title"] for entry in _saved(tmp_path)] == [f"An entry of {platform}" for platform in reversed(PLATFORMS)]  # the entry dated a second later comes first


def test_the_line_of_a_feed_that_is_not_well_formed_names_the_feed_and_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """The error of the parser itself quotes no address: its class and where it stopped are said, and the feed is named by its platform. A feed
    that did not parse gives no entry: what it had in the previous file is kept, as for any other that gave nothing (T-413)."""
    _write_previous(tmp_path, [_entry(SELFHST_PLATFORM, "Kept, alone", KEPT_DAY)])
    _serve(monkeypatch, {SELFHST: TRUNCATED, LINUXSERVER: _rss(_item("A LinuxServer image", 1))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    (line, *others) = _lines(caplog, "WARNING", f"{SELFHST_PLATFORM} feed parse warning: ")
    assert not others and line.startswith(f"{SELFHST_PLATFORM} feed parse warning: SAXParseException: ")
    assert "example.invalid" not in caplog.text
    assert [entry["title"] for entry in _saved(tmp_path)] == ["A LinuxServer image", "Kept, alone"]  # the run ends well, with what was kept (T-413)
