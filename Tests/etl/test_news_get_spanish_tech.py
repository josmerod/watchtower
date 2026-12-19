"""Spanish Tech: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed feed still saves the others.

Four feeds are merged into one file. A failed feed was logged and skipped, as it still is; but when every feed had failed or come
back empty, ``main()`` wrote nothing and ended normally: the cycle printed ``SUCCESS``, and nothing said the source was dead
until its file was a day old.

Now the run fails only when no feed could be read: with nothing to save it ends with a ``RuntimeError``. One failed feed is
still only logged, and the others are saved, as before.

An entry whose feed gives no date is saved without one (T-390): until that change it was stamped with the time of the run.

Since T-519 a feed that gives nothing, because its request failed or because it answered with no entry, keeps in the file the
entries it had in the previous one: until then they went out of it until the feed gave some again, and an answer with no entry
left not even a line.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_spanish_tech as etl
from src.exceptions.etl import ETLError
from src.services.content_search import ContentSearchIndex
from src.services.data_loader import format_article_date, get_sortable_date
from src.utils import datetime_utils
from src.watchers.data_freshness_watcher import SOURCE_FILES, assess_freshness, newest_item_epoch
from Tests.etl.clocks import madrid_clock, utc_clock

REFUSED = requests.ConnectionError("the feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A blog</title><link>https://example.test</link><description>Technology news in Spanish</description></channel></rss>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A blog</title><link>https://example.test</link><description>Technology news in Spanish</description>
<item>
    <title>News of SOURCE</title>
    <link>https://example.test/SOURCE/1</link>
    <guid isPermaLink="false">https://example.test/SOURCE/1</guid>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>What is new in &lt;b&gt;tech&lt;/b&gt; this week.</description>
    <category>Gadgets</category>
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


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _answer(monkeypatch: pytest.MonkeyPatch, **answers: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer each feed as given by its source name (the bytes of a feed, or the error to raise); return the URLs asked, in order."""
    by_url = {etl.FEEDS[source]: answer for source, answer in answers.items()}
    calls: list[str] = []

    def fake_get(url: str, **kwargs: object) -> _Response:
        calls.append(url)
        answer = by_url[url]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


def _one_entry(source: str) -> bytes:
    return ONE_ENTRY_FEED.replace(b"SOURCE", source.encode("ascii"))


