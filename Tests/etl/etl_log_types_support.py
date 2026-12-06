"""What the guard of "an error line names the type of an error, never its message" reads from the source.

A log line inside an ``except`` handler that quotes the exception object prints its message, and the message of a failed request
carries the whole address that was asked for. The tree is read, not run. For every module under ``src/etl`` outside ``news`` and
the three that are another agent's, each log call is placed: in its handler, if it stands in one, and with what the ``try`` of
that handler holds, read straight in its body or followed through a helper into the module the helper comes from.

:class:`Placed` says of one log call what makes it a failure of the guard:

- ``quoted``: it quotes the exception of its handler. The name itself, its text (``str``, ``repr``, ``format``), its ``args``,
  inside an f-string, a ``%``, a ``format()`` or a sum, as an argument of lazy logging, or through a name the handler filled from
  it first. ``type(e).__name__``, ``e.status_code`` and ``exc.cause`` do not quote it: they name the type, a code, or a text a
  helper made safe.
- ``traceback``: it prints a traceback, which carries the message: ``exc_info`` set, or the ``exception`` level.
- ``request``: the ``try`` of the handler holds a request. The text says which call, on what line, and through which helper
  when it does not stand in the body of the ``try``. ``local_only`` says the handler catches local exceptions alone, and then
  the request does not count: nothing it catches came out of it.
- ``wrapper``: the handler catches everything and closes an entry point (``main()``, ``run()``, a function the ``__main__`` block
  calls, or the block itself). The run dies there, and the interpreter prints the traceback.
- ``addresses``: at WARNING, ERROR or CRITICAL, it interpolates a name that is an address (``url``, ``feed_url``, ``item.url``).

:func:`failures` turns the placements into the findings of the guard. A log call that quotes a local exception is none of them:
:func:`local_quotes` lists those, to count them.
"""

import ast
import logging
import re
from functools import cache
from pathlib import Path
from typing import NamedTuple

import requests

CHECKOUT = Path(__file__).resolve().parents[2]
ETL = CHECKOUT / "src" / "etl"

# Not walked: news has its own guards, and these three are another agent's or wait for the user.
NOT_WALKED = {"base.py", "games/games_get_fanatical.py", "expanded/newsapi_etl.py"}

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
LEVELS = {"debug": "DEBUG", "info": "INFO", "warning": "WARNING", "warn": "WARNING", "error": "ERROR", "exception": "ERROR", "critical": "CRITICAL"}
LOUD = {"WARNING", "ERROR", "CRITICAL"}

# What makes a call a request, as far as the source says.
LOGGER = re.compile(r"log", re.IGNORECASE)  # logger, self.logger, logging, log, LOGGER
LIBRARIES = {"requests", "httpx", "cloudscraper", "feedparser", "urllib", "urllib3", "aiohttp", "yt_dlp", "newspaper"}
METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "request", "urlopen", "parse"}
CLIENT = re.compile(r"(session|client|scraper|conn|connection|http|api|browser|page|driver|ydl|downloader|fetcher)$", re.IGNORECASE)
ON_ANY_RECEIVER = {"goto", "extract_info", "extract_flat", "download", "urlopen", "open_url", "navigate"}  # Playwright, yt-dlp, urllib, Selenium
FETCHER = re.compile(r"^fetch", re.IGNORECASE)  # fetch_page, fetch_with_retry, fetcher: a callable whose name says it asks, wherever it is defined
READERS = {"read_csv", "read_json", "read_html", "read_xml", "read_excel", "read_parquet", "read_table", "loadtxt", "genfromtxt"}  # pandas and numpy read an address as well as a file
FIELDS_OF_TEXT = {"args", "message", "msg"}  # of an exception: its text, or what made it
TO_TEXT = {"str", "repr", "format", "ascii"}
ADDRESS = re.compile(r"(^|_)urls?$|^uri$|^href$", re.IGNORECASE)  # url, feed_url, channel_url, bundle.url
UNOWNED = {"Any", "object"}  # annotations that name no class: a receiver typed so is read like one not typed at all
# What an expression the method of a call is looked on may be (Source.typed).
OWN = "own"  # an instance, or the class, of a class of this checkout
FOREIGN = "foreign"  # an object of a library, or what a function that is no constructor gave
CONTAINER = "container"  # a dict, a list, a set, a tuple, an element of one
UNKNOWN = "unknown"  # nothing says: read like OWN, so that nothing is missed for not being typed

