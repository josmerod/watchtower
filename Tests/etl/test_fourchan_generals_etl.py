"""4chan Generals ETL: a run whose every catalog failed fails; an empty answer is still an empty run.

A board whose catalog could not be read was logged and skipped, which is right while the other boards answer. But the loop then ended with an empty list, so the base class counted the run as empty (T-214): the cycle said ``SUCCESS`` for two more cycles and only the third in a row failed. When every board asked failed, the error reaches the class now, which tries ``extract`` four times, records the failure in the circuit breaker and raises ``ETLError`` in that same cycle. A catalog that answers with no thread is an empty run as before: that is the rule of T-214 and it is right.

No test touches the network: ``requests.get`` is faked. None reads or writes the real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py`` gives every ETL test.
"""

import json
import logging
import runpy
from typing import Any, Union

import pytest
import requests

from src.etl.base import BaseETL, ETLError
from src.etl.fourchan import fourchan_generals_etl
from src.etl.fourchan.fourchan_generals_etl import FourChanGeneralsETL
from Tests.etl import etl_log_types_support as s

BOARDS = ["alpha", "beta"]  # two listings, so one can fail while the other answers
LATEST = "latest.json"
PREVIOUS = b'[{"thread_id": 1, "subject": "the thread of yesterday"}]'


def _url(board: str) -> str:
    return FourChanGeneralsETL.CATALOG_URL.format(board=board)


def _catalog(*threads: dict[str, Any]) -> list[dict[str, Any]]:
    """A catalog as the API answers it: pages of threads; no thread gives a catalog with nothing to keep."""
    return [{"page": 1, "threads": list(threads)}]


GENERAL = {"no": 111, "sub": "A thread about one /general/ topic", "com": "The <b>opening</b> post", "replies": 12, "images": 3}
OTHER = {"no": 222, "sub": "Another thread", "com": "Not one of those"}


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, payload: object, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} Client Error")

    def json(self) -> object:
        return self.payload


Answer = Union[_Response, Exception]  # what a catalog answers: a response, or an exception the request raises


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Answer]) -> list[str]:
    """Make ``requests.get`` answer each catalog URL as ``answers`` says; returns the URLs asked."""
    asked: list[str] = []

    def fake_get(url: str, timeout: int) -> _Response:
        assert timeout == 15
        asked.append(url)
        answer = answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(fourchan_generals_etl.requests, "get", fake_get)
    return asked


def _etl() -> FourChanGeneralsETL:
    """An instance on the isolated root over two boards, with no pause between the retries of the class."""
    etl = FourChanGeneralsETL(boards=BOARDS)
    etl.retry_delay = 0  # the class waits 5, 10 and 20 s between its attempts in production; nothing here
    return etl


def _summary(etl: FourChanGeneralsETL) -> dict:
    """The summary of the last run, where the base class writes it."""
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


def _every_catalog(error: Exception) -> dict[str, Answer]:
    """Both boards failing the same way: a request that raises, or an error status that ``raise_for_status()`` turns into one."""
    if isinstance(error, requests.exceptions.HTTPError):
        return {_url(board): _Response([], status_code=int(str(error)[:3])) for board in BOARDS}
    return {_url(board): error for board in BOARDS}


@pytest.mark.parametrize("error", [requests.exceptions.ConnectionError("Name or service not known"), requests.exceptions.HTTPError("403 Client Error")], ids=["connection error", "HTTP 403"])
def test_a_run_whose_every_catalog_failed_fails_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception):
    """Every listing failed its request, by a connection error or by an error status: the run fails in this cycle."""
    etl = _etl()
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    asked = _serve(monkeypatch, _every_catalog(error))

    with pytest.raises(ETLError, match="none of the 2 catalogs asked could be read"):
        etl.run()

    assert len(asked) == 8  # 2 catalogs × 4 attempts of extract (1 + max_retries of the class); the module retries nothing of its own
    assert caplog.text.count("Failed to fetch") == 8  # every failed request stays in the log, once per attempt
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("failed", False, 1)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in etl.output_dir.iterdir() if path.name.startswith("4chan_generals_2")] == []  # no dated copy of a failure
    assert etl.circuit_breaker.state.failure_count == 1


def test_catalogs_without_threads_are_an_empty_run_not_a_failure(monkeypatch: pytest.MonkeyPatch):
    etl = _etl()
    asked = _serve(monkeypatch, {_url("alpha"): _Response(_catalog()), _url("beta"): _Response(_catalog())})

    metrics = etl.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    assert len(asked) == 2  # both catalogs answered: nothing to retry
    assert metrics.is_successful is False
    summary = _summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)
    assert etl.circuit_breaker.state.failure_count == 0


