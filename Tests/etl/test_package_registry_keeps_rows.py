"""Package Registry: the latest file keeps the rows of a registry that gave none in a run (T-469).

``load()`` wrote ``packages_latest.json`` with what the run read alone. When a registry failed, its rows left the file until
a run read it again, and ``/api/v1/expanded``, which reads the file, lost them. The latest file now holds what the run read
and, after it, the rows of every registry that gave no row in the run as the file had them. The dated copy,
``packages_<timestamp>.json``, holds what the run read alone: a history of runs does not repeat old rows.

No request leaves the test: the session of the ETL is doubled, and every address of the fixtures is made up
(``https://example.invalid/...``); only the shape of each answer is the registry's.
"""

import json
import logging
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests

from src.etl.expanded import package_registry_etl as module
from src.exceptions.etl import ETLError

KEYWORD = "made-up"  # one keyword: one request per registry that searches
OLD, NEW = "0.0.1", "9.9.9"  # the version each answer gives: what tells the rows of the run before from those of this run
FIRST = datetime(2026, 12, 7, 6, 0)  # the clock of a first run, pinned: the name of its dated copy
SECOND = datetime(2026, 12, 7, 8, 0)  # and of the run after

# The names each registry answers with, in the run before and in this one. The answer of npm before lists a package that
# the answer now no longer lists.
BEFORE = {"npm": ["lantern", "lantern-old"], "pypi": "harbor", "crates_io": ["cinder", "meadow"]}
NOW = {"npm": ["lantern"], "pypi": "harbor", "crates_io": ["cinder", "meadow"]}
THE_PATH = {"npm": "/-/v1/search", "pypi": "/pypi/", "crates_io": "/api/v1/crates"}  # how each request is told apart, without its host
DOWN = requests.exceptions.ConnectionError("no answer")  # how a registry that is down ends its request: the message names no address


def _npm(names: list[str], version: str) -> dict:
    """An answer of the search of npm: one object per name."""
    return {"objects": [{"package": {"name": name, "version": version, "links": {"npm": f"https://example.invalid/packages/{name}"}}} for name in names]}  # made up


def _pypi(name: str, version: str) -> dict:
    """The JSON of a package of PyPI."""
    return {"info": {"name": name, "version": version, "package_url": f"https://example.invalid/projects/{name}/"}, "releases": {}}  # made up


def _crates(names: list[str], version: str) -> dict:
    """An answer of the search of crates.io."""
    return {"crates": [{"id": name, "max_version": version} for name in names]}


def _answers(names: dict[str, Any], version: str) -> dict[str, Any]:
    """The answer of each registry: npm and crates.io list ``names``, and PyPI answers each package it is asked for under its own name."""
    return {"npm": _npm(names["npm"], version), "pypi": lambda path: _pypi(path.split("/")[2], version), "crates_io": _crates(names["crates_io"], version)}


class _Answer:
    """What a request gets back: a payload, as an answer of 200."""

    status_code = 200

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _Session:
    """The session of the ETL, doubled.

    ``answers`` names each registry by its key of ``THE_PATH``: a payload, a function of the path asked that gives it, or the
    error its request ends in. ``asked`` keeps the paths.
    """

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers: dict[str, Any] = answers
        self.asked: list[str] = []

    def get(self, url: str, **kwargs: Any) -> _Answer:
        path = urlsplit(url).path
        self.asked.append(path)
        registry = next(key for key, fragment in THE_PATH.items() if fragment in path)
        answer = self.answers[registry]
        if isinstance(answer, BaseException):
            raise answer
        return _Answer(answer(path) if callable(answer) else answer)

    def close(self) -> None:
        return None


def _run(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], moment: datetime) -> tuple[module.PackageRegistryETL, _Session]:
    """A run of the ETL on ``answers``, its clock on ``moment``: the ETL, to read its files, and the session that answered.

    Nothing leaves the test: the double answered every request.
    """
    monkeypatch.setattr(module, "utc_now", lambda: moment)
    etl = module.PackageRegistryETL(keywords=[KEYWORD], pypi_packages=["harbor"], max_retries=0)  # one keyword and one name: one request per registry
    session = _Session(answers)
    etl._http_session = session
    etl.run()
    return etl, session


def _latest(etl: module.PackageRegistryETL) -> list[dict]:
    """What the latest file holds."""
    return json.loads((etl.output_dir / "packages_latest.json").read_text(encoding="utf-8"))


def _dated(etl: module.PackageRegistryETL, moment: datetime) -> list[dict]:
    """What the dated copy of the run whose clock was ``moment`` holds."""
    (path,) = [path for path in etl.output_dir.glob(f"packages_{moment:%Y%m%d_%H%M}*.json")]
    return json.loads(path.read_text(encoding="utf-8"))


def _of(records: list[dict], registry: str) -> list[dict]:
    """The rows of ``registry`` among ``records``."""
    return [record for record in records if record["registry"] == registry]


def _registries_of(records: list[dict]) -> set[str]:
    return {record["registry"] for record in records}