# What a handler catches. OSError is not local: the errors of urllib and of requests are its subclasses.
CATCH_ALL = {"Exception", "BaseException"}
# The errors whose message is built with the address, whatever the ``try`` calls: SourceError and SourceRefused, of the tracker
# modules of ``games`` (``f"{url}: no answer (…)"``, ``f"{url}: HTTP {status}"``), and the ETLError the base class raises with
# the message of the stage that failed.
FROM_A_REQUEST = {"SourceError", "ETLError"}
LOCAL = {"KeyError", "ValueError", "TypeError", "AttributeError", "IndexError", "ArithmeticError", "ZeroDivisionError", "FileNotFoundError", "PermissionError", "FileExistsError", "NotADirectoryError", "IsADirectoryError", "JSONDecodeError", "ValidationError", "UnicodeDecodeError", "UnicodeEncodeError", "StopIteration", "StopAsyncIteration", "AssertionError", "NotImplementedError", "RecursionError"}

REQUEST = "REQUEST"
TRACEBACK = "TRACEBACK"
WRAPPER = "WRAPPER"
ADDRESS_LINE = "ADDRESS"


class LogCall(NamedTuple):
    """A call on a logger: its line, its level (None when the level is a variable), the message, and what formats it."""

    line: int
    last_line: int
    method: str
    level: str | None
    holder: str | None
    message: ast.AST | None
    arguments: tuple[ast.AST, ...]
    keywords: tuple[ast.keyword, ...]

    def interpolated(self) -> list[ast.AST]:
        """The message and what formats it: where a value ends in the line."""
        return [node for node in (self.message, *self.arguments, *(keyword.value for keyword in self.keywords if keyword.arg != "exc_info")) if node is not None]

    def traceback(self) -> bool:
        """Whether the call prints a traceback, which carries the message of the exception: ``exc_info`` set, or the ``exception`` level."""
        return self.method == "exception" or any(keyword.arg == "exc_info" and not (isinstance(keyword.value, ast.Constant) and not keyword.value.value) for keyword in self.keywords)

    def text(self) -> str:
        """The message as the source has it."""
        return ast.unparse(self.message)[:150] if self.message is not None else ""

    def key(self) -> tuple[str | None, str]:
        """What names the call inside its module: the function that holds it, and the start of its message."""
        return self.holder, self.text()[:60]


class Placed(NamedTuple):
    """A log call placed in its module."""

    call: LogCall
    quoted: bool
    traceback: bool
    request: str | None
    local_only: bool
    wrapper: bool
    addresses: str

    def said(self) -> str:
        """The line with the message, as a finding names it."""
        return f":{self.call.line}: {self.call.level or '?'}: {self.call.text()}"


class Finding(NamedTuple):
    """A log call the guard fails on: the kind, the module-relative line with the message, what makes it one, and the call."""

    kind: str
    where: str
    evidence: str
    call: LogCall


class Module(NamedTuple):
    path: Path
    tree: ast.Module


class Hit(NamedTuple):
    """A request: its line, its text, and the helper it was followed through ("" when it stands in the ``try`` itself)."""

    line: int
    text: str
    origin: str

    def said(self) -> str:
        return f"the try holds a request at line {self.line}: {self.text[:90]}" + (f" through {self.origin}" if self.origin else "")


def walked() -> list[Path]:
    """Every module under ``src/etl`` but ``news``, the base class and the two that are another agent's or wait for the user."""
    return sorted(path for path in ETL.rglob("*.py") if "__pycache__" not in path.parts and "news" not in path.relative_to(ETL).parts[:-1] and path.relative_to(ETL).as_posix() not in NOT_WALKED)


def relative(path: Path) -> str:
    return path.relative_to(ETL).as_posix()


