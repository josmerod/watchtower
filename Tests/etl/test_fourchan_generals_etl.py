"""4chan Generals ETL: a run whose every catalog failed fails; an empty answer is still an empty run.

A board whose catalog could not be read was logged and skipped, which is right while the other boards answer. But the loop then ended with an empty list, so the base class counted the run as empty (T-214): the cycle said ``SUCCESS`` for two more cycles and only the third in a row failed. When every board asked failed, the error reaches the class now, which tries ``extract`` four times, records the failure in the circuit breaker and raises ``ETLError`` in that same cycle. A catalog that answers with no thread is an empty run as before: that is the rule of T-214 and it is right.

A board whose catalog could not be read, or that answers with no thread at all, keeps in the file the threads the previous file holds of it, in its place among the boards, with one warning that names the board and the count (T-519): until it, the run wrote what the other boards answered alone, ended well, and the threads of that board were gone until it gave some again. A catalog that answers threads and none of them is a *General* is no board that gave nothing: nothing is kept for it and no line speaks of it.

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


# --- The threads of a board that gave nothing stay in the file (T-519) ---


def _thread(board: str, number: int) -> dict[str, Any]:
    """A thread as the module writes it (``test_general_threads_are_saved_as_before`` pins the shape)."""
    return {"board": board, "thread_id": number, "subject": "A thread about one /general/ topic", "comment": "The opening post", "timestamp": None, "last_modified": None, "replies": 12, "images": 3, "url": f"https://boards.4chan.org/{board}/thread/{number}"}


EVERY_BOARD = [_thread(board, number) for board, number in zip(BOARDS, (111, 222), strict=True)]  # what a run before left where both boards answered
DOWN = requests.exceptions.ConnectionError("Name or service not known")
GIVES_NOTHING = [  # the two ways a board gives nothing in a run, and the words that end its warning
    pytest.param(DOWN, FourChanGeneralsETL.COULD_NOT_BE_READ, id="cannot-be-read"),
    pytest.param(_Response(_catalog()), FourChanGeneralsETL.GAVE_NO_THREAD, id="answers-with-no-thread"),
]


def _good_run_before(monkeypatch: pytest.MonkeyPatch, etl: FourChanGeneralsETL) -> bytes:
    """The file a run leaves where both boards answered: what the next run keeps of a board that gives nothing. Returns its bytes."""
    _serve(monkeypatch, {_url(board): _Response(_catalog({**GENERAL, "no": thread["thread_id"]})) for board, thread in zip(BOARDS, EVERY_BOARD, strict=True)})
    assert etl.run().is_successful is True
    return (etl.output_dir / LATEST).read_bytes()


def _saved(etl: FourChanGeneralsETL) -> list[dict]:
    return json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))


def _kept(caplog: pytest.LogCaptureFixture, etl: FourChanGeneralsETL) -> list[str]:
    """The lines of the ETL's logger that say what was kept of a board that gave nothing."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith("Kept ")]


def _assert_no_address(caplog: pytest.LogCaptureFixture) -> None:
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