def _previous(root: Path) -> Path:
    """The file of the last good run, as production has it before a failed one."""
    path = root / "data" / "news" / "spanish_tech_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _saved(root: Path) -> list[dict[str, object]]:
    return json.loads((root / "data" / "news" / "spanish_tech_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_of_every_feed_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())  # no @with_retry here: each feed is asked once, its failure logged
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["spanish_tech_latest.json"]  # nothing written


def test_feeds_without_entries_in_every_feed_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, EMPTY_FEED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["spanish_tech_latest.json"]


def test_one_failed_feed_costs_only_that_feed(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    failed, *others = etl.FEEDS
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in others}, **{failed: REFUSED})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    assert [entry["source"] for entry in _saved(root)] == [f"spanish_tech_{source}" for source in others]  # the others are saved, as before
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert f"Failed to fetch {failed}: ConnectionError" in lines  # the failed feed is logged, as before


def test_a_run_that_reads_nothing_logs_the_error_before_it_ends(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    # The scheduler learns it from the exit code; the common log learns it from this line, as from the other feeds of the folder
    errors = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "ERROR"]
    assert "Spanish Tech ETL failed: RuntimeError" in errors  # the type of the error alone (T-397): the lines above it name the feeds that failed


def test_the_error_lines_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The lines interpolated the error of the request and of the run. They name its type: the message quotes the address of the feed."""
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, requests.ConnectionError(MARK)))
    caplog.set_level(logging.ERROR)

    with pytest.raises(RuntimeError):
        etl.main()

    assert [record.getMessage() for record in caplog.records] == [f"Failed to fetch {source}: ConnectionError" for source in etl.FEEDS] + ["Spanish Tech ETL failed: RuntimeError"]
    assert MARK not in caplog.text


def test_a_feed_with_one_entry_in_every_feed_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    saved = _saved(root)
    assert [(entry["source"], entry["title"], entry["link"]) for entry in saved] == [(f"spanish_tech_{source}", f"News of {source}", f"https://example.test/{source}/1") for source in etl.FEEDS]
    assert {entry["summary"] for entry in saved} == {"What is new in tech this week."} and {entry["language"] for entry in saved} == {"es"}
    assert {entry["published"] for entry in saved} == {"2026-12-05T10:00:00+00:00"} and all(entry["categories"] == ["Gadgets"] for entry in saved)
    assert [path.name for path in (root / "data" / "news").iterdir()] == ["spanish_tech_latest.json"]  # this ETL writes no timestamped copy


PUBLISHED = b"<pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>"
UNDATED = _one_entry("xataka").replace(PUBLISHED, b"")  # an entry the feed gives without a date
DATED = _one_entry("hipertextual")
FILE = Path("data") / "news" / "spanish_tech_latest.json"


def _answer_one_undated(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """One feed gives an entry without a date, another a dated one, the other two stay empty."""
    return _answer(monkeypatch, xataka=UNDATED, hipertextual=DATED, genbeta=EMPTY_FEED, wwwhatsnew=EMPTY_FEED)


def test_an_entry_whose_feed_gives_no_date_is_saved_without_one(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """An entry whose feed gives no date is saved without one: the clock of the run stays in ``fetched_at``. Until the change the entry was
    stamped with that clock, an instant at which nothing was published (T-390).
    """
    _answer_one_undated(monkeypatch)

    etl.main()

    undated, dated = _saved(root)
    assert (undated["source"], dated["source"]) == ("spanish_tech_xataka", "spanish_tech_hipertextual")
    assert undated["published"] == "" and dated["published"] == "2026-12-05T10:00:00+00:00"
    assert undated["fetched_at"] and datetime.fromisoformat(undated["fetched_at"]).tzinfo is not None


def test_an_entry_without_a_date_sorts_and_shows_by_the_time_it_was_read_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The News tab sorts each entry by the first date field it finds and shows that one: for an entry without a ``published`` it is
    ``fetched_at``, the same instant the invented date held, so the entry sits and reads where it did. The search service reads the same
    fields and finds the entry (T-390).
    """
    _answer_one_undated(monkeypatch)

    etl.main()

    undated, _dated = _saved(root)
    read_at = datetime.fromisoformat(undated["fetched_at"])
    assert get_sortable_date(undated) == read_at and format_article_date(undated) == read_at.strftime("%Y-%m-%d %H:%M UTC")
    assert {hit["title"] for hit in ContentSearchIndex(data_dir=root / "data").search("news")} == {"News of xataka", "News of hipertextual"}


def test_the_freshness_watcher_does_not_read_the_clock_of_the_run_as_a_publication_date(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``spanish_tech`` is watched by the age of its newest ``published``. Until the change an entry without a date was dated with the clock
    of the run, so a feed whose entries came without dates made the file look published at every run, for ever (T-390). Now such an entry
    dates nothing: the file is dated by its dated entries, and by none when there is none.
    """
    path = root / FILE
    (entry,) = [source for source in SOURCE_FILES if source["key"] == "spanish_tech"]
    _answer(monkeypatch, **{**dict.fromkeys(etl.FEEDS, EMPTY_FEED), "xataka": UNDATED, "hipertextual": _one_entry("hipertextual").replace(PUBLISHED, b"")})

    etl.main()

    assert newest_item_epoch(path, "published") is None  # entries were read, none dated: the file is judged by its age alone
    (record,) = assess_freshness([entry], data_dir=root / "data", now=time.time() + 30 * 86400)["sources"]
    assert "content_age_hours" not in record

    _answer_one_undated(monkeypatch)

    etl.main()

    assert newest_item_epoch(path, "published") == datetime(2026, 12, 5, 10, 0, tzinfo=UTC).timestamp()  # the dated entry: the other brings nothing to "now"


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
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(
    monkeypatch: pytest.MonkeyPatch, root: Path, clock: Callable[[datetime], type[datetime]], dated_ten: str
) -> None:
    """An entry the feed dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and in a search (T-390).

    ``GMT`` gave a stamp without its zone, and ``UT`` stayed as the feed wrote it. The search service takes a stamp without a zone as UTC (T-390), and cannot
    read the other one at all: that entry ranked last.
    """
    feed, *others = etl.FEEDS
    _answer(monkeypatch, **{feed: _dated_feed(dated_ten)}, **dict.fromkeys(others, EMPTY_FEED))
    monkeypatch.setattr(etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the run

    etl.main()

    saved = _saved(root)
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the search service
    assert [result["title"] for result in ContentSearchIndex(data_dir=root / "data").search("dated")] == ["Dated ten", "Dated half past nine"]
    assert [(entry["title"], entry["published"]) for entry in saved] == [("Dated half past nine", "2026-12-05T09:30:00+00:00"), ("Dated ten", "2026-12-05T10:00:00+00:00")]


# ---- T-519: the entries of a feed that gave nothing stay in the file, whether it could not be read or answered with no entry ----

QUIET, *ANSWERING = etl.FEEDS  # the feed that gives nothing in these runs, and the ones that answer
QUIET_SOURCE = f"spanish_tech_{QUIET}"  # how an entry names its feed
FOLDER = Path("data") / "news"
DAY, OLDER_DAY = "2026-12-05T10:00:00+00:00", "2026-11-01T10:00:00+00:00"  # the date of an entry a feed answers with, and an older one
DOWN = requests.ConnectionError("the wire was cut")
GIVES_NOTHING = [(DOWN, "the feed could not be read in this run"), (EMPTY_FEED, "the feed gave no entry in this run")]  # the two ways a feed gives nothing, and the words that end its warning
KEPT_TITLES = ["Kept, the newest", "Kept, older", "Kept, without a date"]
ANSWERED = [f"News of {source}" for source in ANSWERING]  # what the other feeds answer in these runs: one entry each


def _entry(source: str, title: str, published: str = DAY) -> dict[str, object]:
    """An entry as the module writes it (``test_a_feed_with_one_entry_in_every_feed_is_saved_as_before`` pins the whole shape)."""
    return {"source": source, "title": title, "link": f"https://example.test/{title.replace(' ', '-')}", "published": published, "summary": "A summary", "categories": ["Gadgets"], "fetched_at": "2026-12-05T18:06:00+00:00", "language": "es"}


# What a run before left where every feed answered: three entries of the quiet feed (the newest of the file, an older one, one without a date) and an older one of each other feed.
EVERY_FEED = [_entry(QUIET_SOURCE, "Kept, the newest"), *(_entry(f"spanish_tech_{source}", f"Of the run before, {source}", OLDER_DAY) for source in ANSWERING), _entry(QUIET_SOURCE, "Kept, older", OLDER_DAY), _entry(QUIET_SOURCE, "Kept, without a date", "")]


def _write_previous(root: Path, entries: list[dict[str, object]] | bytes) -> bytes:
    """The ``latest`` file of the run before. Returns its bytes: a run that fails must leave them as they are."""
    path = _previous(root)
    path.write_bytes(entries if isinstance(entries, bytes) else json.dumps(entries, indent=2, ensure_ascii=False).encode("utf-8"))
    return path.read_bytes()


def _lines(caplog: pytest.LogCaptureFixture, level: str, start: str = "") -> list[str]:
    """The lines of the module's logger at ``level`` that begin with ``start``."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == level and record.getMessage().startswith(start)]


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING, ids=["cannot be read", "answers with no entry"])
def test_a_feed_that_gives_nothing_keeps_its_entries_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, gives: Any, ending: str) -> None:
    """T-519. Until it, the run wrote what the other feeds answered alone, ended well, and the entries of that feed were gone from the file until it
    gave some again; an answer with no entry left not even a line. They are kept now, as the previous file holds them, in the place of their feed,
    and what the other feeds answered replaces theirs. One warning names the feed and the count; no warning and no error names an address."""
    previous = _write_previous(root, EVERY_FEED)
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in ANSWERING}, **{QUIET: gives})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = _saved(root)
    assert [entry["title"] for entry in saved] == [*KEPT_TITLES, *ANSWERED]
    assert [entry for entry in saved if entry["source"] == QUIET_SOURCE] == [entry for entry in EVERY_FEED if entry["source"] == QUIET_SOURCE]  # as they were, dates and all
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]  # this ETL writes no dated copy, as before
    assert (root / FOLDER / etl.LATEST_FILE).read_bytes() != previous
    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept 3 entries of {QUIET} from the previous file: {ending}"]
    assert _lines(caplog, "ERROR") == ([f"Failed to fetch {QUIET}: ConnectionError"] if gives is DOWN else [])  # the line that says the feed failed, as it was; an answer with no entry is no failed request
    assert calls == [etl.FEEDS[QUIET], *(etl.FEEDS[source] for source in ANSWERING)]  # each feed asked once
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING, ids=["cannot be read", "answers with no entry"])
def test_a_first_run_with_a_feed_that_gives_nothing_writes_what_it_read_and_says_it(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, gives: Any, ending: str) -> None:
    """No previous file: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the feed gave
    nothing, and that the previous file held none of its entries (T-438)."""
    _answer(monkeypatch, **{source: _one_entry(source) for source in ANSWERING}, **{QUIET: gives})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [entry["title"] for entry in _saved(root)] == ANSWERED
    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept nothing of {QUIET} from the previous file: {ending}, and the file held none of its entries"]


