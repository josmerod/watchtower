"""Base exception classes for Watchtower."""

from __future__ import annotations

import logging
import re
import traceback
from datetime import datetime
from functools import cache
from typing import Any

from src.utils.datetime_utils import utc_now


class WatchtowerError(Exception):
    """Base exception for all Watchtower errors.

    This provides a rich exception with context information,
    error codes, and structured error data.
    """

    def __init__(
        self,
        message: str,
        error_code: str | None = None,
        context: dict[str, Any] | None = None,
        cause: Exception | None = None,
        user_message: str | None = None,
    ):
        """Initialize the exception.

        Args:
            message: Technical error message for developers.
            error_code: Unique error code for this error type.
            context: Additional context about the error.
            cause: The underlying exception that caused this error.
            user_message: User-friendly error message.
        """
        super().__init__(message)

        self.message = message
        self.error_code = error_code or self._generate_error_code()
        self.context = context or {}
        self.cause = cause
        self.user_message = user_message or message
        self.timestamp = utc_now()
        self.traceback_str = traceback.format_exc()

        # Chain the exception if cause is provided
        if cause:
            self.__cause__ = cause

    def _generate_error_code(self) -> str:
        """Generate a default error code based on class name.

        Returns:
            Generated error code.
        """
        return f"WT_{self.__class__.__name__.upper()}"

    def to_dict(self) -> dict[str, Any]:
        """Convert exception to dictionary representation.

        Returns:
            Dictionary representation of the exception.
        """
        return {
            "error_code": self.error_code,
            "message": self.message,
            "user_message": self.user_message,
            "context": self.context,
            "timestamp": self.timestamp.isoformat(),
            "exception_type": self.__class__.__name__,
            "traceback": self.traceback_str,
            "cause": str(self.cause) if self.cause else None,
        }

    def add_context(self, key: str, value: Any) -> WatchtowerError:
        """Add context information to the exception.

        Args:
            key: Context key.
            value: Context value.

        Returns:
            Self for method chaining.
        """
        self.context[key] = value
        return self

    def with_user_message(self, message: str) -> WatchtowerError:
        """Set a user-friendly message.

        Args:
            message: User-friendly error message.

        Returns:
            Self for method chaining.
        """
        self.user_message = message
        return self


class WatchtowerWarning(UserWarning):
    """Base warning class for Watchtower warnings."""

    def __init__(
        self,
        message: str,
        category: str | None = None,
        context: dict[str, Any] | None = None,
    ):
        """Initialize the warning.

        Args:
            message: Warning message.
            category: Warning category.
            context: Additional context.
        """
        super().__init__(message)
        self.message = message
        self.category = category
        self.context = context or {}
        self.timestamp = utc_now()


class ConfigurationError(WatchtowerError):
    """Exception raised for configuration-related errors."""

    def __init__(
        self,
        message: str,
        config_key: str | None = None,
        config_value: Any | None = None,
        **kwargs,
    ):
        """Initialize configuration error.

        Args:
            message: Error message.
            config_key: Configuration key that caused the error.
            config_value: Configuration value that caused the error.
            **kwargs: Additional arguments for base class.
        """
        context = kwargs.get("context", {})
        if config_key:
            context["config_key"] = config_key
        if config_value is not None:
            context["config_value"] = str(config_value)

        kwargs["context"] = context
        kwargs["error_code"] = kwargs.get("error_code", "WT_CONFIG_ERROR")

        super().__init__(message, **kwargs)


class ValidationError(WatchtowerError):
    """Exception raised for data validation errors."""

    def __init__(
        self,
        message: str,
        field_name: str | None = None,
        field_value: Any | None = None,
        validation_rule: str | None = None,
        **kwargs,
    ):
        """Initialize validation error.

        Args:
            message: Error message.
            field_name: Name of the field that failed validation.
            field_value: Value that failed validation.
            validation_rule: Validation rule that was violated.
            **kwargs: Additional arguments for base class.
        """
        context = kwargs.get("context", {})
        if field_name:
            context["field_name"] = field_name
        if field_value is not None:
            context["field_value"] = str(field_value)
        if validation_rule:
            context["validation_rule"] = validation_rule

        kwargs["context"] = context
        kwargs["error_code"] = kwargs.get("error_code", "WT_VALIDATION_ERROR")

        super().__init__(message, **kwargs)


