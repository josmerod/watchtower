"""The circuit breaker of a BaseETL through its runs: count, trip, skip and recover (T-324).

Until T-324 the only place this scenario ran was ``Tests/verify_circuit_breaker.py``, a script pytest never collected
and that, run by name, wrote ``data/test_circuit_breaker/`` under the checkout. It runs here now, under the isolated
root every ETL test gets from ``Tests/etl/conftest.py``.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest

from src.etl import circuit_breaker
from src.etl.base import ETLError, SimpleETL
from src.etl.circuit_breaker import CircuitBreaker
from src.utils.datetime_utils import utc_now


class FailingETL(SimpleETL):
    """An ETL that fails while it extracts for as long as ``failures_left`` says, and then returns one record."""

    failures_left = 10**9

    def extract(self):
        self.failures_left -= 1
        if self.failures_left >= 0:
            raise ValueError("Simulated failure")
        return [{"id": 1}]


@pytest.fixture
def etl() -> FailingETL:
    """An ETL without retries, whose breaker trips at the second failure and that fails until told otherwise."""
    etl = FailingETL(name="test_circuit_breaker", max_retries=0, retry_delay=0)
    etl.circuit_breaker.failure_threshold = 2
    etl.failures_left = 10**9
    return etl


def _state(etl: FailingETL) -> tuple[int, bool]:
    return etl.circuit_breaker.state.failure_count, etl.circuit_breaker.state.is_open


def test_the_breaker_counts_the_failures_trips_and_skips_the_next_run(etl: FailingETL) -> None:
    with pytest.raises(ETLError, match="Simulated failure"):
        etl.run()
    assert _state(etl) == (1, False)

    with pytest.raises(ETLError, match="Simulated failure"):
        etl.run()
    assert _state(etl) == (2, True)
    assert etl.circuit_breaker.state.total_trips == 1 and etl.circuit_breaker.state.recovery_time > utc_now()
    assert _state(FailingETL(name="test_circuit_breaker")) == (2, True), "the state is the file's: another instance reads it"

    metrics = etl.run()  # an open breaker skips the run without raising: exit 0 in the orchestrator
    assert metrics.records_extracted == 0
    assert [detail["type"] for detail in metrics.errors_detail] == ["CircuitBreakerOpen"]
    assert _state(etl) == (2, True), "a skipped run is neither a failure nor a success"


def test_after_the_recovery_time_one_run_goes_through_and_a_failure_keeps_it_open(etl: FailingETL) -> None:
    for _ in range(2):
        with pytest.raises(ETLError):
            etl.run()
    etl.circuit_breaker.state.recovery_time = utc_now() - timedelta(minutes=1)
    etl.circuit_breaker._save_state()

    with pytest.raises(ETLError, match="Simulated failure"):
        etl.run()
    assert _state(etl) == (3, True), "it failed again: the count grows and the breaker stays open"
    assert etl.circuit_breaker.state.recovery_time > utc_now(), "with a recovery time counted from now"
    assert etl.circuit_breaker.state.total_trips == 1, "and it is still the same trip"


def test_a_run_that_succeeds_closes_the_breaker(etl: FailingETL) -> None:
    for _ in range(2):
        with pytest.raises(ETLError):
            etl.run()
    etl.circuit_breaker.state.recovery_time = utc_now() - timedelta(minutes=1)
    etl.failures_left = 0  # the next extract returns its record

    metrics = etl.run()

    assert metrics.is_successful and metrics.records_extracted == 1
    state = etl.circuit_breaker.state
    assert (state.failure_count, state.is_open, state.recovery_time, state.last_failure_time) == (0, False, None, None)
    assert state.total_trips == 1, "the trips are a count of what happened, and stay"


# --- Under whose name the breaker writes (T-456) ---
#
# A trip («Circuit breaker for … TRIPPED after N failures») and a state that could not be saved came out under
# ``src.etl.circuit_breaker``, and so did the other lines of the breaker: whoever read the log of an ETL did not see that its
# breaker had opened. The base class builds the breaker with its own logger, and every line of the breaker goes under it, the
# INFO ones too; a breaker built alone keeps the logger of the module. The breaker writes no line at DEBUG today.

OWN_NAME = circuit_breaker.logger.name  # the logger of the module, read off it and never typed (T-491), for a breaker that is given none
BEGINS = ("Circuit breaker for", "Failed to load circuit breaker state", "Failed to save circuit breaker state")  # how the lines of the breaker begin


def _lines_of_the_breaker(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, str]]:
    """The records of the lines of the breaker among all the test captured: the logger, the level and the message."""
    return [(record.name, record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith(BEGINS)]


@contextmanager
def _both_loggers_at(caplog: pytest.LogCaptureFixture, etl: FailingETL) -> Iterator[None]:
    """Capture every record of the ETL's logger and of the module's, at every level: the test fails on the name a line comes out under."""
    with caplog.at_level(logging.DEBUG, logger=etl.logger.name), caplog.at_level(logging.DEBUG, logger=OWN_NAME):
        yield


def test_the_base_class_builds_the_breaker_with_its_own_logger(etl: FailingETL) -> None:
    assert etl.logger.name == "ETL.test_circuit_breaker"
    assert etl.circuit_breaker.logger is etl.logger


def test_a_breaker_built_alone_keeps_the_logger_of_its_module(tmp_path: Path) -> None:
    breaker = CircuitBreaker("alone", base_path=tmp_path)

    assert breaker.logger is circuit_breaker.logger
    assert breaker.logger.name == OWN_NAME


def test_a_trip_and_a_state_that_cannot_be_saved_are_said_under_the_etl_logger(etl: FailingETL, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two failed runs trip the breaker, and its state file cannot be written: every line comes under the ETL's logger."""
    state_file = etl.circuit_breaker.state_file
    write_text = Path.write_text

    def refusing(self: Path, *args, **kwargs):
        if self == state_file:
            raise OSError("Disk full")
        return write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", refusing)
    with _both_loggers_at(caplog, etl):
        for _ in range(2):
            with pytest.raises(ETLError, match="Simulated failure"):
                etl.run()
        assert etl.circuit_breaker.state.is_open
        etl.run()  # the open breaker skips the third run

    # The line names the breaker's ETL, then what is lost and what happens next (T-506): the decision of this run was already made,
    # the next one starts from the state saved before it (closed when none was ever saved), and an unsaved state never trips the breaker.
    said = "Failed to save circuit breaker state for test_circuit_breaker: Disk full — the decision of this run stands; the next one reads the state saved before it, or none and starts closed, so a state that cannot be saved never trips the breaker by itself"
    assert [(name, level, message) for name, level, message in _lines_of_the_breaker(caplog) if level == "ERROR"] == [
        ("ETL.test_circuit_breaker", "ERROR", said),
        ("ETL.test_circuit_breaker", "ERROR", "Circuit breaker for test_circuit_breaker TRIPPED after 2 failures."),
        ("ETL.test_circuit_breaker", "ERROR", said),
    ]
    # The run that the open breaker skipped is said at WARNING by the breaker too, under the same name; the line names the time of recovery
    skipped = [(name, level) for name, level, message in _lines_of_the_breaker(caplog) if message.startswith(f"Circuit breaker for {etl.name} is OPEN")]
    assert skipped == [("ETL.test_circuit_breaker", "WARNING")]
    assert all(name != OWN_NAME for name, _, _ in _lines_of_the_breaker(caplog)), "nothing of this breaker under the name of the module"


