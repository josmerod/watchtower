"""The error lines of the dashboard name the TYPE of a request error and never its message (T-410, point 4).

In the dashboard an error line does not only go to the log: the catch-all handler of a callback returns
``dbc.Alert(f"Error ...: {e}")``, so the message is painted on the page. The message of a failed request repeats the
whole address that was asked for, and an address can carry a key. ``src.exceptions.base`` gives the two helpers a
line takes its text from: ``error_text(error)`` (the class, the HTTP status, and the message only of a local error)
and ``error_frames(error)`` (the frames of the error and of those beneath it, without one message).

This guard reads the source, as ``Tests/unit/test_etl_json_written_whole.py`` does. The syntax tree of every module
under ``src/web/dashboard`` is walked and, inside each ``except`` handler that names its exception, a line fails
in two cases:

- ``QUOTE``: the caught exception is held as a value where text can be made of it. A log call (a level of the
  module's logger, of ``logging``, or ``print``); an argument of ``Alert(...)`` or of an ``html.*`` component; an
  f-string, a ``%`` or a ``format()``; another call it is handed to (``str(e)``, ``_load_error(label, e)``); its
  text by another name (``e.args``, ``e.message``); what the handler returns or fills. The same of a name the
  handler filled from it first (``detail = str(e)``, and then every use of ``detail``).
- ``TRACEBACK``: a log call with ``exc_info`` truthy, the ``exception`` level, or ``traceback.format_exc()`` and
  its kind (``sys.exc_info()`` among them): they print the message with the frames. A handler that does not
  name its exception can print one too, so every handler is read for it.

A handler of Flask is read the same (T-422): a function decorated with ``x.errorhandler(...)`` is given the error
as its first parameter, as an ``except`` handler is given it after ``as`` (``callback_request_refused`` of
``app.py`` receives the errors Dash raises when it refuses a callback request, T-175). A function that is not such
a handler has no error to quote, whatever its parameters are called.

``error_text(e)``, ``error_frames(e)``, ``type(e).__name__``, ``e.__class__.__name__`` and ``isinstance(e, ...)``
do not quote it: they take the exception and give a safe text or the type. Neither does a bare ``raise``, nor
``raise ... from e``. The frames travel as text: the line keeps its words and says
``logger.error(f"<the same words>: {error_text(e)}\\n{error_frames(e)}")``.

A hit outside a handler is not a line to change, so it has no place in ``ALLOWED``. This guard looks inside
``except`` handlers and the handlers of Flask only. A search of the text finds more: a variable named ``e`` that is not an exception, lines
that are commented out, and the function a handler handed the exception to (``_load_error`` of ``courses_tab``
formats a parameter): there the handler is the line to change, and the helper takes the text since.
"""

import ast
import re
from pathlib import Path
from typing import NamedTuple

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
DASHBOARD = CHECKOUT / "src" / "web" / "dashboard"

QUOTE = "QUOTE"
TRACEBACK = "TRACEBACK"

# What stays as it is: (module under src/web/dashboard, function, start of the line) -> why it stays.
ALLOWED: dict[tuple[str, str, str], str] = {
    ("app.py", "callback_request_refused", 'if request.path != "/_dash-update-component" or _raised_by_o'): (
        "the error is handed to a function that only names the files of its frames and answers yes or no: no line is written there, "
        "and a yes sends the error back to Flask (T-175)"
    ),
}

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
# The levels of a logger, by the name they are called by: ``logger.error(...)``, ``logging.exception(...)``.
LEVELS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"})
# The attributes of an error that hold its text, or the error beneath it.
TEXT = frozenset({"args", "message", "user_message", "msg", "strerror", "text", "body", "content", "__str__", "__repr__", "__traceback__", "__cause__", "__context__"})
# The calls that take the error and give what may be said: a safe text, the type, or an answer.
KEEPS = frozenset({"error_text", "error_frames", "type", "isinstance"})
# What prints or formats the traceback of the error being handled.
TRACEBACK_CALLS = frozenset({"format_exc", "print_exc", "format_exception", "format_exception_only", "print_exception", "exc_info"})