def log_calls(tree: ast.AST) -> list[LogCall]:
    """Every call on a logger, by line: ``logger.error(...)``, ``self.logger.warning(...)``, ``logging.info(...)``, ``logger.log(level, ...)``."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or (node.func.attr not in LEVELS and node.func.attr != "log"):
            continue
        if not LOGGER.search(ast.unparse(node.func.value)):
            continue
        method = node.func.attr
        if method == "log":
            level = _constant_level(node.args[0]) if node.args else None
            message, arguments = (node.args[1], tuple(node.args[2:])) if len(node.args) > 1 else (None, ())
        else:
            level, message, arguments = LEVELS[method], (node.args[0] if node.args else None), tuple(node.args[1:])
        holder = _innermost_holding(tree, node.lineno, FUNCTIONS)
        found.append(LogCall(node.lineno, node.end_lineno, method, level, holder.name if holder is not None else None, message, arguments, tuple(node.keywords)))
    return sorted(found, key=lambda call: call.line)


def _constant_level(node: ast.AST | None) -> str | None:
    """The level of a ``logger.log(...)``: ``logging.WARNING``, ``WARNING`` or ``"warning"``."""
    name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
    return LEVELS.get(name.lower())


def quotes(node: ast.AST | None, names: set[str]) -> bool:
    """Whether ``node`` is the text of a name of ``names``: the name, its text, its args, in an f-string, a ``%``, a ``format()``, a sum,
    a conditional or a container, or with a method called on it (``str(e).strip()``). A call to any other function gives nothing
    on: it may name the type (``_fault(e)``, ``type(e).__name__``)."""
    if node is None:
        return False
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Attribute):
        return node.attr in FIELDS_OF_TEXT and quotes(node.value, names)
    if isinstance(node, ast.Subscript):
        return quotes(node.value, names)
    if isinstance(node, ast.Call):
        to_text = isinstance(node.func, ast.Name) and node.func.id in TO_TEXT
        formatting = isinstance(node.func, ast.Attribute) and node.func.attr == "format"
        on_the_text = isinstance(node.func, ast.Attribute) and quotes(node.func.value, names)
        return on_the_text or (to_text or formatting) and any(quotes(argument, names) for argument in node.args)
    if isinstance(node, ast.BinOp):
        return quotes(node.left, names) or quotes(node.right, names)
    if isinstance(node, ast.JoinedStr):
        return any(quotes(value.value, names) for value in node.values if isinstance(value, ast.FormattedValue))
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(quotes(item, names) for item in node.elts)
    if isinstance(node, ast.Dict):
        return any(quotes(value, names) for value in node.values if value is not None)
    if isinstance(node, ast.BoolOp):
        return any(quotes(value, names) for value in node.values)
    if isinstance(node, ast.IfExp):
        return quotes(node.body, names) or quotes(node.orelse, names)
    if isinstance(node, (ast.Starred, ast.Await)):
        return quotes(node.value, names)
    return False


def is_address(node: ast.AST) -> bool:
    """A name that is an address: ``url``, ``feed_url``, ``item.url``, ``item["url"]``, ``item.get("url")``."""
    if isinstance(node, (ast.Name, ast.Attribute)):
        return bool(ADDRESS.search(node.id if isinstance(node, ast.Name) else node.attr))
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "url"
    return _reads(node, "url")


def _reads(node: ast.AST, key: str) -> bool:
    """Whether ``node`` is ``<something>.get(key, ...)``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == key


def _is_address_value(node: ast.AST) -> bool:
    """An argument that is an address: a name that is one, or a literal that starts with ``http``."""
    return is_address(node) or isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.lower().startswith(("http://", "https://"))


def _addresses(node: ast.AST) -> list[str]:
    """The names that are addresses in ``node``, each once."""
    return sorted({ast.unparse(inner) for inner in ast.walk(node) if is_address(inner)})


def _innermost_holding(tree: ast.AST, line: int, kind: type) -> ast.AST | None:
    """The innermost ``kind`` of ``tree`` that holds the line."""
    holders = [holder for holder in ast.walk(tree) if isinstance(holder, kind) and holder.lineno <= line <= holder.end_lineno]
    return max(holders, key=lambda holder: holder.lineno) if holders else None


