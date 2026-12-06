"""What the guard of "a record never stores the message of a request error" reads from the source.

A run summary, a metrics file or the output of an ETL keeps what failed in a record: ``{"message": str(e)}`` under
``errors_detail``, ``add_error_detail(error_message=...)``, or through a helper that takes the exception and writes one. The
message of a failed request carries the whole address that was asked for. The tree is read, not run.

Inside each ``except`` handler whose ``try`` holds a request (read by :mod:`Tests.etl.etl_log_types_support`, which this module
follows), and in the rest of its function after the ``try`` (a name the handler filled from the exception may build the record
later), six kinds of store fail:

- ``RECORD``: a record holds the text of the exception: a dict literal, a field assigned through a subscript or an attribute,
  a keyword of ``dict(...)``.
- ``DETAIL``: a call to ``add_error_detail`` with an argument that is the text of the exception.
- ``COLLECTED``: the exception is added to a list or a set (``append``, ``extend``, ``add``, ``insert``).
- ``RETURNED``: the handler returns the text of the exception to whoever called.
- ``RAISED``: ``sys.exit`` is given the text of the exception: it prints it and the run ends.
- ``HANDS``: any other call receives the exception. Its result may be the message, or the record it writes.

The text is read as the other guard reads it (:func:`Tests.etl.etl_log_types_support.quotes`), with three differences. A method
is read on what it is called (``str(e).strip()``). A call to ``error_text``, to ``error_frames``, to ``type``, to ``isinstance``,
to ``issubclass`` or to ``getattr`` hands nothing on: it gives the type, the frames without a message, a yes and a no, or an
attribute that is not its text. Any other call that receives the exception hands it on, and its result may be the message. A
conversion to text alone (``message = str(e)``) keeps nothing: where the text goes is read there.

A function of :data:`STORING` takes an exception and writes a record from it. It is read where it is defined, its parameter
in place of the exception of a handler, and a handler may hand it the exception: the function is the one guarded.

A handler that catches local exceptions alone, under a ``try`` that holds a request, stores no address: nothing it catches
came out of the request. A handler that closes an entry point counts whatever it catches, and so does the base class, whose
stages make the requests. Not a store, and not this guard's: a call on a logger (the other guard's). What a handler raises is
read once, by :func:`unchained`: an error raised with the text of the exception caught and without ``from`` keeps its message,
and ``error_text`` follows an error to its cause by that ``from`` alone.

:func:`walked` is every module under ``src/etl`` but two: ``news`` is read here for its records (its own guards read its log
lines), and ``games_get_fanatical.py`` and ``expanded/newsapi_etl.py`` are another agent's or wait for the user.
"""

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from Tests.etl import etl_log_types_support as s

# The functions that take an exception and write a record from it: read where they are defined.
STORING = {"the_error_itself", "_note_error", "_note_failed_run"}

SAFE = {"error_text", "error_frames", "type", "isinstance", "issubclass", "getattr", "hasattr"}
HOLDS_NOTHING = SAFE | STORING  # what a call may be named for its result to be no text of the exception
COLLECTORS = {"append", "extend", "add", "insert"}
EXCEPTION = re.compile(r"exc|err|^e$", re.IGNORECASE)  # the parameter of a storing function: exc, error, e
NOT_WALKED = {"games/games_get_fanatical.py", "expanded/newsapi_etl.py"}
# The base class: its stages make the requests, and the tree cannot see them through a stage it only calls.
ALWAYS = {"base.py"}

RECORD = "RECORD"
DETAIL = "DETAIL"
COLLECTED = "COLLECTED"
RETURNED = "RETURNED"
RAISED = "RAISED"
HANDS = "HANDS"


class Finding(NamedTuple):
    """A store the guard fails on: the kind, the module-relative line, what makes it one, the node, the function that holds it
    and the start of its text."""

    kind: str
    where: str
    evidence: str
    node: ast.AST
    holder: str | None
    text: str

    def key(self) -> tuple[str | None, str]:
        """What names the store inside its module: the function that holds it, and the start of its text."""
        return self.holder, self.text[:60]


def walked() -> list[Path]:
    """Every module under ``src/etl`` but the two that are not this guard's."""
    return sorted(path for path in s.ETL.rglob("*.py") if "__pycache__" not in path.parts and s.relative(path) not in NOT_WALKED)


def _name(func: ast.AST) -> str | None:
    """The name of what a call calls: ``error_text``, ``self.add_error_detail``, ``stats[...].append``."""
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _reads_attribute_text(call: ast.Call) -> bool:
    """``getattr(e, "args")``, ``getattr(e, "message")``: the text of the exception through its attribute."""
    return bool(call.args[1:]) and isinstance(call.args[1], ast.Constant) and call.args[1].value in s.FIELDS_OF_TEXT