# Where the error is held. A line is described by the first of these it holds: the reader looks there first.
_LOG, _PAGE, _FORMAT, _RETURN, _VALUE, _CALL, _OTHER = range(7)


class Failure(NamedTuple):
    """A line inside a handler, of ``except`` or of Flask, that quotes the error it holds or prints its traceback."""

    line: int
    function: str
    kind: str
    how: str
    start: str


def _name_of(func: ast.AST) -> str | None:
    """The name ``func`` is called by: ``error`` of ``logger.error``, ``Alert`` of ``dbc.Alert``, or a plain one."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _flask_handler(function: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The name ``function`` receives the error in, when Flask hands it one: a function decorated with ``x.errorhandler(...)`` takes it as its first parameter."""
    if not any(isinstance(decorator, ast.Call) and _name_of(decorator.func) == "errorhandler" for decorator in function.decorator_list):
        return None
    return function.args.args[0].arg if function.args.args else None


def _is_log(call: ast.Call) -> bool:
    """A call that writes a line: a level of a logger, of ``logging``, or ``print``."""
    func = call.func
    name = _name_of(func)
    if isinstance(func, ast.Name):
        return name == "print" or name in LEVELS
    return isinstance(func, ast.Attribute) and name in LEVELS


def _is_page(call: ast.Call) -> bool:
    """A call whose argument is painted on the page: ``Alert(...)`` or a component of ``html``."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "Alert":
        return True
    return func.attr not in LEVELS and isinstance(func.value, ast.Name) and func.value.id == "html"


def _prints_traceback(call: ast.Call) -> str | None:
    """How a call prints the traceback of the error a handler holds: the frames, and with them its message."""
    func = call.func
    name = _name_of(func)
    if _is_log(call):
        if name == "exception":
            return f"the exception level: {ast.unparse(func)}(...)"
        for keyword in call.keywords:
            if keyword.arg == "exc_info" and not (isinstance(keyword.value, ast.Constant) and not keyword.value.value):
                return f"exc_info in {ast.unparse(func)}(...)"
        return None
    from_module = isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in {"traceback", "sys"}
    if name in TRACEBACK_CALLS and (isinstance(func, ast.Name) or from_module):
        return f"{ast.unparse(func)}(...)"
    return None


def _uses(nodes: list[ast.AST], tainted: frozenset[str]) -> list[tuple[ast.Name, str]]:
    """Where ``nodes`` hold a name of ``tainted`` as a value text can be made of: (the name, where)."""

    found: list[tuple[ast.Name, str]] = []
    way: list[tuple[int, str]] = []

    def where() -> str:
        return min(way, default=(_OTHER, "the handler itself"))[1]

    def visit(current: ast.AST) -> None:
        if isinstance(current, ast.Name):
            if current.id in tainted and isinstance(current.ctx, ast.Load):
                found.append((current, where()))
            return
        if isinstance(current, ast.Attribute):
            if current.attr == "__name__" and isinstance(current.value, ast.Attribute) and current.value.attr == "__class__":
                return  # the type, by another spelling
            if current.attr in TEXT:
                root = current
                while isinstance(root, ast.Attribute):
                    root = root.value
                if isinstance(root, ast.Name):
                    if root.id in tainted and isinstance(root.ctx, ast.Load):
                        found.append((root, where()))
                    return
                visit(root)  # items[e].text
                return
            if isinstance(current.value, ast.Name) and current.value.id in tainted:
                return  # e.errno, e.response, e.__class__: a part of the error that is not its text
            visit(current.value)
            return
        if isinstance(current, ast.Call):
            func = current.func
            if isinstance(func, ast.Name) and func.id in KEEPS:
                return  # error_text(e), error_frames(e), type(e), isinstance(e, X)
            kind, words = _CALL, f"handed to {ast.unparse(func)}(...)"
            if _is_log(current):
                kind, words = _LOG, f"a log call: {ast.unparse(func)}(...)"
            elif _is_page(current):
                kind, words = _PAGE, f"the argument of {ast.unparse(func)}(...)"
            elif isinstance(func, ast.Attribute) and func.attr == "format":
                kind, words = _FORMAT, "a format()"
            way.append((kind, words))
            visit(func)
            for argument in current.args:
                visit(argument)
            for keyword in current.keywords:
                visit(keyword.value)
            way.pop()
            return
        if isinstance(current, ast.JoinedStr):
            way.append((_FORMAT, "an f-string"))
            for child in ast.iter_child_nodes(current):
                visit(child)
            way.pop()
            return
        if isinstance(current, ast.BinOp) and isinstance(current.op, ast.Mod) and isinstance(current.left, ast.Constant) and isinstance(current.left.value, str):
            way.append((_FORMAT, "a % format"))
            visit(current.left)
            visit(current.right)
            way.pop()
            return
        if isinstance(current, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = current.targets if isinstance(current, ast.Assign) else [current.target]
            way.append((_VALUE, f"the value of {', '.join(ast.unparse(t) for t in targets)}"))
            if current.value is not None:
                visit(current.value)
            way.pop()
            for target in targets:
                for index in _indexes(target):
                    visit(index)  # x[e] = 1
            return
        if isinstance(current, ast.NamedExpr):
            way.append((_VALUE, f"the value of {current.target.id}"))
            visit(current.value)
            way.pop()
            return
        if isinstance(current, (ast.For, ast.AsyncFor)):
            way.append((_VALUE, f"the loop over {ast.unparse(current.target)}"))
            visit(current.iter)
            way.pop()
            for child in ast.iter_child_nodes(current):
                visit(child)
            return
        if isinstance(current, ast.comprehension):
            way.append((_VALUE, f"the loop over {ast.unparse(current.target)}"))
            visit(current.iter)
            way.pop()
            visit(current.target)
            for condition in current.ifs:
                visit(condition)
            return
        if isinstance(current, ast.withitem):
            if current.optional_vars is not None:
                way.append((_VALUE, f"the value of {ast.unparse(current.optional_vars)}"))
            visit(current.context_expr)
            if current.optional_vars is not None:
                way.pop()
                visit(current.optional_vars)
            return
        if isinstance(current, ast.Return):
            way.append((_RETURN, "what the handler returns"))
            if current.value is not None:
                visit(current.value)
            way.pop()
            return
        if isinstance(current, ast.Raise):
            raised = current.exc
            if raised is not None and not (isinstance(raised, ast.Name) and raised.id in tainted):
                way.append((_OTHER, "an error raised here"))
                visit(raised)
                way.pop()
            return  # raise, raise e, raise X(...) from e: the error goes on, its text is not made here
        if isinstance(current, ast.Compare):
            return  # a comparison says yes or no
        for child in ast.iter_child_nodes(current):
            visit(child)

    for node in nodes:
        visit(node)
    return found


def _own_nodes(handler: ast.ExceptHandler | ast.FunctionDef | ast.AsyncFunctionDef):
    """Every node of the handler's body; a handler nested in it is read on its own."""
    pending = list(handler.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, ast.ExceptHandler):
            pending.extend(ast.iter_child_nodes(node))