def test_a_run_where_every_feed_answers_writes_what_it_read_and_carries_nothing_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The previous file holds an older entry of each feed: the file of the run is what the feeds answered, each entry once, and no line speaks of kept entries."""
    _write_previous(root, EVERY_FEED)
    _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [entry["title"] for entry in _saved(root)] == [f"News of {source}" for source in etl.FEEDS]
    assert _lines(caplog, "WARNING") == []


def test_a_run_where_no_feed_gives_an_entry_fails_and_the_previous_file_stays(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What was read alone decides whether the run fails. The previous file holds entries of every feed, enough to write a file from: they are not
    written as a run of their own, and no line says that entries were kept."""
    previous = _write_previous(root, EVERY_FEED)
    _answer(monkeypatch, **{QUIET: DOWN, **dict.fromkeys(ANSWERING, EMPTY_FEED)})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert (root / FOLDER / etl.LATEST_FILE).read_bytes() == previous
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]
    assert _lines(caplog, "WARNING", "Kept ") == []


DAMAGED = [  # a file of the run before that cannot be read whole, and how the line of the reading says it
    pytest.param(b'[{"title": "half of an entry"', "JSONDecodeError:", id="not-JSON"),  # the file of a write that failed, or of a restore cut short
    pytest.param(b'{"entries": []}', "ValueError: the file holds no list of entries", id="not-a-list"),  # JSON, and not the shape of the file
    pytest.param(b'[{"source": "spanish_tech_xataka", "title": "Kept"}, "a line of text"]', "ValueError: the file holds no list of entries", id="a-record-of-another-kind"),
]


@pytest.mark.parametrize(("previous", "how"), DAMAGED)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, previous: bytes, how: str) -> None:
    """T-496. The previous file is read to keep entries from it: one that is there and cannot be read whole ends the run with ``ETLError`` before anything
    is written. The helper says how in one line at ERROR, the wrapper of the script says the type and raises it, and the file stays as it is."""
    was = _write_previous(root, previous)
    _answer(monkeypatch, **{source: _one_entry(source) for source in ANSWERING}, **{QUIET: DOWN})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(ETLError):
        etl.main()

    said, closed = _lines(caplog, "ERROR")[-2:]
    assert said.startswith(f"The file of the run before could not be read whole ({how}") and said.endswith("): the run ends here and leaves the file as it is")
    assert closed == "Spanish Tech ETL failed: ETLError"  # the type of the error alone
    assert _lines(caplog, "WARNING", "Kept ") == []  # no feed says that nothing was kept: the reading ended first
    assert (root / FOLDER / etl.LATEST_FILE).read_bytes() == was == previous
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]  # nothing written next to it either