def _tainted(handler: ast.ExceptHandler, call: LogCall) -> set[str]:
    """The exception of ``handler`` and the names its body filled from its text before ``call``."""
    names = {handler.name} if handler.name else set()
    for statement in handler.body:
        for node in ast.walk(statement):
            bound = [target for target in node.targets if isinstance(target, ast.Name)] if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name) else []
            if bound and node.lineno < call.line and quotes(node.value, names):
                names.update(target.id for target in bound)
    return names


def _caught(handler: ast.ExceptHandler) -> list[str]:
    """The names of the types ``handler`` catches, ``RequestException`` for ``requests.RequestException``; a bare ``except`` catches none by name."""
    if handler.type is None:
        return []
    caught = [handler.type] if not isinstance(handler.type, ast.Tuple) else list(handler.type.elts)
    return [element.id if isinstance(element, ast.Name) else element.attr if isinstance(element, ast.Attribute) else "?" for element in caught]


def _catches_local_exceptions_alone(handler: ast.ExceptHandler) -> bool:
    """Whether every type ``handler`` catches is one no request raises."""
    caught = _caught(handler)
    return bool(caught) and all(name in LOCAL for name in caught)


def _catches_everything(handler: ast.ExceptHandler) -> bool:
    return handler.type is None or any(name in CATCH_ALL for name in _caught(handler))


def _class_names(annotation: ast.AST | None) -> list[str]:
    """The names of the classes an annotation is made of: ``Tag | None`` gives ``Tag``, ``dict[str, Page]`` gives ``Page``."""
    if annotation is None or isinstance(annotation, ast.Constant):
        return _class_names(ast.parse(annotation.value, mode="eval").body) if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str) else []
    if isinstance(annotation, ast.BinOp):
        return [*_class_names(annotation.left), *_class_names(annotation.right)]
    if isinstance(annotation, (ast.Name, ast.Attribute)):
        return [annotation.id if isinstance(annotation, ast.Name) else annotation.attr]
    if isinstance(annotation, ast.Subscript):
        return _class_names(annotation.value)
    return []


def _catches_from_a_request(handler: ast.ExceptHandler) -> str | None:
    """What ``handler`` catches of an error whose message carries the address, when it catches one; None when it catches none."""
    caught = [name for name in _caught(handler) if name in FROM_A_REQUEST]
    return f"the handler catches {', '.join(caught)}, whose message carries the address" if caught else None


def _wrappers(tree: ast.AST) -> set[int]:
    """The catch-all handlers that close an entry point: around the whole of a ``main()``, a ``run()`` or a function the ``__main__`` block
    calls by name, or standing in that block."""
    bodies: list[list[ast.stmt]] = []
    called: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.If) and isinstance(statement.test, ast.Compare) and isinstance(statement.test.left, ast.Name) and statement.test.left.id == "__name__":
            bodies.append(statement.body)
            called.update(node.func.id for node in ast.walk(statement) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name))
    bodies.extend(function.body for function in tree.body if isinstance(function, FUNCTIONS) and (function.name in {"main", "run"} or function.name in called))
    found: set[int] = set()
    for body in bodies:
        for statement in body:
            tries = [statement] if isinstance(statement, ast.Try) else [inner for inner in statement.body if isinstance(inner, ast.Try)] if isinstance(statement, ast.If) else []
            found.update(id(handler) for try_node in tries for handler in try_node.handlers if _catches_everything(handler))
    return found


