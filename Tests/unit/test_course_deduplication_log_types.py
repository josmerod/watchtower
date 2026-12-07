"""What the deduplication of a courses file says of an error (T-479): what ``error_text`` keeps, in the handler that closes the
standalone run of the module.

``deduplicate_courses_file`` reads a JSON file, removes the duplicates and writes it back, and its catch-all handler wrote the
error as it was. The ``__main__`` block of the module runs that function: the line says ``error_text`` now, whatever the ``try``
holds, as the handlers that close an entry point do in the other guardians. The level, the logger and the words stay, and the
function still answers the path and zero duplicates. A local error keeps its message, with its class.

Nothing is read or written under the checkout's ``data/``. The address and the key below are made up.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from src.utils import course_deduplication
from src.utils.course_deduplication import deduplicate_courses_file

LOGGER = course_deduplication.logger.name
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/a?key={KEY}"  # an address a course may hold, as an error of the file may quote it


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the logger of the module said at ERROR."""
    return [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == logging.ERROR]


def test_an_error_whose_message_quotes_an_address_is_said_by_its_class(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The deduplication raises an error whose message quotes the address of a course, key included: the line says the class
    alone, and the function answers the path and zero duplicates, as before."""

    def refuses(courses: list[dict[str, object]], key_field: str = "url", prefer_newer: bool = True) -> None:
        raise ValueError(f"a course of the file names no title, only {KEYED}")

    monkeypatch.setattr(course_deduplication, "deduplicate_courses", refuses)
    path = tmp_path / "courses.json"
    path.write_text(json.dumps([{"title": "Made up", "url": KEYED}]), encoding="utf-8")

    assert deduplicate_courses_file(str(path)) == (str(path), 0)

    said = errors(caplog)
    assert all(HOST not in text and KEY not in text for text in said), said
    assert said == [f"Error deduplicating courses file {path}: ValueError"]


@pytest.mark.parametrize("text", [None, "not json"], ids=["a file that is not there", "a file that is not JSON"])
def test_a_local_error_keeps_its_message(tmp_path: Path, caplog: pytest.LogCaptureFixture, text: str | None) -> None:
    """A file that is not there and a file that is not JSON: local errors, whose message stays, with the class."""
    path = tmp_path / "courses.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    try:
        with open(path, encoding="utf-8") as handle:
            json.load(handle)
    except (OSError, ValueError) as error:
        said = f"{type(error).__name__}: {error}"

    assert deduplicate_courses_file(str(path)) == (str(path), 0)

    assert errors(caplog) == [f"Error deduplicating courses file {path}: {said}"]
