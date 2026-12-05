"""Ask HN (``news_get_hackernews_ask``): a run that reads nothing ends with an error and keeps the previous files (T-362 / T-363).

The module reads the Ask HN stories of the official API: one request for the list, then one per story, and it keeps
the stories whose title starts with "Ask HN:". Until the change a failed request, and a list that gave no post, ended
the run with a log line and exit code 0, and the cycle said SUCCESS.

No test touches the network: the session is faked. No test reads or writes a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import socket
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_hackernews_ask as etl
from src.utils import file_system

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
        "created_at": datetime.fromtimestamp(STORY_TIME).isoformat(),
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
