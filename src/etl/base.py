"""Base ETL classes and patterns for Watchtower."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.error
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any, Generic, TypeVar, cast

import certifi
import requests

# Set SSL certificate file globally for the ETL process
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

# Retryable exception types for HTTP requests
_RETRYABLE_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.HTTPError,
    TimeoutError,
    ConnectionError,
    urllib.error.URLError,
)
# T-401: ten seconds to establish a connection, thirty for the body. Each address of a name is tried in turn with
# the whole connect timeout, and a site that was down answered nothing for a minute per request with thirty.
_FETCH_TIMEOUT = (10, 30)


def _before_sleep_log_retry(retry_state: Any) -> None:
    """Log before sleeping on a retry: the ETL that asked, the attempt, the seconds waited and the class of the error.

    Never the address that was asked for: it can carry a key, and the line printed it until T-410.
    """
    # retry_state.args[0] is self (the bound method), and an ETL has a name
    etl = retry_state.args[0] if retry_state.args else None
    failure = retry_state.outcome.exception() if retry_state.outcome is not None else None
    _retry_logger.warning(
        "Retrying the request of %s (attempt %d/3), waiting %.1fs: %s",
        getattr(etl, "name", "?"),
        retry_state.attempt_number,
        getattr(retry_state.next_action, "sleep", 0),
        error_text(failure) if failure is not None else "no error",
    )


# Added Type, ensured Generic, List, Any, TypeVar
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from src.config.settings import get_settings
from src.data_quality.deduplication import DeduplicationEngine
from src.etl.circuit_breaker import CircuitBreaker
from src.etl.proxy_manager import ProxyManager
from src.exceptions.base import error_frames, error_text, handle_exception
from src.exceptions.etl import CheckpointError, ETLError
from src.models.base import Stamp, TimestampedModel
from src.utils.datetime_utils import in_utc, utc_now, utc_stamp
from src.utils.etl_runs import entry_script, record_run
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger, get_performance_logger

# The logger of the tenacity retry callbacks, which run before any instance exists. It comes from get_logger like
# every other logger of this file, and with the path of this module for name (T-472).
_retry_logger = get_logger(__name__)

# Type variables for generic ETL
InputType = TypeVar("InputType")
OutputType = TypeVar("OutputType")


class ETLMetrics(BaseModel):
    """Model for ETL execution metrics.

    Enhanced in Epic 1, Story 1.1 to include detailed error tracking and checkpoint status.

    The times of a run are stamps of ours (T-409): the naive UTC clock of ``utc_now()`` in memory, and the zone named in
    every dump, the one a summary is written from.
    """

    start_time: Stamp
    end_time: Stamp | None = None
    duration_seconds: float | None = None
    records_extracted: int = 0
    records_transformed: int = 0
    records_loaded: int = 0
    records_failed: int = 0
    error_count: int = 0
    warnings_count: int = 0

    # Story 1.1: Enhanced error tracking
    errors_detail: list[dict[str, Any]] = []

    # Story 1.1: Checkpoint status tracking
    checkpoint_status: str | None = None  # "resumed" | "new_run" | "checkpoint_saved" | "checkpoint_failed"

    # Story 4.1: Deduplication metrics
    duplicates_found: int = 0
    duplicates_removed: int = 0
    deduplication_time_seconds: float = 0.0

    def finish(self) -> None:
        self.end_time = utc_now()
        if self.start_time:
            self.duration_seconds = (self.end_time - self.start_time).total_seconds()

    @property
    def success_rate(self) -> float:
        # For ETLs with deduplication, records_transformed may be reduced to
        # the final unique item count before load. Treat successful loading of
        # that post-transform/post-dedupe set as 100%, rather than penalizing
        # duplicate removal as if records failed.
        total_records = self.records_transformed or self.records_extracted
        if total_records == 0:
            return 100.0 if self.error_count == 0 and self.records_failed == 0 else 0.0
        return (self.records_loaded / total_records) * 100

    @property
    def is_successful(self) -> bool:
        return self.records_loaded > 0 and self.error_count == 0

    def add_error_detail(
        self,
        error_message: str,
        error_type: str,
        stack_trace: str | None = None,
        context: dict[str, Any] | None = None,
        input_data: Any = None,
    ) -> None:
        """Add detailed error information to metrics.

        What lands here is written into the run summary and the metrics files. A caller that
        holds an exception says of it what ``error_text`` and ``error_frames`` say: the message
        of a request error repeats the whole address that was asked for, key included, so the
        message goes to no file (T-410).

        Args:
            error_message: What ``error_text`` gives for the exception: its class with its HTTP status, and its message
                only when the error is a local one. Anything else is a sentence of the caller's own.
            error_type: Exception class name
            stack_trace: What ``error_frames`` gives: the frames, without one message (optional)
            context: Additional context about the error
            input_data: Input data that caused the error (sanitized)
        """
        error_detail: dict[str, Any] = {
            "timestamp": utc_stamp(utc_now()),
            "message": error_message,
            "type": error_type,
        }

        if stack_trace:
            error_detail["stack_trace"] = stack_trace

        if context:
            error_detail["context"] = context

        if input_data is not None:
            # Truncate large input data to prevent massive metrics files
            input_str = str(input_data)
            if len(input_str) > 500:
                input_str = input_str[:500] + "... (truncated)"
            error_detail["input_data"] = input_str

        self.errors_detail.append(error_detail)
        self.error_count += 1


class ETLCheckpoint(BaseModel):
    """Model for ETL checkpointing.

    The two times are stamps of ours (T-409): a checkpoint read from a file comes in without its zone however the file
    says it, and the file is written again naming it.
    """

    etl_name: str
    checkpoint_id: str
    timestamp: Stamp
    last_processed_id: str | None = None
    last_processed_timestamp: Stamp | None = None
    processed_count: int = 0
    metadata: dict[str, Any] = {}


class BaseETL(ABC, Generic[InputType, OutputType]):
    """Base class for all ETL processes with comprehensive error handling and monitoring."""

    # T-214: runs in a row that may end without records before one fails. A single empty run can be a
    # slow source; three cycles, about eight hours in production, is a source that stopped answering.
    EMPTY_RUNS_BEFORE_FAILURE = 3

    def __init__(
        self,
        name: str,
        description: str | None = None,
        batch_size: int | None = None,
        enable_checkpointing: bool = True,
        max_retries: int = 3,
        retry_delay: int = 5,
        enable_deduplication: bool = True,
        title_similarity_threshold: float = 0.8,
        enable_enrichment: bool = False,
    ):
        self.name = name
        self.description = description or f"ETL process: {name}"
        self.settings = get_settings()
        self.batch_size = batch_size or self.settings.etl.batch_size
        self.enable_checkpointing = enable_checkpointing
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.enable_deduplication = enable_deduplication
        self.title_similarity_threshold = title_similarity_threshold
        self.enable_enrichment = enable_enrichment
        self.logger = get_logger(f"ETL.{name}")
        self.perf_logger = get_performance_logger(f"ETL.{name}")
        self.metrics = ETLMetrics(start_time=utc_now())
        self.current_checkpoint: ETLCheckpoint | None = None
        # settings' validator backfills project_root via _find_project_root(), so it is never None here
        self.data_dir = Path(cast("str", self.settings.project_root)) / "data" / name
        self.checkpoint_dir = self.data_dir / "checkpoints"
        self.output_dir = self.data_dir / "output"

        # Initialize deduplication engine
        self.deduplication_engine = DeduplicationEngine(title_similarity_threshold=self.title_similarity_threshold) if self.enable_deduplication else None

        # Story 7.1: Initialize Circuit Breaker. With the logger of this ETL: a trip, and a state that cannot be saved, are read under
        # the name of the ETL whose breaker opened (T-456), as the rest of its run is
        self.circuit_breaker = CircuitBreaker(etl_name=name, base_path=self.data_dir, etl_logger=self.logger)

        # Story 7.2: Initialize Proxy Manager
        self.proxy_manager = ProxyManager()
        # T-353: the session `http_session` returns while no proxy is configured; None until the first request
        self._http_session: requests.Session | None = None
        # T-401: the one `fetch_url` asks through, without the transport's retries
        self._fetch_session: requests.Session | None = None
        self._request_gave_up = False
        # T-423: whether a stage of the run going on said the failure at ERROR, where it happened. The two lines that
        # follow it under the logger of the ETL go out at DEBUG then.
        self._stage_said_failure = False

        self._ensure_directories()

    def _ensure_directories(self) -> None:
        for directory in [self.data_dir, self.checkpoint_dir, self.output_dir]:
            directory.mkdir(parents=True, exist_ok=True)

    def _load_checkpoint(self) -> ETLCheckpoint | None:
        if not self.enable_checkpointing:
            return None
        checkpoint_file_path = self.checkpoint_dir / "latest.json"
        if not checkpoint_file_path.exists():
            self.logger.info(f"No checkpoint file found at {checkpoint_file_path}.")
            return None
        try:
            self.logger.debug(f"Loading checkpoint from {checkpoint_file_path}")
            checkpoint_data = json.loads(checkpoint_file_path.read_text(encoding="utf-8"))
            return ETLCheckpoint(**checkpoint_data)
        except OSError as e:
            # The class of the error (``error_text``, the form of T-410) and the file by its name: it is always this one, under the
            # ETL's own folder. Each line of a checkpoint that fails says so.
            self.logger.error(f"I/O error loading checkpoint {checkpoint_file_path.name}: {error_text(e)}")
            raise CheckpointError(
                f"I/O error loading checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="load",
                etl_name=self.name,
            ) from e
        except json.JSONDecodeError as e:
            self.logger.error(f"JSON decode error loading checkpoint {checkpoint_file_path.name}: {error_text(e)}")
            raise CheckpointError(
                f"JSON decode error loading checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="load",
                etl_name=self.name,
            ) from e
        except PydanticValidationError as e:
            self.logger.error(f"Pydantic validation error loading checkpoint {checkpoint_file_path.name}: {error_text(e)}")
            raise CheckpointError(
                f"Pydantic validation error loading checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="load",
                etl_name=self.name,
            ) from e
        except Exception as e:
            self.logger.error(
                f"Unexpected error loading checkpoint {checkpoint_file_path}: {e}",
                exc_info=True,
            )
            raise CheckpointError(
                f"Unexpected error loading checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="load",
                etl_name=self.name,
            ) from e

    def _save_checkpoint(self, checkpoint: ETLCheckpoint) -> None:
        if not self.enable_checkpointing:
            return
        checkpoint_file_path = self.checkpoint_dir / "latest.json"
        try:
            self.logger.debug(f"Saving checkpoint to {checkpoint_file_path}")
            checkpoint_json = checkpoint.model_dump_json(indent=2)
            checkpoint_file_path.write_text(checkpoint_json, encoding="utf-8")
            # At DEBUG since T-449: an ETL that checkpoints every page wrote one INFO line per page, 56 in a run of Gumroad
            self.logger.debug(f"Checkpoint {checkpoint.checkpoint_id} saved successfully to {checkpoint_file_path}")
        except OSError as e:
            # As when a checkpoint is loaded: the class of the error, and the file by its name
            self.logger.error(f"I/O error saving checkpoint {checkpoint_file_path.name}: {error_text(e)}")
            raise CheckpointError(
                f"I/O error saving checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="save",
                etl_name=self.name,
            ) from e
        except TypeError as e:  # Pydantic model_dump_json can raise TypeError
            self.logger.error(f"Serialization error saving checkpoint {checkpoint_file_path.name}: {error_text(e)}")
            raise CheckpointError(
                f"Serialization error saving checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="save",
                etl_name=self.name,
            ) from e
        except Exception as e:
            self.logger.error(
                f"Unexpected error saving checkpoint {checkpoint_file_path}: {e}",
                exc_info=True,
            )
            raise CheckpointError(
                f"Unexpected error saving checkpoint: {e}",
                checkpoint_path=str(checkpoint_file_path),
                operation="save",
                etl_name=self.name,
            ) from e

    def _entry_script(self) -> str | None:
        """The registered script this process was started as, for its row of the runs aggregate (T-303).

        The orchestrator starts a script as ``python <script>``, so the row can name it; under pytest there is no
        such script, and the row goes without it. The row is written all the same if this fails.
        """
        try:
            return entry_script(Path(cast("str", self.settings.project_root)))
        except Exception as e:
            self.logger.debug(f"Could not name the entry script for the runs aggregate: {e}")
            return None

    @property
    def http_session(self) -> Any:  # requests.Session
        """Get a configured HTTP session.

        With proxies configured every access returns a new session, so that each request leaves through the next
        proxy. Without them every session would be the same one, so the instance keeps a single session: its
        connections are reused from request to request and it keeps whatever the sources set during the run, as any
        session does. ``run`` closes it (T-353).
        """
        if self.proxy_manager.proxies:
            return self.proxy_manager.get_session(retries=self.max_retries)
        if self._http_session is None:
            self._http_session = self.proxy_manager.get_session(retries=self.max_retries)
        return self._http_session

    @property
    def _request_session(self) -> Any:  # requests.Session
        """The session ``fetch_url`` asks through: ``http_session`` without the transport's own retries (T-401).

        ``fetch_url`` asks a failed request again twice; on a session whose adapter retried each of those too, one
        address cost twelve connections. The users of ``http_session`` keep its retries: that adapter is the only
        level they have.
        """
        if self.proxy_manager.proxies:
            return self.proxy_manager.get_session(retries=0)
        if self._fetch_session is None:
            self._fetch_session = self.proxy_manager.get_session(retries=0)
        return self._fetch_session

    def close_http_session(self) -> None:
        """Close the sessions kept, if any was kept; the next access opens others."""
        kept, self._http_session, self._fetch_session = (self._http_session, self._fetch_session), None, None
        for session in kept:
            if session is None:
                continue
            try:
                session.close()
            except Exception as e:  # closing a connection must never fail the run
                self.logger.debug(f"Could not close the HTTP session: {e}")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type(_RETRYABLE_ERRORS),
        before_sleep=_before_sleep_log_retry,
        reraise=True,
    )
    def _request(self, url: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", _FETCH_TIMEOUT)
        response = self._request_session.get(url, **kwargs)
        response.raise_for_status()
        return response

    def fetch_url(self, url: str, **kwargs: Any) -> requests.Response:
        """Fetch a URL, asking again the requests that fail in a way worth it.

        This is the recommended method for all HTTP GET requests in ETL subclasses. A connection error, a timeout,
        a 429 and a 5xx are asked again, three attempts in all, two seconds and two seconds apart: the wait doubles
        with the attempt and is never under two (``multiplier=1`` with ``min=2``). It is the only level of retries of
        the request (T-401). A connection has ten seconds to be established and a body thirty to arrive unless the
        caller says otherwise: each address of a name is tried in turn with the whole connect timeout, and a site
        that was down answered nothing for a minute per request with thirty.

        When the third attempt fails the request has given up, and the stage that asked (``extract``, ``transform``,
        ``load``) is not started again by the base class: every request of a new attempt would fail the same way.

        Args:
            url: The URL to fetch.
            **kwargs: Additional keyword arguments forwarded to
                ``requests.Session.get()`` (e.g. *headers*, *params*, *timeout*).

        Returns:
            A ``requests.Response`` object.

        Raises:
            requests.exceptions.RequestException: The error of the third attempt, as it was raised.
        """
        try:
            return self._request(url, **kwargs)
        except _RETRYABLE_ERRORS:
            self._request_gave_up = True
            raise

    def fetch_json(self, url: str, **kwargs: Any) -> Any:
        """Fetch a URL and return the parsed JSON response.

        Convenience wrapper around :meth:`fetch_url` that parses the
        response body as JSON.

        Args:
            url: The URL to fetch.
            **kwargs: Additional keyword arguments forwarded to
                ``requests.Session.get()``.

        Returns:
            Parsed JSON data (typically ``dict`` or ``list``).
        """
        response = self.fetch_url(url, **kwargs)
        return response.json()

    def _generate_checksum(self, data: Any) -> str:
        """Generate SHA256 checksum for data integrity verification.

        Args:
            data: Data to generate checksum for.

        Returns:
            SHA256 hexdigest string.
        """
        return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()

    def _retry_operation(self, operation_name: str, operation_func) -> Any:
        last_exception = None
        for attempt in range(self.max_retries + 1):
            self._request_gave_up = False
            try:
                return operation_func()
            except Exception as e:
                last_exception = e
                if self._request_gave_up:
                    # A request used its three attempts (T-401): every request of a new attempt would fail the same
                    # way, each after its connect timeout.
                    self._stage_said_failure = True
                    self.logger.error(f"{operation_name} failed, its request gave up: {error_text(e)}")
                    raise
                if attempt < self.max_retries:
                    delay = self.retry_delay * (2**attempt)
                    self.logger.warning(f"{operation_name} failed (attempt {attempt + 1}/{self.max_retries + 1}): {error_text(e)}. Retrying in {delay}s...")
                    time.sleep(delay)
                else:
                    attempts = self.max_retries + 1
                    self._stage_said_failure = True
                    self.logger.error(f"{operation_name} failed after {attempts} attempt{'s' if attempts != 1 else ''}: {error_text(e)}")
        if last_exception:
            raise last_exception

    @abstractmethod
    def extract(self) -> list[InputType]:
        """Extracts data from the source.

        This method should be implemented by subclasses to define the data
        extraction logic from a specific source.

        Returns:
            List[InputType]: A list of raw data items.
        """
        pass

    @abstractmethod
    def transform(self, data: list[InputType]) -> list[OutputType]:
        """Transforms the extracted data.

        This method should be implemented by subclasses to define the
        data transformation logic, converting raw data into a structured
        or processed format.

        Args:
            data: A list of raw data items extracted from the source.

        Returns:
            List[OutputType]: A list of transformed data items.
        """
        pass

    @abstractmethod
    def load(self, data: list[OutputType]) -> None:
        """Loads the transformed data into the destination.

        This method should be implemented by subclasses to define the
        data loading logic, storing the processed data in a target
        system (e.g., database, file).

        Args:
            data: A list of transformed data items to be loaded.
        """
        pass

    def should_stop_on_error(self, error: Exception) -> bool:
        return isinstance(error, (KeyboardInterrupt, MemoryError, SystemExit))

    def _purge_old_artifacts(self) -> None:
        """Purge timestamped artifacts older than settings.etl.cleanup_old_data_days.

        Keeps `*_latest.*` files always. Applies to files within `self.output_dir`. A file that cannot be removed is
        skipped and said, by its name under the output folder, with the class of the error. A failure of the purge itself
        is not caught here: it goes up to ``run``, which says the step once and goes on. Until 2026-12-07 the purge
        swallowed it in a line of its own, and the line of the run was never written.
        """
        days = self.settings.etl.cleanup_old_data_days
        if days <= 0:
            return
        # The epoch of the cutoff is taken in UTC: read without its zone, the clock of ``utc_now()`` is taken as the
        # time of the machine, and in a zone east of Greenwich the cutoff falls an hour early, so a file half an hour
        # past its time stayed (T-409).
        cutoff = in_utc(utc_now()).timestamp() - (days * 86400)
        for file_path in self.output_dir.glob("**/*"):
            if not file_path.is_file():
                continue
            name = file_path.name
            if "latest" in name:
                continue
            try:
                if file_path.stat().st_mtime < cutoff:
                    file_path.unlink(missing_ok=True)
            except Exception as e:
                # Its name under the output folder: the name alone at the top, the folder of one below
                self.logger.warning(f"Retention purge skipped for {file_path.relative_to(self.output_dir).as_posix()}: {error_text(e)}")

    def _apply_deduplication(self, data: list[OutputType]) -> list[OutputType]:
        """Apply deduplication to transformed data.

        Args:
            data: List of transformed data items.

        Returns:
            List of deduplicated data items.
        """
        if not self.enable_deduplication or not self.deduplication_engine:
            self.logger.debug("Deduplication disabled, returning original data")
            return data

        if not data:
            self.logger.debug("No data to deduplicate")
            return data

        # Filter for items that inherit from TimestampedModel
        timestamped_data: list[OutputType] = []
        for item in data:
            if isinstance(item, TimestampedModel):
                timestamped_data.append(item)
            else:
                # For non-TimestampedModel items, just add them back without deduplication
                timestamped_data.append(item)

        # Only deduplicate TimestampedModel items
        # (isinstance cannot narrow the unbounded OutputType TypeVar, hence the cast)
        deduplicable_items = cast("list[TimestampedModel]", [item for item in timestamped_data if isinstance(item, TimestampedModel)])
        non_deduplicable_items = [item for item in timestamped_data if not isinstance(item, TimestampedModel)]

        if not deduplicable_items:
            self.logger.debug("No deduplicable items found")
            return data

        # Apply deduplication
        deduplication_start = utc_now()
        try:
            result = self.deduplication_engine.find_duplicates(deduplicable_items)

            # Update metrics
            deduplication_time = (utc_now() - deduplication_start).total_seconds()
            self.metrics.duplicates_found = len(result.duplicate_groups)
            self.metrics.duplicates_removed = result.duplicates_removed
            self.metrics.deduplication_time_seconds = deduplication_time

            self.logger.info(f"Deduplication completed: {result.total_items} items -> {len(result.unique_items)} unique, {result.duplicates_removed} duplicates removed in {deduplication_time:.2f}s")

            # Return unique items + non-deduplicable items
            unique_items = result.unique_items

            # Convert unique_items back to models if they are dicts and we have a model class
            # DeduplicationEngine returns dicts, but we need to maintain the original model type
            if deduplicable_items and unique_items and isinstance(unique_items[0], dict):
                model_class = type(deduplicable_items[0])
                try:
                    # Deliberate re-typing of unique_items: dicts -> original model class
                    unique_items = [model_class(**item) for item in unique_items]  # type: ignore[misc]
                except Exception as e:
                    self.logger.warning(f"Failed to convert deduplicated items back to model {model_class.__name__}: {e}")
                    # Fallback to returning dicts if conversion fails, though this might cause downstream issues

            final_items = unique_items + non_deduplicable_items

            # Update record count for transformed items
            self.metrics.records_transformed = len(final_items)

            # On the dict fallback path above, callers receive plain dicts despite the
            # list[OutputType] signature (pre-existing, acknowledged wart in the warning log)
            return cast("list[OutputType]", final_items)

        except Exception as e:
            self.logger.error(f"Deduplication failed: {error_text(e)}")
            self.metrics.add_error_detail(
                error_message=f"Deduplication failed: {error_text(e)}",
                error_type=type(e).__name__,
                context={"etl_name": self.name, "item_count": len(deduplicable_items)},
            )
            # Return original data if deduplication fails
            return data

    def on_run_start(self) -> None:
        """The step a class built on this one takes where each run starts; nothing here.

        ``run()`` calls it once each run, first thing after it starts the metrics and the timer of the run: before the circuit
        breaker is read and before the first stage, so a run that the breaker then skips has called it too (T-448). It is the door
        for what an instance carries from one run to the next and every run makes whole again: a class built on this one defines
        no ``run`` of its own (T-359), so until this hook existed that could be done only outside ``run()``.
        """

    def run(self) -> ETLMetrics:
        """Executes the complete ETL pipeline.

        This method orchestrates the ETL process by:
        1. Initializing metrics and performance logging.
        2. Calling the `on_run_start` hook, the step a class built on this one takes where a run starts (T-448).
        3. Reading the circuit breaker: an open one skips the run.
        4. Attempting to load a checkpoint if enabled.
        5. Calling the `extract` method to get data.
        6. Calling the `transform` method to process the extracted data.
        7. Calling the `load` method to store the transformed data.
        8. Handling retries for each stage (extract, transform, load).
        9. Managing checkpoint saving and deletion.
        10. Capturing metrics, logging results, and handling exceptions.

        Returns:
            ETLMetrics: An object containing metrics about the ETL run.

        Raises:
            ETLError: If the ETL process encounters an unrecoverable error, or when it ends without
                records for ``EMPTY_RUNS_BEFORE_FAILURE`` runs in a row (T-214).
        """
        self.logger.info(f"Starting ETL process: {self.name}")
        self.perf_logger.start(f"ETL_{self.name}")
        self.metrics = ETLMetrics(start_time=utc_now())
        # T-423: a run starts without a failure said by a stage of the one before
        self._stage_said_failure = False
        # T-448: the step of the class built on this one, once per run, before the breaker is read and before the first stage
        self.on_run_start()

        # Story 7.1: Check Circuit Breaker
        if not self.circuit_breaker.can_proceed():
            self.logger.warning(f"ETL {self.name} skipped due to open circuit breaker.")
            recovery_time = self.circuit_breaker.state.recovery_time
            self.metrics.add_error_detail(
                error_message="Circuit breaker is open. ETL execution skipped.", error_type="CircuitBreakerOpen", context={"recovery_time": utc_stamp(recovery_time) if recovery_time else None}
            )
            self.metrics.finish()
            return self.metrics

        run_threw_exception = False
        try:
            # Story 1.1: Track checkpoint status
            self.current_checkpoint = self._load_checkpoint()
            if self.current_checkpoint:
                self.metrics.checkpoint_status = "resumed"
                self.logger.info(f"Resuming from checkpoint: {self.current_checkpoint.checkpoint_id}")
            else:
                self.metrics.checkpoint_status = "new_run"

            extracted = self._retry_operation("extract", self.extract)
            self.metrics.records_extracted = len(extracted)
            self.logger.info(f"Extracted {self.metrics.records_extracted} records")

            if not extracted:
                self.logger.info("No data extracted.")
            else:
                transformed = self._retry_operation("transform", lambda: self.transform(extracted))
                self.metrics.records_transformed = len(transformed)
                self.logger.info(f"Transformed {self.metrics.records_transformed} records")

                if not transformed:
                    self.logger.info("No data after transformation. Skipping load.")
                else:
                    # Story 4.1: Apply deduplication after transformation
                    deduplicated = self._apply_deduplication(transformed)

                    # Story 8.x: Apply AI Enrichment (if enabled)
                    enriched = deduplicated
                    if self.enable_enrichment:
                        try:
                            from src.intelligence.enrichment import ContentEnricher

                            enricher = ContentEnricher()
                            # Enrichment is only enabled for ETLs whose OutputType is a BaseModel;
                            # the unbounded OutputType TypeVar cannot express that bound, hence the casts.
                            enriched = cast("list[OutputType]", enricher.enrich_batch(cast("list[BaseModel]", deduplicated)))
                        except Exception as e:
                            # The type of the error: enrichment asks a model, and the message of its request repeats the address (T-410)
                            self.logger.warning(f"AI Enrichment failed: {error_text(e)}")
                            enriched = deduplicated  # Fallback to unenriched

                    self._retry_operation("load", lambda: self.load(enriched))
                    self.metrics.records_loaded = len(enriched)
                    self.logger.info(f"Loaded {self.metrics.records_loaded} records")

                    if self.enable_checkpointing and self.metrics.is_successful:
                        (self.checkpoint_dir / "latest.json").unlink(missing_ok=True)

                    # Retention: purge old timestamped artifacts. The purge says each file it skips, and lets a failure of
                    # itself come up: it is said here once, with the class of the error (``error_text``, the form of T-410),
                    # and the run goes on. Its records are loaded, and a purge of a class built on this one may raise too.
                    try:
                        self._purge_old_artifacts()
                    except Exception as e:
                        self.logger.warning(f"Retention step failed: {error_text(e)}")

            # Every run ends here, with records or without (T-214): _note_empty_run() says which in
            # the summary. One without records leaves the circuit breaker as it is: nothing to count.
            if self.metrics.is_successful:
                self.logger.info(f"ETL process completed successfully. Success rate: {self.metrics.success_rate:.1f}%")
                # Story 7.1: Record success
                self.circuit_breaker.record_success()

        except Exception as e:
            run_threw_exception = True

            # Story 7.1: Record failure
            self.circuit_breaker.record_failure()

            # Story 1.1: Capture detailed error information. The message of a request error repeats the address that was
            # asked for, key included, and the summary and the metrics files are read by the Metrics tab: the detail
            # says what error_text says of the error, and error_frames keeps where it happened (T-410).
            err_ctx = {"etl_name": self.name, "metrics": self.metrics.model_dump()}
            self.metrics.add_error_detail(error_message=error_text(e), error_type=type(e).__name__, stack_trace=error_frames(e), context=err_ctx)

            # T-423: a stage that failed inside ``_retry_operation`` already said the failure at ERROR, where it happened, and
            # this line says the same error again: it goes out at DEBUG. A failure outside the stages (a checkpoint that
            # cannot be read, or removed after the load) has no line of a stage, and this one stays at ERROR.
            handle_exception(e, logger=self.logger, reraise=False, add_context=err_ctx, level=logging.DEBUG if self._stage_said_failure else logging.ERROR)
            final_msg = f"ETL process '{self.name}' failed: {error_text(e)}"
            # ``from None``: the interpreter prints neither the cause's message nor its frames, a traceback quotes both.
            # The error raised keeps the frames where it happened, and ``cause`` for whoever reads it.
            raise ETLError(final_msg, context=err_ctx, cause=e).with_traceback(e.__traceback__) from None
        finally:
            self.close_http_session()
            self.metrics.finish()
            # T-214: how the run ended goes into its summary; a streak of empty runs fails this one (raised below)
            empty_failure = self._note_empty_run(run_threw_exception)
            self.perf_logger.end(success=not run_threw_exception and self.metrics.error_count == 0)

            # Persist per-run summary (always attempt; best-effort)
            try:
                ts = utc_now().strftime("%Y%m%d_%H%M%S")
                run_summary = {
                    "etl_name": self.name,
                    "start_time": utc_stamp(self.metrics.start_time),
                    "end_time": utc_stamp(self.metrics.end_time) if self.metrics.end_time else None,
                    "duration_seconds": self.metrics.duration_seconds,
                    "records_extracted": self.metrics.records_extracted,
                    "records_transformed": self.metrics.records_transformed,
                    "records_loaded": self.metrics.records_loaded,
                    "records_failed": self.metrics.records_failed,
                    "error_count": self.metrics.error_count,
                    # Story 1.1: Include enhanced metrics
                    "errors_detail": self.metrics.errors_detail,
                    "checkpoint_status": self.metrics.checkpoint_status,
                    "success": self.metrics.is_successful and self.metrics.error_count == 0,
                    **self.run_verdict,  # status, empty_streak, last_records_at (T-214)
                    "output_dir": str(self.output_dir),
                }
                # Write timestamped and latest summaries in ETL output dir, whole: a write that fails leaves the previous file for
                # the Metrics tab. ``default=str`` writes the datetimes the context of an error holds, as the dump in place did.
                write_json_whole(self.output_dir / f"run_summary_{ts}.json", run_summary, default=str)
                write_json_whole(self.output_dir / "run_summary_latest.json", run_summary, default=str)

                # Update global aggregated metrics (project_root is validator-backfilled, never None). One writer at
                # a time under a lock, and the dead rows dropped (T-300, T-303); the row names its script.
                root = Path(cast("str", self.settings.project_root))
                record_run(root, self.name, run_summary, self._entry_script())
                metrics_dir = root / "data" / "metrics"

                # Story 1.1: Save per-ETL metrics in data/metrics/{etl_name}/ pattern
                etl_metrics_dir = metrics_dir / self.name
                etl_metrics_dir.mkdir(parents=True, exist_ok=True)

                # Create timestamped metrics file as specified in AC2. The name of the file keeps the clock it has, as every
                # file name does; the ``timestamp`` the file holds is the same moment, written as a stamp that names its zone.
                stamped = utc_now()
                per_etl_metrics_file = etl_metrics_dir / f"{stamped:%Y%m%d_%H%M%S}_metrics.json"

                # Store full metrics object with enhanced details
                metrics_data = {
                    "etl_name": self.name,
                    "timestamp": utc_stamp(stamped),
                    "start_time": utc_stamp(self.metrics.start_time),
                    "end_time": utc_stamp(self.metrics.end_time) if self.metrics.end_time else None,
                    "duration_seconds": self.metrics.duration_seconds,
                    "records_extracted": self.metrics.records_extracted,
                    "records_transformed": self.metrics.records_transformed,
                    "records_loaded": self.metrics.records_loaded,
                    "records_failed": self.metrics.records_failed,
                    "error_count": self.metrics.error_count,
                    "warnings_count": self.metrics.warnings_count,
                    "success_rate": self.metrics.success_rate,
                    "is_successful": self.metrics.is_successful,
                    # Enhanced tracking from Story 1.1
                    "errors_detail": self.metrics.errors_detail,
                    "checkpoint_status": self.metrics.checkpoint_status,
                    **self.run_verdict,  # status, empty_streak, last_records_at (T-214)
                    "output_dir": str(self.output_dir),
                    "story_1_1_enhanced": True,
                }

                write_json_whole(per_etl_metrics_file, metrics_data, default=str)

                # Also update latest file for this ETL
                latest_metrics_file = etl_metrics_dir / "latest_metrics.json"
                write_json_whole(latest_metrics_file, metrics_data, default=str)

                self.logger.debug(f"Per-ETL metrics saved to {per_etl_metrics_file}")
            except Exception as e:
                self.logger.warning(f"Failed to write ETL run summary: {error_text(e)}")

        if empty_failure:
            # Raised outside the try above on purpose: a quiet source is not a failing dependency, so
            # the circuit breaker keeps no record of it and the ETL is asked again next cycle.
            raise ETLError(empty_failure, context={**self.run_verdict, "etl_name": self.name})

        return self.metrics

    def _previous_run_summary(self) -> dict[str, Any]:
        """The summary of the last run, or an empty dict when there is none or it cannot be read."""
        try:
            summary = json.loads((self.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return summary if isinstance(summary, dict) else {}

    def _note_empty_run(self, run_failed: bool) -> str | None:
        """Say how this run ended in its summary, and why it fails when a streak of empty runs says so (T-214).

        A run that raises fails on its own, and the orchestrator counts it. One that ends without a
        record and without an error used to exit 0, which is how a source stayed silent for seven
        months while every cycle read ``Successful``. Each summary now carries the streak of
        consecutive empty runs, and the ``EMPTY_RUNS_BEFORE_FAILURE``-th in a row fails. A source
        that never loaded records counts the same way: every ETL of a cycle is expected to bring
        records, and one that never did is a defect no one has seen.

        Args:
            run_failed: Whether the pipeline raised.

        Returns:
            The reason this run fails, or None when it does not.
        """
        previous = self._previous_run_summary()
        streak_before = previous.get("empty_streak")
        last_records_at = previous.get("last_records_at") or (previous.get("end_time") if previous.get("records_loaded") else None)
        if run_failed:
            # A failed run is a failure of its own: the streak counts consecutive empty runs, and starts over
            self.run_verdict = {"status": "failed", "empty_streak": 0, "last_records_at": last_records_at}
            return None
        if self.metrics.records_loaded > 0:
            self.run_verdict = {"status": "ok", "empty_streak": 0, "last_records_at": utc_stamp(self.metrics.end_time) if self.metrics.end_time else None}
            return None

        streak = (streak_before if isinstance(streak_before, int) else 0) + 1
        self.run_verdict = {"status": "empty", "empty_streak": streak, "last_records_at": last_records_at}
        if streak < self.EMPTY_RUNS_BEFORE_FAILURE:
            self.logger.warning(f"ETL '{self.name}' loaded no records ({streak} of {self.EMPTY_RUNS_BEFORE_FAILURE} runs in a row before it fails)")
            return None

        reason = f"ETL '{self.name}' loaded no records for {streak} runs in a row; " + (f"the last run with records ended at {last_records_at}" if last_records_at else "it has never loaded records")
        self.logger.error(reason)
        self.metrics.add_error_detail(error_message=reason, error_type="EmptyStreak", context={**self.run_verdict, "etl_name": self.name})
        return reason


class SimpleETL(BaseETL[dict, dict]):
    def __init__(self, name: str, **kwargs):
        super().__init__(name, **kwargs)

    def extract(self) -> list[dict[str, Any]]:
        return []

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return data

    def load(self, data: list[dict[str, Any]]) -> None:
        out_f = self.output_dir / f"{self.name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        # Whole, never onto the previous file; ``default=str`` as before, so the bytes are the same
        write_json_whole(out_f, data, default=str)
        self.logger.info(f"Data saved to {out_f}")


class DataFrameETL(BaseETL[InputType, OutputType], Generic[InputType, OutputType]):  # Explicitly Generic again
    def __init__(self, name: str, **kwargs):
        super().__init__(name, **kwargs)
        try:
            import pandas as pd

            self.pd = pd
        except ImportError:
            self.logger.error("Pandas required but not installed.")
            raise

    @abstractmethod
    def extract_to_dataframe(self) -> Any:  # pd.DataFrame
        """Extracts data and returns it as a Pandas DataFrame.

        Subclasses should implement this method to fetch data from a source
        and structure it into a Pandas DataFrame.

        Returns:
            pandas.DataFrame: The extracted data as a DataFrame.
        """
        pass

    @abstractmethod
    def transform_dataframe(self, df: Any) -> list[OutputType]:  # df: pd.DataFrame
        """Transforms data from a Pandas DataFrame into a list of OutputType objects.

        Subclasses should implement this method to perform data processing,
        cleaning, and transformation using DataFrame operations, then convert
        the results into the desired output format.

        Args:
            df (pandas.DataFrame): The input DataFrame to be transformed.

        Returns:
            List[OutputType]: A list of transformed data objects.
        """
        pass

    def extract(self) -> list[InputType]:
        self.logger.debug("DataFrameETL.extract() using extract_to_dataframe().")
        df = self.extract_to_dataframe()
        return df.to_dict(orient="records") if df is not None else []

    def transform(self, data: list[InputType]) -> list[OutputType]:
        if not data:
            return []
        df = self.pd.DataFrame(data)
        return self.transform_dataframe(df)

    def load(self, data: list[OutputType]) -> None:
        if not data:
            self.logger.info("No data to load.")
            return
        df_to_save = self.pd.DataFrame([i.model_dump() if isinstance(i, BaseModel) else i for i in data])
        out_f = self.output_dir / f"{self.name}_output.csv"
        df_to_save.to_csv(out_f, index=False)
        self.logger.info(f"DataFrameETL default load saved to {out_f}")

    def save_as_csv(self, data: list[dict[str, Any]], filename: str | None = None) -> Path:
        if not filename:
            filename = f"{self.name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        out_f = self.output_dir / filename
        self.pd.DataFrame(data).to_csv(out_f, index=False, encoding="utf-8")
        self.logger.info(f"Data saved as CSV to {out_f}")
        return out_f

    def save_as_parquet(self, data: list[dict[str, Any]], filename: str | None = None) -> Path:
        if not filename:
            filename = f"{self.name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.parquet"
        out_f = self.output_dir / filename
        self.pd.DataFrame(data).to_parquet(out_f, index=False)
        self.logger.info(f"Data saved as Parquet to {out_f}")
        return out_f
