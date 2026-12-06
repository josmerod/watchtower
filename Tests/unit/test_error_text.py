"""What a log line, a run summary or a metrics file may say of an error (T-410): ``error_text`` and ``error_frames``.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can carry
a key. The two helpers of ``src.exceptions.base`` name the class of an error, with its HTTP status, and add its message only
when the message is local. ``error_frames`` is what the interpreter prints of the error and of the errors beneath it, with every
message replaced that way.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``); no request leaves this file.
"""

import os
import subprocess
import sys
import textwrap
import traceback
import urllib.error
from pathlib import Path

import pytest
import requests

from src.exceptions.base import WatchtowerError, error_frames, error_text
from src.exceptions.etl import ETLError

CHECKOUT = Path(__file__).resolve().parents[2]
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = "https://example.invalid/v1/items?key=NOT-A-REAL-KEY"  # the address asked for, with the key in its query string

# What an address leaves in the text of an error. The list is written here again on purpose: the module's own list is not read.
MARKERS = ("://", "url:", "host=", "key=", "apikey=", "api_key=", "token=", "sig=", "signature=", "secret=", "password=", "authorization:", "bearer ")


class SourceError(Exception):
    """Stands for the error of the tracker under ``src/etl/games/``: the rule reads the family of the class, by the names in it."""


class SourceRefused(Exception):
    """Stands for the error of the tracker under ``src/etl/price_watch/``: the rule reads the family of the class, by the names in it."""


def _answer(status: int) -> requests.Response:
    """What ``requests`` returns for ``status``: ``raise_for_status`` raises an ``HTTPError`` that carries it."""
    response = requests.Response()
    response.status_code = status
    response.reason = "Service Unavailable"
    response.url = ADDRESS
    return response


def _refused() -> None:
    """One frame of this file: what ``raise_for_status`` raises for a 503, a message that repeats the address asked for."""
    _answer(503).raise_for_status()


def _refusal() -> requests.exceptions.HTTPError:
    """The error of a 503, as ``requests`` raises it, with the frames it was raised in."""
    with pytest.raises(requests.exceptions.HTTPError) as raised:
        _refused()
    return raised.value


@pytest.fixture()
def refused() -> requests.exceptions.HTTPError:
    return _refusal()


def _names_none(text: str) -> None:
    """``text`` names neither the address, nor its host, nor the key."""
    assert HOST not in text and KEY not in text, text
    assert "example" not in text, text


def _frame_lines(frames: str) -> list[str]:
    """The ``File`` lines of ``frames``, each with the name of the function of its frame at the end."""
    return [line for line in frames.splitlines() if line.startswith('  File "')]


def _interpreter(error: BaseException, last_line: str) -> str:
    """What ``traceback.format_exception`` prints of ``error``, which stands alone, with its last line replaced by ``last_line``."""
    printed = traceback.format_exception(error)
    assert printed[-1] != last_line, "the interpreter prints the message: the line given here is the one that replaces it"
    return "".join(printed[:-1]) + last_line


def _structure(text: str) -> list[str]:
    """The frame lines, the headers and the separators of a traceback text: what the interpreter prints of it, messages aside."""
    return [line for line in text.splitlines() if line.startswith(('  File "', "Traceback", "The above exception", "During handling"))]


def _as_the_interpreter(error: BaseException) -> str:
    """What the interpreter prints of ``error`` and of the errors beneath it, messages included."""
    return "".join(traceback.format_exception(error))


# --- error_text: the head ---


def test_a_request_error_is_named_by_its_class_and_its_status_and_neither_the_address_nor_the_key_is_written(refused: requests.exceptions.HTTPError) -> None:
    """The case of the row: the message repeats the address with its key, and the text says ``HTTPError 503``."""
    assert ADDRESS in str(refused) and KEY in str(refused)  # the premise: the address is in the message

    assert error_text(refused) == "HTTPError 503"
    _names_none(error_text(refused))
    _names_none(error_frames(refused))


def test_the_status_is_read_from_the_code_of_a_urllib_error_and_from_the_response_an_error_carries() -> None:
    """``urlopen`` raises an ``HTTPError`` whose ``code`` is the status; ``requests`` attaches the answer to its errors."""
    assert error_text(urllib.error.HTTPError(ADDRESS, 503, "Service Unavailable", None, None)) == "HTTPError 503"

    with_response = requests.exceptions.ConnectionError("the connection was refused")
    with_response.response = _answer(503)
    assert error_text(with_response) == "ConnectionError 503"

    without_response = requests.exceptions.ConnectionError("the connection was refused")
    without_response.response = requests.Response()  # a fresh answer: its ``status_code`` is None
    assert error_text(without_response) == "ConnectionError"


