"""The handlers of ``src/api/public.py`` quote local errors alone: their lines stay as they are (T-479).

Every handler of the module reads files under ``data/`` and makes no request, and none builds a model out of what a record holds:
asked over doubles that held a made-up address with its key in seventeen shapes, none raised an error whose message quoted it.
What they raise is local: the decoder, the reader of JSON, the type of a payload, a record that is not an object. So the line of
the log and the ``detail`` the client receive stay, with the message of the error as the exception holds it. The five ``detail``
lines are on ``ALLOWED`` of ``Tests/unit/test_log_types_platform.py``.

These tests were green before that decision and still are: they pin what stays. The day a line changes, they change with it and
its entry leaves ``ALLOWED``. Every double holds the made-up address and its key: no line and no answer may.
"""

import json
import logging
from httpx import Response
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.api.public as public_api
from src.api.main import app

client = TestClient(app)

LOGGER = public_api.logger.name  # read off the module (T-491): every use below follows a rename of its logger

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


def _write_bytes(data_dir: Path, relative: str, payload: bytes) -> None:
    """Write ``payload`` as it is under the data root of the doubles."""
    target = data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)


def _said(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """What the logger of the module said at ``level``."""
    return [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == level]


def _nothing_of_the_address(caplog: pytest.LogCaptureFixture, response: Response) -> None:
    """No record at any level and no answer holds the address or the key the doubles hold."""
    for record in caplog.records:
        assert HOST not in record.getMessage() and KEY not in record.getMessage(), record.getMessage()
    assert HOST not in response.text and KEY not in response.text, response.text


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Path:
    """The data root of the public API is a folder under ``tmp_path``, and every level of its logger reaches the records."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    monkeypatch.setattr(public_api, "_get_data_dir", lambda: tmp_path)
    return tmp_path


def test_markets_quotes_the_decoder_alone(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The file of the markets is cut inside the address: the line and the ``detail`` say what the decoder said, and nothing of the file."""
    _write_bytes(data_dir, public_api.MARKETS_FILE, CUT)

    response = client.get("/api/v1/markets")

    said = decoder_says(CUT)
    assert response.status_code == 500 and response.json() == {"detail": said}
    assert _said(caplog, logging.ERROR) == [f"Error fetching markets: {said}"]
    _nothing_of_the_address(caplog, response)


def test_radar_skips_its_unreadable_file_and_keeps_the_message(data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """One source of the radar, whose file cannot be read: the route answers with nothing, and one WARNING names the file and the decoder."""
    monkeypatch.setattr(public_api, "RADAR_SOURCES", [{"key": "made_up", "files": ["news/made_up_latest.json"], "category": "Made up"}])
    _write_bytes(data_dir, "news/made_up_latest.json", CUT)

    response = client.get("/api/v1/radar")

    said = decoder_says(CUT)
    assert response.status_code == 200 and response.json() == {"generated_at": None, "count": 0, "items": []}
    assert _said(caplog, logging.WARNING) == [f"Skipping unreadable radar file news/made_up_latest.json: {said}"]
    _nothing_of_the_address(caplog, response)


def test_freshness_quotes_the_type_of_the_payload_alone(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The file of the freshness summary is nothing but the address: the line and the ``detail`` name the type of the payload."""
    _write_bytes(data_dir, public_api.FRESHNESS_FILE, json.dumps(KEYED).encode())

    response = client.get("/api/v1/freshness")

    said = "Unexpected freshness payload type: str"
    assert response.status_code == 500 and response.json() == {"detail": said}
    assert _said(caplog, logging.ERROR) == [f"Error fetching freshness: {said}"]
    _nothing_of_the_address(caplog, response)


def test_digest_quotes_the_type_of_the_payload_alone(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The file of the digest is a list that holds the address: the line and the ``detail`` name the type of the payload."""
    _write_bytes(data_dir, public_api.DIGEST_FILE, json.dumps([KEYED]).encode())

    response = client.get("/api/v1/digest")

    said = "Unexpected digest payload type: list"
    assert response.status_code == 500 and response.json() == {"detail": said}
    assert _said(caplog, logging.ERROR) == [f"Error fetching digest: {said}"]
    _nothing_of_the_address(caplog, response)


def test_security_kev_quotes_the_error_of_a_record_that_is_no_list(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The envelope of the security file holds an ``items`` that is not a list: the line and the ``detail`` say what Python said of it."""
    _write_bytes(data_dir, public_api.SECURITY_FILE, json.dumps({"items": 5, "made": KEYED}).encode())

    response = client.get("/api/v1/security/kev")

    said = "object of type 'int' has no len()"
    assert response.status_code == 500 and response.json() == {"detail": said}
    assert _said(caplog, logging.ERROR) == [f"Error fetching security KEV: {said}"]
    _nothing_of_the_address(caplog, response)


def test_valencia_events_quotes_the_type_of_the_payload_alone(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The file of the events holds an ``events`` that is not a list: the line and the ``detail`` name the type of the payload."""
    _write_bytes(data_dir, public_api.VALENCIA_EVENTS_FILE, json.dumps({"events": KEYED, "made": KEYED}).encode())

    response = client.get("/api/v1/valencia/events")

    said = "Unexpected Valencia events payload type: str"
    assert response.status_code == 500 and response.json() == {"detail": said}
    assert _said(caplog, logging.ERROR) == [f"Error fetching Valencia events: {said}"]
    _nothing_of_the_address(caplog, response)


def test_the_aid_skips_its_unreadable_file_and_keeps_the_message(data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """One portal of the aid, whose file cannot be read: the route answers with nothing, and one WARNING names the file and the decoder."""
    monkeypatch.setattr(public_api, "AID_SOURCES", [{"key": "made_up", "file": "made_up_latest.json", "territory": "espana"}])
    _write_bytes(data_dir, f"{public_api.AID_FILE_DIR}/made_up_latest.json", CUT)

    response = client.get("/api/v1/spanish-aid/records")

    said = decoder_says(CUT)
    assert response.status_code == 200 and response.json() == {"generated_at": None, "count": 0, "items": []}
    assert _said(caplog, logging.WARNING) == [f"Skipping unreadable aid file made_up_latest.json: {said}"]
    _nothing_of_the_address(caplog, response)