class AuthenticationError(WatchtowerError):
    """Exception raised for authentication-related errors."""

    def __init__(self, message: str, **kwargs):
        """Initialize authentication error.

        Args:
            message: Error message.
            **kwargs: Additional arguments for base class.
        """
        kwargs["error_code"] = kwargs.get("error_code", "WT_AUTH_ERROR")
        kwargs["user_message"] = "Authentication failed. Please check your credentials."
        super().__init__(message, **kwargs)


class AuthorizationError(WatchtowerError):
    """Exception raised for authorization-related errors."""

    def __init__(self, message: str, required_permission: str | None = None, **kwargs):
        """Initialize authorization error.

        Args:
            message: Error message.
            required_permission: Permission that was required.
            **kwargs: Additional arguments for base class.
        """
        context = kwargs.get("context", {})
        if required_permission:
            context["required_permission"] = required_permission

        kwargs["context"] = context
        kwargs["error_code"] = kwargs.get("error_code", "WT_AUTHZ_ERROR")
        kwargs["user_message"] = "You don't have permission to perform this action."
        super().__init__(message, **kwargs)


class ResourceNotFoundError(WatchtowerError):
    """Exception raised when a resource is not found."""

    def __init__(
        self,
        message: str,
        resource_type: str | None = None,
        resource_id: str | None = None,
        **kwargs,
    ):
        """Initialize resource not found error.

        Args:
            message: Error message.
            resource_type: Type of resource that was not found.
            resource_id: ID of the resource that was not found.
            **kwargs: Additional arguments for base class.
        """
        context = kwargs.get("context", {})
        if resource_type:
            context["resource_type"] = resource_type
        if resource_id:
            context["resource_id"] = resource_id

        kwargs["context"] = context
        kwargs["error_code"] = kwargs.get("error_code", "WT_RESOURCE_NOT_FOUND")
        kwargs["user_message"] = f"The requested {resource_type or 'resource'} was not found."
        super().__init__(message, **kwargs)


class DependencyError(WatchtowerError):
    """Exception raised for dependency-related errors."""

    def __init__(
        self,
        message: str,
        dependency_name: str | None = None,
        dependency_version: str | None = None,
        **kwargs,
    ):
        """Initialize dependency error.

        Args:
            message: Error message.
            dependency_name: Name of the missing/incompatible dependency.
            dependency_version: Required version of the dependency.
            **kwargs: Additional arguments for base class.
        """
        context = kwargs.get("context", {})
        if dependency_name:
            context["dependency_name"] = dependency_name
        if dependency_version:
            context["dependency_version"] = dependency_version

        kwargs["context"] = context
        kwargs["error_code"] = kwargs.get("error_code", "WT_DEPENDENCY_ERROR")
        super().__init__(message, **kwargs)


# --- What may be said of an error (T-410) ---
#
# The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
# carry a key. A log line, a run summary and a metrics file take what they say of an error from the two functions below.

# What an address leaves in the text of an error. Looked up in the lower-cased message, once.
_ADDRESS_MARKERS = (
    "://",
    "url:",
    "host=",
    "key=",
    "apikey=",
    "api_key=",
    "token=",
    "sig=",
    "signature=",
    "secret=",
    "password=",
    "authorization:",
    "bearer ",
)

# The classes whose message is built with an address, by NAME: the trackers under ``src/etl/games`` and ``src/etl/price_watch``
# build theirs as ``f"{url}: no answer (…)"``, and so does every subclass of theirs (``SourceUnreadable``). By the names in the
# line of classes of the error, because they live under the ETLs and importing them here would bring a circular import.
# ``ETLError`` is not among them: a stage raises it by hand with the explanation written for the operator, and the base class
# of the ETLs builds its own from what :func:`error_text` says.
_BUILT_WITH_AN_ADDRESS = frozenset({"SourceError", "SourceRefused"})

# An address with its scheme, up to the first space; and a name written with a dot, as a host is (its last part starts with a
# letter, so a number does not count), or an address written as numbers.
_ADDRESS_WITH_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
_HOST_NAME = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z][a-z0-9-]+\b|\b(?:\d{1,3}\.){3}\d{1,3}\b", re.IGNORECASE)

# The two separators of the interpreter between the errors of a chain.
_DIRECT_CAUSE = "The above exception was the direct cause of the following exception:"
_DURING_HANDLING = "During handling of the above exception, another exception occurred:"


