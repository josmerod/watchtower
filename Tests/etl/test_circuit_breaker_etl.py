"""The circuit breaker of a BaseETL through its runs: count, trip, skip and recover (T-324).

Until T-324 the only place this scenario ran was ``Tests/verify_circuit_breaker.py``, a script pytest never collected
and that, run by name, wrote ``data/test_circuit_breaker/`` under the checkout. It runs here now, under the isolated
root every ETL test gets from ``Tests/etl/conftest.py``.
"""

from datetime import timedelta

import pytest

from src.etl.base import ETLError, SimpleETL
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