def test_the_lines_of_a_recovery_and_of_a_reset_go_under_the_etl_logger_too(etl: FailingETL, caplog: pytest.LogCaptureFixture) -> None:
    """The INFO lines of the breaker, at the recovery time and after a run that succeeds: under the ETL's logger as the rest."""
    for _ in range(2):
        with pytest.raises(ETLError):
            etl.run()
    etl.circuit_breaker.state.recovery_time = utc_now() - timedelta(minutes=1)
    etl.failures_left = 0  # the next extract returns its record

    with _both_loggers_at(caplog, etl):
        assert etl.run().is_successful

    assert [(name, message) for name, level, message in _lines_of_the_breaker(caplog) if level == "INFO"] == [
        ("ETL.test_circuit_breaker", "Circuit breaker for test_circuit_breaker recovery time passed. Tentatively closing."),
        ("ETL.test_circuit_breaker", "Circuit breaker for test_circuit_breaker reset after success."),
    ]
    assert all(name != OWN_NAME for name, _, _ in _lines_of_the_breaker(caplog))


def test_the_lines_of_a_breaker_built_alone_stay_under_the_logger_of_its_module(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Without a logger of an ETL, the lines of the breaker keep coming out under the name of its module, as they always did."""
    breaker = CircuitBreaker("alone", failure_threshold=1, base_path=tmp_path)

    with caplog.at_level(logging.DEBUG, logger=OWN_NAME):
        breaker.state_file.write_text("{ not json", encoding="utf-8")
        breaker._load_state()  # WARNING: a state that cannot be read
        breaker.record_failure()  # ERROR: it trips at the first failure
        assert breaker.can_proceed() is False  # WARNING: open
        breaker.state.recovery_time = utc_now() - timedelta(minutes=1)
        assert breaker.can_proceed() is True  # INFO: the recovery time passed
        breaker.record_success()  # INFO: reset

    assert [name for name, _, _ in _lines_of_the_breaker(caplog)] == [OWN_NAME] * 5
    assert [level for _, level, _ in _lines_of_the_breaker(caplog)] == ["WARNING", "ERROR", "WARNING", "INFO", "INFO"]