def _said(caplog: pytest.LogCaptureFixture, etl: module.PackageRegistryETL, start: str) -> list[str]:
    """The lines at WARNING that the run wrote under the logger of the ETL and that begin with ``start``."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING and record.getMessage().startswith(start)]


def _summary(etl: module.PackageRegistryETL) -> dict:
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


def test_the_file_keeps_the_rows_of_a_registry_that_failed_and_takes_the_new_rows_of_the_others(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """npm is down in the second run; PyPI and crates.io answer. The latest file keeps the rows npm gave in the first run, as they were, and takes the
    new rows of the other two. The dated copy of the run holds the two alone. The run ends well, with its line of error."""
    before, _ = _run(monkeypatch, _answers(BEFORE, OLD), FIRST)
    first = _latest(before)

    with caplog.at_level(logging.WARNING):
        etl, _ = _run(monkeypatch, {**_answers(NOW, NEW), "npm": DOWN}, SECOND)

    latest = _latest(etl)
    assert _of(latest, "npm") == _of(first, "npm")  # as the first run wrote them: their version, and the clock of that run in scraped_at
    read = [record for record in latest if record["registry"] != "npm"]
    assert _registries_of(read) == {"pypi", "crates_io"} and {record["version"] for record in read} == {NEW}
    assert _dated(etl, SECOND) == read
    assert _said(caplog, etl, "Kept ") == [f"Kept {len(BEFORE['npm'])} rows of npm from the previous file: the registry gave no row in this run"]
    assert [(entry["message"], entry["type"], entry["context"]) for entry in etl.metrics.errors_detail] == [("Registry failed: npm", "ConnectionError", {"registry": "npm"})]
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("ok", False, 1)


def test_when_every_registry_answers_the_file_holds_the_new_rows_alone(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The three registries answer in the second run: every row of the latest file is the one of this run. A package that the answer of its registry
    no longer lists goes with the old rows of that registry: the file is the last answer of each registry. Nothing is kept, and no line says so."""
    before, _ = _run(monkeypatch, _answers(BEFORE, OLD), FIRST)
    assert "npm_lantern-old" in {record["package_id"] for record in _latest(before)}

    with caplog.at_level(logging.WARNING):
        etl, _ = _run(monkeypatch, _answers(NOW, NEW), SECOND)

    latest = _latest(etl)
    assert latest == _dated(etl, SECOND)
    assert {record["version"] for record in latest} == {NEW}
    assert "npm_lantern-old" not in {record["package_id"] for record in latest}
    assert _said(caplog, etl, "Kept ") == []


def test_a_first_run_writes_the_files_as_it_did(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """No file of a run before, and every registry answering: the latest file and the dated copy hold the rows read, and no line says anything was kept."""
    with caplog.at_level(logging.WARNING):
        etl, _ = _run(monkeypatch, _answers(NOW, NEW), FIRST)

    assert _latest(etl) == _dated(etl, FIRST)
    assert _registries_of(_latest(etl)) == {"npm", "pypi", "crates_io"}
    assert _said(caplog, etl, "Kept ") == []


def test_a_first_run_with_a_registry_down_has_nothing_to_keep(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """No file of a run before, and npm down: there is nothing to keep. The files hold the rows read, and the run ends well."""
    with caplog.at_level(logging.WARNING):
        etl, _ = _run(monkeypatch, {**_answers(NOW, NEW), "npm": DOWN}, FIRST)

    assert _latest(etl) == _dated(etl, FIRST)
    assert _registries_of(_latest(etl)) == {"pypi", "crates_io"}
    assert _said(caplog, etl, "Kept ") == []


@pytest.mark.parametrize(
    ("text", "ends_with"),
    [("{", "JSONDecodeError"), (json.dumps({"packages": []}), "it holds no list of rows")],
    ids=["not JSON", "not a list"],
)
def test_a_previous_file_that_cannot_be_read_gives_nothing_and_says_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, text: str, ends_with: str
) -> None:
    """The file of the run before cannot be read, and npm is down: nothing is kept, so the latest file holds the rows read alone. One warning names the
    file by its name and says why it could not be read: the class of the error, never its message. The run ends well: the other registries answered."""
    before, _ = _run(monkeypatch, _answers(BEFORE, OLD), FIRST)
    (before.output_dir / "packages_latest.json").write_text(text, encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        etl, _ = _run(monkeypatch, {**_answers(NOW, NEW), "npm": DOWN}, SECOND)

    assert _registries_of(_latest(etl)) == {"pypi", "crates_io"}
    said = _said(caplog, etl, "Could not read the previous packages_latest.json")
    assert len(said) == 1 and said[0].endswith(ends_with), said
    assert _said(caplog, etl, "Kept ") == []


def test_the_run_that_reads_no_registry_loads_nothing_and_the_third_in_a_row_fails(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The three registries down: ``extract()`` answers nothing, and ``run()`` loads nothing, so the latest file stays as the last run that read
    something wrote it. Nothing is raised the first two times: the summary says ``status: empty`` with the three errors. The third run in a row
    ends in ``ETLError`` (T-214)."""
    before, _ = _run(monkeypatch, _answers(BEFORE, OLD), FIRST)
    file = before.output_dir / "packages_latest.json"
    was = file.read_bytes()
    every_down = {"npm": DOWN, "pypi": DOWN, "crates_io": DOWN}

    for _ in range(2):
        with caplog.at_level(logging.WARNING):
            etl, _ = _run(monkeypatch, every_down, SECOND)
        assert file.read_bytes() == was
        summary = _summary(etl)
        assert (summary["status"], summary["success"], summary["error_count"], summary["records_loaded"]) == ("empty", False, 3, 0)

    with caplog.at_level(logging.WARNING), pytest.raises(ETLError, match="loaded no records for 3 runs in a row"):
        _run(monkeypatch, every_down, SECOND)
    assert file.read_bytes() == was
    assert _said(caplog, before, "Kept ") == []  # ``load()`` never ran: the logger is the same for every run of the ETL