@cache
def _http_libraries() -> tuple[tuple[type[BaseException], ...], type[BaseException]]:
    """The errors that come out of an HTTP library: ``urllib``, ``requests`` and ``httpx``.

    Their message repeats the address that was asked for, with its query string. They are imported here, the first time one
    is looked for, and kept from then on: ``src.utils.file_system`` imports this module, so every process of the project
    does, and the two clients take about a quarter of a second to import on a development machine. Each is imported guarded,
    as ``src/utils/retry.py`` does: this module must stay importable without any of them, and ``httpx`` is no dependency of
    the project (it arrives with ``openai``).

    Returns:
        Every class the errors of the three libraries derive from, and the ``HTTPError`` of ``urllib``, whose ``code`` is
        the status of the answer.
    """
    import urllib.error

    errors: tuple[type[BaseException], ...] = (urllib.error.URLError,)
    try:
        from requests.exceptions import RequestException

        errors += (RequestException,)
    except ImportError:  # pragma: no cover - requests is not installed
        pass
    try:
        from httpx import HTTPError

        errors += (HTTPError,)
    except ImportError:  # pragma: no cover - httpx is not installed
        pass
    return errors, urllib.error.HTTPError


def _status_of(error: BaseException) -> int | None:
    """The HTTP status ``error`` carries, or None when it carries none.

    ``urlopen`` raises an ``HTTPError`` whose ``code`` is the status of the answer. ``requests`` attaches the answer to the
    errors it raises once an answer came, and ``httpx`` does the same: the status is the ``status_code`` of that ``response``.
    """
    _, urllib_http_error = _http_libraries()
    status = getattr(error, "code", None) if isinstance(error, urllib_http_error) else getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _text_of(error: BaseException) -> str:
    """``str(error)``, and an empty string when that itself raises: the interpreter gives such an error no text either."""
    try:
        return str(error)
    except Exception:
        return ""


def _from_http_library(error: BaseException) -> bool:
    """Whether ``error``, or an error under it through ``__cause__``, came out of an HTTP library.

    Only ``__cause__`` is followed, each error once: an error raised over a request error carries its message in its own.
    """
    http_errors, _ = _http_libraries()
    walked: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and not any(current is seen for seen in walked):
        walked.append(current)
        if isinstance(current, http_errors):
            return True
        current = current.__cause__
    return False


def _clean_message(error: BaseException) -> str | None:
    """The message of ``error`` when nothing says it names an address, and None otherwise."""
    text = _text_of(error)
    if not text or _from_http_library(error):
        return None
    lowered = text.lower()
    if any(marker in lowered for marker in _ADDRESS_MARKERS):
        return None
    return text


def _from_the_trackers(error: BaseException) -> bool:
    """Whether ``error`` is of the family of the trackers' errors: a subclass named otherwise is one of them too."""
    return any(klass.__name__ in _BUILT_WITH_AN_ADDRESS for klass in type(error).__mro__)


def _what_happened(error: BaseException) -> str | None:
    """The message of an error of the trackers without the addresses it was built with; None when nothing safe is left.

    The trackers write ``f"{url}: HTTP 403"`` and ``f"{url}: no answer (ConnectionError)"``. What comes after the address is
    what the operator needs to tell a refusal from a page that changed, so every address with its scheme is cut and the rest
    is kept. The rest is read by the net of markers, and refused when it names a host written without its scheme, an address
    written as numbers, or nothing at all.
    """
    text = _text_of(error)
    if not text or _from_http_library(error):
        return None
    text = _ADDRESS_WITH_SCHEME.sub(" ", text).strip(" :")
    if not text or _HOST_NAME.search(text) or any(marker in text.lower() for marker in _ADDRESS_MARKERS):
        return None
    return text


def error_text(error: BaseException) -> str:
    """What a log line, a run summary or a metrics file may say of ``error``.

    The head is the name of the class, and the HTTP status when the error carries one: ``ConnectionError 503``, or
    ``KeyError``. The message is added after ``": "`` only for a local error, one that:

    * came out of no HTTP library (``requests``, ``urllib`` or ``httpx``), and has no such error beneath it through
      ``__cause__``;
    * is of no class whose message is built with an address (``SourceError``, ``SourceRefused`` and their subclasses): such an
      error keeps what its message says after the addresses are cut, and gives the head alone when nothing safe is left;
    * holds no marker of an address in its text: a scheme, ``url:``, ``host=``, ``key=``, ``token=``, ``bearer``, ...

    Any other error gives the head alone. The message of a failed request repeats the address that was asked for, with its
    query string, and an address can carry a key (T-410). The markers are a net under the classes: a local error raised by
    hand, or by a browser library, loses its message too when it names an address. An error whose ``str()`` is empty, or
    raises, gives the head alone as well.

    An ``ETLError`` is a local error like any other. One that a stage raises by hand keeps its explanation, which names a
    source and no address (``ETLError: nothing read from source X``). One raised over a request error, or whose message
    quotes an address, gives the head alone as the request error does.

    Args:
        error: The exception to describe.

    Returns:
        The text. The function itself never raises.
    """
    head = type(error).__name__
    status = _status_of(error)
    if status is not None:
        head = f"{head} {status}"
    message = _what_happened(error) if _from_the_trackers(error) else _clean_message(error)
    return f"{head}: {message}" if message else head


