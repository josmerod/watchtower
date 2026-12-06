"""Ask HN (``news_get_hackernews_ask``): a run that reads nothing ends with an error and keeps the previous files (T-362 / T-363).

The module reads the Ask HN stories of the official API: one request for the list, then one per story, and it keeps
the stories whose title starts with "Ask HN:". Until the change a failed request, and a list that gave no post, ended
the run with a log line and exit code 0, and the cycle said SUCCESS.

A run that reads part of the list keeps what it read and says the rest (T-381): one ERROR line per story lost, with
the class of its error and never the address its message quotes, one line with the count, and a failure when nothing
at all could be saved. Until that change each loss was a WARNING and an empty result was saved over the previous files.

No test touches the network: the session is faked. No test reads or writes a real ``data/``: the project root is
``tmp_path``.

The freshness watcher reads ``created_at`` as UTC (T-390): the stamp is the instant of the post in UTC, and the age of a
post is counted on that clock, whatever the clock of the machine. The tests of that hand the module a ``datetime`` whose
clock is Madrid's (``Tests.etl.clocks``), because the zone of the machine that runs the tests is not decided here.
"""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_hackernews_ask as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

API = "https://hacker-news.firebaseio.com/v0"
LIST_URL = f"{API}/askstories.json"
STORY_TIME = 1767229200
STORY = {"id": 7, "title": "Ask HN: How do you test a feed?", "by": "alice", "score": 10, "descendants": 5, "time": STORY_TIME, "type": "story", "kids": [8, 9]}
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["hackernews_ask_latest.csv", "hackernews_ask_latest.json"]


class _Response:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self.payload


class _Session:
    """The API: one answer per URL, a JSON value or an error to raise. It records what was asked, in order.

    An error is given as a class (raised with a fixed message) or as an instance, ready raised with the message a real one carries.
    """

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def get(self, url: str, timeout: int | None = None) -> _Response:
        self.asked.append(url)
        answer = self.answers[url]
        if isinstance(answer, type):
            raise answer("no answer")
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)