def _bound_names(target: ast.AST) -> set[str]:
    """The names a target fills: ``a`` and ``b`` of ``a, b[e] = ...``, never the index."""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Starred):
        return _bound_names(target.value)
    if isinstance(target, (ast.Attribute, ast.Subscript)):
        return _bound_names(target.value)
    if isinstance(target, (ast.Tuple, ast.List)):
        found: set[str] = set()
        for element in target.elts:
            found |= _bound_names(element)
        return found
    return set()


def _names(targets: list[ast.AST]) -> frozenset[str]:
    """The names a list of targets fills."""
    return frozenset(name for target in targets for name in _bound_names(target))


def _indexes(target: ast.AST) -> list[ast.AST]:
    """What a target reads while it is filled: the ``e`` of ``x[e] = 1`` and of ``x[e].attr = 1``."""
    if isinstance(target, ast.Subscript):
        return [target.slice, *_indexes(target.value)]
    if isinstance(target, ast.Attribute):
        return _indexes(target.value)
    if isinstance(target, ast.Starred):
        return _indexes(target.value)
    if isinstance(target, ast.Tuple):
        return [index for element in target.elts for index in _indexes(element)]
    return []


def _assignment(node: ast.AST) -> tuple[ast.AST | None, frozenset[str]]:
    """The value a statement fills names from, and those names."""
    if isinstance(node, ast.Assign):
        return node.value, _names(node.targets)
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
        return node.value, _names([node.target])
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return node.iter, _names([node.target])
    if isinstance(node, ast.withitem):
        return node.context_expr, _names([node.optional_vars] if node.optional_vars is not None else [])
    return None, frozenset()