@pytest.mark.parametrize("dead", BOARDS)
@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING)
def test_a_board_that_gives_nothing_keeps_its_threads_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, gives: Any, ending: str, dead: str):
    """T-519. Until it, the run wrote what the other boards answered alone, ended well, and the threads of that board were gone from the file until it
    gave some again; a catalog with no thread left not even a line. They are kept now, as the previous file holds them, in the place of
    their board, and what the other board answered replaces its own. One warning names the board and the count; no line names an address."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    answering = next(board for board in BOARDS if board != dead)
    asked = _serve(monkeypatch, {_url(dead): gives, _url(answering): _Response(_catalog({**GENERAL, "no": 333}))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    saved = _saved(etl)
    assert [thread["board"] for thread in saved] == BOARDS  # in the order of the boards: the kept threads in the place of their board
    assert [thread for thread in saved if thread["board"] == dead] == [thread for thread in EVERY_BOARD if thread["board"] == dead]  # as they were, every field
    assert [thread for thread in saved if thread["board"] == answering] == [_thread(answering, 333)]
    assert json.loads(sorted(etl.output_dir.glob("4chan_generals_2*.json"))[-1].read_text(encoding="utf-8")) == saved  # the dated snapshot of the run holds them too
    assert _kept(caplog, etl) == [f"Kept 1 thread of {dead} from the previous file: {ending}"]
    assert asked == [_url(board) for board in BOARDS]  # each catalog asked once: the failure is logged inside the extract, so the class goes on
    assert _summary(etl)["status"] == "ok"
    _assert_no_address(caplog)


@pytest.mark.parametrize("quiet", BOARDS)
def test_a_board_whose_catalog_answers_threads_that_are_no_generals_keeps_nothing_of_it_and_says_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, quiet: str):
    """Not a board that gave nothing: its catalog was read and lists threads. The run writes what its filter keeps of them, nothing here; the
    thread of the run before is not kept, because the catalog no longer lists it (archived or dead), and no line speaks of it. A board without
    a *General* is common (/v/ answers hundreds of threads and none), so keeping it like a dead one said "Kept" of it every cycle."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    answering = next(board for board in BOARDS if board != quiet)
    _serve(monkeypatch, {_url(quiet): _Response(_catalog(OTHER)), _url(answering): _Response(_catalog({**GENERAL, "no": 333}))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    assert _saved(etl) == [_thread(answering, 333)]
    assert _kept(caplog, etl) == []
    assert _summary(etl)["status"] == "ok"


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING)
def test_a_first_run_with_a_board_that_gives_nothing_saves_the_others_and_says_that_nothing_was_kept(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, gives: Any, ending: str):
    """No previous file: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the board
    gave nothing, and that the previous file held none of its threads (T-438)."""
    etl = _etl()
    _serve(monkeypatch, {_url("alpha"): gives, _url("beta"): _Response(_catalog(GENERAL))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    assert _saved(etl) == [_thread("beta", 111)]
    assert _kept(caplog, etl) == [f"Kept nothing of alpha from the previous file: {ending}, and the file held none of its threads"]


def test_a_run_where_every_board_answers_saves_what_it_read_and_carries_nothing_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """The previous file holds a thread the run does not get again: it is not carried into the file of the run, which holds what the boards answered,
    and no line speaks of kept threads."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    _serve(monkeypatch, {_url("alpha"): _Response(_catalog(GENERAL)), _url("beta"): _Response(_catalog({**GENERAL, "no": 333}))})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.run().is_successful is True

    assert _saved(etl) == [_thread("alpha", 111), _thread("beta", 333)]
    assert _kept(caplog, etl) == []


def test_the_threads_kept_by_a_run_are_in_the_next_one_once_while_the_board_stays_down(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """Run after run while a board gives nothing: its kept threads are in every file once, as they were in the file of the good run."""
    etl = _etl()
    _good_run_before(monkeypatch, etl)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    for _ in range(2):
        _serve(monkeypatch, {_url("alpha"): DOWN, _url("beta"): _Response(_catalog({**GENERAL, "no": 333}))})

        assert etl.run().is_successful is True

        assert _saved(etl) == [EVERY_BOARD[0], _thread("beta", 333)]

    assert _kept(caplog, etl) == [f"Kept 1 thread of alpha from the previous file: {FourChanGeneralsETL.COULD_NOT_BE_READ}"] * 2  # one line per run


def test_a_run_where_every_catalog_fails_fails_and_the_file_of_the_last_good_run_stays(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """What was read alone decides whether the run fails. The previous file holds threads of both boards, enough to write a file from: they are not
    written as a run of their own, and no line says that threads were kept."""
    etl = _etl()
    before = _good_run_before(monkeypatch, etl)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, _every_catalog(DOWN))

    with pytest.raises(ETLError, match="none of the 2 catalogs asked could be read"):
        etl.run()

    assert (etl.output_dir / LATEST).read_bytes() == before
    assert _kept(caplog, etl) == []


def test_a_run_where_no_board_gives_a_general_thread_is_an_empty_run_and_the_file_of_the_last_good_run_stays(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """Every catalog answered, and none of its threads is a *General* (T-214): the run is an empty one, ``load`` is not reached, and the file stays."""
    etl = _etl()
    before = _good_run_before(monkeypatch, etl)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, {_url(board): _Response(_catalog(OTHER)) for board in BOARDS})

    assert etl.run().is_successful is False

    assert _summary(etl)["status"] == "empty"
    assert (etl.output_dir / LATEST).read_bytes() == before
    assert _kept(caplog, etl) == []


DAMAGED = [  # a file of the run before that cannot be read whole, and how the line of the reading says it
    pytest.param(b'[{"thread_id": 111, "subject": "half of a thread"', "JSONDecodeError:", id="not-JSON"),  # the file of a write that failed, or of a restore cut short
    pytest.param(b'{"threads": []}', "ValueError: the file holds no list of threads", id="not-a-list"),  # JSON, and not the shape of the file
    pytest.param(b'[{"board": "alpha", "thread_id": 111}, "a line of text"]', "ValueError: the file holds no list of threads", id="a-record-of-another-kind"),
]


@pytest.mark.parametrize(("previous", "how"), DAMAGED)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, previous: bytes, how: str):
    """T-496. The previous file is read to keep threads from it: one that is there and cannot be read whole ends the load with ``ETLError`` before
    anything is written, and the class ends the run with it: one failure in the circuit breaker, and ``failed`` in its summary. The helper says how
    in one line at ERROR, no line says that threads were kept, and the file stays as it is."""
    etl = _etl()
    (etl.output_dir / LATEST).write_bytes(previous)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, {_url("alpha"): DOWN, _url("beta"): _Response(_catalog(GENERAL))})

    with pytest.raises(ETLError):
        etl.run()

    (said, *again) = [record.getMessage() for record in caplog.records if record.getMessage().startswith("The file of the run before could not be read whole")]
    assert said.startswith(f"The file of the run before could not be read whole ({how}") and said.endswith("): the run ends here and leaves the file as it is")
    assert len(again) == 3 and all(line == said for line in again)  # the class asks the load four times, and every reading says the same
    assert _kept(caplog, etl) == []
    assert (etl.output_dir / LATEST).read_bytes() == previous
    assert [path.name for path in etl.output_dir.glob("4chan_generals_2*.json")] == []  # no dated snapshot of a failure
    assert _summary(etl)["status"] == "failed"
    assert etl.circuit_breaker.state.failure_count == 1