class Source:
    """The source of the checkout: each module parsed once, and what a name resolves to."""

    def __init__(self, root: Path = CHECKOUT) -> None:
        self.root = root.resolve()

    @cache
    def module_at(self, path: Path) -> Module:
        return Module(path, ast.parse(path.read_text(encoding="utf-8")))

    def resolve(self, dotted: str, from_file: Path | None = None, level: int = 0) -> Path | None:
        """The file of the module ``dotted``: absolute, or ``level`` dots up from the package of ``from_file``. None for a library."""
        if level:
            package = from_file.parent if from_file else self.root
            for _ in range(level - 1):
                package = package.parent
            base = package
            parts = [part for part in dotted.split(".") if part]
        elif dotted == "src" or dotted.startswith("src."):
            base, parts = self.root, dotted.split(".")
        else:
            return None
        for candidate in (base.joinpath(*parts).with_suffix(".py"), base.joinpath(*parts) / "__init__.py"):
            if candidate.is_file():
                return candidate
        return None

    def defined(self, path: Path, name: str, kind: type) -> ast.AST | None:
        """The class, or the module-level function, ``name`` of the module ``path``."""
        return next((node for node in self.module_at(path).tree.body if isinstance(node, kind) and node.name == name), None)

    def imported(self, path: Path, name: str) -> tuple[str, str, int] | None:
        """Where ``name`` comes from when the module ``path`` imports it with ``from``: (the dotted module, the name there, the dots)."""
        for node in self.module_at(path).tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.asname == name or (alias.asname is None and alias.name == name):
                        return node.module or "", alias.name, node.level
        return None

    def imported_module(self, path: Path, name: str) -> str | None:
        """The dotted name of the module bound to ``name`` by an ``import`` of the module ``path``."""
        for node in self.module_at(path).tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if (alias.asname or alias.name.split(".")[0]) == name:
                        return alias.name
        return None

    def own_class(self, module: Module, name: str) -> bool:
        """Whether ``name`` is a class of this checkout for the module ``module``: defined there, or imported from another module of it."""
        if self.defined(module.path, name, ast.ClassDef) is not None:
            return True
        imported = self.imported(module.path, name)
        path = self.resolve(imported[0], module.path, imported[2]) if imported else None
        return path is not None and self.defined(path, imported[1], ast.ClassDef) is not None

    def typed(self, module: Module, node: ast.AST, seen: frozenset[str] = frozenset()) -> set[str]:
        """What the expression ``node`` may be, among ``OWN``, ``FOREIGN``, ``CONTAINER`` and ``UNKNOWN``. A method called on it is looked
        for in the classes of the module when it may be ``OWN``, and also when nothing says (``UNKNOWN``): never when it is a library's
        object or a dict, whatever the method is called."""
        if isinstance(node, ast.Name):
            return self.typed_name(module, node, seen)
        if isinstance(node, ast.Attribute):  # self.anything: not read; a.b: as a is
            return {UNKNOWN} if isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"} else self.typed(module, node.value, seen)
        if isinstance(node, ast.Await):
            return self.typed(module, node.value, seen)
        if isinstance(node, ast.IfExp):
            return self.typed(module, node.body, seen) | self.typed(module, node.orelse, seen)
        if isinstance(node, ast.BoolOp):
            return set().union(*(self.typed(module, value, seen) for value in node.values))
        if isinstance(node, ast.Call):
            maker = node.func
            name = maker.id if isinstance(maker, ast.Name) else maker.attr if isinstance(maker, ast.Attribute) else None
            if name and self.own_class(module, name):
                return {OWN}
            function = self.defined(module.path, name, FUNCTIONS) if name else None  # a factory of the module: what it says it returns
            typed = _class_names(function.returns) if function is not None and function.returns is not None else None
            return {UNKNOWN} if function is not None and typed is None else {OWN} if typed and any(self.own_class(module, klass) for klass in typed) else {FOREIGN}
        if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.Tuple, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.Subscript)):
            return {CONTAINER}
        return {UNKNOWN}

    def typed_name(self, module: Module, node: ast.Name, seen: frozenset[str]) -> set[str]:
        """What the name ``node`` may be where it stands: what its annotation says, else what the function that holds it assigned to it
        before, else what the module gave it."""
        holder = _innermost_holding(module.tree, node.lineno, FUNCTIONS)
        if holder is None:
            return self.typed_at_module_level(module, node.id)
        arguments = holder.args
        argument = next((item for item in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs] if item.arg == node.id), None)
        if argument is not None:
            return self.typed_annotation(module, argument.annotation)
        if node.id in seen:
            return {UNKNOWN}
        values = [statement.value for statement in ast.walk(holder) if isinstance(statement, ast.Assign) and statement.lineno < node.lineno and any(isinstance(target, ast.Name) and target.id == node.id for target in statement.targets)]
        values += [statement.value for statement in ast.walk(holder) if isinstance(statement, ast.AnnAssign) and statement.lineno < node.lineno and isinstance(statement.target, ast.Name) and statement.target.id == node.id]
        if values:
            return set().union(*(self.typed(module, value, seen | {node.id}) for value in values))
        bound = [item for item in ast.walk(holder) if isinstance(item, (ast.For, ast.AsyncFor, ast.comprehension)) and isinstance(item.target, ast.Name) and item.target.id == node.id]
        bound += [item for statement in ast.walk(holder) if isinstance(statement, (ast.With, ast.AsyncWith)) for item in statement.items if isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == node.id]
        return {UNKNOWN} if bound else self.typed_at_module_level(module, node.id)

    def typed_at_module_level(self, module: Module, name: str) -> set[str]:
        """What the module gives ``name``: one of its classes, else what it assigned to it, else something of a library."""
        if self.defined(module.path, name, ast.ClassDef) is not None:
            return {OWN}
        values = [statement.value for statement in module.tree.body if isinstance(statement, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in statement.targets)]
        values += [statement.value for statement in module.tree.body if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.target.id == name]
        if values:
            return set().union(*(self.typed(module, value, frozenset({name})) for value in values))
        return {OWN} if self.own_class(module, name) else {FOREIGN}

    def typed_annotation(self, module: Module, annotation: ast.AST | None) -> set[str]:
        """What an annotation says: a class of this checkout, or one of elsewhere. ``Any``, or nothing: ``UNKNOWN``."""
        typed = _class_names(annotation) if annotation is not None else None
        if typed is None or set(typed) <= UNOWNED:
            return {UNKNOWN}
        return {OWN} if any(self.own_class(module, klass) for klass in typed) else {FOREIGN}

    def request(self, module: Module, call: ast.Call, seen: frozenset[tuple[Path, str, int]] = frozenset()) -> Hit | None:
        """The request ``call`` is, or makes through what it calls."""
        func = call.func
        if isinstance(func, ast.Attribute):
            receiver, method = func.value, func.attr
            if isinstance(receiver, ast.Call):  # requests.Session().get(...), cloudscraper.create_scraper().get(...): the library made the client
                maker = receiver.func
                name = maker.value.id if isinstance(maker, ast.Attribute) and isinstance(maker.value, ast.Name) else maker.id if isinstance(maker, ast.Name) else None
            else:
                name = receiver.id if isinstance(receiver, ast.Name) else receiver.attr if isinstance(receiver, ast.Attribute) else None
            if (name in LIBRARIES and method in METHODS) or method in ON_ANY_RECEIVER or FETCHER.match(method) or (name is not None and CLIENT.search(name) and method in METHODS) or (method in READERS and any(_is_address_value(argument) for argument in call.args)):
                return Hit(call.lineno, ast.unparse(call), "")
            if isinstance(receiver, ast.Name) and receiver.id in {"self", "cls"}:
                return self.method(module, method, call, seen)
            imported = self.imported_module(module.path, name) if isinstance(receiver, ast.Name) and name else None
            if imported:
                return self.followed(module, imported, method, 0, call, seen)
            if isinstance(receiver, (ast.Name, ast.Attribute, ast.Subscript, ast.Call, ast.Await)):
                typed = self.typed(module, receiver)
                return self.method(module, method, call, seen) if typed & {OWN, UNKNOWN} else None
            return self.method(module, method, call, seen)
        if isinstance(func, ast.Name):
            if func.id == "urlopen" or FETCHER.match(func.id) or (func.id in READERS and any(_is_address_value(argument) for argument in call.args)):
                return Hit(call.lineno, ast.unparse(call), "")
            defined = self.defined(module.path, func.id, FUNCTIONS)
            if defined is not None:
                return self.holds(module, defined, call, seen)
            imported = self.imported(module.path, func.id)
            if imported:
                return self.followed(module, *imported, call, seen)
        return None

    def holds(self, module: Module, function: ast.FunctionDef | ast.AsyncFunctionDef, call: ast.Call, seen: frozenset[tuple[Path, str, int]]) -> Hit | None:
        """The request ``function`` makes, now or through what it calls; read once per function, so a helper that calls itself ends."""
        key = (module.path, function.name, function.lineno)
        if key in seen:
            return None
        for node in ast.walk(function):
            if isinstance(node, ast.Call) and node is not call:
                found = self.request(module, node, seen | {key})
                if found:
                    return found._replace(origin=found.origin or f"{module.path.relative_to(self.root).as_posix()}:{function.name}")
        return None

    def method(self, module: Module, name: str, call: ast.Call, seen: frozenset[tuple[Path, str, int]]) -> Hit | None:
        """A method ``name`` called on something of this module: in the class of the call, else in the classes of the module."""
        enclosing = _innermost_holding(module.tree, call.lineno, ast.ClassDef)
        classes = [enclosing] if enclosing is not None else [node for node in module.tree.body if isinstance(node, ast.ClassDef)]
        for klass in classes:
            found = self.in_class(module, klass, name, call, seen)
            if found:
                return found
        return None

    def in_class(self, module: Module, klass: ast.ClassDef, name: str, call: ast.Call, seen: frozenset[tuple[Path, str, int]]) -> Hit | None:
        """The method ``name`` of ``klass``, else of a base of it, here or in the module it is imported from."""
        method = next((node for node in klass.body if isinstance(node, FUNCTIONS) and node.name == name), None)
        if method is not None:
            return self.holds(module, method, call, seen)
        for base in klass.bases:
            base_name = base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else None
            if base_name is None:
                continue
            here = self.defined(module.path, base_name, ast.ClassDef)
            imported = None if here else self.imported(module.path, base_name)
            base_path = self.resolve(imported[0], module.path, imported[2]) if imported else None
            elsewhere = here or (self.defined(base_path, imported[1], ast.ClassDef) if base_path else None)
            if isinstance(elsewhere, ast.ClassDef):
                found = self.in_class(module if here else self.module_at(base_path), elsewhere, name, call, seen)
                if found:
                    return found
        return None

    def followed(self, module: Module, dotted: str, name: str, level: int, call: ast.Call, seen: frozenset[tuple[Path, str, int]]) -> Hit | None:
        """``name`` of the module ``dotted``: followed when the module is of this checkout."""
        path = self.resolve(dotted, module.path, level)
        if path is None:
            return None
        function = self.defined(path, name, FUNCTIONS)
        if function is not None:
            return self.holds(self.module_at(path), function, call, seen)
        klass = self.defined(path, name, ast.ClassDef)
        constructor = next((node for node in klass.body if isinstance(node, FUNCTIONS) and node.name == "__init__"), None) if klass else None
        return self.holds(self.module_at(path), constructor, call, seen) if constructor is not None else None