def _aliases(handler: ast.ExceptHandler | ast.FunctionDef | ast.AsyncFunctionDef, tainted: frozenset[str]) -> frozenset[str]:
    """``tainted`` and every name the handler fills from it: ``detail = str(e)``, ``for line in e.args``."""
    aliases = set(tainted)
    changed = True
    while changed:
        changed = False
        for node in _own_nodes(handler):
            value, targets = _assignment(node)
            if value is None or targets <= aliases:
                continue
            if _uses([value], frozenset(aliases)):
                aliases |= targets
                changed = True
    return frozenset(aliases)


def _start(lines: list[str], number: int) -> str:
    """The first characters of the line, as ``ALLOWED`` names it."""
    return lines[number - 1].strip()[:60]


def _failures(tree: ast.AST, lines: list[str]) -> list[Failure]:
    """Every failure of the handlers of a module, those of ``except`` and those of Flask, in the order of the source."""

    found: list[Failure] = []

    def read(node: ast.AST, tainted: frozenset[str], holder: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, FUNCTIONS):
                held = _flask_handler(child)
                if held is not None:
                    # A handler of Flask is given the error as an ``except`` handler that names it.
                    found.extend(_tracebacks_of(child, child.name, lines))
                    found.extend(_quotes_of(child, _aliases(child, tainted | {held}), child.name, lines))
                read(child, tainted, child.name)
            elif isinstance(child, ast.ExceptHandler):
                # A traceback is printed the same whether or not the handler names its exception.
                found.extend(_tracebacks_of(child, holder, lines))
                inner = tainted
                if child.name:
                    inner = _aliases(child, tainted | {child.name})
                    found.extend(_quotes_of(child, inner, holder, lines))
                read(child, inner, holder)
            else:
                read(child, tainted, holder)

    read(tree, frozenset(), "<module>")
    return sorted(found, key=lambda f: (f.line, f.kind))


def _tracebacks_of(handler: ast.ExceptHandler | ast.FunctionDef | ast.AsyncFunctionDef, holder: str, lines: list[str]) -> list[Failure]:
    """What the handler prints a traceback with: the frames, and with them the message of the error."""
    return [Failure(node.lineno, holder, TRACEBACK, how, _start(lines, node.lineno)) for node in _own_nodes(handler) if isinstance(node, ast.Call) and (how := _prints_traceback(node))]


def _quotes_of(handler: ast.ExceptHandler | ast.FunctionDef | ast.AsyncFunctionDef, tainted: frozenset[str], holder: str, lines: list[str]) -> list[Failure]:
    """Where the handler holds the error it was given as a value text can be made of."""
    return [Failure(name.lineno, holder, QUOTE, how, _start(lines, name.lineno)) for name, how in _uses(handler.body, tainted)]


def _failures_of(text: str) -> list[Failure]:
    return _failures(ast.parse(text), text.split("\n"))


