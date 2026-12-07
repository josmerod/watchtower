"""What ``handle_exception`` of ``src.exceptions/base`` says of an error (T-410).

Its one caller is ``BaseETL.run()``. Its line said the message of the error, and carried as extra fields the whole ``to_dict()``
of the WatchtowerError: the message, the traceback, the cause and the context. ``StructuredFormatter`` merges the extra fields
into the JSON line, so all of it reached the log. The message of a failed request repeats the address that was asked for, with
its query string, and an address can carry a key.

What the function returns and raises does not change: a ``WatchtowerError`` that keeps its message and its cause.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``); no request leaves this file.
"""

import json
import logging
from typing import Any

import pytest
import requests

from src.exceptions.base import WatchtowerError, handle_exception
from src.exceptions.etl import ETLError
from src.utils.logging import StructuredFormatter

ADDRESS = "https://example.invalid/v1/items?key=NOT-A-REAL-KEY"  # the address asked for, with the key in its query string
STAGE = {"etl_name": "feed_etl"}
LOGGER = logging.getLogger("tests.handle_exception")  # a plain logger of the test: no handler of the project writes a file


def _refused() -> requests.exceptions.HTTPError:
    """The error of a 503, as ``requests`` raises it: its message repeats the address asked for."""
    answer = requests.Response()
    answer.status_code = 503
    answer.reason = "Service Unavailable"
    answer.url = ADDRESS
    with pytest.raises(requests.exceptions.HTTPError) as raised:
        answer.raise_for_status()
    return raised.value


@pytest.fixture()
def refused() -> requests.exceptions.HTTPError:
    return _refused()


def _handle(caplog: pytest.LogCaptureFixture, error: Exception, **kwargs: Any) -> WatchtowerError | None:
    """``handle_exception`` on the logger of this file, under capture at ERROR."""
    with caplog.at_level(logging.ERROR, logger=LOGGER.name):
        return handle_exception(error, logger=LOGGER, **kwargs)