def _api(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> _Session:
    """Make ``create_session()`` return a session that answers from ``answers``."""
    session = _Session(answers)
    monkeypatch.setattr(etl, "create_session", lambda: session)
    return session


def _previous(root: Path) -> Path:
    """The two ``_latest`` files of the last good run. A failed run must leave every one as it is."""
    folder = root / "data" / "hackernews_ask"
    folder.mkdir(parents=True)
    for name in NAMES:
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == NAMES  # no timestamped copy of a failed run
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the Ask HN tests never touch the network")

    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every path the module resolves lands under ``tmp_path``: its own project root, and the one of ``ensure_directories``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


@pytest.fixture
def no_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The module pauses between stories: no pause here."""
    pauses: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """Until the change the fetch caught the error, logged it and returned an empty list, and the run exited 0."""
    folder = _previous(root)
    session = _api(monkeypatch, {LIST_URL: requests.ConnectionError})

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert session.asked == [LIST_URL]  # the module has no retry of its own: one attempt
    _assert_kept(folder)


def test_a_list_without_stories_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """The request succeeds and the list is empty: nothing to read, and the run says so."""
    folder = _previous(root)
    session = _api(monkeypatch, {LIST_URL: []})

    with pytest.raises(RuntimeError, match="Hacker News Ask ETL read nothing"):
        etl.main()

    assert session.asked == [LIST_URL]
    _assert_kept(folder)


def test_a_list_whose_every_story_fails_to_load_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """The list came, but no story could be read: each failure is logged, and a run that reads nothing still fails."""
    folder = _previous(root)
    session = _api(monkeypatch, {LIST_URL: [1, 2], f"{API}/item/1.json": requests.HTTPError, f"{API}/item/2.json": requests.HTTPError})

    with pytest.raises(RuntimeError, match="Hacker News Ask ETL read nothing"):
        etl.main()

    assert session.asked == [LIST_URL, f"{API}/item/1.json", f"{API}/item/2.json"]
    _assert_kept(folder)


def test_a_list_with_one_story_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    _api(monkeypatch, {LIST_URL: [7], f"{API}/item/7.json": STORY})

    etl.main()

    folder = root / "data" / "hackernews_ask"
    latest = folder / "hackernews_ask_latest.json"
    (post, *_) = json.loads(latest.read_text(encoding="utf-8"))
    assert set(post) == {
        "id",
        "title",
        "url",
        "text",
        "author",
        "score",
        "comments_count",
        "time",
        "created_at",
        "type",
        "kids",
        "fetched_at",
        "hours_since_posted",
        "engagement_score",
        "category",
        "discussion_quality",
        "freshness",
        "priority_score",
        "has_question",
        "is_trending",
        "platform",
        "text_length",
    }
    assert {
        key: post[key]
        for key in (
            "id",
            "title",
            "url",
            "text",
            "author",
            "score",
            "comments_count",
            "time",
            "created_at",
            "type",
            "kids",
            "engagement_score",
            "category",
            "discussion_quality",
            "freshness",
            "priority_score",
            "platform",
            "text_length",
            "has_question",
            "is_trending",
        )
    } == {
        "id": 7,
        "title": "Ask HN: How do you test a feed?",
        "url": "https://news.ycombinator.com/item?id=7",
        "text": "",
        "author": "alice",
        "score": 10,
        "comments_count": 5,
        "time": STORY_TIME,
        "created_at": datetime.fromtimestamp(STORY_TIME, UTC).isoformat(),  # the instant of the post, in UTC
        "type": "story",
        "kids": [8, 9],
        "engagement_score": 20,  # the score and two points per comment
        "category": "general",  # no keyword of the module in the title
        "discussion_quality": "low",
        "freshness": "older",  # posted on 2026-01-01
        "priority_score": 20,
        "platform": "hackernews_ask",
        "text_length": 0,
        "has_question": True,  # "how"
        "is_trending": False,
    }
    assert no_waits == [0.1]  # the pause after a story
    (dated_json,) = list(folder.glob("hackernews_ask_2*.json"))
    assert dated_json.read_bytes() == latest.read_bytes() and len(list(folder.glob("hackernews_ask_2*.csv"))) == 1
    assert (folder / "hackernews_ask_latest.csv").read_bytes() != PREVIOUS


def test_the_creation_date_names_the_instant_of_the_post_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]) -> None:
    """The API dates a post by a Unix time. Until the change the module wrote the hour of its own clock, without a zone, and the
    freshness watcher read that hour as UTC."""
    created = datetime.fromtimestamp(STORY_TIME, UTC)
    clock = madrid_clock(created + timedelta(days=2))
    assert clock.fromtimestamp(STORY_TIME).isoformat() != created.isoformat()  # the clock of the test is not UTC's
    monkeypatch.setattr(etl, "datetime", clock)
    session = _api(monkeypatch, {LIST_URL: [7], f"{API}/item/7.json": STORY})

    (post,) = etl.fetch_ask_hn_posts(session)

    moment = datetime.fromisoformat(post["created_at"])
    assert moment.tzinfo is not None and moment.utcoffset() == timedelta(0)  # the string names its zone, and it is UTC
    assert moment == created  # and it means the instant of the post
    assert datetime.fromisoformat(post["fetched_at"]) == created + timedelta(days=2)  # the time of the run is written in UTC too


def _post(created_at: str) -> dict:
    return {"id": 7, "title": "Ask HN: How do you test a feed?", "url": "https://news.ycombinator.com/item?id=7", "text": "", "author": "alice", "score": 10, "comments_count": 5, "time": STORY_TIME, "created_at": created_at, "type": "story", "kids": [8, 9]}


def test_the_age_of_a_post_is_counted_on_one_clock_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The age of a post decides its freshness. Until the change the post was dated in the local hour and read as UTC against the
    local hour of now: five hours and a half old came out as six and a half on a Madrid clock."""
    created = datetime.fromtimestamp(STORY_TIME, UTC)
    clock = madrid_clock(created + timedelta(hours=5.5))
    assert clock.now().isoformat() != clock.now(UTC).isoformat()  # the clock of the test is not UTC's
    monkeypatch.setattr(etl, "datetime", clock)

    (post,) = etl.process_ask_hn_posts([_post(created.isoformat())])

    assert post["hours_since_posted"] == 5.5 and post["freshness"] == "very_fresh"


def test_a_creation_date_without_a_zone_is_read_as_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    """A date without a zone is UTC everywhere (T-390): a post saved without one is not read in the hour of the machine."""
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime.fromtimestamp(STORY_TIME, UTC) + timedelta(hours=5)))

    (post,) = etl.process_ask_hn_posts([_post(datetime.fromtimestamp(STORY_TIME, UTC).replace(tzinfo=None).isoformat())])

    assert post["hours_since_posted"] == 5.0


