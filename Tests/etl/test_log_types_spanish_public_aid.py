"""What the modules of ``src/etl/spanish_public_aid`` say of a failed request (T-410): the type of the error, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it, and a traceback printed it again. Here the session of
the portal is doubled: ``get`` raises an error whose message holds a made-up address with a made-up key, or answers with a
status. The log is read then: no line at WARNING or above, nor anything captured, holds the address or the key; each line
names the class of the error; and the run ends as it ended before (the same exception, the same exit code).

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file,
and no file is written at all: the ETL is built with the four attributes its request reads.
"""

import logging
from typing import TypeVar
from urllib.parse import urlsplit

import pytest
import requests

from Tests.etl import etl_log_types_support as s
from src.etl.spanish_public_aid import _portal_base as portal
from src.utils.logging import StructuredFormatter, get_logger

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string

_Mistake = TypeVar("_Mistake", bound=BaseException)


def raised(error: _Mistake) -> _Mistake:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def no_answer() -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(ADDRESS).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the most recent call first."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


# --- The base of the portals: one polite GET, and the end of a run ---#

PORTAL = "toy"
LOGGER = f"ETL.{portal.AID_ETL_NAME}.{PORTAL}"  # the name the base class gives the logger of a portal
ATTEMPTS = portal.PORTAL_ATTEMPTS  # a network failure or a 5xx gets one attempt more


class _Session:
    """The session of a portal: every GET raises the one error it was given, or answers with the one status."""

    def __init__(self, answer: BaseException | int) -> None:
        self.answer = answer
        self.asked: list[str] = []

    def get(self, url: str, **options: object) -> requests.Response:
        self.asked.append(url)
        if isinstance(self.answer, BaseException):
            raise self.answer
        response = requests.Response()
        response.status_code = self.answer
        return response


class _Portal(portal.PortalAidETL):
    """The smallest concrete portal; its stage of extraction is set by each test."""

    def extract(self) -> list[dict[str, object]]:
        return []


def _etl(monkeypatch: pytest.MonkeyPatch, answer: BaseException | int) -> _Portal:
    """A portal ETL with the attributes its request reads; no folder is made for it, and no second is waited between two attempts."""
    etl = _Portal.__new__(_Portal)
    etl.portal = PORTAL
    etl.logger = get_logger(LOGGER)
    etl.request_delay_seconds = portal.PORTAL_REQUEST_DELAY_SECONDS
    etl._last_request_at = 0.0
    etl.session = _Session(answer)
    monkeypatch.setattr(portal.time, "sleep", lambda seconds: None)
    return etl


def test_an_attempt_that_cannot_connect_is_logged_by_its_number_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of an attempt that failed named the address that was asked for, the key included, and quoted the error of the request. One attempt more, then the run fails, as before."""
    etl = _etl(monkeypatch, no_answer())

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(portal.PortalUnavailableError, match=f"unreachable after {ATTEMPTS} attempts"):
            etl.get(ADDRESS)

    assert etl.session.asked == [ADDRESS] * ATTEMPTS  # a network failure gets one attempt more, as before
    assert [line.message for line in s.loud(caplog, LOGGER)] == [f"Attempt {attempt}/{ATTEMPTS} failed: ConnectionError" for attempt in (1, 2)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_an_attempt_that_got_a_server_error_is_logged_by_its_number_and_its_status(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of an attempt that got a 5xx named the address that was asked for. Its status stays; one attempt more, then the run fails, as before."""
    etl = _etl(monkeypatch, 503)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(portal.PortalUnavailableError, match=f"unreachable after {ATTEMPTS} attempts"):
            etl.get(ADDRESS)

    assert etl.session.asked == [ADDRESS] * ATTEMPTS
    assert [line.message for line in s.loud(caplog, LOGGER)] == [f"Attempt {attempt}/{ATTEMPTS} got HTTP 503" for attempt in (1, 2)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_refused_portal_fails_the_run_and_its_line_says_the_class_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The portal refuses: ``run_portal`` exits 1, as before. Its last line quoted the error of the portal, whose message names the address that was refused."""
    etl = _etl(monkeypatch, 403)
    monkeypatch.setattr(etl, "run", lambda: etl.get(ADDRESS))  # the run asks the page the portal refuses

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert portal.run_portal(etl) == 1

    assert etl.session.asked == [ADDRESS]  # a refusal is never asked again, as before
    assert [line.message for line in s.loud(caplog, LOGGER)] == ["toy failed: PortalRefusedError"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_an_unreachable_portal_fails_the_run_and_its_line_says_the_class_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The portal cannot be reached: ``run_portal`` exits 1, as before. Its last line quoted the error of the portal, whose message repeats the address and the error of the request."""
    etl = _etl(monkeypatch, no_answer())
    monkeypatch.setattr(etl, "run", lambda: etl.get(ADDRESS))

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert portal.run_portal(etl) == 1

    assert [line.message for line in s.loud(caplog, LOGGER)] == [f"Attempt {attempt}/{ATTEMPTS} failed: ConnectionError" for attempt in (1, 2)] + ["toy failed: PortalUnavailableError"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))
