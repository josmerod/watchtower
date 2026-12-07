"""The handlers of ``src/api/routers.py``: a line that may quote an error whose message carries an address says its class, and the
client receives that class, never the message (T-479).

Nine routes build ``UnifiedItem`` records out of the files under ``data/``. A record that fails the model raises pydantic's
``ValidationError``, whose message quotes the field as the model read it (what an ETL wrote: an address with its key can be in
it; pydantic cuts a long one in the middle and prints a short one whole) and always an address of the documentation of pydantic.
In those nine handlers the line of the log and the ``detail`` the client receives say ``error_text(e)``: the class alone.

``/benchmarks`` reads a local file and builds no model: its handler catches local exceptions alone (a record that is not an
object), and its two lines keep the message. That test was green before the change and still is: it pins what stays.

No test reads the checkout's ``data/``: every route is bound to a double under ``tmp_path``, and no path under ``data/`` is left
for it to read. No request is made: the routes are asked through ``TestClient``.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api import routers
from src.api.main import app
from src.services import data_loader

client = TestClient(app)

LOGGER = routers.logger.name  # read off the module (T-491): every use below follows a rename of its logger

# Made up: the host and the key. The record of a source that gives the link of a record as a list, and the link carries its key.
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
KEYED = f"https://{HOST}/a?key={KEY}"
RECORD = {"title": "A made-up title", "link": [KEYED], "published": "2026-12-01T00:00:00Z"}

# The nine routes that build ``UnifiedItem`` records: where they are asked, the word of their line, and the registry they read.
ROUTES = [
    ("/api/v1/news", "news", "NEWS_SOURCES_CONFIG"),
    ("/api/v1/knowledge-garden", "knowledge", "KNOWLEDGE_SOURCES_CONFIG"),
    ("/api/v1/games", "games", "GAMES_SOURCES_CONFIG"),
    ("/api/v1/arxiv", "arxiv", "ARXIV_SOURCES_CONFIG"),
    ("/api/v1/ai-platforms", "ai-platforms", "AI_PLATFORMS_SOURCES_CONFIG"),
    ("/api/v1/expanded", "expanded", "EXPANDED_SOURCES_CONFIG"),
    ("/api/v1/spanish-aid", "spanish-aid", "SPANISH_AID_SOURCES_CONFIG"),
    ("/api/v1/cloud-updates", "cloud-updates", "CLOUD_UPDATES_SOURCES_CONFIG"),
    ("/api/v1/valencia-local", "valencia-local", "VALENCIA_LOCAL_SOURCES_CONFIG"),
]


def _source(root: Path, *records: dict[str, Any]) -> dict[str, dict[str, str]]:
    """A registry of one source, ``made_up``, whose file under ``root`` holds ``records``."""
    path = root / "made_up_latest.json"
    path.write_text(json.dumps(list(records)), encoding="utf-8")
    return {"made_up": {"path": str(path), "name": "Made up"}}


def _errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What the logger of the module said at ERROR."""
    return [record for record in caplog.records if record.name == LOGGER and record.levelno == logging.ERROR]


@pytest.fixture(autouse=True)
def every_line(caplog: pytest.LogCaptureFixture) -> None:
    """Every level of the logger of the module reaches the records of the test."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)


@pytest.mark.parametrize(("path", "word", "config"), ROUTES, ids=[route[0] for route in ROUTES])
def test_a_record_that_fails_the_model_is_said_in_the_log_by_its_class_alone(path: str, word: str, config: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The record of the file makes the model fail (its link is a list where a string is wanted), and the message of that error
    quotes the list with its keyed address: the line says the class, and neither the address nor the key."""
    monkeypatch.setattr(routers, config, _source(tmp_path, RECORD))

    client.get(path)

    (record,) = _errors(caplog)
    text = record.getMessage()
    assert HOST not in text and KEY not in text, text
    assert text == f"Error fetching {word}: ValidationError"


@pytest.mark.parametrize(("path", "word", "config"), ROUTES, ids=[route[0] for route in ROUTES])
def test_the_client_receives_the_class_of_the_error_and_never_its_message(path: str, word: str, config: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The same failure: the answer is a 500 whose ``detail`` is the class of the error, and nothing of the message is in it."""
    monkeypatch.setattr(routers, config, _source(tmp_path, RECORD))

    response = client.get(path)

    assert response.status_code == 500
    assert HOST not in response.text and KEY not in response.text, response.text
    assert response.json() == {"detail": "ValidationError"}


@pytest.mark.parametrize(("path", "word", "config"), ROUTES, ids=[route[0] for route in ROUTES])
def test_a_local_error_keeps_its_message_in_the_log_and_in_the_detail(path: str, word: str, config: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The reader of the files refuses, with an error whose message is a local one: the line and the ``detail`` keep it, with the
    class. The reader is a double: the real one answers an empty list when a file cannot be read."""
    failure = PermissionError("no such section")  # a local message: no address in it

    def refuses(file_path: str, dedupe: Any = None) -> list[dict[str, Any]]:
        raise failure

    monkeypatch.setattr(routers, "load_data_from_file", refuses)
    monkeypatch.setattr(routers, config, {"made_up": {"path": "made_up.json", "name": "Made up"}})

    response = client.get(path)

    assert response.status_code == 500
    assert response.json() == {"detail": "PermissionError: no such section"}
    (record,) = _errors(caplog)
    assert record.getMessage() == f"Error fetching {word}: PermissionError: no such section"


def test_benchmarks_reads_a_local_file_alone_and_keeps_the_message_of_a_local_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """``/benchmarks`` builds no model: a record that is not an object raises a ``TypeError`` whose message is a local one, and
    the line and the ``detail`` keep it as the exception holds it. Green before the change and still: it pins what stays."""
    path = tmp_path / "made_up_latest.json"
    path.write_text(json.dumps([1]), encoding="utf-8")  # a record that is not an object
    registry = {"made_up": {"path": str(path), "name": "Made up", "dedupe": False}}  # as written: no dedupe touches the records
    monkeypatch.setattr(routers, "BENCHMARKS_SOURCES_CONFIG", registry)
    monkeypatch.setattr(data_loader, "BENCHMARKS_SOURCES_CONFIG", registry)  # where the reader looks the rule of a file up by its path

    response = client.get("/api/v1/benchmarks")

    kept = "'int' object does not support item assignment"  # the message as the exception holds it: the two lines stay as they are
    assert response.status_code == 500
    assert response.json() == {"detail": kept}
    (record,) = _errors(caplog)
    assert record.getMessage() == f"Error fetching benchmarks: {kept}"
