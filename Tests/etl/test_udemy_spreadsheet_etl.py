"""The Udemy spreadsheet ETL: a failed download is a failed run, never an empty answer.

``extract`` caught every error of the download and returned an empty list until 2026-12-06, so a spreadsheet that refused or did
not answer counted as an empty run: ``SUCCESS`` in the cycle while the previous file grew old, and only the third in a row failed
(T-214). The request propagates now and ``BaseETL.run()`` fails the run with it.
"""

import json
import logging
from pathlib import Path

import pandas as pd
import pytest
import requests

from src.config.settings import get_settings
from src.etl.courses import udemy_spreadsheet_etl
from src.exceptions.etl import ETLError

# Where the Courses tab reads the ETL: get_data_path("udemy", "udemy_courses.json").
DASHBOARD_FILE = Path("data") / "udemy" / "udemy_courses.json"
PREVIOUS = [{"title": "the course of the previous run"}]


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _etl() -> udemy_spreadsheet_etl.UdemySpreadsheetETL:
    etl = udemy_spreadsheet_etl.UdemySpreadsheetETL()
    etl.max_retries = 0  # one attempt: no sleep between two
    return etl


def _sheet(rows: list[dict[str, object]]) -> pd.DataFrame:
    columns = ["Course ID", "Course Title", "Date Added", "Collection Language", "Category", "Subcategory"]
    return pd.DataFrame(rows, columns=columns)


def _previous_file(tmp_path: Path) -> Path:
    path = tmp_path / DASHBOARD_FILE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(PREVIOUS), encoding="utf-8")
    return path


def test_a_failed_download_fails_the_run_and_keeps_the_previous_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that gets no answer is an error of the run, never an empty answer: the streak rule and the summary must see it."""
    previous = _previous_file(tmp_path)
    monkeypatch.setattr(pd, "read_csv", lambda *args, **kwargs: (_ for _ in ()).throw(requests.exceptions.ConnectionError("no answer")))

    with pytest.raises(ETLError) as failed:
        _etl().run()

    assert isinstance(failed.value.cause, requests.exceptions.ConnectionError)  # ``__cause__`` is None since T-410: the base class raises its error from None
    assert json.loads(previous.read_text(encoding="utf-8")) == PREVIOUS


def test_a_refusal_fails_the_run_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The export that answers an error page is not a sheet either."""
    previous = _previous_file(tmp_path)
    monkeypatch.setattr(pd, "read_csv", lambda *args, **kwargs: (_ for _ in ()).throw(pd.errors.ParserError("Error tokenizing data")))

    with pytest.raises(ETLError) as failed:
        _etl().run()

    assert isinstance(failed.value.cause, pd.errors.ParserError)
    assert json.loads(previous.read_text(encoding="utf-8")) == PREVIOUS


@pytest.mark.parametrize("sheet", [_sheet([]), pd.errors.EmptyDataError("No columns to parse from file")], ids=["no rows", "an empty body"])
def test_an_empty_sheet_is_an_empty_run_not_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sheet: object) -> None:
    """A sheet without rows is an answer: the first such run ends well and writes no file over the previous one."""
    previous = _previous_file(tmp_path)
    answer = (lambda *args, **kwargs: (_ for _ in ()).throw(sheet)) if isinstance(sheet, Exception) else (lambda *args, **kwargs: sheet)
    monkeypatch.setattr(pd, "read_csv", answer)

    _etl().run()

    assert json.loads(previous.read_text(encoding="utf-8")) == PREVIOUS


def test_the_run_writes_the_file_the_dashboard_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pd,
        "read_csv",
        lambda *args, **kwargs: _sheet(
            [
                {"Course ID": "4890048", "Course Title": "Docker for beginners", "Collection Language": "English", "Category": "Development", "Subcategory": "DevOps"},
                {"Course ID": "2", "Course Title": ""},  # a row without a title is left out
            ]
        ),
    )

    _etl().run()

    saved = json.loads((tmp_path / DASHBOARD_FILE).read_text(encoding="utf-8"))
    assert [(course["title"], course["url"], course["provider"]) for course in saved] == [("Docker for beginners", "https://www.udemy.com/course/4890048/", "Udemy")]


def test_the_archive_that_cannot_be_written_is_said_not_swallowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """``output/latest.json`` is an archive no reader opens: the dashboard file is whole already, so the run ends well and says it."""
    etl = _etl()
    real_write = udemy_spreadsheet_etl.write_json_whole

    def write(path: Path, *args: object, **kwargs: object) -> None:
        if path == etl.output_dir / "latest.json":
            raise OSError("disk full")
        real_write(path, *args, **kwargs)

    monkeypatch.setattr(udemy_spreadsheet_etl, "write_json_whole", write)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        etl.load([{"title": "Docker for beginners"}])

    assert json.loads((tmp_path / DASHBOARD_FILE).read_text(encoding="utf-8")) == [{"title": "Docker for beginners"}]
    assert not (etl.output_dir / "latest.json").exists()
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING] == ["The archive latest.json was not written (OSError)"]
