"""Kagi RSS ETL: a run that could read no feed fails instead of ending with exit code 0.

Six feeds go into six files, and until now ``main()`` logged every error and ended with exit code 0, so the cycle said ``SUCCESS`` while the previous files grew old. One feed that cannot be read costs that feed alone; only a run that reads nothing at all is a failed one, and it keeps the previous files.

A second defect, found by the agents of PR 108: ``save_kagi_articles`` logged a JSON file it could not write and went on, so the run ended with exit code 0 as well. Now a JSON write that fails ends the run: nothing is written after it. The CSV copy next to each JSON file has no reader in the repository: a CSV write that fails is still only logged, and the run goes on.

No test touches the network: ``feedparser.parse``, which makes the requests, is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import logging
import time
import urllib.error
from pathlib import Path

import feedparser
import pytest

from src.etl.news import news_get_kagi as etl
from src.utils import file_system

FEEDS = etl.KAGI_RSS_FEEDS
URLS = list(FEEDS.values())
_parse = feedparser.parse  # the real one, kept before a test replaces it
ONE_ITEM = "<item><title>One entry</title><link>https://example.com/one</link><pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate><description>A summary</description></item>"


def _feed(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``; no item gives a feed without entries."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A feed for the tests</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(items)}</channel></rss>"
    ).encode()


def _refused() -> feedparser.FeedParserDict:
    """What feedparser answers when its own request fails (an unreachable host, a timeout): a bozo feed without an entry; it raises nothing."""
    feed = feedparser.FeedParserDict(bozo=True, entries=[], feed=feedparser.FeedParserDict(), headers={})
    feed.bozo_exception = urllib.error.URLError("[Errno 11001] getaddrinfo failed>")  # ``URLError`` prints its reason inside ``<urlopen error ...>``
    return feed


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, bytes | Exception | feedparser.FeedParserDict]) -> list[str]:
    """Make ``feedparser.parse`` answer each feed address with ``answers[address]``; returns the addresses asked, in order."""
    calls: list[str] = []

    def fake_parse(url: str) -> feedparser.FeedParserDict:
        calls.append(url)
        answer = answers[url]
        if isinstance(answer, Exception):
            raise answer
        return _parse(answer) if isinstance(answer, bytes) else answer

    monkeypatch.setattr(etl.feedparser, "parse", fake_parse)
    return calls


@pytest.fixture(autouse=True)
def isolated_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path the script resolves lands under tmp_path, so nothing is read or written under the checkout."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)  # ensure_directories() resolves its relative paths there too
    return tmp_path


@pytest.fixture
def no_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting; returns the seconds asked."""
    pauses: list[float] = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    return pauses


def _files(root: Path) -> dict[str, bytes]:
    """Every file under ``data/`` of ``root`` with its bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in (root / "data").rglob("*") if path.is_file()}


def _previous(root: Path) -> dict[str, bytes]:
    """The files of the last run that read something: one JSON and one CSV per category; returns what is under ``data/``."""
    for category in FEEDS:
        folder = root / "data" / f"kagi_{category}"
        folder.mkdir(parents=True)
        (folder / f"kagi_{category}.json").write_bytes(b'[{"title": "the article of yesterday"}]\r\n')
        (folder / f"kagi_{category}.csv").write_bytes(b"title,url\r\nthe article of yesterday,https://example.com/yesterday\r\n")
    return _files(root)


def test_a_failed_request_of_every_feed_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, {url: _refused() for url in URLS})

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match="Kagi ETL read nothing"):
        etl.main()

    assert calls == URLS  # one request per feed: feedparser answers a failed request with an empty feed, and the ETL does not retry that
    assert no_waits == [1.0] * len(URLS)  # the pause between two feeds, and nothing else
    assert "Error parsing feed from Kagi ai: <urlopen error [Errno 11001] getaddrinfo failed>" in caplog.text  # the cause stays in the log
    assert _files(tmp_path) == previous


def test_a_feed_that_raises_out_of_feedparser_is_tried_three_times_and_the_run_still_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    """What feedparser lets through (a connection the server closes) goes through the ETL's own retry loop; the run fails when no feed could be read."""
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, {url: ConnectionResetError("Remote end closed connection without response") for url in URLS})

    with pytest.raises(RuntimeError, match="Kagi ETL read nothing"):
        etl.main()

    assert all(calls.count(url) == 3 for url in URLS)  # the ETL's own loop: three attempts, five seconds apart
    assert no_waits == [5.0, 5.0, 1.0] * len(URLS)
    assert _files(tmp_path) == previous