class Reading:
    """One module of ``src/etl`` read with the source behind it."""

    def __init__(self, path: Path, source: Source | None = None) -> None:
        self.source = source or Source()
        self.path = path
        self.module = self.source.module_at(path)
        self.wrappers = _wrappers(self.module.tree)
        self._requests: dict[int, Hit | None] = {}

    def handler_at(self, line: int) -> ast.ExceptHandler | None:
        return _innermost_holding(self.module.tree, line, ast.ExceptHandler)

    def try_of(self, handler: ast.ExceptHandler) -> ast.Try | None:
        return next((node for node in ast.walk(self.module.tree) if isinstance(node, ast.Try) and any(inner is handler for inner in node.handlers)), None)

    def _statements_of_the_try(self, handler: ast.ExceptHandler) -> list[ast.stmt]:
        """What runs under the handlers of the ``try`` of ``handler``: its body and its ``else``. Not its ``finally``: what that raises
        is not caught here."""
        try_node = self.try_of(handler)
        return [*(try_node.body if try_node else []), *(try_node.orelse if try_node else [])]

    def hit_in(self, handler: ast.ExceptHandler) -> Hit | None:
        """The first request the ``try`` of ``handler`` holds."""
        if id(handler) not in self._requests:
            self._requests[id(handler)] = next((hit for statement in self._statements_of_the_try(handler) for node in ast.walk(statement) if isinstance(node, ast.Call) and (hit := self.source.request(self.module, node)) is not None), None)
        return self._requests[id(handler)]

    def request_in(self, handler: ast.ExceptHandler) -> str | None:
        """What makes the ``try`` of ``handler`` hold a request, as text; None when it holds none."""
        hit = self.hit_in(handler)
        return hit.said() if hit else None

    def calls_in(self, handler: ast.ExceptHandler) -> str:
        """What the ``try`` of ``handler`` calls, as text: what a local exception was read against."""
        calls = sorted({(node.lineno, ast.unparse(node)[:60]) for statement in self._statements_of_the_try(handler) for node in ast.walk(statement) if isinstance(node, ast.Call)})
        return "; ".join(f"{line}: {text}" for line, text in calls[:4]) + (f" … (+{len(calls) - 4})" if len(calls) > 4 else "")


