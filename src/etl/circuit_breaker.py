"""Circuit Breaker for ETL processes.

Prevents cascading failures by temporarily disabling ETLs that fail repeatedly.
"""

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import cast

from pydantic import BaseModel

from src.config.settings import get_settings
from src.models.base import Stamp
from src.utils.datetime_utils import utc_now
from src.utils.logging import get_logger

# Of a breaker built without the logger of an ETL (T-456); one built with it writes under that one
logger = get_logger(__name__)


class CircuitBreakerState(BaseModel):
    """Persistent state for the circuit breaker.

    The two times are stamps of ours (T-409): the naive UTC clock of ``utc_now()`` in memory, and the zone named in the
    file. A state read back from its file comes in without its zone, however the file says it.
    """

    etl_name: str
    failure_count: int = 0
    last_failure_time: Stamp | None = None
    is_open: bool = False
    recovery_time: Stamp | None = None
    total_trips: int = 0


class CircuitBreaker:
    """Manages the health state of an ETL process.

    Every line of the breaker goes under ``self.logger``: the logger of the ETL it belongs to when it is built with one, which is
    what ``BaseETL`` does (T-456), and otherwise the logger of this module. Until 2026-12-07 a trip, and a state that could not be
    saved, came out under ``src.etl.circuit_breaker``: whoever read the log of an ETL did not see that its breaker had opened.
    """

    def __init__(
        self,
        etl_name: str,
        failure_threshold: int = 5,
        recovery_timeout_minutes: int = 30,
        base_path: Path | None = None,
        etl_logger: logging.Logger | None = None,
    ):
        self.etl_name = etl_name
        self.failure_threshold = failure_threshold
        self.recovery_timeout_minutes = recovery_timeout_minutes
        # The logger the lines of the breaker go under: that of the ETL when it is given one (T-456), and the module's own otherwise
        self.logger = etl_logger if etl_logger is not None else logger

        settings = get_settings()
        # settings' validator backfills project_root, so it is never None here
        base_path = base_path or (Path(cast("str", settings.project_root)) / "data" / etl_name)
        self.state_file = base_path / "circuit_breaker.json"

        # Ensure directory exists
        if not self.state_file.parent.exists():
            self.state_file.parent.mkdir(parents=True, exist_ok=True)

        self.state = self._load_state()

    def _load_state(self) -> CircuitBreakerState:
        """Load state from JSON file."""
        if self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                return CircuitBreakerState(**data)
            except Exception as e:
                self.logger.warning(f"Failed to load circuit breaker state for {self.etl_name}: {e}")

        return CircuitBreakerState(etl_name=self.etl_name)

    def _save_state(self) -> None:
        """Save state to JSON file.

        The decision that led here was already made with the state in memory: this run stands by it, and the save carries it to
        the next one (T-506). A state that cannot be saved never trips the breaker by itself — the next process reads the state
        saved before it, or none and starts closed.
        """
        try:
            self.state_file.write_text(self.state.model_dump_json(indent=2), encoding="utf-8")
        except Exception as e:
            lost = "the decision of this run stands; the next one reads the state saved before it, or none and starts closed, so a state that cannot be saved never trips the breaker by itself"
            self.logger.error(f"Failed to save circuit breaker state for {self.etl_name}: {e} — {lost}")

    def can_proceed(self) -> bool:
        """Check if the ETL is allowed to run."""
        if not self.state.is_open:
            return True

        # Check if recovery time has passed
        if self.state.recovery_time and utc_now() >= self.state.recovery_time:
            self.logger.info(f"Circuit breaker for {self.etl_name} recovery time passed. Tentatively closing.")
            # Note: We don't fully close it yet; we allow one run to prove itself.
            # But for simplicity in this implementation, we can just return True.
            # If it fails again, it will trip immediately if we don't reset count.
            # Strategy: Let it run. If it succeeds, record_success will reset.
            # If it fails, record_failure will update timestamp and keep it open.
            return True

        self.logger.warning(f"Circuit breaker for {self.etl_name} is OPEN. Recovery at {self.state.recovery_time} (UTC).")
        return False

    def record_success(self) -> None:
        """Record a successful run."""
        if self.state.failure_count > 0 or self.state.is_open:
            self.logger.info(f"Circuit breaker for {self.etl_name} reset after success.")
            self.state.failure_count = 0
            self.state.is_open = False
            self.state.recovery_time = None
            self.state.last_failure_time = None
            self._save_state()

    def record_failure(self) -> None:
        """Record a failed run."""
        self.state.failure_count += 1
        self.state.last_failure_time = utc_now()

        if self.state.failure_count >= self.failure_threshold:
            if not self.state.is_open:
                self.state.is_open = True
                self.state.total_trips += 1
                self.logger.error(f"Circuit breaker for {self.etl_name} TRIPPED after {self.state.failure_count} failures.")

            # Extend recovery time (could be exponential, but fixed for now)
            self.state.recovery_time = utc_now() + timedelta(minutes=self.recovery_timeout_minutes)

        self._save_state()