def test_an_error_whose_str_is_empty_gives_its_head_alone() -> None:
    assert str(TimeoutError()) == "" and error_text(TimeoutError()) == "TimeoutError"
    assert str(KeyError()) == "" and error_text(KeyError()) == "KeyError"


def test_an_error_whose_str_raises_gives_its_head_alone() -> None:
    """The interpreter prints ``<exception str() failed>`` for one of these; here it must not raise inside an error handler."""

    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no text for this one")

    assert error_text(Unprintable()) == "Unprintable"


# --- error_text: the message of a local error is kept ---


@pytest.mark.parametrize(("error", "said"), [(KeyError("title"), "KeyError: 'title'"), (OSError(28, "No space left on device"), "OSError: [Errno 28] No space left on device")], ids=["key", "disk"])
def test_a_local_error_keeps_its_message(error: Exception, said: str) -> None:
    assert error_text(error) == said


def test_the_errors_the_policy_asks_again_are_local_and_keep_their_message() -> None:
    """A built-in ``TimeoutError`` or ``ConnectionError`` comes out of no HTTP library: nothing says its message holds an address."""
    assert error_text(TimeoutError("timed out")) == "TimeoutError: timed out"
    assert error_text(ConnectionError("connection reset by peer")) == "ConnectionError: connection reset by peer"


def test_a_watchtower_error_raised_over_a_local_error_keeps_its_own_message() -> None:
    wrapped = WatchtowerError("could not parse the feed", cause=ValueError("bad json"))

    assert error_text(wrapped) == "WatchtowerError: could not parse the feed"


def test_the_rule_about_the_trackers_reads_the_family_of_the_class_by_name() -> None:
    """A subclass of ``SourceError``, named otherwise, is an error of the trackers too: ``SourceUnreadable`` under ``src/etl/price_watch`` is raised with the address asked for, and a rule that read the name of the class alone let its message through."""

    class SourceUnreadable(SourceError):
        pass

    class Deeper(SourceUnreadable):
        pass

    said = error_text(SourceUnreadable(f"{ADDRESS}: HTTP 200, but not the page the parser needs"))
    assert said == "SourceUnreadable: HTTP 200, but not the page the parser needs"
    _names_none(said)
    assert error_text(Deeper(f"{ADDRESS}: no answer (TimeoutError)")) == "Deeper: no answer (TimeoutError)"


# --- error_text: the head alone ---


def test_a_watchtower_error_raised_over_a_request_error_gives_its_head_alone(refused: requests.exceptions.HTTPError) -> None:
    """What ``handle_exception`` builds: the message of the request error, and the error beneath as its cause."""
    wrapped = WatchtowerError(message=str(refused), cause=refused)

    assert error_text(wrapped) == "WatchtowerError"
    _names_none(error_text(wrapped))


def test_an_error_with_a_request_error_beneath_it_gives_its_head_alone_whatever_its_own_message() -> None:
    """The error beneath forbids the message even when the one above names no address: the message of the one above may be its copy."""
    below = requests.exceptions.ConnectionError("name or service not known")  # no address in it
    assert error_text(below) == "ConnectionError"

    wrapped = WatchtowerError("the source did not answer", cause=below)
    assert error_text(wrapped) == "WatchtowerError"

    higher = WatchtowerError("nothing was read", cause=wrapped)  # two levels up: every error under it is looked at
    assert error_text(higher) == "WatchtowerError"


@pytest.mark.parametrize("error", [requests.exceptions.ConnectionError("name or service not known"), urllib.error.URLError("connection reset")], ids=["requests", "urllib"])
def test_an_error_that_came_out_of_an_http_library_gives_its_head_alone_even_when_its_message_names_no_address(error: Exception) -> None:
    assert error_text(error) == type(error).__name__


def test_an_error_that_came_out_of_httpx_gives_its_head_alone() -> None:
    httpx = pytest.importorskip("httpx")

    assert error_text(httpx.ConnectError("all attempts failed")) == "ConnectError"
    answered = httpx.HTTPStatusError("server error", request=httpx.Request("GET", ADDRESS), response=httpx.Response(503))
    assert error_text(answered) == "HTTPStatusError 503"


