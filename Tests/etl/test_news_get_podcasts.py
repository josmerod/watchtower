"""Podcasts: a run that reads nothing ends with an error and keeps the previous files (the T-362 / T-363 rule).

The module reads its feeds into one file. A feed that fails is logged and skipped as before; a run fails only when no
feed gave an episode. Until the change such a run logged a warning and exited 0, and the cycle said SUCCESS.

No test touches the network: ``requests.get`` is faked. No test reads or writes a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_podcasts as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
PREVIOUS = b'[{"title": "yesterday"}]\n'
FIRST = next(iter(etl.PODCAST_FEEDS))  # the first feed of the dictionary
FOLDERS = ("data", "podcasts")


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Podcast</title><link>https://example.com/</link><description>episodes</description>' + "".join(items) + "</channel></rss>"
    ).encode("utf-8")


def _episode(source: str) -> str:
    """One ``<item>``: an episode named after its feed, so that no two feeds share one."""
    link = f"https://example.com/{source}"
    return f"<item><title>Episode of {source}</title><link>{link}</link><guid>{link}</guid><pubDate>{PUBLISHED}</pubDate></item>"


class _Response:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


def _answer(monkeypatch: pytest.MonkeyPatch, answers: dict[str, bytes | type[Exception]]) -> list[str]:
    """Make ``requests.get`` give each URL its answer, a feed in bytes or an error to raise. Returns what was asked, in order."""
    asked: list[str] = []

    def get(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> _Response:
        asked.append(url)
        answer = answers[url]
        if isinstance(answer, type):
            raise answer("no answer")
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", get)
    return asked


def _healthy(overrides: dict[str, bytes | type[Exception]]) -> dict[str, bytes | type[Exception]]:
    """Every feed with one episode of its own, except the ones in ``overrides``."""
    return {url: _rss(_episode(source)) for source, url in etl.PODCAST_FEEDS.items()} | overrides


def _previous(root: Path) -> Path:
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root.joinpath(*FOLDERS)
    folder.mkdir(parents=True)
    for name in ("podcasts_latest.json", "podcasts_latest.csv"):
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == ["podcasts_latest.csv", "podcasts_latest.json"]  # no timestamped copy of a failed run
    for name in ("podcasts_latest.json", "podcasts_latest.csv"):
        assert (folder / name).read_bytes() == PREVIOUS


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the podcasts tests never touch the network")

    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every path the module resolves lands under ``tmp_path``: its own project root, and the one of ``ensure_directories``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting."""
    pauses: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Every feed refuses the connection: each is tried three times, nothing is read and the run fails."""
    folder = _previous(root)
    asked = _answer(monkeypatch, dict.fromkeys(etl.PODCAST_FEEDS.values(), requests.ConnectionError))

    with pytest.raises(RuntimeError, match="Podcasts ETL read nothing"):
        etl.main()

    assert asked == [url for url in etl.PODCAST_FEEDS.values() for _ in range(3)]  # three attempts per feed
    assert len(sleeps) == 2 * len(etl.PODCAST_FEEDS)  # the pause before the second and the third attempt, per feed
    _assert_kept(folder)


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_failed_feed_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], broken: str) -> None:
    """The other feeds are saved: one dead feed is not a dead source."""
    _previous(root)
    dead_url = etl.PODCAST_FEEDS[FIRST]
    _answer(monkeypatch, _healthy({dead_url: requests.ConnectionError if broken == "raises" else _rss()}))

    etl.main()

    saved = json.loads(root.joinpath(*FOLDERS, "podcasts_latest.json").read_text(encoding="utf-8"))
    assert len(saved) == len(etl.PODCAST_FEEDS) - 1 and FIRST not in {episode["source"] for episode in saved}


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Every feed answers, with nothing in it: tried three times each, as before, and then the run fails instead of exiting 0."""
    folder = _previous(root)
    asked = _answer(monkeypatch, {url: _rss() for url in etl.PODCAST_FEEDS.values()})

    with pytest.raises(RuntimeError, match="Podcasts ETL read nothing"):
        etl.main()

    assert asked == [url for url in etl.PODCAST_FEEDS.values() for _ in range(3)]
    _assert_kept(folder)


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    _answer(monkeypatch, _healthy({}))

    etl.main()

    folder = root.joinpath(*FOLDERS)
    latest = folder / "podcasts_latest.json"
    saved = json.loads(latest.read_text(encoding="utf-8"))
    assert len(saved) == len(etl.PODCAST_FEEDS) == 17  # one episode per feed
    (first, *_) = saved
    link = f"https://example.com/{FIRST}"
    assert first["title"] == f"Episode of {FIRST}" and first["url"] == link and first["source"] == FIRST and first["published_at"] == PUBLISHED
    assert {key: value for key, value in first["metadata"].items() if key != "processed_at"} == {"api_source": "rss", "episode_id": link, "feed_source": etl.PODCAST_FEEDS[FIRST]}
    (dated,) = list(folder.glob("podcasts_2*.json"))
    assert dated.read_bytes() == latest.read_bytes()
    assert (folder / "podcasts_latest.csv").read_bytes() != PREVIOUS and len(list(folder.glob("podcasts_2*.csv"))) == 1


def test_every_feed_is_asked_over_tls() -> None:
    """No feed of the list is plain ``http://``: what a request carries in the clear can be read and changed on the way (T-381).

    The ADHD Experts feed was the last one. Its address answers over TLS, so the module asks it over ``https://``.
    """
    assert [source for source, url in etl.PODCAST_FEEDS.items() if not url.startswith("https://")] == []
    assert etl.PODCAST_FEEDS["ADHDExperts"] == "https://feeds.libsyn.com/44408/rss"


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _answer(monkeypatch, _healthy({}))
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    saved = json.loads(root.joinpath(*FOLDERS, "podcasts_latest.json").read_text(encoding="utf-8"))
    assert {episode["metadata"]["processed_at"] for episode in saved} == {"2026-12-05T12:00:00+00:00"} and len(saved) == len(etl.PODCAST_FEEDS)


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _answer(monkeypatch, _healthy({}))

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Podcasts ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Podcasts ETL process: OSError"


def test_the_lines_of_a_feed_that_cannot_be_read_name_the_feed_and_the_type_of_the_error_and_never_an_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The lines of the attempts and of the giving up interpolated the error of the request, and named the feed by its address.
    They name the feed and the type of the error: the message quotes an address."""
    dead_url = etl.PODCAST_FEEDS[FIRST]

    def get(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> _Response:
        if url == dead_url:
            raise requests.ConnectionError(MARK)
        (source, *_) = [source for source, feed in etl.PODCAST_FEEDS.items() if feed == url]
        return _Response(_rss(_episode(source)))

    monkeypatch.setattr(etl.requests, "get", get)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    episodes = etl.get_podcast_episodes()

    assert len(episodes) == len(etl.PODCAST_FEEDS) - 1  # the other feeds are read as before
    assert sleeps == [5, 5]
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == [f"Attempt {attempt}/3 failed for {FIRST}: ConnectionError" for attempt in (1, 2, 3)] + [f"Error fetching podcast feed {FIRST} after 3 attempts: ConnectionError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)