def test_feeds_without_entries_fail_the_run_and_keep_the_previous_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, {url: _feed() for url in URLS})

    with pytest.raises(RuntimeError, match="Kagi ETL read nothing"):
        etl.main()

    assert calls == URLS and no_waits == [1.0] * len(URLS)  # the feeds answered: one request each
    assert _files(tmp_path) == previous


def test_one_feed_that_cannot_be_read_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    """The other five feeds are saved and the run ends well; the two files of the sixth stay as they were."""
    previous = _previous(tmp_path)
    refused = FEEDS["ai"]
    _serve(monkeypatch, {url: (_refused() if url == refused else _feed(ONE_ITEM)) for url in URLS})

    etl.main()

    files = _files(tmp_path)
    assert len(files) == len(previous)  # nothing else was written
    for name in ("data/kagi_ai/kagi_ai.json", "data/kagi_ai/kagi_ai.csv"):
        assert files[name] == previous[name]
    assert [json.loads(files[f"data/kagi_{category}/kagi_{category}.json"])[0]["title"] for category in FEEDS if category != "ai"] == ["One entry"] * (len(FEEDS) - 1)


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float]):
    _serve(monkeypatch, {url: _feed(ONE_ITEM) for url in URLS})

    etl.main()

    folder = tmp_path / "data" / "kagi_ai"
    (article,) = json.loads((folder / "kagi_ai.json").read_text(encoding="utf-8"))
    assert {key: value for key, value in article.items() if key != "metadata"} == {
        "title": "One entry",
        "url": "https://example.com/one",
        "source": "kagi_ai",
        "published_at": "Sat, 05 Dec 2026 10:00:00 +0000",
        "category": "ai",
        "description": "A summary",
    }
    assert {key: value for key, value in article["metadata"].items() if key != "processed_at"} == {"api_source": "kagi_rss", "feed_category": "ai", "author": "", "tags": []}
    assert (folder / "kagi_ai.csv").read_text(encoding="utf-8").startswith("title,url,source,published_at,category,description,metadata")
    assert sorted(_files(tmp_path)) == sorted(f"data/kagi_{category}/kagi_{category}.{suffix}" for category in FEEDS for suffix in ("json", "csv"))


def test_a_json_file_that_cannot_be_written_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """The JSON file is the one every reader opens. Until now a write that failed was logged and the run went on: exit code 0, the previous file in place and older each cycle."""
    previous = _previous(tmp_path)
    _serve(monkeypatch, {url: _feed(ONE_ITEM) for url in URLS})
    real_open = open

    def refusing_open(file, *args, **kwargs):
        if str(file).endswith(".json"):
            raise OSError("disk full")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(etl, "open", refusing_open, raising=False)  # the ``open`` the module calls is the builtin

    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(OSError, match="disk full"):
        etl.main()

    assert "Error saving Kagi business articles to JSON: disk full" in caplog.text  # the line that names the file is kept
    assert _files(tmp_path) == previous  # nothing was written: the run stopped at its first file


def test_a_csv_file_that_cannot_be_written_is_still_only_logged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture):
    """Nothing in the repository reads the CSV copy, so a CSV write that fails costs the copy alone: it is logged, the six JSON files are saved and the run ends well, as before."""
    import pandas as pd

    def refusing_to_csv(self, *args, **kwargs):
        raise OSError("disk full")

    _serve(monkeypatch, {url: _feed(ONE_ITEM) for url in URLS})
    monkeypatch.setattr(pd.DataFrame, "to_csv", refusing_to_csv)

    with caplog.at_level(logging.ERROR, logger=etl.logger.name):
        etl.main()

    errors = sorted(record.getMessage() for record in caplog.records if record.levelname == "ERROR")
    assert errors == sorted(f"Error saving Kagi {category} articles to CSV: disk full" for category in FEEDS)  # one per category, and nothing else: the run did not fail
    files = _files(tmp_path)
    assert sorted(files) == sorted(f"data/kagi_{category}/kagi_{category}.json" for category in FEEDS)  # no CSV was written
    assert all(json.loads(files[f"data/kagi_{category}/kagi_{category}.json"])[0]["title"] == "One entry" for category in FEEDS)