def _unallowed(failures: list[Failure], relative: str, allowed: dict[tuple[str, str, str], str]) -> list[Failure]:
    """The failures the allowlist does not keep."""
    return [f for f in failures if (relative, f.function, f.start) not in allowed]


def _still_a_failure(key: tuple[str, str, str], relative: str, failures: list[Failure]) -> bool:
    """Whether the line ``key`` names is still there and still quotes the error."""
    return any((relative, f.function, f.start) == key for f in failures)


# ---------------------------------------------------------------------------------------------
# The real tree
# ---------------------------------------------------------------------------------------------


def _modules() -> list[Path]:
    """Every module of the dashboard: the components, ``app.py`` and the rest."""
    return sorted(path for path in DASHBOARD.rglob("*.py") if "__pycache__" not in path.parts)


def _relative(path: Path) -> str:
    return path.relative_to(DASHBOARD).as_posix()


def _key_id(key: tuple[str, str, str]) -> str:
    return " ".join(key)


@pytest.mark.parametrize("path", _modules(), ids=_relative)
def test_no_handler_quotes_the_error_or_prints_its_traceback(path: Path) -> None:
    relative = _relative(path)
    failures = _unallowed(_failures_of(path.read_text(encoding="utf-8")), relative, ALLOWED)
    if failures:
        pytest.fail("\n".join(f"{relative}:{f.line}: {f.function}: {f.kind} ({f.how}): {f.start}" for f in failures))


@pytest.mark.parametrize("key", sorted(ALLOWED), ids=_key_id)
def test_what_is_allowed_is_still_there(key: tuple[str, str, str]) -> None:
    relative = key[0]
    failures = _failures_of((DASHBOARD / relative).read_text(encoding="utf-8"))
    if not _still_a_failure(key, relative, failures):
        pytest.fail(f"{relative}: it is gone, or it already says error_text: take it out of ALLOWED ({ALLOWED[key]})")


# ---------------------------------------------------------------------------------------------
# The repositories of the dashboard, read the same way (T-454)
# ---------------------------------------------------------------------------------------------

REPOSITORIES = CHECKOUT / "src" / "repositories"


def _repository_modules() -> list[Path]:
    """Every module of the repositories: the base, the repositories of the tabs and the manager."""
    return sorted(path for path in REPOSITORIES.rglob("*.py") if "__pycache__" not in path.parts)


def _of_the_package(path: Path) -> str:
    return path.relative_to(REPOSITORIES).as_posix()


@pytest.mark.parametrize("path", _repository_modules(), ids=_of_the_package)
def test_no_repository_quotes_the_error_or_prints_its_traceback(path: Path) -> None:
    """The repositories are read as the components are: until T-454 nothing read ``src/repositories``, and its base wrote the exception as it was for
    every file it could not read. Nothing of the package is on ``ALLOWED``: a line that must stay gets its entry, with its reason."""
    relative = _of_the_package(path)
    failures = _failures_of(path.read_text(encoding="utf-8"))
    if failures:
        pytest.fail("\n".join(f"{relative}:{f.line}: {f.function}: {f.kind} ({f.how}): {f.start}" for f in failures))


# ---------------------------------------------------------------------------------------------
# The guard itself, on a sample module
# ---------------------------------------------------------------------------------------------

