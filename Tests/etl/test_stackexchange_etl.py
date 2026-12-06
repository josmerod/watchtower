"""What the Stack Exchange ETL says of an error (T-410).

The ETL puts its key in the query string of the address it asks for, and the message of a failed request repeats the
whole address. Two of its lines printed that message: the one that says a site could not be fetched (``extract``) and
the one that says the run failed (``main``, with ``exc_info=True``: the traceback printed every message of the chain).

Each says now what ``error_text`` says: the class of the error with its HTTP status, and its message when the error is
a local one. The line of a failed run carries the frames of the error (``error_frames``) instead of a traceback, and
the run fails as before.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request
leaves this file: the session of the ETL is replaced, and the folders of the ETL go to the isolated root that
``Tests/etl/conftest.py`` gives every test.
"""

import logging
import time
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from src.etl.base import ETLError
from src.etl.expanded import stackexchange_etl
from src.etl.expanded.stackexchange_etl import StackExchangeETL
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
BASE = f"https://{HOST}/2.3"  # stands in for the API: the ETL builds the address it asks for from it
RUN_LOGGER = "StackExchangeETL"  # the name ``main`` gives its logger


def _refusal(address: str, **params: str) -> requests.exceptions.HTTPError:
    """The error a 503 leaves, as ``requests`` writes it: its message repeats the whole address asked for, its query string included."""
    asked = requests.Request("GET", address, params=params).prepare()
    answer = requests.Response()
    answer.status_code = 503
    answer.reason = "Service Unavailable"
    answer.url = asked.url
    with pytest.raises(requests.exceptions.HTTPError) as raised:
        answer.raise_for_status()
    return raised.value


class _SessionThatRefuses:
    """A session whose every request is refused, and which keeps what it was asked for."""

    def __init__(self) -> None:
        self.asked: list[requests.PreparedRequest] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> requests.Response:
        self.asked.append(requests.Request("GET", url, params=params).prepare())
        raise _refusal(self.asked[-1].url)


def _says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor the key, nor the reason of the answer: nothing of the message of the request error."""
    for text in texts:
        assert HOST not in text and KEY not in text and "Service Unavailable" not in text, text


def _etl_refusing_every_site() -> tuple[StackExchangeETL, _SessionThatRefuses]:
    """The ETL with one site, a made-up key, the made-up API and a session that refuses."""
    etl = StackExchangeETL(sites=["stackoverflow"], api_key=KEY, retry_delay=0)
    etl.base_url = BASE
    session = _SessionThatRefuses()
    etl._http_session = session
    return etl, session


def test_a_failed_request_of_one_site_is_logged_by_its_site_and_its_class_and_never_by_its_address_or_its_key(caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``extract``. The key travels in the query string of the address, and the message of the error repeats all of it."""
    etl, session = _etl_refusing_every_site()

    with caplog.at_level(logging.WARNING):
        etl.extract()

    assert len(session.asked) == 1 and f"key={KEY}" in session.asked[0].url  # the premise: the key is in the address
    said = [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to fetch site")]
    assert said == ["Failed to fetch site 'stackoverflow': HTTPError 503"]
    assert (etl.api_metrics.failed_requests, etl.api_metrics.successful_requests) == (1, 0)  # the count does not change
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))


def test_a_failed_run_is_logged_by_the_class_of_its_error_and_its_frames_and_still_fails(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``main``: what the base class raises when a stage keeps failing, frames included, and the run fails as before."""
    monkeypatch.setattr(time, "sleep", MagicMock())  # the pauses before each new attempt of the stage: nobody waits

    def refusing(self) -> list[dict[str, Any]]:
        raise _refusal(f"{BASE}/questions", site="stackoverflow", key=KEY)

    monkeypatch.setattr(StackExchangeETL, "extract", refusing)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ETLError) as failed:
            stackexchange_etl.main()

    assert str(failed.value) == "ETL process 'stackexchange' failed: HTTPError 503"
    lines = [record for record in caplog.records if record.getMessage().startswith("ETL failed")]
    assert len(lines) == 1
    line = lines[0]
    said = line.getMessage()
    assert said.startswith("ETL failed: ETLError: ETL process 'stackexchange' failed: HTTPError 503\nTraceback (most recent call last):\n")
    frames = [entry for entry in said.splitlines() if entry.startswith('  File "')]
    assert frames and any(entry.rstrip().endswith("in refusing") for entry in frames)  # where the error was raised
    assert said.rstrip("\n").endswith("src.exceptions.etl.ETLError: ETLError: ETL process 'stackexchange' failed: HTTPError 503")  # the class, then what error_text says
    assert line.exc_info is None  # no traceback object on the record either: it quotes every message of the chain
    _says_nothing_of_it(said, caplog.text, str(line.__dict__), StructuredFormatter().format(line))
