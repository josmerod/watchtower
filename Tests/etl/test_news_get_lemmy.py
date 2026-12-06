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
from pathlib import Path

import pytest
import requests
import tenacity

from src.etl.news import news_get_lemmy as etl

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
    caplog.set_level(logging.WARNING, logger="LemmyETL")

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())  # each community once: the failures are logged inside the fetch, so nothing propagates to retry
    lines = [record.getMessage() for record in caplog.records if record.name == "LemmyETL"]
    assert lines == [f"Could not fetch the Lemmy {community} feed: ConnectionError" for community in etl.FEEDS] + ["Lemmy ETL failed: RuntimeError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == "LemmyETL")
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
    lines = [record.getMessage() for record in caplog.records if record.name == "LemmyETL"]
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