def quotes(node: ast.AST | None, names: set[str]) -> bool:
    """Whether ``node`` is the text of a name of ``names``, or hands the name to a call other than the safe ones."""
    if node is None:
        return False
    if isinstance(node, ast.Call):
        name = _name(node.func)
        if name in HOLDS_NOTHING and not _reads_attribute_text(node):
            return False
        received = (*node.args, *(keyword.value for keyword in node.keywords), node.func.value if isinstance(node.func, ast.Attribute) else None)
        return any(quotes(inner, names) for inner in received if inner is not None)
    if isinstance(node, ast.BoolOp):
        return any(quotes(value, names) for value in node.values)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(quotes(item, names) for item in node.elts)
    if isinstance(node, ast.Dict):
        return any(quotes(value, names) for value in node.values if value is not None)
    if isinstance(node, ast.IfExp):
        return quotes(node.body, names) or quotes(node.orelse, names)
    if isinstance(node, (ast.Starred, ast.Await)):
        return quotes(node.value, names)
    return s.quotes(node, names)


def _given(call: ast.Call, names: set[str]) -> bool:
    """Whether a call receives the text of the exception: as an argument or as a keyword's value."""
    return any(quotes(inner, names) for inner in (*call.args, *(keyword.value for keyword in call.keywords)))


def _stores(node: ast.AST, names: set[str]) -> str | None:
    """The kind of store ``node`` is, as ``KIND: what makes it one``; None when it is none. ``names`` are the exception and the
    names filled from its text."""
    if isinstance(node, ast.Dict):
        keys = [f"'{key.value}'" for key, value in zip(node.keys, node.values) if key is not None and value is not None and quotes(value, names)]
        return f"{RECORD}: a record holds the text of the exception ({', '.join(keys)})" if keys else None
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets, value = (node.targets, node.value) if isinstance(node, ast.Assign) else ([node.target], node.value)
        fields = [ast.unparse(target) for target in targets if isinstance(target, (ast.Subscript, ast.Attribute))]
        return f"{RECORD}: {fields[0]} is given the text of the exception" if fields and quotes(value, names) else None
    if isinstance(node, ast.Return):
        return f"{RETURNED}: returns {ast.unparse(node.value)[:90]}" if quotes(node.value, names) else None
    if not isinstance(node, ast.Call):
        return None
    name = _name(node.func)
    if name == "dict":
        keys = [keyword.arg for keyword in node.keywords if keyword.arg and quotes(keyword.value, names)]
        return f"{RECORD}: dict() is given the text of the exception ({', '.join(keys)})" if keys else None
    if name in s.TO_TEXT:
        return None  # a conversion to text alone keeps nothing: where the text goes is read there
    if name in HOLDS_NOTHING or not _given(node, names):
        return None
    if name == "add_error_detail":
        return f"{DETAIL}: add_error_detail receives the text of the exception"
    if name in COLLECTORS:
        return f"{COLLECTED}: {name}() collects the exception"
    if name == "exit":
        return f"{RAISED}: sys.exit is given the text of the exception"
    return f"{HANDS}: {ast.unparse(node.func)[:60]}() receives the exception"


def _is_log(call: ast.Call) -> bool:
    """A call on a logger, as the other guard places them."""
    return isinstance(call.func, ast.Attribute) and bool(s.LOGGER.search(ast.unparse(call.func.value))) and (call.func.attr in s.LEVELS or call.func.attr == "log")


def _lines_skipped(tree: ast.AST) -> set[int]:
    """The lines that are not this guard's: those of a call on a logger, and those of what is raised."""
    logs = {line for node in ast.walk(tree) if isinstance(node, ast.Call) and _is_log(node) for line in range(node.lineno, node.end_lineno + 1)}
    raised = {line for node in ast.walk(tree) if isinstance(node, ast.Raise) and node.exc is not None for line in range(node.lineno, node.end_lineno + 1)}
    return logs | raised


def _after_the_try(tree: ast.AST, reading: s.Reading, handler: ast.ExceptHandler) -> list[ast.AST]:
    """The nodes of the function of ``handler`` that stand after its ``try``: a name the handler filled may build the record there."""
    try_node, function = reading.try_of(handler), s._innermost_holding(tree, handler.lineno, s.FUNCTIONS)
    if try_node is None or function is None:
        return []
    return [node for node in ast.walk(function) if hasattr(node, "lineno") and node.lineno > try_node.end_lineno]


def _module_of(reading: s.Reading) -> str:
    """The path of the module read under ``src/etl`` of its tree: the checkout's, or that of a sample under a temporary directory."""
    return reading.path.resolve().relative_to(reading.source.root / "src" / "etl").as_posix()


def _reads_a_request(reading: s.Reading, handler: ast.ExceptHandler, module: str) -> bool:
    """Whether a store in ``handler`` may hold the message of a request: its ``try`` holds one and it does not catch local
    exceptions alone, or it catches an error whose message carries the address, or it closes an entry point; in the base class,
    whatever its ``try`` holds."""
    return module in ALWAYS or (reading.request_in(handler) is not None and not s._catches_local_exceptions_alone(handler)) or s._catches_from_a_request(handler) is not None or id(handler) in reading.wrappers


