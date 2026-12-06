"""Hacker News (``news_get_ycombinator``): a run that reads nothing ends with an error and keeps the previous file (T-362 / T-363).

The module reads the top stories of the official API: one request for the list, then one per story. Until the change a
failed request, and a list that gave no story, ended the run with a log line and exit code 0, and the cycle said
SUCCESS.

No test touches the network: the session is faked. No test reads or writes a real ``data/``: the project root is
``tmp_path``.

The freshness watcher reads ``published_at`` as UTC (T-390): the stamp is the instant of the story in UTC, whatever the
clock of the machine. The tests of that hand the module a ``datetime`` whose clock is Madrid's
(``Tests.etl.clocks``), because the zone of the machine that runs the tests is not decided here.
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import requests
import tenacity

from src.etl.news import news_get_ycombinator as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

API = "https://hacker-news.firebaseio.com/v0"
LIST_URL = f"{API}/topstories.json"
STORY_TIME = 1767229200
STORY = {"id": 1, "title": "Show HN: A link", "url": "https://example.com/a", "time": STORY_TIME, "score": 42, "descendants": 7, "by": "alice"}
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["hackernews.csv", "hackernews.json"]


class _Response:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self.payload


class _Session:
    """The API: one answer per URL, a JSON value or an error to raise. It records what was asked, in order."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def get(self, url: str, timeout: int | None = None) -> _Response:
        self.asked.append(url)
        answer = self.answers[url]
        if isinstance(answer, type):
            raise answer("no answer")
        return _Response(answer)


