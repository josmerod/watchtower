"""What the tests of the dashboard's error lines share (T-410, point 4): two failures to raise, a way to call a callback, and what a line may say.

A handler of the dashboard says of an error its TYPE, never the message of a failed request: the message repeats
the whole address that was asked for, and an address can carry a key. A local error keeps its message. The tests
raise one failure of each kind, read what the handler logged and what it returned, and check both.

Nothing here reads or writes the real ``data/``: the callbacks are called with their loaders replaced, or under
the directory of the test, and the address below is built from a host that resolves to nothing and a key that was
made up for these tests.

A handler that catches only a class of its own (``except RepositoryError``, ``except (OSError, ValueError)``) is
met with a failure of that class: a failed request does not reach it bare, but wrapped, as ``BaseRepository.get``
wraps what its read raised, in an error of the class whose message is the whole message of the request.
"""

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, NamedTuple

import dash
import dash_bootstrap_components as dbc
import requests
from dash import html

# Made up for these tests: the host resolves to nothing and the key opens nothing.
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
ADDRESS = f"https://{HOST}/feed?key={KEY}"

# What the two failures are named by, and what a local error keeps.
KINDS = ("request", "local")
REQUEST_TYPE = "ConnectionError"
LOCAL_TEXT = "KeyError: 'title'"
# What a failure of a class of the handler's own keeps of a local error: a message about a file, not about a request.
WRAPPED_LOCAL_MESSAGE = "the file could not be read whole"

# What ``error_frames`` writes: the heading of a traceback and the frame the error is raised from.
FRAMES = "Traceback (most recent call last):"
FRAME_OF_THE_REFUSAL = "in refusing"


def request_error() -> requests.exceptions.ConnectionError:
    """A failed request, as ``requests`` raises it: of an HTTP library, with the whole address in the message."""
    return requests.exceptions.ConnectionError(f"Max retries exceeded with url: {ADDRESS} (Caused by NameResolutionError(<urlopen error [Errno 8] nodename nor servname provided>))")


def local_error() -> KeyError:
    """A local error: nothing was asked for, so its message stays."""
    return KeyError("title")


def failure_of(kind: str, as_type: type[Exception] | None = None) -> Exception:
    """A new failure of the ``kind`` the tests are parametrized with.

    ``as_type`` is the only class a handler catches: the failure is of that class, and carries the message of the
    failure of the ``kind`` (see the module).
    """
    if as_type is None:
        return request_error() if kind == "request" else local_error()
    return as_type(str(request_error()) if kind == "request" else WRAPPED_LOCAL_MESSAGE)


def what_must_be_named(kind: str, as_type: type[Exception] | None = None) -> str:
    """What a line must hold of a failure of this ``kind``: the type alone, or the type with the message."""
    if as_type is not None:
        return as_type.__name__ if kind == "request" else f"{as_type.__name__}: {WRAPPED_LOCAL_MESSAGE}"
    return REQUEST_TYPE if kind == "request" else LOCAL_TEXT


class Broken:
    """A collaborator of a tab (a repository, a service, a manager, a library) whose every method raises the failure.

    ``keeps`` names the attributes that stay what they are: a library (``pandas``) whose one function raises while
    the rest must still work, or a repository whose file is there (``is_available``) and cannot be read (``get``).
    """

    def __init__(self, error: BaseException, keeps: dict[str, Any] | None = None) -> None:
        self._error = error
        self.__dict__.update(keeps or {})

    def __getattr__(self, name: str) -> Callable[..., Any]:
        return refuse(self._error)


