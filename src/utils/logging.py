"""Enhanced logging utilities for Watchtower with structured logging support."""

import errno
import json
import logging
import logging.handlers
import os
import sys
import time
import warnings
from collections.abc import MutableMapping
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows: the rotation of the common log file runs there without its lock
    fcntl = None  # type: ignore[assignment]

# How long a process asks again for the lock of the rotation, and how often. A rotation is a rename, a matter of
# milliseconds; a holder stuck in one (a filesystem that stalls) must not hold every logging thread with it.
LOCK_WAIT_SECONDS = 5.0
LOCK_POLL_SECONDS = 0.01


def _get_settings():
    """Lazy import of settings to avoid circular imports."""
    try:
        from src.config.settings import get_settings

        return get_settings()
    except ImportError:
        # Fallback for basic logging configuration
        return None


class StructuredFormatter(logging.Formatter):
    """Structured JSON formatter for logging."""

    def format(self, record: logging.LogRecord) -> str:
        """Format log record as structured JSON.

        Args:
            record: The log record to format.

        Returns:
            Formatted JSON string.
        """
        log_data = {
            # The wall clock of the process, as before, with its zone at the end: without it the stamp cannot be placed on a timeline
            "timestamp": datetime.fromtimestamp(record.created).astimezone().isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }

        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        # Add extra fields if present
        if hasattr(record, "extra_fields"):
            log_data.update(record.extra_fields)

        # Add process and thread info
        log_data["process_id"] = record.process
        log_data["thread_id"] = record.thread

        return json.dumps(log_data, ensure_ascii=False)


class _FolderMakingRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating file handler that makes its folder when it opens the file, and that, among the processes
    writing it, lets one of them rotate at a time.

    ``delay=True`` keeps the file closed until the first record; ``_open`` then creates the folder, so
    configuring logging, which every import does, creates nothing (T-207). A folder that cannot be made
    fails the way a file that cannot be opened fails: ``handleError`` reports it on stderr, the console
    handler keeps working and the next record tries again.

    Every process that imports ``src`` writes this one file: the API, the dashboard and the five scripts
    the orchestrator runs at a time. ``RotatingFileHandler`` rotates by renaming the file, and a rename does
    not move the handles of the other processes. Each of them, at its next record, found the size over the
    limit and rotated in turn, renaming the new file over the copy the first one had just made: the history
    went with it (T-352). Now a process that finds the file at its path rotated opens the new one instead,
    and one that rotates takes a lock on the file first, so that two over the limit at the same moment
    rotate once between them. The lock is ``flock`` on the file itself, held for the rename alone and gone
    with the process; it is asked for without blocking and asked again for a few seconds, so that a holder
    stuck in a stall holds no logging thread with it. Where there is no ``fcntl`` (Windows, which cannot
    rename a file another process holds open anyway) the rotation runs without it, and where the filesystem
    refuses the lock, or a holder keeps it for too long, it runs without it too, with a warning, rather
    than lose the record.
    """

    def _open(self):
        Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
        return super()._open()

    def _holds_the_file(self) -> bool:
        """Whether the open stream still is the file at ``baseFilename``, by device and inode."""
        if self.stream is None:
            return True
        try:
            return os.path.samestat(os.fstat(self.stream.fileno()), os.stat(self.baseFilename))
        except (OSError, ValueError):  # the file is gone, or the stream is closed and has no descriptor
            return False

    def _open_the_file(self) -> None:
        """Open the file at the path and let go of the stream that was there.

        The old stream is dropped before the new one is opened: should the open fail (a folder that cannot be made, a
        disk that is full), the next record finds no stream and tries again, not a closed one that raises."""
        old, self.stream = self.stream, None
        self.stream = self._open()
        if old is not None:
            try:
                old.close()
            except (OSError, ValueError):  # its last flush goes to a handle the rename left behind
                pass

    def _lock_rotation(self) -> int | None:
        """Take an exclusive lock on the file at the path, for the rotation; the descriptor releases it when closed.

        ``None`` when there is none to take: no ``fcntl`` here, a filesystem that refuses the lock or a holder that
        kept it for ``LOCK_WAIT_SECONDS``, where the rotation goes on without one as it always did and a warning says
        so."""
        if sys.platform == "win32" or fcntl is None:
            return None
        descriptor = os.open(self.baseFilename, os.O_RDONLY)
        try:
            deadline = time.monotonic() + LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return descriptor
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):  # a lost record on every rotation would cost more than a rotation without the lock
                        raise
                    if time.monotonic() >= deadline:
                        raise OSError(errno.EAGAIN, f"held by another process for {LOCK_WAIT_SECONDS:g} s") from None
                    time.sleep(LOCK_POLL_SECONDS)
        except OSError as exc:
            os.close(descriptor)
            warnings.warn(f"{self.baseFilename}: no lock for its rotation ({exc.strerror}): rotating without it", RuntimeWarning, stacklevel=2)
            return None
        except BaseException:
            os.close(descriptor)
            raise

    def emit(self, record: logging.LogRecord) -> None:
        """Write the record; when another process rotated the file since the last one, open the new file first."""
        try:
            if not self._holds_the_file():
                self._open_the_file()
            super().emit(record)
        except Exception:
            self.handleError(record)

    def doRollover(self) -> None:
        """Rotate the file under its lock, unless another process rotated it first; then its record goes to the new file."""
        if not self._holds_the_file():
            self._open_the_file()
            return
        try:
            descriptor = self._lock_rotation()
        except FileNotFoundError:  # rotated a moment ago, and the new file is not there yet
            self._open_the_file()
            return
        try:
            if not self._holds_the_file():  # rotated while this process waited for the lock
                self._open_the_file()
                return
            super().doRollover()
        finally:
            if descriptor is not None:
                os.close(descriptor)


# The loggers of urllib3 that write the address of a request, with its path and its query string: the connection pool, the object
# that counts the retries and the connection. A library's loggers, which this module does not own and only tunes.
_URLLIB3_ADDRESS_LOGGERS = ("urllib3.connectionpool", "urllib3.util.retry", "urllib3.connection")
# How the four lines begin. The pool logs at WARNING «Retrying (…) after connection broken by …» when a connection broke and at
# DEBUG «Retry: …» when a status said to ask again; the counter logs at DEBUG «Incremented Retry for (url=…)»; the connection logs
# at WARNING «Failed to parse headers (url=…)», with a traceback, when ``http.client`` read a defect in the headers of the answer
# (T-433). Each of them holds the path and the query string of the request, and a query string can carry a key.
_URLLIB3_ADDRESS_LINES = ("Retrying (", "Retry: ", "Incremented Retry for (url=", "Failed to parse headers (url=")
_URLLIB3_RETRY_MARK = "__urllib3-retry-warning"  # the attribute the pool adds to its own WARNING, for pip to read


class _NoAddressLines(logging.Filter):
    """Drops the lines urllib3 writes with the address of the request; every other record passes.

    Each of them holds the path and the query string of the request, and a query string can carry a key: every retry wrote
    the key into the common log, three times per request (T-423), and an answer whose headers carry a defect wrote it once
    more, with the headers as they came and a traceback (T-433). The ETL's own line still says that the request failed, and
    the class of the error (``error_text``). The other line of the pool, that it is full and discards connections, is worth
    reading and passes.

    The line of the request itself, at DEBUG under the pool («"GET /path?key=…" HTTP/1.1»), passes too: it is the level of
    the root logger, INFO, that keeps it from being made, and ``Tests/etl/test_proxy_manager.py`` pins that.

    A filter, and not the level of a logger: the level at ERROR would drop the line that says the pool is full too, and a
    module that gives ``urllib3`` a level later would undo it. The filter sits on each logger that writes one of these lines,
    where the record is made: a filter on ``urllib3`` would never see the records of its children.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """``False`` for a line with the address of the request, ``True`` for every other record."""
        return not hasattr(record, _URLLIB3_RETRY_MARK) and not record.getMessage().startswith(_URLLIB3_ADDRESS_LINES)


