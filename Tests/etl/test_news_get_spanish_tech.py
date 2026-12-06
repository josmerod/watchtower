"""Spanish Tech: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed feed still saves the others.

Four feeds are merged into one file. A failed feed was logged and skipped, as it still is; but when every feed had failed or come
back empty, ``main()`` wrote nothing and ended normally: the cycle printed ``SUCCESS``, and nothing said the source was dead
until its file was a day old.

Now the run fails only when no feed could be read: with nothing to save it ends with a ``RuntimeError``. One failed feed is
still only logged, and the others are saved, as before.

An entry whose feed gives no date is saved without one (T-390): until that change it was stamped with the time of the run.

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

import pytest
import requests

from src.etl.news import news_get_spanish_tech as etl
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
    lines = [record.getMessage() for record in caplog.records if record.name == "SpanishTechETL"]
    assert f"Failed to fetch {failed}: ConnectionError" in lines  # the failed feed is logged, as before


def test_a_run_that_reads_nothing_logs_the_error_before_it_ends(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    # The scheduler learns it from the exit code; the common log learns it from this line, as from the other feeds of the folder
    errors = [record.getMessage() for record in caplog.records if record.name == "SpanishTechETL" and record.levelname == "ERROR"]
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