def _api(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> _Session:
    """Make ``create_session()`` return a session that answers from ``answers``."""
    session = _Session(answers)
    monkeypatch.setattr(etl, "create_session", lambda: session)
    return session


def _previous(root: Path) -> Path:
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root / "data" / "hackernews"
    folder.mkdir(parents=True)
    for name in NAMES:
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == NAMES
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the Hacker News tests never touch the network")

    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every path the module resolves lands under ``tmp_path``: its own project root, and the one of ``ensure_directories``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


@pytest.fixture
def no_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The shared retry policy waits between attempts, and the module pauses between stories: neither waits here."""
    pauses: list[float] = []
    monkeypatch.setattr(etl.get_ycombinator_data.retry, "wait", tenacity.wait_none())
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def test_a_failed_request_is_tried_four_times_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """Until the change nothing reached the retry policy: the fetch caught the error and returned an empty list."""
    folder = _previous(root)
    session = _api(monkeypatch, {LIST_URL: requests.ConnectionError})

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert session.asked == [LIST_URL] * 4  # one attempt and three retries
    _assert_kept(folder)


def test_a_list_without_stories_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """The request succeeds and the list is empty: nothing to read, and the run says so."""
    folder = _previous(root)
    session = _api(monkeypatch, {LIST_URL: []})

    with pytest.raises(RuntimeError, match="Hacker News ETL read nothing"):
        etl.main()

    assert session.asked == [LIST_URL]
    _assert_kept(folder)


def test_a_list_whose_every_story_fails_to_load_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """The list came, but no story could be read: each failure is logged, and a run that reads nothing still fails."""
    folder = _previous(root)
    session = _api(monkeypatch, {LIST_URL: [1, 2], f"{API}/item/1.json": requests.ConnectionError, f"{API}/item/2.json": requests.ConnectionError})

    with pytest.raises(RuntimeError, match="Hacker News ETL read nothing"):
        etl.main()

    assert session.asked == [LIST_URL, f"{API}/item/1.json", f"{API}/item/2.json"]
    _assert_kept(folder)


def test_a_list_with_one_story_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    _api(monkeypatch, {LIST_URL: [1], f"{API}/item/1.json": STORY})

    etl.main()

    folder = root / "data" / "hackernews"
    (article,) = json.loads((folder / "hackernews.json").read_text(encoding="utf-8"))
    assert {key: value for key, value in article.items() if key != "metadata"} == {
        "title": "Show HN: A link",
        "url": "https://example.com/a",
        "source": "example.com",  # the domain of the link
        "published_at": datetime.fromtimestamp(STORY_TIME, UTC).isoformat(),  # the instant of the story, in UTC
    }
    assert {key: value for key, value in article["metadata"].items() if key != "processed_at"} == {
        "api_source": "hackernews_api",
        "hn_id": "1",
        "points": 42,
        "comments_url": "https://news.ycombinator.com/item?id=1",
        "comments_count": 7,
        "author": "alice",
    }
    assert no_waits == [0.05]  # the pause after a story
    assert (folder / "hackernews.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == NAMES


def test_the_publication_date_names_the_instant_of_the_story_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]) -> None:
    """The API dates a story by a Unix time. Until the change the module wrote the hour of its own clock, without a zone, and the
    freshness watcher read that hour as UTC: a story an hour or two older than it is."""
    published = datetime.fromtimestamp(STORY_TIME, UTC)
    clock = madrid_clock(published + timedelta(hours=2))
    assert clock.fromtimestamp(STORY_TIME).isoformat() != published.isoformat()  # the clock of the test is not UTC's
    monkeypatch.setattr(etl, "datetime", clock)
    _api(monkeypatch, {LIST_URL: [1], f"{API}/item/1.json": STORY})

    (article,) = etl.get_ycombinator_data()

    moment = datetime.fromisoformat(article["published_at"])
    assert moment.tzinfo is not None and moment.utcoffset() == timedelta(0)  # the string names its zone, and it is UTC
    assert moment == published  # and it means the instant of the story


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _api(monkeypatch, {LIST_URL: [1], f"{API}/item/1.json": STORY})
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    (article,) = json.loads((root / "data" / "hackernews" / "hackernews.json").read_text(encoding="utf-8"))
    assert article["metadata"]["processed_at"] == "2026-12-05T12:00:00+00:00"


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e!s}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _api(monkeypatch, {LIST_URL: [1], f"{API}/item/1.json": STORY})

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Hacker News ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Hacker News ETL process: OSError"


def test_the_wrapper_of_the_fetch_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The fetch has a wrapper of its own, which logged the message of the error with its traceback too (T-397). It wraps every request:
    the session is asked, and its first answer is the error."""

    class _Lost:
        def get(self, url: str, timeout: int | None = None) -> None:
            raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "create_session", lambda: _Lost())
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.get_ycombinator_data()

    lines = [record for record in caplog.records if record.getMessage().startswith("Error fetching data from Hacker News API: ")]
    assert [logging.Formatter("%(message)s").format(record) for record in lines] == ["Error fetching data from Hacker News API: OSError"]


class _SessionLosingOneStory(_Session):
    """The API that cannot answer the second story."""

    def get(self, url: str, timeout: int | None = None) -> _Response:
        if url.endswith("/item/2.json"):
            raise requests.ConnectionError(MARK)
        return super().get(url, timeout)


def test_the_line_of_a_story_that_cannot_be_read_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The story is lost and the rest of the list is read, as before. The line that says so interpolated the error of the request."""
    session = _SessionLosingOneStory({LIST_URL: [1, 2], f"{API}/item/1.json": STORY})
    monkeypatch.setattr(etl, "create_session", lambda: session)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert [article["hn_id"] for article in etl.get_ycombinator_data()] == ["1"]

    warnings = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "WARNING"]
    assert warnings == ["Error fetching story 2: ConnectionError"]
    assert MARK not in caplog.text


def test_the_line_of_an_article_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """An article no reader can look at is lost, as before. The line that says so interpolated the error."""

    class Unreadable:
        def get(self, key: str, default: Any = None) -> Any:
            raise TypeError(MARK)

    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.process_ycombinator_articles([Unreadable()]) == []

    errors = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert errors == ["Error processing article: TypeError"]
    assert MARK not in caplog.text