def _keep_the_addresses_of_urllib3_out() -> None:
    """Give the loggers of urllib3 that write the address of a request the filter that drops it, once a process."""
    for name in _URLLIB3_ADDRESS_LOGGERS:
        library_logger = logging.getLogger(name)
        if not any(isinstance(one, _NoAddressLines) for one in library_logger.filters):
            library_logger.addFilter(_NoAddressLines())


class WatchtowerLogger:
    """Enhanced logger for Watchtower with better configuration and features."""

    _loggers: dict[str, logging.Logger] = {}
    _configured = False

    @classmethod
    def configure_logging(cls, settings=None) -> None:
        """Configure global logging settings.

        Args:
            settings: Optional settings override.
        """
        if cls._configured:
            return

        # The transport asks again on its own, and urllib3 wrote the address of the request on each retry, key included, and
        # again when the headers of an answer carry a defect. Its loggers get a filter that drops those lines before any
        # handler reads them, whatever level a module gives ``urllib3`` later.
        _keep_the_addresses_of_urllib3_out()

        if settings is None:
            settings = _get_settings()

        # If no settings available, use basic configuration
        if settings is None:
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            )
            cls._configured = True
            return

        # Set root logger level
        root_logger = logging.getLogger()
        root_logger.setLevel(getattr(logging, settings.logging.level.value))

        # Clear existing handlers
        root_logger.handlers.clear()

        # Add console handler if enabled
        if settings.logging.console_enabled:
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setLevel(getattr(logging, settings.logging.level.value))

            if settings.logging.structured:
                console_handler.setFormatter(StructuredFormatter())
            else:
                console_handler.setFormatter(logging.Formatter(settings.logging.format))

            root_logger.addHandler(console_handler)

        # Add file handler if enabled
        if settings.logging.file_enabled:
            log_file = Path(settings.logging.file_path) / "watchtower.log"

            # The folder and the file appear with the first record written, never before (delay=True, and
            # _FolderMakingRotatingFileHandler._open makes the folder): loading the settings creates nothing
            # (T-207), so importing a module, which configures logging, leaves no logs/ behind it.
            file_handler = _FolderMakingRotatingFileHandler(
                log_file,
                maxBytes=settings.logging.file_max_bytes,
                backupCount=settings.logging.file_backup_count,
                encoding="utf-8",
                delay=True,
            )
            file_handler.setLevel(getattr(logging, settings.logging.level.value))

            if settings.logging.structured:
                file_handler.setFormatter(StructuredFormatter())
            else:
                file_handler.setFormatter(logging.Formatter(settings.logging.format))

            root_logger.addHandler(file_handler)

        cls._configured = True

    @classmethod
    def get_logger(cls, name: str | None = None, extra_fields: dict[str, Any] | None = None) -> logging.Logger:
        """Get a logger with optional extra fields.

        Args:
            name: Logger name. If None, uses the calling module's name.
            extra_fields: Additional fields to include in structured logs.

        Returns:
            Configured logger instance.
        """
        if not cls._configured:
            cls.configure_logging()

        if name is None:
            # Auto-detect caller's module name
            import inspect

            frame = inspect.stack()[1]
            module = inspect.getmodule(frame[0])
            name = module.__name__ if module else "watchtower"

        # Use cached logger if available
        if name in cls._loggers:
            logger = cls._loggers[name]
        else:
            logger = logging.getLogger(name)
            cls._loggers[name] = logger

        # Add extra fields adapter if provided
        if extra_fields:
            # LoggerAdapter is duck-compatible with Logger for all logging calls;
            # the declared return type stays Logger to avoid breaking callers.
            logger = LoggerAdapter(logger, extra_fields)  # type: ignore[assignment]

        return logger