# What the trackers say after the address: they build their errors as ``f"{url}: what happened"`` (``src/etl/games`` and ``src/etl/price_watch``).
TRACKERS = [
    (SourceError(f"{ADDRESS}: HTTP 403"), "SourceError: HTTP 403"),
    (SourceError(f"{ADDRESS}: no answer (ConnectionError)"), "SourceError: no answer (ConnectionError)"),
    (SourceError(f"{ADDRESS}: the answer is not JSON. The listing is empty"), "SourceError: the answer is not JSON. The listing is empty"),
    (SourceRefused(f"{ADDRESS}: HTTP 429"), "SourceRefused: HTTP 429"),
    (SourceError("Instant Gaming: the page holds no listing"), "SourceError: Instant Gaming: the page holds no listing"),
    (SourceRefused("asked too often"), "SourceRefused: asked too often"),
]
TRACKERS_HEAD_ALONE = [
    SourceError(ADDRESS),  # an address and nothing else
    SourceError(f"{ADDRESS} {ADDRESS}"),  # two, and nothing else
    SourceError(f"{ADDRESS}: the answer carries key={KEY} in its text"),  # a key stays after the address is cut
    SourceError(f"{HOST}: HTTP 403"),  # a host named without its scheme
    SourceError("192.0.2.10: connection refused"),  # an address written as numbers (the range of documentation, RFC 5737)
]


@pytest.mark.parametrize(("error", "said"), TRACKERS, ids=["refused", "no-answer", "not-json", "too-many", "listing", "plain"])
def test_an_error_of_the_trackers_keeps_what_happened_and_loses_its_address(error: Exception, said: str) -> None:
    """The operator gets to know whether the site refused, answered another page or nothing: the address alone goes."""
    assert error_text(error) == said
    _names_none(error_text(error))


@pytest.mark.parametrize("error", TRACKERS_HEAD_ALONE, ids=["address-alone", "two-addresses", "a-key-stays", "host-without-scheme", "numbers"])
def test_an_error_of_the_trackers_gives_its_head_alone_when_nothing_safe_is_left(error: Exception) -> None:
    assert error_text(error) == type(error).__name__
    _names_none(error_text(error))


def test_a_local_error_raised_by_hand_whose_message_holds_an_address_gives_its_head_alone() -> None:
    error = ValueError(f"nothing in {ADDRESS}")
    assert str(error) == f"nothing in {ADDRESS}"

    assert error_text(error) == "ValueError"


@pytest.mark.parametrize("marker", MARKERS)
def test_a_local_error_whose_message_holds_a_marker_of_an_address_gives_its_head_alone(marker: str) -> None:
    """A net under the classes: the text is built here, so that no line of this file reads like a credential."""
    error = ValueError(f"the answer mentioned {marker}{KEY}")
    assert str(error) == f"the answer mentioned {marker}{KEY}"

    assert error_text(error) == "ValueError"


@pytest.mark.parametrize("marker", MARKERS)
def test_the_markers_are_looked_up_in_the_lower_cased_text(marker: str) -> None:
    error = ValueError(f"the answer mentioned {marker.upper()}{KEY}")

    assert error_text(error) == "ValueError"


# --- error_text: an ETLError is a local error ---


def _gave_up() -> None:
    """A stage that gives up over a request error and names it as the cause: its own ``ETLError`` says no address."""
    try:
        raise requests.exceptions.ConnectionError(f"Max retries exceeded with url: /v1/items?key={KEY}")
    except requests.exceptions.ConnectionError as failure:
        raise ETLError("stage failed") from failure


def _answered_with_its_own_error() -> None:
    """A handler that raises its ``ETLError`` over a request error without naming it as the cause: the request error is its ``__context__``."""
    try:
        raise requests.exceptions.ConnectionError(f"Max retries exceeded with url: /v1/items?key={KEY}")
    except requests.exceptions.ConnectionError:
        raise ETLError("the source X did not answer")


def test_an_etl_error_that_names_no_address_keeps_its_explanation() -> None:
    """An ``ETLError`` a stage raises by hand is what the operator reads in the log and in the run summary."""
    assert error_text(ETLError("nothing read from source X")) == "ETLError: nothing read from source X"


def test_an_etl_error_whose_message_quotes_a_request_error_gives_its_head_alone() -> None:
    """A handler that copies the message of a request error into its ``ETLError``: the marker of the address is caught."""
    error = ETLError(f"could not read: 404 Client Error: Not Found for url: {ADDRESS}")
    assert str(error) == f"could not read: 404 Client Error: Not Found for url: {ADDRESS}"

    assert error_text(error) == "ETLError"
    _names_none(error_text(error))


def test_an_etl_error_raised_over_a_request_error_gives_its_head_alone() -> None:
    """The request error is the cause: whatever the message of the ``ETLError`` says, it may be its copy."""
    with pytest.raises(ETLError) as raised:
        _gave_up()
    assert isinstance(raised.value.__cause__, requests.exceptions.ConnectionError)

    assert error_text(raised.value) == "ETLError"


