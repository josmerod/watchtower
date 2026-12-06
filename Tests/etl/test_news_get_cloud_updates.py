"""Cloud Updates: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed feed still saves the others.

Three feeds are merged into one file. A failed feed was logged and skipped, as it still is; but when every feed had failed or come
back empty, ``main()`` wrote nothing and ended normally: the cycle printed ``SUCCESS``, and nothing said the source was dead
until its file was a day old.

Now the run fails only when no feed could be read: with nothing to save it ends with a ``RuntimeError``. One failed feed is
still only logged, and the others are saved, as before.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import requests

from src.etl.news import news_get_cloud_updates as etl
from src.constants.etl import WATCHTOWER_USER_AGENT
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
    lines = [record.getMessage() for record in caplog.records if record.name == "CloudUpdatesETL"]
    assert f"Failed to fetch {failed}: ConnectionError" in lines  # the failed feed is logged, as before


def test_a_run_that_reads_nothing_logs_the_error_before_it_ends(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    # The scheduler learns it from the exit code; the common log learns it from this line, as from the other feeds of the folder
    errors = [record.getMessage() for record in caplog.records if record.name == "CloudUpdatesETL" and record.levelname == "ERROR"]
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
