"""Cloud Updates: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed feed still saves the others.

Three feeds are merged into one file. A failed feed was logged and skipped, as it still is; but when every feed had failed or come
back empty, ``main()`` wrote nothing and ended normally: the cycle printed ``SUCCESS``, and nothing said the source was dead
until its file was a day old.

Now the run fails only when no feed could be read: with nothing to save it ends with a ``RuntimeError``. One failed feed is
still only logged, and the others are saved, as before.

Since T-519 a feed that gives nothing, because its request failed or because it answered with no entry, keeps in the file the
entries it had in the previous one: until then they went out of it until the feed gave some again, and an answer with no entry
left not even a line.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_cloud_updates as etl
from src.constants.etl import WATCHTOWER_USER_AGENT
from src.exceptions.etl import ETLError
from src.utils import file_system

REFUSED = requests.ConnectionError("the feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A blog</title><link>https://example.test</link><description>Cloud provider updates</description></channel></rss>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A blog</title><link>https://example.test</link><description>Cloud provider updates</description>
<item>
    <title>News of SOURCE</title>
    <link>https://example.test/SOURCE/1</link>
    <guid isPermaLink="false">https://example.test/SOURCE/1</guid>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>What is new in &lt;b&gt;compute&lt;/b&gt; this week.</description>
    <category>Compute</category>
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
    path = root / "data" / "cloud_updates" / "cloud_updates_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _saved(root: Path) -> list[dict[str, object]]:
    return json.loads((root / "data" / "cloud_updates" / "cloud_updates_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_of_every_feed_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())  # no @with_retry here: each feed is asked once, its failure logged
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["cloud_updates_latest.json"]  # no timestamped copy of a failure


def test_feeds_without_entries_in_every_feed_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, EMPTY_FEED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["cloud_updates_latest.json"]


def test_one_failed_feed_costs_only_that_feed(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    failed, *others = etl.FEEDS
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in others}, **{failed: REFUSED})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    assert [entry["source"] for entry in _saved(root)] == [f"cloud_{source}" for source in others]  # the others are saved, as before
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert f"Failed to fetch {failed}: ConnectionError" in lines  # the failed feed is logged, as before


def test_a_run_that_reads_nothing_logs_the_error_before_it_ends(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    # The scheduler learns it from the exit code; the common log learns it from this line, as from the other feeds of the folder
    errors = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "ERROR"]
    assert "Cloud Updates ETL failed: RuntimeError" in errors  # the type of the error alone (T-397): the lines above it name the feeds that failed


def test_the_error_lines_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The lines interpolated the error of the request and of the run. They name its type: the message quotes the address of the feed."""
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, requests.ConnectionError(MARK)))
    caplog.set_level(logging.ERROR)

    with pytest.raises(RuntimeError):
        etl.main()

    assert [record.getMessage() for record in caplog.records] == [f"Failed to fetch {source}: ConnectionError" for source in etl.FEEDS] + ["Cloud Updates ETL failed: RuntimeError"]
    assert MARK not in caplog.text