class Unreadable:
    """A file that is there and cannot be read: ``read_text`` raises the failure."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def exists(self) -> bool:
        return True

    def read_text(self, *args: Any, **kwargs: Any) -> str:
        raise self._error


class Unwritable:
    """A file that is there and reads whole (an empty object), whose folder can be made and that cannot be written:
    the temporary sibling a writer puts beside it first fails with the same fault. A writer that reads its file
    before it writes it finds a sound one."""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.parent = SimpleNamespace(mkdir=lambda *args, **kwargs: None)
        self.name = "unwritable.json"

    def exists(self) -> bool:
        return True

    def read_text(self, *args: Any, **kwargs: Any) -> str:
        return "{}"

    def write_text(self, *args: Any, **kwargs: Any) -> int:
        raise self._error

    def with_name(self, name: str) -> "UnwritableTemp":
        return UnwritableTemp(self._error)


class UnwritableTemp:
    """The temporary sibling of an ``Unwritable`` file: its write fails, and the sweep may ask it to go."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def write_text(self, *args: Any, **kwargs: Any) -> int:
        raise self._error

    def unlink(self, *args: Any, **kwargs: Any) -> None:
        return None



def refuse(error: BaseException) -> Callable[..., Any]:
    """A stand-in for a loader or a service that raises ``error`` from a frame of its own, so it has a traceback."""

    def refusing(*args: Any, **kwargs: Any) -> Any:
        raise error

    return refusing


def leaks(text: str) -> list[str]:
    """What ``text`` lets slip of the address of the request: the address itself, its host or its key."""
    return [name for name, value in (("address", ADDRESS), ("host", HOST), ("key", KEY)) if value in text]