def _the_line(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    """The one record logged at ERROR."""
    records = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(records) == 1, [record.getMessage() for record in records]
    return records[0]


def _names_none_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its key, nor the reason of the answer: nothing of the message of the request error."""
    for text in texts:
        assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text and "Service Unavailable" not in text, text


# --- a request error ---


def test_a_request_error_is_logged_by_its_class_and_its_status_with_the_stage_and_nothing_else_of_it(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    """The case of the row. Neither the line, nor its extra fields, nor the JSON line the log holds say any of its message."""
    assert ADDRESS in str(refused)  # the premise

    wrapped = _handle(caplog, refused, reraise=False, add_context=dict(STAGE))

    assert isinstance(wrapped, WatchtowerError)
    line = _the_line(caplog)
    _names_none_of_it(line.getMessage(), str(line.extra_fields), caplog.text, StructuredFormatter().format(line))
    assert line.getMessage() == "Exception occurred in feed_etl: HTTPError 503"
    assert line.exc_info is None  # no traceback either: it would quote the message
    assert line.extra_fields == {"error_code": "WT_WATCHTOWERERROR", "exception_type": "WatchtowerError", "etl_name": "feed_etl"}
    written = json.loads(StructuredFormatter().format(line))  # what the log file holds
    assert written["message"] == "Exception occurred in feed_etl: HTTPError 503"
    assert {key: written[key] for key in ("error_code", "exception_type", "etl_name")} == line.extra_fields


def test_without_a_stage_in_the_context_the_line_names_none(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    _handle(caplog, refused, reraise=False)
    without_a_name = _the_line(caplog)
    caplog.clear()

    _handle(caplog, refused, reraise=False, add_context={"item_count": 3})

    assert without_a_name.getMessage() == "Exception occurred: HTTPError 503"
    assert _the_line(caplog).getMessage() == "Exception occurred: HTTPError 503"
    assert _the_line(caplog).extra_fields == {"error_code": "WT_WATCHTOWERERROR", "exception_type": "WatchtowerError", "etl_name": None}


def test_an_etl_error_raised_over_a_request_error_is_logged_by_its_class_alone(caplog: pytest.LogCaptureFixture) -> None:
    """A stage that gives up over a request error: the request error is its cause, and its message may be a copy of it."""

    def gave_up() -> None:
        try:
            raise _refused()
        except requests.exceptions.HTTPError as failure:
            raise ETLError(f"could not read {ADDRESS}") from failure

    with pytest.raises(ETLError) as raised:
        gave_up()

    returned = _handle(caplog, raised.value, reraise=False, add_context=dict(STAGE))

    assert returned is raised.value
    line = _the_line(caplog)
    _names_none_of_it(line.getMessage(), str(line.extra_fields), StructuredFormatter().format(line))
    assert line.getMessage() == "Exception occurred in feed_etl: ETLError"
    assert line.extra_fields == {"error_code": "WT_ETL_ERROR", "exception_type": "ETLError", "etl_name": "feed_etl"}


# --- a local error keeps its message ---


def test_a_local_error_keeps_its_message_in_the_line(caplog: pytest.LogCaptureFixture) -> None:
    _handle(caplog, ValueError("the feed is empty"), reraise=False, add_context=dict(STAGE))

    line = _the_line(caplog)
    assert line.getMessage() == "Exception occurred in feed_etl: ValueError: the feed is empty"
    assert line.extra_fields == {"error_code": "WT_WATCHTOWERERROR", "exception_type": "WatchtowerError", "etl_name": "feed_etl"}


def test_an_etl_error_of_a_stage_keeps_its_explanation_in_the_line(caplog: pytest.LogCaptureFixture) -> None:
    """What ``run()`` hands over when a stage raises: the error itself, which already is a ``WatchtowerError``."""
    error = ETLError("nothing read from source X")

    returned = _handle(caplog, error, reraise=False, add_context=dict(STAGE))

    assert returned is error
    line = _the_line(caplog)
    assert line.getMessage() == "Exception occurred in feed_etl: ETLError: nothing read from source X"
    assert line.extra_fields == {"error_code": "WT_ETL_ERROR", "exception_type": "ETLError", "etl_name": "feed_etl"}


# --- what is returned, raised and kept does not change ---


def test_the_error_returned_keeps_its_message_and_its_cause(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    """The callers read them. They go to no log line."""
    wrapped = _handle(caplog, refused, reraise=False, add_context=dict(STAGE))

    assert isinstance(wrapped, WatchtowerError)
    assert wrapped.message == str(refused) and ADDRESS in wrapped.message
    assert wrapped.cause is refused and wrapped.__cause__ is refused
    assert wrapped.context["etl_name"] == "feed_etl"
    _names_none_of_it(caplog.text)


def test_with_reraise_the_same_line_is_logged_and_the_error_is_raised_as_before(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    with caplog.at_level(logging.ERROR, logger=LOGGER.name):
        with pytest.raises(WatchtowerError) as raised:
            handle_exception(refused, logger=LOGGER, reraise=True, add_context=dict(STAGE))

    assert raised.value.message == str(refused) and raised.value.cause is refused
    line = _the_line(caplog)
    assert line.getMessage() == "Exception occurred in feed_etl: HTTPError 503"
    _names_none_of_it(str(line.extra_fields), caplog.text)


def test_without_a_logger_nothing_is_logged_and_the_error_is_returned_as_before(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    with caplog.at_level(logging.ERROR, logger=LOGGER.name):
        wrapped = handle_exception(refused, reraise=False, add_context=dict(STAGE))

    assert isinstance(wrapped, WatchtowerError)
    assert wrapped.message == str(refused) and wrapped.cause is refused and wrapped.context == STAGE
    assert caplog.records == []


# --- the level of the line (T-423) ---


def test_the_line_goes_out_at_the_level_given_and_says_the_same_thing(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    """``BaseETL.run()`` asks for DEBUG when the stage that failed already said it at ERROR: the same line, with the same extra fields, one level down."""
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        handle_exception(refused, logger=LOGGER, reraise=False, add_context=dict(STAGE), level=logging.DEBUG)

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [("DEBUG", "Exception occurred in feed_etl: HTTPError 503")]
    line = caplog.records[0]
    assert line.extra_fields == {"error_code": "WT_WATCHTOWERERROR", "exception_type": "WatchtowerError", "etl_name": "feed_etl"}
    _names_none_of_it(str(line.extra_fields), caplog.text, StructuredFormatter().format(line))


def test_by_default_the_line_goes_out_once_at_error_and_nothing_else_at_debug(caplog: pytest.LogCaptureFixture, refused: requests.exceptions.HTTPError) -> None:
    """What every other caller gets. The capture is at DEBUG: a second line, at any level, would be seen."""
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        handle_exception(refused, logger=LOGGER, reraise=False, add_context=dict(STAGE))

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [("ERROR", "Exception occurred in feed_etl: HTTPError 503")]
