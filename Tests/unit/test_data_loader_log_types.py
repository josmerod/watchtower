"""What the loader of data says of an error (T-479): the one line of the module that quotes an exception stays as it is.

``load_data_from_file`` reads a file under ``data/``: it opens it, parses it and removes the duplicates of what it holds,
making no request and building no model out of a record. What its handler can meet is local (the reader of a file, a record
that is not an object), so the line keeps the message of the error as it was. The census of T-479 names the line; these
tests pin the reason it stays: a line that would say ``error_text`` from now on names the class too, and fails here.

Nothing is read under the checkout's ``data/``: the files are under ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from src.services.data_loader import load_data_from_file

LOGGER = "src.services.data_loader"


def said(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Level and message of what the logger of the module said, at WARNING or above, in order."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == LOGGER and record.levelno >= logging.WARNING]


def test_a_file_that_cannot_be_opened_keeps_the_message_of_the_reader(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A folder where a file was expected: the error of the reader is local, and the line keeps its message; nothing is
    loaded, as before."""
    try:
        with open(tmp_path, encoding="utf-8"):
            pass
    except OSError as error:
        message = str(error)

    assert load_data_from_file(str(tmp_path)) == []

    assert said(caplog) == [(logging.ERROR, f"Error loading data from {tmp_path}: {message}")]


def test_a_record_that_is_no_object_keeps_the_message_of_the_error(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A list that holds a number where a record was expected: a local error of the removal of the duplicates, and the line
    keeps its message; nothing is loaded, as before."""
    path = tmp_path / "records.json"
    path.write_text(json.dumps([1]), encoding="utf-8")

    assert load_data_from_file(str(path)) == []

    assert said(caplog) == [(logging.ERROR, f"Error loading data from {path}: 'int' object has no attribute 'get'")]


def test_a_file_that_is_not_json_quotes_no_error(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A file that is not JSON has its own handler, which names the file and quotes no error; nothing is loaded, as
    before."""
    path = tmp_path / "records.json"
    path.write_text("not json, made up", encoding="utf-8")

    assert load_data_from_file(str(path)) == []

    assert said(caplog) == [(logging.WARNING, f"Could not decode JSON from {path}")]
