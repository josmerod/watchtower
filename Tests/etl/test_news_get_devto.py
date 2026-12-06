"""Dev.to (``news_get_devto``): a run that reads nothing ends with an error and keeps the previous files (T-362 / T-363).

The module reads the top articles of the public API with one request. Until the change a failed request, after its
three attempts, and an answer without articles both ended the run with a log line and exit code 0, and the cycle said
SUCCESS.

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

from src.etl.news import news_get_devto as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

ARTICLE = {
    "title": "A post",
    "url": "https://dev.to/alice/a-post",
    "published_at": "2026-12-05T09:00:00Z",
    "user": {"username": "alice"},
    "positive_reactions_count": 12,
    "comments_count": 3,
    "tag_list": ["python", "testing"],
    "description": "Hello&nbsp;<b>world</b>",
}
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["devto.csv", "devto.json"]


class _Response:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self.payload


def _answer(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[str]:
    """Make ``requests.get`` answer with a JSON value, or raise when given an error class. Returns what was asked, in order."""
    asked: list[str] = []

    def get(url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: int | None = None) -> _Response:
        asked.append(url)
        if isinstance(answer, type):
            raise answer("no answer")
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", get)
    return asked


def _previous(root: Path) -> Path:
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root / "data" / "devto"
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
        raise AssertionError("the Dev.to tests never touch the network")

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


def test_a_failed_request_is_tried_three_times_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Until the change the loop logged the error of the third attempt and returned an empty list, and the run exited 0."""
    folder = _previous(root)
    asked = _answer(monkeypatch, requests.ConnectionError)

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert asked == [etl.API_URL] * 3  # the module's own loop: three attempts
    assert sleeps == [5, 5]  # the pause before the second and the third attempt
    _assert_kept(folder)


def test_an_answer_without_articles_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """The request succeeds and the API answers an empty list: nothing to read, and the run says so."""
    folder = _previous(root)
    asked = _answer(monkeypatch, [])

    with pytest.raises(RuntimeError, match=r"Dev.to ETL read nothing"):
        etl.main()

    assert asked == [etl.API_URL]
    _assert_kept(folder)


def test_an_answer_with_one_article_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _answer(monkeypatch, [ARTICLE])

    etl.main()

    folder = root / "data" / "devto"
    (article, *_) = json.loads((folder / "devto.json").read_text(encoding="utf-8"))
    assert {key: value for key, value in article.items() if key != "metadata"} == {
        "title": "A post",
        "url": "https://dev.to/alice/a-post",
        "source": "dev.to",
        "published_at": "2026-12-05T09:00:00Z",
        "author": "alice",
        "score": 12,
        "num_comments": 3,
        "tags": ["python", "testing"],
        "summary": "Hello world",  # the blurb is stored as plain text
    }
    assert set(article["metadata"]) == {"api_source", "processed_at"} and article["metadata"]["api_source"] == "devto_public_api"
    assert sleeps == []  # a healthy run never waits
    assert (folder / "devto.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == NAMES


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _answer(monkeypatch, [ARTICLE])
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    (article, *_) = json.loads((root / "data" / "devto" / "devto.json").read_text(encoding="utf-8"))
    assert article["metadata"]["processed_at"] == "2026-12-05T12:00:00+00:00"


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e!s}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _answer(monkeypatch, [ARTICLE])

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Dev.to ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Dev.to ETL process: OSError"


class _Unreadable:
    """An article no reader can look at: every lookup raises, with the address in the message."""

    def get(self, key: str, default: Any = None) -> Any:
        raise TypeError(MARK)


def test_the_lines_of_the_attempts_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Each attempt that failed interpolated the error of the request. The lines name its type: the message quotes the address."""

    def refusing(url: str, **kwargs: Any) -> _Response:
        raise requests.ConnectionError(MARK)

    monkeypatch.setattr(etl.requests, "get", refusing)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(requests.ConnectionError):
        etl.get_devto_articles()

    assert sleeps == [5, 5]
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Attempt 1/3 failed: ConnectionError", "Attempt 2/3 failed: ConnectionError", "Attempt 3/3 failed: ConnectionError", "Error fetching Dev.to data after 3 attempts: ConnectionError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)


def test_the_line_of_an_article_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An article the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    _answer(monkeypatch, [_Unreadable()])
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.get_devto_articles() == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error parsing Dev.to article: TypeError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)