def _chain(error: BaseException) -> list[tuple[BaseException, bool]]:
    """``error`` and the errors beneath it, the nearest first, each once.

    Each comes with whether the error above it named it as its ``__cause__``; else it is the ``__context__`` the interpreter
    attaches, unless that one is suppressed (``raise ... from None``), which a traceback does not print either.
    """
    walked: list[tuple[BaseException, bool]] = []
    current, by_cause = error, False
    while not any(current is seen for seen, _ in walked):
        walked.append((current, by_cause))
        if current.__cause__ is not None:
            current, by_cause = current.__cause__, True
        elif current.__suppress_context__ or current.__context__ is None:
            break
        else:
            current, by_cause = current.__context__, False
    return walked


def error_frames(error: BaseException) -> str:
    """The frames of ``error`` and of the errors beneath it, as a traceback prints them, without one message.

    What ``traceback.format_exception(error)`` returns, with every message replaced by :func:`error_text`. The chain comes
    first, the deepest error first: the error, then its ``__cause__``, else its ``__context__``, each once. Between two
    errors goes the interpreter's own separator. Of each error come the lines of its traceback as they are, then one last
    line with its class and its text. It starts with ``Traceback (most recent call last):``; an error with no traceback gives
    its last line alone.

    Args:
        error: The exception to describe.

    Returns:
        The text, which ends with a newline as a traceback does.
    """
    parts: list[str] = []
    below_by_cause = False
    for current, by_cause in reversed(_chain(error)):
        if parts:
            parts.append(f"\n{_DIRECT_CAUSE if below_by_cause else _DURING_HANDLING}\n")
        if current.__traceback__ is not None:
            parts.append("Traceback (most recent call last):\n")
            parts.extend(traceback.format_tb(current.__traceback__))
        parts.append(f"{type(current).__module__}.{type(current).__qualname__}: {error_text(current)}\n")
        below_by_cause = by_cause
    return "".join(parts)


def handle_exception(
    exception: Exception,
    logger=None,
    reraise: bool = True,
    add_context: dict[str, Any] | None = None,
    level: int = logging.ERROR,
) -> WatchtowerError | None:
    """Handle and optionally convert exceptions to WatchtowerError.

    When a logger is given, one line is logged at ``level``, ERROR unless said otherwise. It says the class of the exception,
    with its HTTP status, and the stage when ``add_context`` holds ``etl_name``: ``Exception occurred in feed_etl: HTTPError
    503``. Its extra fields are the code, the type and the name of the ETL, nothing more. Never the message of the error as a
    request raised it, nor its traceback, nor its cause: the message repeats the address that was asked for, and an address
    can carry a key (T-410). A local error keeps its message in the line. The WatchtowerError returned or raised keeps its own
    message and its cause, as it always did.

    Args:
        exception: The exception to handle.
        logger: Logger to use for logging the exception.
        reraise: Whether to reraise the exception.
        add_context: Additional context to add to the exception.
        level: The level of the line, ``logging.ERROR`` by default. ``BaseETL.run()`` asks for ``logging.DEBUG`` when the
            stage that failed already said the failure at ERROR, where it happened (T-423): the same line, with the same
            extra fields, goes out one level down.

    Returns:
        WatchtowerError if not reraising, None otherwise.

    Raises:
        The original exception or a WatchtowerError.
    """
    # Convert to WatchtowerError if not already
    if isinstance(exception, WatchtowerError):
        watchtower_error = exception
    else:
        watchtower_error = WatchtowerError(
            message=str(exception),
            cause=exception,
            context=add_context or {},
        )

    # Add additional context if provided
    if add_context:
        for key, value in add_context.items():
            watchtower_error.add_context(key, value)

    # Log the exception if logger is provided
    if logger:
        stage = (add_context or {}).get("etl_name")
        logger.log(
            level,
            f"Exception occurred in {stage}: {error_text(exception)}" if stage else f"Exception occurred: {error_text(exception)}",
            extra={"extra_fields": {"error_code": watchtower_error.error_code, "exception_type": type(watchtower_error).__name__, "etl_name": stage}},
        )

    if reraise:
        raise watchtower_error

    return watchtower_error