def place(path: Path, source: Source | None = None) -> list[Placed]:
    """Every log call of the module ``path`` that stands in a handler, or that is loud, placed."""
    reading = Reading(path, source)
    placed = []
    for call in log_calls(reading.module.tree):
        handler = reading.handler_at(call.line)
        if handler is None and call.level in {"DEBUG", "INFO"}:
            continue
        quoted = traceback = wrapper = local_only = False
        request = None
        if handler is not None:
            names = _tainted(handler, call)
            quoted = any(quotes(node, names) for node in call.interpolated())
            traceback = call.traceback()
            wrapper = id(handler) in reading.wrappers
            local_only = _catches_local_exceptions_alone(handler)
            request = reading.request_in(handler) or _catches_from_a_request(handler)
        addresses = ", ".join(address for node in call.interpolated() if (address := ", ".join(_addresses(node)))) if call.level in LOUD or call.level is None else ""
        placed.append(Placed(call, quoted, traceback, request, local_only, wrapper, addresses))
    return placed


def say(name: str, placed: list[Placed]) -> list[Finding]:
    """The findings of a module from what its log calls are; ``name`` is how a finding names the module."""
    said = []
    for item in placed:
        where = name + item.said()
        of_a_request = item.request is not None and not item.local_only
        if of_a_request and item.quoted:
            said.append(Finding(REQUEST, where, f"quotes the exception; {item.request}", item.call))
        if of_a_request and item.traceback:
            said.append(Finding(TRACEBACK, where, f"prints a traceback; {item.request}", item.call))
        if item.wrapper and (item.quoted or item.traceback):
            said.append(Finding(WRAPPER, where, f"{'quotes the exception' if item.quoted else 'prints a traceback'} in the handler that closes the entry point", item.call))
        if item.addresses:
            said.append(Finding(ADDRESS_LINE, where, f"names an address: {item.addresses}", item.call))
    return said