class LoggerAdapter(logging.LoggerAdapter):
    """Logger adapter that adds extra fields to log records."""

    def __init__(self, logger: logging.Logger, extra_fields: dict[str, Any]):
        """Initialize the adapter.

        Args:
            logger: The base logger.
            extra_fields: Extra fields to add to log records.
        """
        super().__init__(logger, {})
        self.extra_fields = extra_fields

    def process(self, msg: str, kwargs: MutableMapping[str, Any]) -> tuple:
        """Process the log record to add extra fields.

        Args:
            msg: Log message.
            kwargs: Keyword arguments.

        Returns:
            Processed message and kwargs.
        """
        if "extra" not in kwargs:
            kwargs["extra"] = {}

        kwargs["extra"]["extra_fields"] = self.extra_fields

        return msg, kwargs


class PerformanceLogger:
    """Logger for performance monitoring."""

    def __init__(self, logger: logging.Logger):
        """Initialize performance logger.

        Args:
            logger: Base logger to use.
        """
        self.logger = logger
        self.start_time: datetime | None = None

    def start(self, operation: str) -> None:
        """Start timing an operation.

        Args:
            operation: Name of the operation being timed.
        """
        self.start_time = datetime.now()
        self.operation = operation
        self.logger.info(f"Starting operation: {operation}")

    def end(self, success: bool = True, extra_data: dict[str, Any] | None = None) -> None:
        """End timing an operation.

        An operation that failed goes out at DEBUG and says ``failed`` (T-423): its run already said the failure at ERROR
        where it happened, and this line said ``completed`` at ERROR.

        Args:
            success: Whether the operation was successful.
            extra_data: Additional data to log.
        """
        if self.start_time is None:
            self.logger.warning("Performance timer was not started")
            return

        duration = (datetime.now() - self.start_time).total_seconds()

        log_data = {
            "operation": self.operation,
            "duration_seconds": duration,
            "success": success,
        }

        if extra_data:
            log_data.update(extra_data)

        outcome = "completed" if success else "failed"
        level = logging.INFO if success else logging.DEBUG
        self.logger.log(
            level,
            f"Operation {self.operation} {outcome} in {duration:.3f}s",
            extra={"extra_fields": log_data},
        )

        self.start_time = None


def get_logger(name: str | None = None, extra_fields: dict[str, Any] | None = None) -> logging.Logger:
    """Get a configured logger instance.

    This is the main function to use for getting loggers in the application.

    Args:
        name: Logger name. If None, auto-detects from calling module.
        extra_fields: Additional fields for structured logging.

    Returns:
        Configured logger instance.
    """
    return WatchtowerLogger.get_logger(name, extra_fields)


def get_performance_logger(name: str | None = None) -> PerformanceLogger:
    """Get a performance logger for timing operations.

    Args:
        name: Logger name. If None, auto-detects from calling module.

    Returns:
        Performance logger instance.
    """
    base_logger = get_logger(name)
    return PerformanceLogger(base_logger)


def configure_logging(settings=None) -> None:
    """Configure global logging settings.

    Args:
        settings: Optional settings override.
    """
    WatchtowerLogger.configure_logging(settings)