SAMPLE = '''
import logging
import traceback

logger = logging.getLogger("sample")


def quotes_in_a_log_call(source):
    try:
        source()
    except Exception as e:
        logger.error(f"Error in the sample controller: {e}")
        logger.error("The list of alert rules could not be read: %s", e)
        logger.warning("Cine: could not load the sessions: %s", e)
        logger.error("Video card failed for %s: %s", "title", e)
        logger.debug(f"Skipping metrics file {path}: {e}")
        logging.error("a request failed: %s", e)
        print(f"Error (Deals): {e}")


def quotes_on_the_page(source):
    try:
        source()
    except Exception as exc:
        return dbc.Alert(f"No se pudo actualizar la lista: {exc}", color="danger")
        return html.Small(f"Error: {exc}", className="text-danger")
        return [dbc.Alert([f"Error al cargar la pestaña: {exc!s}"], color="danger")]


def quotes_through_a_name(source):
    try:
        source()
    except Exception as e:
        detail = str(e)
        logger.error("The feed could not be read: %s", detail)
        content = f"Error: {e}"
        return dbc.Alert(content, color="danger")
        info["error"] = e


def hands_it_to_another_function(source):
    try:
        source()
    except Exception as e:
        return dbc.Alert(_load_error("label", e), color="danger")
        raise RuntimeError(f"could not read the list: {e}")


def prints_the_traceback(source):
    try:
        source()
    except Exception as e:
        logger.exception("Cine: could not update the list")
        logger.error("Error in the shortcuts controller: %s", e, exc_info=True)
        logger.error("Error in the shortcuts controller", exc_info=True)
        logging.exception("x")
        logger.error("Error showing CVEs:\\n%s", traceback.format_exc())
        traceback.print_exc()


def prints_the_traceback_without_a_name(source):
    try:
        source()
    except Exception:
        logger.exception("Security CVE filter failed")
        logger.error("The slow-render watch failed on one round and goes on.", exc_info=True)
        logger.warning("NVD CVE file not readable at %s: %s", path, sys.exc_info()[1])


def says_what_may_be_said(source):
    try:
        source()
    except Exception as e:
        logger.error(f"Error in the sample controller: {error_text(e)}")
        logger.error("The list of alert rules could not be read: %s", error_text(e))
        logger.error(f"Cine: could not update the list: {error_text(e)}\\n{error_frames(e)}")
        logger.error("The card failed for %s (%s)", "title", type(e).__name__)
        logger.warning("The tab could not be rendered (%s)", e.__class__.__name__)
        return dbc.Alert(f"Error al buscar: {error_text(e)}", color="danger")
        return dbc.Alert(_load_error("label", error_text(e)), color="danger")
        said = error_text(e)
        logger.error("The feed could not be read: %s", said)
        info["error"] = error_text(e)
        if isinstance(e, KeyError):
            return None
        status = e.response.status_code
        raise RuntimeError("could not read the list") from e
        raise


def no_handler(source):
    e = source()
    logger.error(f"Error loading the sample: {e}")
    return dbc.Alert(f"Error: {e!s}")


@server.errorhandler(KeyError)
@server.errorhandler(IndexError)
def refuses_as_an_except_handler_does(error: Exception):
    if request.path != "/_dash-update-component" or raised_by_ours(error):
        raise error
    logger.warning("Dash refused a callback request: %s.", error)
    logger.error("Dash refused a callback request", exc_info=True)
    detail = str(error)
    logger.warning("What was refused: %s", detail)
    return "", 204


@server.errorhandler(ValueError)
def says_what_may_be_said_of_a_flask_handler(error):
    logger.warning("Dash refused a callback request: %s.", error_text(error))
    raise error
    return "", 204


@app.route("/elsewhere")
def not_a_handler(error):
    logger.error(f"Error loading the page: {error}")
    return "", 500


@server.errorhandler(404)
def has_no_error_to_hold():
    return "nothing here", 404
'''

