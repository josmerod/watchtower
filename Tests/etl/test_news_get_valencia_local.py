"""Valencia Local: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed feed still saves the other.

Two feeds are merged into one file. A failed feed was logged and skipped, as it still is; but when both had failed or come back
empty, ``main()`` wrote nothing and ended normally: the cycle printed ``SUCCESS``, and nothing said the source was dead until
its file was a day old.

Now the run fails only when no feed could be read: with nothing to save it ends with a ``RuntimeError``. One failed feed is
still only logged, and the other is saved, as before.

``fetch_feeds`` requests every feed with the certificate verified. A workaround that meant to skip the check for the
transport feed never applied (its test looked for ``metrovalencia``, a name the key ``metro_valencia`` does not contain)
and was removed: one test pins that nothing is relaxed.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from src.etl.news import news_get_valencia_local as etl
from src.utils import file_system

REFUSED = requests.ConnectionError("the feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Local news</title><link>https://example.test</link><description>Local news and transport updates</description></channel></rss>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Local news</title><link>https://example.test</link><description>Local news and transport updates</description>
<item>
    <title>News of SOURCE</title>
    <link>https://example.test/SOURCE/1</link>
    <guid isPermaLink="false">https://example.test/SOURCE/1</guid>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>What is new in &lt;b&gt;the city&lt;/b&gt; this week.</description>
    <category>City</category>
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
    path = root / "data" / "valencia_local" / "valencia_local_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _saved(root: Path) -> list[dict[str, object]]:
    return json.loads((root / "data" / "valencia_local" / "valencia_local_latest.json").read_text(encoding="utf-8"))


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


def test_a_write_that_fails_halfway_keeps_the_previous_file_and_leaves_no_half_one(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The file was written in place, and ``open(..., "w")`` empties it before the first byte of the new text is there: a run that died
    mid-write (a full disk, here) left the previous file gone and the start of the new text in its place.

    The text now goes to a temporary file next to it that then replaces it: the previous file stays, the run fails with the error
    of the disk, and the temporary file goes (T-381).
    """
    previous = _previous(root)
    _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})
    _run_out_of_space(monkeypatch, writes_before=0)

    with pytest.raises(OSError, match="No space left"):
        etl.main()

    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["valencia_local_latest.json"]  # nothing half written, no temporary file left


UNDATED = _one_entry("20minutos_cv").replace(b"<pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>", b"")


def test_an_entry_whose_feed_gives_no_date_is_saved_without_one(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """An entry whose feed gives no date is saved without a date. Until the change it was stamped with the time of the run, an instant at which
    nothing was published.

    Every reader that shows or sorts the entry takes ``fetched_at`` for an entry without a ``published`` (the loader, and the News tab and the API
    through it; the search service; the public radar; the Tech Radar tab; the weekly digest), which is that same instant, so nothing moves for it. The
    CSV export of the News tab shows an empty date cell where it had the invented time. The freshness watcher takes ``fetched_at`` for no date
    (PR 121): the entry is no news of the hour for it, and the dated entries of the file decide (``Tests/unit/test_data_freshness_watcher.py``).
    """
    _answer(monkeypatch, **{"20minutos_cv": UNDATED, "metro_valencia": _one_entry("metro_valencia")})

    etl.main()

    assert [(entry["source"], entry["published"]) for entry in _saved(root)] == [("valencia_20minutos_cv", ""), ("valencia_metro_valencia", "2026-12-05T10:00:00+00:00")]


def test_a_failed_request_of_every_feed_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, REFUSED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())  # no @with_retry here: each feed is asked once, its failure logged
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["valencia_local_latest.json"]  # nothing written


def test_feeds_without_entries_in_every_feed_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, EMPTY_FEED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["valencia_local_latest.json"]


def test_one_failed_feed_costs_only_that_feed(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    failed, *others = etl.FEEDS
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in others}, **{failed: requests.ConnectionError(MARK)})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    assert [entry["source"] for entry in _saved(root)] == [f"valencia_{source}" for source in others]  # the other feed is saved, as before
    lines = [record.getMessage() for record in caplog.records if record.name == "ValenciaLocalETL"]
    assert f"Failed to fetch {failed}: ConnectionError" in lines  # the failed feed is logged, as before: the type of the error, never its message (T-397)
    assert not any(MARK in line for line in lines)


def test_a_run_that_reads_nothing_logs_the_error_before_it_ends(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, requests.ConnectionError(MARK)))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    # The scheduler learns it from the exit code; the common log learns that the run failed from this line, as from the other feeds of the folder
    errors = [record.getMessage() for record in caplog.records if record.name == "ValenciaLocalETL" and record.levelname == "ERROR"]
    assert errors == [f"Failed to fetch {source}: ConnectionError" for source in etl.FEEDS] + ["Valencia Local ETL failed: RuntimeError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == "ValenciaLocalETL")


def test_a_feed_with_one_entry_in_every_feed_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    calls = _answer(monkeypatch, **{source: _one_entry(source) for source in etl.FEEDS})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    saved = _saved(root)
    assert [(entry["source"], entry["title"], entry["link"]) for entry in saved] == [(f"valencia_{source}", f"News of {source}", f"https://example.test/{source}/1") for source in etl.FEEDS]
    assert {entry["summary"] for entry in saved} == {"What is new in the city this week."} and {entry["content_type"] for entry in saved} == {"local_news"}
    assert {entry["published"] for entry in saved} == {"2026-12-05T10:00:00+00:00"} and all(entry["categories"] == ["City"] for entry in saved)
    assert [path.name for path in (root / "data" / "valencia_local").iterdir()] == ["valencia_local_latest.json"]  # this ETL writes no timestamped copy


def test_every_feed_is_requested_with_the_certificate_verified(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``requests`` verifies unless told not to: ``verify`` must be ``True`` or absent for each feed of the table."""
    source_by_url = {url: source for source, url in etl.FEEDS.items()}
    verify_by_feed: dict[str, object] = {}

    def fake_get(url: str, **kwargs: object) -> _Response:
        verify_by_feed[url] = kwargs.get("verify", True)  # absent is the default of requests: verified
        return _Response(_one_entry(source_by_url[url]))

    monkeypatch.setattr(etl.requests, "get", fake_get)

    etl.main()

    assert verify_by_feed == dict.fromkeys(etl.FEEDS.values(), True)  # every feed once, none with the check off
