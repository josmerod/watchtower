"""The handler of ``src/api/search.py`` quotes a local error alone: its line stays as it is (T-479).

The search reads the index, and the index reads files under ``data/`` and makes no request: it skips a file it cannot read with a
WARNING of its own (``src/services/content_search.py``, a local quote as well) and turns every field of a record into a string,
so the model of an item cannot fail. Nothing today raises an error whose message carries an address: asked over doubles that held
a made-up address with its key in seventeen shapes, the route raised none. So the line of the log and the ``detail`` the client
receives stay, with the message of the error as the exception holds it. The ``detail`` line is on ``ALLOWED`` of
``Tests/unit/test_log_types_platform.py``.

These tests were green before that decision and still are: they pin what stays.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import src.api.search as search_api
from src.api.main import app
from src.services import content_search
from src.services.content_search import ContentSearchIndex

client = TestClient(app)

# Both read off their module (T-491): every use below follows a rename of either logger
LOGGER = search_api.logger.name
INDEX_LOGGER = content_search.logger.name

# Made up: the host and the key.
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
KEYED = f"https://{HOST}/m?key={KEY}"
CUT = f'{{"made": "{KEYED}"'.encode()  # JSON cut inside the address: the reader of JSON fails on it


def decoder_says(payload: bytes) -> str:
    """What the reader of JSON says of ``payload``: the message of its error, as the exception holds it."""
    try:
        json.loads(payload.decode("utf-8"))
    except json.JSONDecodeError as error:
        return str(error)
    raise AssertionError("the double is valid JSON")


def _write(data_dir: Path, relative: str, payload: bytes) -> None:
    """Write ``payload`` as it is under the data root of the index."""
    target = data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)


def _loud(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """What the route and its index said at WARNING or above: the logger and the message."""
    return [(record.name, record.getMessage()) for record in caplog.records if record.name in {LOGGER, INDEX_LOGGER} and record.levelno >= logging.WARNING]


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Path:
    """The index of the search is bound to a folder under ``tmp_path``, and every level of both loggers reaches the records."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    caplog.set_level(logging.DEBUG, logger=INDEX_LOGGER)
    monkeypatch.setattr(search_api, "_get_index", lambda: ContentSearchIndex(data_dir=tmp_path))
    return tmp_path


def test_a_file_the_index_cannot_read_is_skipped_and_the_route_answers(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A file of a collection is cut inside the address: the index skips it with one WARNING of its own, and the search answers
    with nothing. The route logs no error."""
    _write(data_dir, "news/techcrunch_latest.json", CUT)

    response = client.get("/api/v1/search", params={"q": "made"})

    said = decoder_says(CUT)
    assert response.status_code == 200 and response.json() == {"query": "made", "count": 0, "items": []}
    assert _loud(caplog) == [(INDEX_LOGGER, f"Skipping unreadable search file techcrunch_latest.json: {said}")]
    for _, text in _loud(caplog):
        assert HOST not in text and KEY not in text, text


def test_a_record_whose_fields_are_not_strings_fails_no_model(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A record whose title is an object and whose link is a list, the link with its key: the index turns both into strings, the
    model of an item does not fail, and the search answers the record. Nothing is logged at WARNING or above."""
    _write(data_dir, "news/techcrunch_latest.json", json.dumps([{"title": {"href": KEYED}, "link": [KEYED], "published": "2026-12-01T00:00:00Z"}]).encode())

    response = client.get("/api/v1/search", params={"q": "href"})

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1 and body["items"][0]["kind"] == "news"
    assert _loud(caplog) == []


def test_a_local_error_of_the_index_keeps_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The index raises a local error: the line and the ``detail`` keep its message as the exception holds it. The index is a
    double: the real one skips what it cannot read and raises nothing."""
    failure = OSError("no such section")  # a local message: no address in it

    class Refuses:
        def search(self, query: str, limit: int = 25) -> list[dict[str, Any]]:
            raise failure

    monkeypatch.setattr(search_api, "_get_index", Refuses)

    response = client.get("/api/v1/search", params={"q": "made"})

    assert response.status_code == 500 and response.json() == {"detail": "no such section"}
    errors = [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == logging.ERROR]
    assert errors == ["Error running content search for 'made': no such section"]