# (a fragment of the line, the function, the kind of the failure): every line of the sample that must fail.
EXPECTED: list[tuple[str, str, str]] = [
    ('logger.error(f"Error in the sample controller: {e}")', "quotes_in_a_log_call", QUOTE),
    ('alert rules could not be read: %s", e)', "quotes_in_a_log_call", QUOTE),
    ('logger.warning("Cine: could not load the sessions: %s", e)', "quotes_in_a_log_call", QUOTE),
    ('"Video card failed for %s: %s", "title", e)', "quotes_in_a_log_call", QUOTE),
    ('logger.debug(f"Skipping metrics file {path}: {e}")', "quotes_in_a_log_call", QUOTE),
    ('logging.error("a request failed: %s", e)', "quotes_in_a_log_call", QUOTE),
    ('print(f"Error (Deals): {e}")', "quotes_in_a_log_call", QUOTE),
    ('dbc.Alert(f"No se pudo actualizar la lista: {exc}"', "quotes_on_the_page", QUOTE),
    ('html.Small(f"Error: {exc}"', "quotes_on_the_page", QUOTE),
    ('f"Error al cargar la pestaña: {exc!s}"', "quotes_on_the_page", QUOTE),
    ("detail = str(e)", "quotes_through_a_name", QUOTE),
    ('feed could not be read: %s", detail)', "quotes_through_a_name", QUOTE),
    ('content = f"Error: {e}"', "quotes_through_a_name", QUOTE),
    ("dbc.Alert(content, color=", "quotes_through_a_name", QUOTE),
    ('info["error"] = e', "quotes_through_a_name", QUOTE),
    ('dbc.Alert(_load_error("label", e)', "hands_it_to_another_function", QUOTE),
    ('raise RuntimeError(f"could not read the list: {e}")', "hands_it_to_another_function", QUOTE),
    ('logger.exception("Cine: could not update the list")', "prints_the_traceback", TRACEBACK),
    ('controller: %s", e, exc_info=True)', "prints_the_traceback", TRACEBACK),
    ('controller: %s", e, exc_info=True)', "prints_the_traceback", QUOTE),
    ('logger.error("Error in the shortcuts controller", exc_info=True)', "prints_the_traceback", TRACEBACK),
    ('logging.exception("x")', "prints_the_traceback", TRACEBACK),
    ("traceback.format_exc()", "prints_the_traceback", TRACEBACK),
    ("traceback.print_exc()", "prints_the_traceback", TRACEBACK),
    ('logger.exception("Security CVE filter failed")', "prints_the_traceback_without_a_name", TRACEBACK),
    ('goes on.", exc_info=True)', "prints_the_traceback_without_a_name", TRACEBACK),
    ("sys.exc_info()[1])", "prints_the_traceback_without_a_name", TRACEBACK),
    ("or raised_by_ours(error):", "refuses_as_an_except_handler_does", QUOTE),
    ('logger.warning("Dash refused a callback request: %s.", error)', "refuses_as_an_except_handler_does", QUOTE),
    ('logger.error("Dash refused a callback request", exc_info=True)', "refuses_as_an_except_handler_does", TRACEBACK),
    ("detail = str(error)", "refuses_as_an_except_handler_does", QUOTE),
    ('What was refused: %s", detail)', "refuses_as_an_except_handler_does", QUOTE),
]


def _line(fragment: str) -> int:
    """The line of the sample holding ``fragment``, which ends where a name would (``e`` is not ``error_text``)."""
    found = [number for number, text in enumerate(SAMPLE.split("\n"), start=1) if re.search(re.escape(fragment) + r"(?![A-Za-z0-9_])", text)]
    assert len(found) == 1, (fragment, found)
    return found[0]


def _sample_failures(text: str = SAMPLE) -> list[Failure]:
    return _failures_of(text)


def test_the_sample_fails_where_it_should_and_nowhere_else() -> None:
    seen = {(f.line, f.function, f.kind) for f in _sample_failures()}
    assert seen == {(_line(fragment), function, kind) for fragment, function, kind in EXPECTED}


def test_positive_control_a_line_that_quotes_the_error_fails() -> None:
    seen = {(f.line, f.function, f.kind, f.how) for f in _sample_failures()}
    assert (_line('logger.error(f"Error in the sample controller: {e}")'), "quotes_in_a_log_call", QUOTE, "a log call: logger.error(...)") in seen


def test_negative_control_error_text_passes() -> None:
    assert not [f for f in _sample_failures() if f.function == "says_what_may_be_said"]


def test_a_variable_named_e_outside_a_handler_is_not_a_line() -> None:
    assert not [f for f in _sample_failures() if f.function == "no_handler"]