def test_a_feed_with_one_entry_in_every_feed_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    saved = _saved(root)
    assert [(entry["source"], entry["title"], entry["link"]) for entry in saved] == [(f"cloud_{source}", f"News of {source}", f"https://example.test/{source}/1") for source in etl.FEEDS]
    assert {entry["summary"] for entry in saved} == {"What is new in compute this week."} and {entry["content_type"] for entry in saved} == {"cloud_update"}
    assert {entry["published"] for entry in saved} == {"2026-12-05T10:00:00+00:00"} and all(entry["categories"] == ["Compute"] for entry in saved)
    dated = list((root / "data" / "cloud_updates").glob("cloud_updates_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved


def test_the_cncf_feed_keeps_its_key_with_the_typo_because_readers_use_its_value(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The key of the CNCF feed carries a typo (``cncc``) and reaches the file as the ``source`` of each of its entries. It stays.

    Readers take that value as it is: the News tab shows it in the Source column of its table and of its global search, and that search
    matches the term against it; the CSV export of the tab writes it; the search service (``src/services/content_search.py``) indexes
    it, ranks a term found in it and returns it. A rename would change what they show and what a search for "cncc" finds (T-381).
    """
    assert "cncc_blog" in etl.FEEDS and etl.FEEDS["cncc_blog"] == "https://www.cncf.io/feed/"
    _answer(monkeypatch, cncc_blog=_one_entry("cncc_blog"), aws_whats_new=EMPTY_FEED, github_blog=EMPTY_FEED)

    etl.main()

    assert [entry["source"] for entry in _saved(root)] == ["cloud_cncc_blog"]  # the key, as the readers know it


def _run_out_of_space(monkeypatch: pytest.MonkeyPatch, writes_before: int) -> None:
    """Make ``json.dump`` write ``writes_before`` files whole and fail on the next, as a full disk does, once the start of the text is out."""
    real_dump = json.dump
    written = 0

    def dump(entries: object, file: object, **kwargs: object) -> None:
        nonlocal written
        written += 1
        if written <= writes_before:
            real_dump(entries, file, **kwargs)  # type: ignore[arg-type]
            return
        file.write("[{")  # type: ignore[attr-defined]
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(file_system.json, "dump", dump)  # the helper dumps: write_json_whole, of src/utils/file_system


@pytest.mark.parametrize("failing", ["the latest file", "the dated copy"])
def test_a_json_write_that_fails_halfway_leaves_no_half_file(monkeypatch: pytest.MonkeyPatch, root: Path, failing: str) -> None:
    """The two JSON files were written in place, the latest file first and then the dated copy, and ``open(..., "w")`` empties a file before the
    first byte of its new text is there: a run that died mid-write (a full disk, here) left the start of the new text in place of the file it
    was writing, the latest file gone or half a dated copy next to it.

    Each now goes to a temporary file next to it that then replaces it: a file is either the previous one or the whole new one, the run
    fails with the error of the disk, and the temporary file goes (T-381).
    """
    previous = _previous(root)
    _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})
    _run_out_of_space(monkeypatch, writes_before=0 if failing == "the latest file" else 1)

    with pytest.raises(OSError, match="No space left"):
        etl.main()

    if failing == "the latest file":
        assert previous.read_bytes() == PREVIOUS  # never opened for writing
    else:
        assert [entry["source"] for entry in _saved(root)] == [f"cloud_{source}" for source in etl.FEEDS]  # the latest file was replaced, whole, before the failure
    assert [path.name for path in previous.parent.iterdir()] == ["cloud_updates_latest.json"]  # nothing half written, no temporary file left


UNDATED = _one_entry("cncc_blog").replace(b"<pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>", b"")


def test_an_entry_whose_feed_gives_no_date_is_saved_without_one(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """An entry whose feed gives no date is saved without a date. Until the change it was stamped with the time of the run, an instant at which
    nothing was published.

    Every reader that shows or sorts the entry takes ``fetched_at`` for an entry without a ``published`` (the loader, and the News tab and the API through it; the
    search service; the public radar; the Tech Radar tab; the weekly digest), which is that same instant, so nothing moves for it. The CSV export of the News
    tab shows an empty date cell where it had the invented time. The freshness watcher takes ``fetched_at`` for no date (PR 121), and this file it judges
    by its age alone.
    """
    _answer(monkeypatch, cncc_blog=UNDATED, aws_whats_new=_one_entry("aws_whats_new"), github_blog=_one_entry("github_blog"))

    etl.main()

    assert [(entry["source"], entry["published"]) for entry in _saved(root)] == [
        ("cloud_aws_whats_new", "2026-12-05T10:00:00+00:00"),
        ("cloud_cncc_blog", ""),
        ("cloud_github_blog", "2026-12-05T10:00:00+00:00"),
    ]


def _feed_dated(source: str, written: str) -> bytes:
    """The one-entry feed of ``source`` whose entry carries the date ``written``, as a feed writes it."""
    return _one_entry(source).replace(b"Sat, 05 Dec 2026 10:00:00 +0000", written.encode("ascii"))


@pytest.mark.parametrize(
    ("written", "stamp"),
    [
        ("Sat, 05 Dec 2026 10:00:00 GMT", "2026-12-05T10:00:00+00:00"),
        ("Sat, 05 Dec 2026 10:00:00 UTC", "2026-12-05T10:00:00+00:00"),
        ("Sat, 05 Dec 2026 10:00:00 UT", "2026-12-05T10:00:00+00:00"),
        ("Sat, 05 Dec 2026 10:00:00 +0000", "2026-12-05T10:00:00+00:00"),  # the shape every fixture wrote until now
        ("Sat, 05 Dec 2026 10:00:00 XX", "Sat, 05 Dec 2026 10:00:00 XX"),  # a zone name no reader knows: the text as it was written
    ],
)
def test_a_date_that_names_utc_is_saved_with_its_zone(monkeypatch: pytest.MonkeyPatch, root: Path, written: str, stamp: str) -> None:
    """A date that names UTC (``GMT``, ``UTC``, ``UT``) is saved as the offset it is.

    Until the change the parser read it through ``%Z``, which drops the zone (and does not know ``UT``, which stayed raw): the
    stamp came out without one, 100 of the 120 stamps of the file in production (T-390). No entry moves for a reader that takes
    a stamp without zone as UTC (the loader, the freshness watcher, the search service): UTC is what the feed named. Only the
    text says the zone, in the file and in the answers of the API.
    """
    source, *others = etl.FEEDS
    _answer(monkeypatch, **{source: _feed_dated(source, written)}, **{other: EMPTY_FEED for other in others})

    etl.main()

    assert [entry["published"] for entry in _saved(root)] == [stamp]


def test_the_request_carries_the_user_agent_of_watchtower(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-396: every feed is asked under the name of Watchtower, the descriptive agent of T-336, as the readers of the family."""
    _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})
    served = etl.requests.get
    seen: list[object] = []

    def spy(url: str, **kwargs: object) -> _Response:
        seen.append(kwargs["headers"])
        return served(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", spy)

    etl.main()

    assert seen == [{"User-Agent": WATCHTOWER_USER_AGENT}] * len(etl.FEEDS)


# ---- T-519: the entries of a feed that gave nothing stay in the file, whether it could not be read or answered with no entry ----

QUIET, *ANSWERING = etl.FEEDS  # the feed that gives nothing in these runs, and the ones that answer
QUIET_SOURCE = f"cloud_{QUIET}"  # how an entry names its feed
FOLDER = Path("data") / "cloud_updates"
DAY, OLDER_DAY = "2026-12-05T10:00:00+00:00", "2026-11-01T10:00:00+00:00"  # the date of an entry a feed answers with, and an older one
DOWN = requests.ConnectionError("the wire was cut")
GIVES_NOTHING = [(DOWN, "the feed could not be read in this run"), (EMPTY_FEED, "the feed gave no entry in this run")]  # the two ways a feed gives nothing, and the words that end its warning
KEPT_TITLES = ["Kept, the newest", "Kept, older", "Kept, without a date"]
ANSWERED = [f"News of {source}" for source in ANSWERING]  # what the other feeds answer in these runs: one entry each


def _entry(source: str, title: str, published: str = DAY) -> dict[str, object]:
    """An entry as the module writes it (``test_a_feed_with_one_entry_in_every_feed_is_saved_as_before`` pins the whole shape)."""
    return {"source": source, "title": title, "link": f"https://example.test/{title.replace(' ', '-')}", "published": published, "summary": "A summary", "categories": ["Compute"], "fetched_at": "2026-12-05T18:06:00+00:00", "language": "en", "content_type": "cloud_update"}


# What a run before left where every feed answered: three entries of the quiet feed (the newest of the file, an older one, one without a date) and an older one of each other feed.
EVERY_FEED = [_entry(QUIET_SOURCE, "Kept, the newest"), *(_entry(f"cloud_{source}", f"Of the run before, {source}", OLDER_DAY) for source in ANSWERING), _entry(QUIET_SOURCE, "Kept, older", OLDER_DAY), _entry(QUIET_SOURCE, "Kept, without a date", "")]


def _write_previous(root: Path, entries: list[dict[str, object]] | bytes) -> bytes:
    """The ``latest`` file of the run before. Returns its bytes: a run that fails must leave them as they are."""
    path = _previous(root)
    path.write_bytes(entries if isinstance(entries, bytes) else json.dumps(entries, indent=2, ensure_ascii=False).encode("utf-8"))
    return path.read_bytes()


def _lines(caplog: pytest.LogCaptureFixture, level: str, start: str = "") -> list[str]:
    """The lines of the module's logger at ``level`` that begin with ``start``."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == level and record.getMessage().startswith(start)]


def _assert_no_address(caplog: pytest.LogCaptureFixture) -> None:
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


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
    latest = root / FOLDER / etl.LATEST_FILE
    assert latest.read_bytes() != previous
    (dated,) = [path for path in latest.parent.iterdir() if path.name != etl.LATEST_FILE]
    assert dated.read_bytes() == latest.read_bytes()  # the dated copy of the run holds them too
    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept 3 entries of {QUIET} from the previous file: {ending}"]
    assert _lines(caplog, "ERROR") == ([f"Failed to fetch {QUIET}: ConnectionError"] if gives is DOWN else [])  # the line that says the feed failed, as it was; an answer with no entry is no failed request
    assert calls == [etl.FEEDS[QUIET], *(etl.FEEDS[source] for source in ANSWERING)]  # each feed asked once
    _assert_no_address(caplog)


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
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]  # no dated copy of a failure
    assert _lines(caplog, "WARNING", "Kept ") == []


def test_the_entries_kept_by_a_run_are_in_the_next_one_once_and_are_gone_when_the_feed_answers_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Run after run while a feed gives nothing, and the run when it answers again. Its entries are in every file once, with the dates they had:
    nothing is carried from a file into the next one twice, and what the feed gives replaces what was kept for it."""
    _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})
    etl.main()
    its_entries = [entry for entry in _saved(root) if entry["source"] == QUIET_SOURCE]
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    for _ in range(2):  # the feed gives nothing in two runs one after the other
        _answer(monkeypatch, **{source: _one_entry(source) for source in ANSWERING}, **{QUIET: DOWN})
        etl.main()
        saved = _saved(root)
        assert [entry["title"] for entry in saved] == [f"News of {QUIET}", *ANSWERED]
        assert [entry for entry in saved if entry["source"] == QUIET_SOURCE] == its_entries

    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept 1 entry of {QUIET} from the previous file: the feed could not be read in this run"] * 2  # one line per run
    _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})
    etl.main()
    assert [entry["title"] for entry in _saved(root)] == [f"News of {source}" for source in etl.FEEDS]
    assert len(_lines(caplog, "WARNING", "Kept ")) == 2  # the run where every feed answers says nothing of kept entries


DAMAGED = [  # a file of the run before that cannot be read whole, and how the line of the reading says it
    pytest.param(b'[{"title": "half of an entry"', "JSONDecodeError:", id="not-JSON"),  # the file of a write that failed, or of a restore cut short
    pytest.param(b'{"entries": []}', "ValueError: the file holds no list of entries", id="not-a-list"),  # JSON, and not the shape of the file
    pytest.param(b'[{"source": "cloud_aws_whats_new", "title": "Kept"}, "a line of text"]', "ValueError: the file holds no list of entries", id="a-record-of-another-kind"),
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
    assert closed == "Cloud Updates ETL failed: ETLError"  # the type of the error alone
    assert _lines(caplog, "WARNING", "Kept ") == []  # no feed says that nothing was kept: the reading ended first
    assert (root / FOLDER / etl.LATEST_FILE).read_bytes() == was == previous
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]  # nothing written next to it either