# What requests says for a story it could not get: the class, and a message that quotes the address of the story.
STORY_HOST = "hacker-news.firebaseio.com"
REFUSED = requests.ConnectionError(f"HTTPSConnectionPool(host='{STORY_HOST}', port=443): Max retries exceeded with url: /v0/item/1.json (Caused by NameResolutionError)")
UNAVAILABLE = requests.HTTPError(f"503 Server Error: Service Unavailable for url: https://{STORY_HOST}/v0/item/2.json")


def _error_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the module wrote at ERROR level, one string per record."""
    return [record.getMessage() for record in caplog.records if record.name == "HackerNewsAskETL" and record.levelname == "ERROR"]


def test_the_stories_the_list_loses_are_counted_and_said_once_each_at_error_level(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """A list of three stories of which two cannot be read is not a clean run of one story: each story lost is said at ERROR level with
    the class of its error, and the run says how many of the list were lost. The rest is saved, as before.

    Until the change each failure was a WARNING with the whole message of the exception, which quotes the address of the story, and
    nothing counted them: a run that loaded one story and lost the rest looked like a good one.
    """
    _api(monkeypatch, {LIST_URL: [1, 2, 7], f"{API}/item/1.json": REFUSED, f"{API}/item/2.json": UNAVAILABLE, f"{API}/item/7.json": STORY})

    etl.main()

    saved = json.loads((root / "data" / "hackernews_ask" / "hackernews_ask_latest.json").read_text(encoding="utf-8"))
    assert [post["id"] for post in saved] == [7]  # what was read is saved
    errors = _error_lines(caplog)
    assert [line for line in errors if "story 1" in line and "ConnectionError" in line] and [line for line in errors if "story 2" in line and "HTTPError" in line]
    assert len([line for line in errors if "Could not read story" in line or "Could not process story" in line]) == 2  # one line per story lost, neither for the one that was read
    assert any(line.startswith("Could not read 2 of the 3 listed stories") and line.endswith("Ask HN posts read: 1") for line in errors)  # the count, in one line
    assert not any(STORY_HOST in line for line in errors)  # the class of the error, never the address it quotes


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_two_wrappers_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The wrapper of the fetch and the wrapper of the run logged the message of the error. They name its type: the message of a ``requests`` error
    quotes the address of the API (T-397)."""
    _previous(root)
    _api(monkeypatch, {LIST_URL: requests.ConnectionError(MARK)})

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert _error_lines(caplog) == ["Error fetching Ask HN posts: ConnectionError", "HackerNews Ask ETL failed: ConnectionError"]
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == "HackerNewsAskETL")


def test_a_post_that_cannot_be_processed_is_counted_and_said_at_error_level(caplog: pytest.LogCaptureFixture) -> None:
    """The second place a story is lost: the fetch gives a post and the processing fails on it. It is said at ERROR level and counted."""
    good = {"id": 7, "title": "Ask HN: How do you test a feed?", "created_at": "2026-01-01T00:00:00"}
    broken = {"id": 8, "title": "Ask HN: A post without a date the module understands", "created_at": "not a date"}

    processed = etl.process_ask_hn_posts([broken, good])

    assert [post["id"] for post in processed] == [7]
    errors = _error_lines(caplog)
    assert [line for line in errors if "post 8" in line and "ValueError" in line]
    assert any(line.startswith("Could not process 1 of the 2 posts read") and line.endswith("kept: 1") for line in errors)


def test_stories_that_are_read_but_none_can_be_processed_fail_the_run_and_keep_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, no_waits: list[float]) -> None:
    """The list gave a story and the processing cannot handle it: nothing would be saved. Until the change ``main()`` did not look at
    what the processing returned and wrote an empty list over the two files of the last good run.
    """
    folder = _previous(root)
    _api(monkeypatch, {LIST_URL: [7], f"{API}/item/7.json": {**STORY, "score": None}})  # a score the processing cannot add

    with pytest.raises(RuntimeError, match="Hacker News Ask ETL read nothing"):
        etl.main()

    _assert_kept(folder)