def test_general_threads_are_saved_as_before(monkeypatch: pytest.MonkeyPatch):
    etl = _etl()
    _serve(monkeypatch, {_url("alpha"): _Response(_catalog(GENERAL, OTHER)), _url("beta"): _Response(_catalog())})

    metrics = etl.run()

    assert metrics.is_successful is True
    summary = _summary(etl)
    assert (summary["status"], summary["records_extracted"], summary["records_transformed"], summary["records_loaded"]) == ("ok", 2, 1, 1)
    (thread,) = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert thread == {
        "board": "alpha",
        "thread_id": 111,
        "subject": "A thread about one /general/ topic",
        "comment": "The opening post",
        "timestamp": None,
        "last_modified": None,
        "replies": 12,
        "images": 3,
        "url": "https://boards.4chan.org/alpha/thread/111",
    }


def test_a_failed_catalog_is_skipped_and_the_other_board_is_loaded(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """One listing fails and another answers with threads: the run goes on, as before, and the failure says so in the log."""
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    asked = _serve(monkeypatch, {_url("alpha"): requests.exceptions.ConnectionError("Name or service not known"), _url("beta"): _Response(_catalog(GENERAL))})

    metrics = etl.run()

    assert metrics.is_successful is True
    assert len(asked) == 2  # the run succeeded on its first attempt
    assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name] == ["Failed to fetch /alpha/: ConnectionError"]
    (thread,) = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert thread["board"] == "beta" and thread["thread_id"] == 111
    assert _summary(etl)["status"] == "ok"


def test_a_failed_catalog_is_logged_by_its_board_and_the_type_of_its_error_never_by_its_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """The line of a catalog that could not be read names the board and what ``error_text`` says of the error: neither the address that was asked for, nor the key in it, nor the message that repeats them (T-410). The run goes on with the board that answered, as before."""
    etl = _etl()
    address = "https://example.invalid/{board}/catalog.json?key=NOT-A-REAL-KEY"  # made up, and so is its key
    etl.CATALOG_URL = address
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    _serve(monkeypatch, {address.format(board="alpha"): s.http_error(address.format(board="alpha"), status=503), address.format(board="beta"): _Response(_catalog(GENERAL))})

    metrics = etl.run()

    assert metrics.is_successful is True
    assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name] == ["Failed to fetch /alpha/: HTTPError 503"]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text and "Server Error" not in caplog.text
    (thread,) = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert thread["board"] == "beta" and thread["thread_id"] == 111


def test_the_wrapper_of_the_script_says_what_error_text_says_and_raises_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path, caplog: pytest.LogCaptureFixture):
    """The ``__main__`` block, run as the orchestrator runs it, says of a failed run what ``error_text`` says of the error the class raises, and raises it as before. Every catalog refuses with an error whose message repeats an address and its key: neither is in the log nor in the run summary (T-410)."""
    address = "https://example.invalid/{board}/catalog.json?key=NOT-A-REAL-KEY"  # made up, and so is its key
    init = BaseETL.__init__

    def without_a_pause(self: BaseETL, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        self.retry_delay = 0  # as in _etl(): the class waits 5, 10 and 20 s between its attempts in production

    monkeypatch.setattr(BaseETL, "__init__", without_a_pause)
    _serve(monkeypatch, {_url(board): s.http_error(address.format(board=board), status=503) for board in fourchan_generals_etl.DEFAULT_BOARDS})
    logger = fourchan_generals_etl.__name__  # the script names its logger with the path of its file: read off the module, never typed (T-472)
    caplog.set_level(logging.ERROR, logger=logger)

    with pytest.raises(ETLError, match=f"none of the {len(fourchan_generals_etl.DEFAULT_BOARDS)} catalogs asked could be read"):
        runpy.run_path(fourchan_generals_etl.__file__, run_name="__main__")

    said = [record.getMessage() for record in caplog.records if record.name == logger]
    boards = len(fourchan_generals_etl.DEFAULT_BOARDS)
    assert [line for line in said if line.startswith("ETL failed with error")] == [
        f"ETL failed with error: ETLError: ETL process '4chan_generals' failed: RuntimeError: 4chan Generals ETL read nothing: none of the {boards} catalogs asked could be read; nothing was saved and the previous file is kept"
    ]
    refused = [line for line in said if line.startswith("Failed to fetch")]
    assert len(refused) == boards * 4  # every catalog, at each of the 4 attempts of extract
    assert set(refused) == {f"Failed to fetch /{board}/: HTTPError 503" for board in fourchan_generals_etl.DEFAULT_BOARDS}
    assert not any(record.exc_info for record in caplog.records)  # no traceback in the log: the raise brings it
    summary = json.loads((tmp_path / "data" / "4chan_generals" / "output" / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["status"], summary["success"]) == ("failed", False)
    for text in (caplog.text, json.dumps(summary)):
        assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text and "Server Error" not in text
        assert not any(_url(board) in text for board in fourchan_generals_etl.DEFAULT_BOARDS)