def failures(path: Path, source: Source | None = None) -> list[Finding]:
    """What the guard says about ``path``: a finding for every log call that quotes the exception of a request, prints a traceback
    where the run dies or where the ``try`` holds a request, or that names an address at WARNING, ERROR or CRITICAL."""
    return say(relative(path), place(path, source))


def local_quotes(path: Path, source: Source | None = None) -> list[Placed]:
    """The log calls in a handler that quote a local exception and stay as they are: the ``try`` holds no request, or the handler
    catches local exceptions alone. Not the wrappers of the entry points: those change whatever the ``try`` holds."""
    return [item for item in place(path, source) if item.quoted and not item.wrapper and (item.request is None or item.local_only)]


# What a test reads of the log, to pin the line it drives.


class Said(NamedTuple):
    """One record at WARNING, ERROR or CRITICAL: its level, its message, and whether it printed a traceback."""

    level: str
    message: str
    traceback: bool


def loud(caplog, logger: str | None = None) -> list[Said]:
    """The records at WARNING, ERROR or CRITICAL that the test captured, from the logger ``logger`` alone when it is named.
    The shared retry policy warns through ``watchtower.retry`` before every new attempt, so a test that drives a retried
    request names the logger of the module."""
    return [Said(record.levelname, record.getMessage(), record.exc_info is not None) for record in caplog.records if record.levelno >= logging.WARNING and (logger is None or record.name == logger)]


def http_error(address: str, status: int | None = None, kind: type[requests.RequestException] = requests.HTTPError) -> requests.RequestException:
    """A request error whose message repeats ``address``, as ``requests`` builds them, on a response that carries ``status``."""
    response = requests.Response()
    response.status_code = status
    response.url = address
    reason = f"{status} Server Error" if status is not None else "Name or service not known"
    return kind(f"{reason} for url: {address}", response=response)