# (a fragment of the line, the kind of the failure, how): every line of the Flask handler of the sample that must fail.
FLASK_HANDLER = "refuses_as_an_except_handler_does"
HANDLED_BY_FLASK: list[tuple[str, str, str]] = [
    ("or raised_by_ours(error):", QUOTE, "handed to raised_by_ours(...)"),
    ('logger.warning("Dash refused a callback request: %s.", error)', QUOTE, "a log call: logger.warning(...)"),
    ('logger.error("Dash refused a callback request", exc_info=True)', TRACEBACK, "exc_info in logger.error(...)"),
    ("detail = str(error)", QUOTE, "the value of detail"),
    ('What was refused: %s", detail)', QUOTE, "a log call: logger.warning(...)"),
]


def test_a_flask_handler_is_read_as_an_except_handler_is() -> None:
    """A function decorated with ``x.errorhandler(...)`` is given the error as its first parameter: its lines fail as those of an ``except`` handler that names it."""
    seen = {(f.line, f.function, f.kind, f.how) for f in _sample_failures()}

    assert all((_line(fragment), FLASK_HANDLER, kind, how) in seen for fragment, kind, how in HANDLED_BY_FLASK)


def test_what_passes_in_an_except_handler_passes_in_a_flask_handler_and_no_other_function_is_read() -> None:
    """The same line through ``error_text`` and a bare ``raise`` pass. A route function, whatever its parameter is called, and a handler of a status code, which receives no error, are not read."""
    assert not [f for f in _sample_failures() if f.function in {"says_what_may_be_said_of_a_flask_handler", "not_a_handler", "has_no_error_to_hold"}]


def test_what_the_reader_takes_for_a_flask_handler() -> None:
    """The first parameter of a function decorated with ``x.errorhandler(...)``, whatever the decorator is called on; nothing for any other function."""
    decorated = {node.name: node for node in ast.walk(ast.parse(SAMPLE)) if isinstance(node, FUNCTIONS) and node.decorator_list}

    assert {name: _flask_handler(node) for name, node in decorated.items()} == {
        FLASK_HANDLER: "error",
        "says_what_may_be_said_of_a_flask_handler": "error",
        "not_a_handler": None,
        "has_no_error_to_hold": None,
    }


def test_the_where_is_what_the_reader_sees_first() -> None:
    seen = {(f.line, f.function): f.how for f in _sample_failures()}
    assert seen[(_line('dbc.Alert(f"No se pudo actualizar la lista: {exc}"'), "quotes_on_the_page")] == "the argument of dbc.Alert(...)"
    assert seen[(_line("detail = str(e)"), "quotes_through_a_name")] == "the value of detail"
    assert seen[(_line('content = f"Error: {e}"'), "quotes_through_a_name")] == "an f-string"
    assert seen[(_line('dbc.Alert(content, color='), "quotes_through_a_name")] == "the argument of dbc.Alert(...)"
    assert seen[(_line('info["error"] = e'), "quotes_through_a_name")] == "the value of info['error']"
    assert seen[(_line('dbc.Alert(_load_error("label", e)'), "hands_it_to_another_function")] == "the argument of dbc.Alert(...)"
    assert seen[(_line('logger.warning("Cine: could not load the sessions: %s", e)'), "quotes_in_a_log_call")] == "a log call: logger.warning(...)"
    assert seen[(_line('logger.exception("Cine: could not update the list")'), "prints_the_traceback")] == "the exception level: logger.exception(...)"


def test_a_line_of_the_allowlist_stays_and_one_that_is_gone_is_said() -> None:
    relative = "sample.py"
    failures = _sample_failures()
    kept = next(f for f in failures if f.line == _line('logger.error(f"Error in the sample controller: {e}")'))
    key = (relative, kept.function, kept.start)
    allowed = {key: "the sample says so"}
    assert _still_a_failure(key, relative, failures)
    assert kept not in _unallowed(failures, relative, allowed)
    assert not _still_a_failure(key, relative, _sample_failures(SAMPLE.replace("controller: {e}", "controller: {error_text(e)}")))