def strings_of(value: Any) -> list[str]:
    """Every string ``value`` holds: a component of Dash, a tree of them, a tuple of outputs, a dict, a list."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (*strings_of(key), *strings_of(item))]
    if isinstance(value, (list, tuple, set)):
        return [text for item in value for text in strings_of(item)]
    if hasattr(value, "to_plotly_json"):
        return strings_of(value.to_plotly_json())
    return []


def sid(ident: Any) -> str:
    """A pattern id as the renderer stringifies it: JSON, keys sorted, no spaces."""
    return ident if isinstance(ident, str) else json.dumps(ident, sort_keys=True, separators=(",", ":"))


def bare_app(*register: Callable[[dash.Dash], Any]) -> dash.Dash:
    """A Dash app with an empty root and the callbacks of ``register`` on it, to call them as the browser does."""
    app = dash.Dash("test-log-types", external_stylesheets=[dbc.themes.BOOTSTRAP], suppress_callback_exceptions=True)
    app.layout = html.Div(id="root")
    for register_callbacks in register:
        register_callbacks(app)
    return app


def callback_of(app: dash.Dash, marker: str, through: str | None = None, exact: bool = False) -> dict[str, Any]:
    """The callback whose output spec is (``exact``) or holds ``marker``, as the app lists it for the renderer.

    ``through`` names an Input or a State of the callback, when more than one writes the same output: a
    clientside one that clears a component the server controller fills too.
    """
    found = [entry for entry in app._callback_list if (entry["output"] == marker if exact else marker in entry["output"]) and (through is None or any(spec["id"] == through for spec in entry["inputs"] + entry["state"]))]
    assert len(found) == 1, (marker, [entry["output"] for entry in found])
    return found[0]


def entry(ident: Any, prop: str, value: Any) -> dict[str, Any]:
    """One slot of a request, as the renderer sends it: the id stringified, the property and its value."""
    return {"id": sid(ident), "property": prop, "value": value}


def fire(app: dash.Dash, marker: str, values: dict[str, Any] | None = None, changed: str | None = None, inputs: list[dict[str, Any]] | None = None, through: str | None = None, exact: bool = False) -> Any:
    """POST the callback as the browser would and return what it answered (see ``callback_of`` for how it is found).

    ``values`` maps ``id.property`` to the value sent (``id`` as the renderer stringifies it: JSON for a pattern
    id); a slot left out is sent as ``None``. ``inputs`` gives the slots themselves, in the order of the callback,
    when they are not plain components: an ALL input takes, as its slot, the list of every button on screen.
    ``changed`` is the ``id.prop`` the renderer reports: the first Input by default.
    """
    callback = callback_of(app, marker, through, exact)
    values = values or {}
    if callback["output"].startswith(".."):
        outputs = [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in callback["output"][2:-2].split("...")]
    else:
        outputs = dict(zip(("id", "property"), callback["output"].rsplit(".", 1), strict=True))
    slots = inputs if inputs is not None else [{**spec, "value": values.get(f"{spec['id']}.{spec['property']}")} for spec in callback["inputs"]]
    body = {
        "output": callback["output"],
        "outputs": outputs,
        "inputs": slots,
        "changedPropIds": [changed or f"{slots[0]['id']}.{slots[0]['property']}"],
        "state": [{**spec, "value": values.get(f"{spec['id']}.{spec['property']}")} for spec in callback["state"]],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-800:]
    return response.get_json()["response"]


class Said(NamedTuple):
    """What a handler said of a failure: the lines its module logged, the strings of what it returned, what it printed."""

    lines: list[tuple[int, str]]
    returned: list[str]
    printed: list[str]
    tracebacks: int

    @property
    def log(self) -> list[str]:
        return [message for _, message in self.lines]

    @property
    def every(self) -> list[str]:
        return [*self.log, *self.returned, *self.printed]


def what_was_said(module: ModuleType, invoke: Callable[[], Any], caplog, capsys) -> tuple[Said, Any]:
    """Call ``invoke`` and gather what ``module`` said meanwhile: what its logger wrote, what came back, what was printed."""
    before = len(caplog.records)
    capsys.readouterr()
    with caplog.at_level(logging.DEBUG, logger=module.__name__):
        returned = invoke()
    records = [record for record in caplog.records[before:] if record.name == module.__name__]
    said = Said(
        lines=[(record.levelno, record.getMessage()) for record in records],
        returned=strings_of(returned),
        printed=capsys.readouterr().out.splitlines(),
        tracebacks=sum(record.exc_info is not None for record in records),
    )
    return said, returned


def the_texts(returned: list[str]) -> list[str]:
    """Of the strings of what came back, those that speak of a failure, when there are; else the first ones."""
    spoken = [text for text in returned if "rror" in text or "fall" in text]
    return (spoken or returned)[:6]


def assert_named(said: Said, kind: str, *, as_type: type[Exception] | None = None, log: bool = False, page: bool = False, printed: bool = False, frames: bool = False, level: int = logging.ERROR) -> None:
    """What a handler must say of a failure of this ``kind``, wherever it speaks of it.

    The type is named, the address of the request never appears, and no record carries a traceback of its own. A
    local error keeps its message. The level of the line does not change. A line that printed a traceback keeps
    its frames, as text of that line.
    """
    named = what_must_be_named(kind, as_type)
    assert said.tracebacks == 0, f"a record carries a traceback of its own: {said.log}"
    for text in said.every:
        assert not leaks(text), f"the {leaks(text)[0]} of the request is in: {text[:300]}"
    if printed:
        assert any(named in text for text in said.printed), f"the console does not name the type: {said.printed}"
    if page:
        assert any(named in text for text in said.returned), f"the page does not name the type: {the_texts(said.returned)}"
    if log or frames:
        quoting = [message for number, message in said.lines if named in message and number == level]
        assert quoting, f"the log does not name the type at {logging.getLevelName(level)}: {said.lines}"
    if frames:
        assert any(FRAMES in message and FRAME_OF_THE_REFUSAL in message for message in quoting), f"the line does not carry the frames: {said.log}"


@dataclass(frozen=True)
class Case:
    """One handler of the dashboard: what makes it fail, how it is called, and where it speaks of the error.

    ``log``: it writes a line that quotes the error. ``page``: it returns something whose text quotes it.
    ``printed``: it prints the error to the console. ``frames``: the line printed a traceback and now carries the
    frames. ``level``: the level of the line, which does not change. ``as_type``: the only class the handler
    catches, when it does not catch them all.
    """

    id: str
    module: ModuleType
    fail: Callable[[Any, BaseException, Path | None], None]
    call: Callable[[], Any]
    log: bool = False
    page: bool = False
    printed: bool = False
    frames: bool = False
    level: int = logging.ERROR
    as_type: type[Exception] | None = None


def failing(module: ModuleType, names: Iterable[str] = (), broken: Iterable[str] = (), keeps: dict[str, dict[str, Any]] | None = None) -> Callable[[Any, BaseException, Path | None], None]:
    """Make the module fail: each name of ``names`` becomes a callable that raises the failure, and each collaborator of ``broken`` a ``Broken``.

    The handler's ``try`` meets the failure there. ``keeps`` maps the name of a collaborator of ``broken`` to the
    attributes its stand-in keeps (see ``Broken``). ``workdir`` is the directory of the test, for the failures that
    need one.
    """

    def fail(monkeypatch: Any, error: BaseException, workdir: Path | None) -> None:
        for name in names:
            monkeypatch.setattr(module, name, refuse(error))
        for name in broken:
            monkeypatch.setattr(module, name, Broken(error, (keeps or {}).get(name)))

    return fail


def direct(case_id: str, module: ModuleType, function: Callable[[], Any], names: Iterable[str] = (), broken: Iterable[str] = (), fail: Callable[[Any, BaseException, Path | None], None] | None = None, keeps: dict[str, dict[str, Any]] | None = None, **speaks: Any) -> Case:
    """A function of the module, called as it is, once ``names`` (or ``broken``, or ``fail``) raise the failure."""
    return Case(case_id, module, fail or failing(module, names, broken, keeps), function, **speaks)


def fired(case_id: str, module: ModuleType, register: Callable[[dash.Dash], Any], marker: str, values: dict[str, Any] | None = None, changed: str | None = None, inputs: list[dict[str, Any]] | None = None, through: str | None = None, exact: bool = False, names: Iterable[str] = (), broken: Iterable[str] = (), fail: Callable[[Any, BaseException, Path | None], None] | None = None, keeps: dict[str, dict[str, Any]] | None = None, **speaks: Any) -> Case:
    """A callback of the module, called through the endpoint of a bare app (so ``dash.ctx`` is Dash's own)."""

    def call() -> Any:
        return fire(bare_app(register), marker, values, changed, inputs, through, exact)

    return Case(case_id, module, fail or failing(module, names, broken, keeps), call, **speaks)


def fired_on(case_id: str, module: ModuleType, app: dash.Dash, marker: str, values: dict[str, Any] | None = None, changed: str | None = None, inputs: list[dict[str, Any]] | None = None, through: str | None = None, exact: bool = False, names: Iterable[str] = (), broken: Iterable[str] = (), fail: Callable[[Any, BaseException, Path | None], None] | None = None, keeps: dict[str, dict[str, Any]] | None = None, **speaks: Any) -> Case:
    """A callback of the module that ``app`` already holds: the dashboard's own app, built once when it is imported."""

    def call() -> Any:
        return fire(app, marker, values, changed, inputs, through, exact)

    return Case(case_id, module, fail or failing(module, names, broken, keeps), call, **speaks)


def check(case: Case, kind: str, monkeypatch: Any, caplog: Any, capsys: Any, workdir: Path | None = None) -> tuple[Said, Any]:
    """Raise a failure of this ``kind`` in the handler and read what it said of it, on both sides."""
    error = failure_of(kind, case.as_type)
    case.fail(monkeypatch, error, workdir)
    said, returned = what_was_said(case.module, case.call, caplog, capsys)
    assert_named(said, kind, as_type=case.as_type, log=case.log, page=case.page, printed=case.printed, frames=case.frames, level=case.level)
    return said, returned