def test_an_etl_error_raised_while_handling_a_request_error_keeps_its_own_message() -> None:
    """Only ``__cause__`` is followed: the request error is the context here, and the handler names a source, not an address."""
    with pytest.raises(ETLError) as raised:
        _answered_with_its_own_error()
    assert isinstance(raised.value.__context__, requests.exceptions.ConnectionError) and raised.value.__cause__ is None

    assert error_text(raised.value) == "ETLError: the source X did not answer"


# --- the module stays importable without the HTTP libraries, and imports none of them unasked ---


def _alone(tmp_path: Path, code: str) -> None:
    """Run ``code`` in a fresh interpreter on this checkout, with no ``WATCHTOWER_`` variable of this process; it must end with 0."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["PYTHONPATH"] = str(CHECKOUT)
    environment["WATCHTOWER_PROJECT_ROOT"] = str(tmp_path)

    done = subprocess.run([sys.executable, "-X", "utf8", "-c", textwrap.dedent(code)], cwd=tmp_path, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=120)

    assert done.returncode == 0, f"the subprocess ended with {done.returncode}\nstdout:\n{done.stdout}\nstderr:\n{done.stderr}"


def test_the_module_is_importable_without_the_http_libraries(tmp_path: Path) -> None:
    """``requests`` and ``httpx`` are imported guarded. Without them the module imports, and the rules that need neither hold."""
    _alone(
        tmp_path,
        f"""
        import sys
        import urllib.error


        class Blocking:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in ("requests", "httpx"):
                    raise ImportError(name + " is not installed here")
                return None


        sys.meta_path.insert(0, Blocking())
        import src.exceptions.base as base

        assert "requests" not in sys.modules and "httpx" not in sys.modules
        assert base._http_libraries() == ((urllib.error.URLError,), urllib.error.HTTPError)
        assert base.error_text(ValueError("nothing in {ADDRESS}")) == "ValueError"
        assert base.error_text(urllib.error.HTTPError("{ADDRESS}", 503, "refused", None, None)) == "HTTPError 503"
        assert base.error_text(KeyError("title")) == "KeyError: 'title'"
        assert base.error_frames(KeyError("title")) == "builtins.KeyError: KeyError: 'title'\\n"
        """,
    )


def test_importing_the_module_imports_no_http_library(tmp_path: Path) -> None:
    """``src.utils.file_system`` imports this module, so every process of the project does. The three libraries, a quarter of a second together, come the first time one is looked for, and are kept from then on."""
    _alone(
        tmp_path,
        """
        import sys

        import src.exceptions.base as base


        def loaded():
            return sorted({name.split(".")[0] for name in sys.modules if name.split(".")[0] in ("requests", "httpx", "urllib")})


        assert loaded() == [], loaded()  # the module imported none of the three
        assert "requests" not in sys.modules and "httpx" not in sys.modules

        classes, http_error = base._http_libraries()

        assert (http_error.__module__, http_error.__name__) == ("urllib.error", "HTTPError")
        assert [(cls.__module__, cls.__name__) for cls in classes] == [("urllib.error", "URLError"), ("requests.exceptions", "RequestException"), ("httpx", "HTTPError")]
        assert loaded() == ["httpx", "requests", "urllib"], loaded()  # the first look imported them
        again = base._http_libraries()
        assert again is not None and again[0] is classes  # and kept: the same objects from then on
        """,
    )


# --- error_frames ---


def _wrap() -> None:
    """A wrapper that keeps the whole message of the request error and the error beneath it, as ``handle_exception`` does."""
    try:
        _refused()
    except requests.exceptions.HTTPError as failure:
        raise WatchtowerError(str(failure), cause=failure) from failure


def test_the_frames_of_a_chain_whose_messages_hold_a_key_hold_the_frames_of_both_and_neither_message() -> None:
    """One frame of this file per error: ``_refused`` under the request error, ``_wrap`` under the one that wraps it."""
    with pytest.raises(WatchtowerError) as raised:
        _wrap()

    frames = error_frames(raised.value)
    interpreted = _as_the_interpreter(raised.value)

    assert ADDRESS in interpreted and KEY in interpreted  # the premise: the interpreter's own traceback names both, twice
    assert _structure(frames) == _structure(interpreted), frames  # the same frames, the same header and separator
    # Most recent call last: the request error passed through ``_wrap`` before it was caught there, and the one raised over it
    # passed through the frame of this test.
    assert [line.rsplit(" ", 1)[-1] for line in _frame_lines(frames)] == ["_wrap", "_refused", "raise_for_status", "test_the_frames_of_a_chain_whose_messages_hold_a_key_hold_the_frames_of_both_and_neither_message", "_wrap"], frames
    assert "requests.exceptions.HTTPError: HTTPError 503" in frames and "src.exceptions.base.WatchtowerError: WatchtowerError" in frames
    assert frames.rstrip("\n").endswith("src.exceptions.base.WatchtowerError: WatchtowerError")  # the deepest error first, the one raised last
    assert "The above exception was the direct cause of the following exception:" in frames
    assert frames.startswith("Traceback (most recent call last):")
    _names_none(frames)
    assert "Service Unavailable" not in frames  # neither message: the one of the request error is not there in any form


def test_the_frames_of_an_error_with_one_frame_are_what_the_interpreter_prints_message_aside() -> None:
    try:
        raise ValueError("the feed is empty")  # the only frame: this one
    except ValueError as raised:
        error = raised

    frames = error_frames(error)

    assert len(_frame_lines(frames)) == 1, frames
    assert frames == _interpreter(error, "builtins.ValueError: ValueError: the feed is empty\n")


def test_an_error_that_was_never_raised_gives_its_last_line_alone() -> None:
    never_raised = requests.exceptions.HTTPError(f"503 Server Error for url: {ADDRESS}", response=_answer(503))  # built by hand, never raised

    assert error_frames(KeyError("title")) == "builtins.KeyError: KeyError: 'title'\n"
    assert error_frames(never_raised) == "requests.exceptions.HTTPError: HTTPError 503\n"


def test_in_the_frames_a_local_error_keeps_its_message_and_the_context_is_printed_as_the_interpreter_does() -> None:
    def handle() -> None:
        try:
            _refused()
        except requests.exceptions.HTTPError:
            raise ValueError("the feed could not be read")

    with pytest.raises(ValueError) as raised:
        handle()

    frames = error_frames(raised.value)

    assert _structure(frames) == _structure(_as_the_interpreter(raised.value)), frames
    assert frames.rstrip("\n").endswith("builtins.ValueError: ValueError: the feed could not be read")
    assert "requests.exceptions.HTTPError: HTTPError 503" in frames
    assert "During handling of the above exception, another exception occurred:" in frames
    _names_none(frames)


def test_a_chain_of_three_errors_prints_both_separators_in_the_order_of_the_interpreter() -> None:
    def run() -> None:
        try:
            _wrap()
        except WatchtowerError:
            raise RuntimeError("the run failed")

    with pytest.raises(RuntimeError) as raised:
        run()

    frames = error_frames(raised.value)

    assert _structure(frames) == _structure(_as_the_interpreter(raised.value)), frames
    http, wrapped, failed = frames.index("requests.exceptions.HTTPError: HTTPError 503"), frames.index("src.exceptions.base.WatchtowerError: WatchtowerError"), frames.index("builtins.RuntimeError")
    assert http < wrapped < failed
    assert http < frames.index("The above exception was the direct cause of the following exception:") < wrapped < frames.index("During handling of the above exception, another exception occurred:") < failed
    assert frames.rstrip("\n").endswith("builtins.RuntimeError: RuntimeError: the run failed")
    _names_none(frames)


def test_an_error_raised_from_none_prints_nothing_of_the_error_beneath_as_the_interpreter_does() -> None:
    """The modules that cut the chain on purpose, so that no traceback names the error beneath, are cut here too."""

    def cut_out() -> None:
        try:
            _refused()
        except requests.exceptions.HTTPError:
            raise ValueError("the feed could not be read") from None

    with pytest.raises(ValueError) as raised:
        cut_out()

    frames = error_frames(raised.value)

    assert _structure(frames) == _structure(_as_the_interpreter(raised.value)), frames  # one error printed, as the interpreter does
    assert _frame_lines(frames)[-1].endswith(" in cut_out"), frames
    assert frames.rstrip("\n").endswith("builtins.ValueError: ValueError: the feed could not be read")
    assert "During handling" not in frames and "direct cause" not in frames and "HTTPError" not in frames


def test_a_chain_that_runs_in_a_circle_prints_each_error_once() -> None:
    first, second = ValueError("first"), TypeError("second")
    first.__cause__, second.__cause__ = second, first

    frames = error_frames(first)

    assert frames == "builtins.TypeError: TypeError: second\n\nThe above exception was the direct cause of the following exception:\nbuiltins.ValueError: ValueError: first\n"


def test_the_frames_of_a_request_error_are_those_of_the_interpreter_with_its_message_replaced() -> None:
    refused = _refusal()

    assert error_frames(refused) == _interpreter(refused, "requests.exceptions.HTTPError: HTTPError 503\n")