def _filled(statements: list[ast.stmt], names: set[str], line: int) -> set[str]:
    """``names`` and those its statements bound from their text before ``line``."""
    for statement in statements:
        for node in ast.walk(statement):
            bound = [target for target in node.targets if isinstance(target, ast.Name)] if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name) else []
            if bound and node.lineno < line and quotes(node.value, names):
                names.update(target.id for target in bound)
    return names


def _within(inner: ast.AST, outer: ast.AST) -> bool:
    """Whether ``inner`` is a node inside ``outer``."""
    return inner is not outer and any(node is inner for node in ast.walk(outer))


def _findings(module: str, tree: ast.AST, nodes: list[ast.AST], names_of: Callable[[ast.AST], set[str]], skip: set[int], exempt: set[str]) -> list[Finding]:
    """A finding for each node of ``nodes`` that is a store of a name of ``names_of(node)``; a line of ``skip`` and a call to a
    function of ``exempt`` are left out."""
    found = []
    for node in nodes:
        if not hasattr(node, "lineno") or node.lineno in skip or (isinstance(node, ast.Call) and _name(node.func) in exempt):
            continue
        store = _stores(node, names_of(node))
        if store:
            kind, evidence = store.split(": ", 1)
            holder = s._innermost_holding(tree, node.lineno, s.FUNCTIONS)
            found.append(Finding(kind, f"{module}:{node.lineno}", evidence, node, holder.name if holder is not None else None, ast.unparse(node)[:60]))
    return found


def _once(found: list[Finding]) -> list[Finding]:
    """One finding per store: a node reached from two handlers is said once, a call that receives the exception inside a store
    is not said again, and a record that is returned is a record."""
    kept: list[Finding] = []
    for finding in found:
        if any(other.node is finding.node and other.kind == finding.kind for other in kept):
            continue
        if finding.kind == HANDS and any(_within(finding.node, other.node) for other in kept):
            continue
        kept.append(finding)
    return [finding for finding in kept if finding.kind != RETURNED or not any(_within(other.node, finding.node) for other in kept if other.kind == RECORD)]


def failures(path, source: s.Source | None = None) -> list[Finding]:
    """What the guard says about ``path``: a finding for every record, return or call that holds the text of the exception of a
    request, and for every store in a function that takes an exception and writes a record."""
    reading = s.Reading(path, source)
    tree = reading.module.tree
    module = _module_of(reading)
    skip = _lines_skipped(tree)
    found = []
    for handler in (node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)):
        if not _reads_a_request(reading, handler, module):
            continue
        first = {handler.name} if handler.name else set()
        inside = [node for statement in handler.body for node in ast.walk(statement)]
        found += _findings(module, tree, inside, lambda node: _filled(handler.body, set(first), node.lineno), skip, STORING)
        found += _findings(module, tree, _after_the_try(tree, reading, handler), lambda node: _filled(handler.body, set(first), handler.end_lineno + 1), skip, STORING)
    for function in (node for node in ast.walk(tree) if isinstance(node, s.FUNCTIONS) and node.name in STORING):
        annotated = [item for item in [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs] if item.annotation is not None and "Exception" in ast.unparse(item.annotation)]
        for argument in annotated or [item for item in function.args.args if EXCEPTION.search(item.arg)]:
            for node in ast.walk(function):
                found += _findings(module, tree, [node], lambda node: _filled(function.body, {argument.arg}, getattr(node, "lineno", 0)), skip, STORING - {function.name})
    return _once(found)


def unchained(reading: s.Reading, path: Path) -> list[Finding]:
    """The raises in a handler that may hold the message of a request and do not name the exception caught with ``from``: the error
    they raise keeps that message wherever it goes, and ``error_text`` sees through an error only by its cause. The lines of what
    is raised are no store, so this is the one reading the guard makes of them."""
    module = _module_of(reading)
    found = []
    for handler in (node for node in ast.walk(reading.module.tree) if isinstance(node, ast.ExceptHandler)):
        if not _reads_a_request(reading, handler, module):
            continue
        names = {handler.name} if handler.name else set()
        for node in (item for statement in handler.body for item in ast.walk(statement)):
            if isinstance(node, ast.Raise) and node.cause is None and isinstance(node.exc, ast.Call) and _given(node.exc, names):
                holder = s._innermost_holding(reading.module.tree, node.lineno, s.FUNCTIONS)
                found.append(Finding("UNCHAINED", f"{module}:{node.lineno}", f"raises {ast.unparse(node.exc.func)[:40]} with the text of the exception and no from", node, holder.name if holder is not None else None, ast.unparse(node)[:60]))
    return found
