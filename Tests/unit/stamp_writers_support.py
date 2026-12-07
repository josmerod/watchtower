"""What the guard of "a stamp Watchtower writes names its zone" reads from the source.

A stamp written into ``data/`` without its zone says the wall clock alone, and whoever reads it gives it a zone of their own:
the local time of the process (T-390, T-409). The tree is read, not run, for every module under ``src`` outside
``etl/news`` (which has its own guards) and the time helpers, which define the clocks.

Six kinds of line fail:

- ``LOCAL``: the clock of the machine. ``datetime.now()`` without a zone, ``datetime.utcnow()``, ``datetime.today()`` and
  ``datetime.fromtimestamp(x)`` without a zone read the hour of the process: another one in the container
  (``Europe/Madrid``) and in CI. A stamp of ours is UTC: ``utc_now()``. Left alone: a clock that names only a FILE
  (``papers_20261206_140000.json``: the name is compact, unique, and nothing reads it as an instant), one made aware
  on the line (``in_utc()``, ``.replace(tzinfo=…)``, ``.astimezone()``, ``.timestamp()``), and a DAY, which is the
  business day of its source and of its country, not an instant: ``date.today()``, or a clock read as one
  (``.date()``, ``.year``, ``.month``, ``.weekday()``, a ``strftime`` whose format has no time). A clock kept under a
  name is a day when the name is read after, and every read reads one (``now = datetime.now()``, then ``now.year``): the
  day is the one of the machine the source calls home, so the line stays as it is and is not turned into UTC.
- ``NAIVE``: a clock without its zone written as it is, directly or through a name the function filled first:
  ``utc_now().isoformat()``, ``str(utc_now())``, ``f"{utc_now()}"``, ``{"scraped_at": utc_now()}``, and the same of a
  ``datetime`` received as a parameter, whose clock is the caller's. A stamp goes through ``utc_stamp()`` or into a field
  typed ``Stamp``. A date alone written from the UTC clock (``utc_now().strftime("%Y-%m-%d")``) carries no zone to name.
- ``HANDED``: ``utc_now()`` given to a call, or set on an attribute, that is none of the helpers and not a field typed
  ``Stamp``. What it lands in is written later by someone else: that field has to say the zone, or the line is allowed
  with the reason why nothing of it reaches a file.
- ``NAKED_READ``: the epoch or the zone of a moment taken without naming its zone: ``datetime.fromisoformat(text).timestamp()``,
  ``moment.astimezone(…)``, and ``utc_now().timestamp()``, which is naive too. A moment without a zone is read in the zone
  of the machine. ``in_utc()`` names the zone first, and so does ``.replace(tzinfo=UTC)`` on the line; ``sortable_date()``
  and ``read_stamp()`` read a date whole.
- ``MIXED``: a date read with ``fromisoformat()`` or ``strptime()`` and a clock on the two sides of one comparison or
  subtraction. The two have to be of one kind, both without a zone or both with it, and the line does not say which: a file
  that names its zone next to one that does not makes it fail or count another hour. Read through ``read_stamp()`` (no
  zone, UTC) and compare with ``utc_now()``; or name the zone on both sides with ``in_utc()``. Not a finding: a clock that
  takes the zone of the date it is compared with (``datetime.now(expires.tzinfo)``).
- ``BUILT``: a ``datetime(...)`` built by hand with no ``tzinfo`` keyword, from starred pieces or from named ones
  (``datetime(*published_parsed[:6])``, ``datetime(year, month, day)``): the pieces are a wall clock, and the line does not say
  whose (T-426). An instant of ours names its zone in the call (``datetime(2026, 12, 6, tzinfo=UTC)``), and a starred argument
  excuses nothing. A day of a source, or a date that never reaches a file, stays as it is: allow the line with the reason why
  nothing of it is written into ``data/`` without its zone.

What a reader cannot see, it does not say: a module's own function that parses a date (``_parse(text) < utc_now()``), or a
stamp read from a dictionary and written on unchanged. ``Tests/unit/test_stamp_writers.py`` walks the tree with
:func:`failures`; :func:`read` reads a snippet, for the tests of this reader.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import NamedTuple

CHECKOUT = Path(__file__).resolve().parents[2]

# Not walked: `news` has its own guards (T-390, T-397), and the time helpers define the clocks the guard reads for.
NOT_WALKED = ("etl/news/", "utils/datetime_utils.py")

NAIVE = "utc_now"
LOCAL = {"now", "utcnow", "today", "fromtimestamp"}
HELPERS = {"utc_stamp", "naive_utc", "in_utc", "read_stamp", "sortable_date"}
READERS = {"fromisoformat", "strptime"}
ZONE_OR_EPOCH = {"timestamp", "astimezone"}
TEXT_OF = {"isoformat"}
TEXT_BY_CALL = {"str", "format"}
LOOKS = {"isinstance", "getattr", "hasattr", "callable", "type"}
# The methods through which a clock is still a clock, or the text of one: every other call makes something else of it.
STILL_A_CLOCK = {"replace", "strftime"}
# The parts of a clock that are a day alone, and the methods that return one.
PARTS_OF_A_DAY = {"year", "month", "day"}
DATES = {"date", "weekday", "isoweekday", "isocalendar", "toordinal"}
# What ``use`` says of a clock read as a day alone.
READ_A_DAY = {f".{part}" for part in PARTS_OF_A_DAY} | {f".{method}()" for method in DATES}
A_MOMENT = re.compile(r"%[HIMSfTv]")
FILE_NAME = re.compile(r"\.(json|csv|parquet|log|md|txt|xlsx|html|zip|bak|jsonl)\b")
JOIN = {"join", "joinpath"}
STAMP_ANNOTATION = re.compile(r"\bStamp\b")
DATETIME_ANNOTATION = re.compile(r"\bdatetime\b")
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
BLOCKS = (ast.Dict, ast.List, ast.Tuple, ast.Set, ast.Compare, ast.Subscript, ast.keyword, ast.JoinedStr, ast.FormattedValue, ast.Starred)
ASSIGNMENTS = (ast.Assign, ast.AnnAssign, ast.NamedExpr)
CLOCK_KINDS = ("naive", "aware", "local")
HELD = (("naive", "a clock without its zone"), ("local", "the clock of the machine"), ("read", "a date read"), ("parameter", "a datetime received as a parameter"))


class Finding(NamedTuple):
    kind: str
    line: int
    text: str
    why: str

    def said(self, relative: str) -> str:
        return f"{self.kind} {relative}:{self.line}: {self.text[:110]} — {self.why}"


def _skipped(relative: str) -> bool:
    return relative.startswith(NOT_WALKED[0]) or relative in NOT_WALKED[1:]


def walked(root: Path = CHECKOUT) -> list[Path]:
    """Every module under ``src`` but ``etl/news`` and the time helpers."""
    return sorted(path for path in (root / "src").rglob("*.py") if "__pycache__" not in path.parts and not _skipped(path.relative_to(root / "src").as_posix()))


def relative(path: Path, root: Path = CHECKOUT) -> str:
    return path.relative_to(root).as_posix()


def _chain(node: ast.AST) -> str:
    """``datetime.now`` for ``datetime.now()``, ``utc_now`` for ``utc_now()``; empty for anything that is no simple call."""
    if isinstance(node, ast.Attribute):
        return (_chain(node.value) + "." if isinstance(node.value, (ast.Attribute, ast.Name)) else ".") + node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _leaf(node: ast.AST) -> str:
    """The last name of a call: ``now`` for ``datetime.now()``."""
    return _chain(node).rsplit(".", 1)[-1] if isinstance(node, (ast.Attribute, ast.Name)) else ""


def _built_by_hand(node: ast.AST) -> bool:
    """A call of ``datetime(...)`` that names no zone: a date built by hand, starred pieces or named ones, with no ``tzinfo`` keyword
    (T-426)."""
    return isinstance(node, ast.Call) and _leaf(node.func) == "datetime" and not any(keyword.arg == "tzinfo" for keyword in node.keywords)


def _method_on(node: ast.AST | None, value: ast.AST) -> str:
    """The name of the method ``node`` calls: on ``value`` when it is the receiver, or the one ``value`` names; ``""`` when none."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (node.func is value or node.func.value is value):
        return _leaf(node.func)
    return ""


def _names_a_file(whole: ast.JoinedStr) -> bool:
    return any(isinstance(part, ast.Constant) and FILE_NAME.search(str(part.value)) for part in whole.values)


def _in_a_path(module: Module, node: ast.AST) -> bool:
    """Whether ``node`` is joined, or divided, into a path."""
    above = module.parents.get(node)
    return (isinstance(above, ast.BinOp) and isinstance(above.op, ast.Div)) or (isinstance(above, ast.Call) and _leaf(above.func) in JOIN)


def _a_moment(call: ast.Call) -> bool:
    """Whether a ``strftime`` writes a time and not a day alone; unknown formats are moments."""
    return not call.args or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str) or bool(A_MOMENT.search(call.args[0].value))


def _stamp_fields(tree: ast.AST) -> dict[str, int]:
    """The fields of one class typed ``Stamp``, with their line."""
    if not isinstance(tree, ast.ClassDef):
        return {}
    return {
        statement.target.id: statement.lineno
        for statement in tree.body
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and STAMP_ANNOTATION.search(ast.unparse(statement.annotation))
    }


class Module:
    """The tree of one module, the parent of every node, and the names its functions fill with a clock or with a date read."""

    def __init__(self, tree: ast.Module):
        self.tree = tree
        self.parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parents[child] = node
        self.defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        self._ordered: dict[object, tuple[ast.AST, ...]] = {}
        # (the scope, the name) -> [(the line of an assignment, what it holds: a kind, ``date``, or None)]
        self.filled: dict[object, dict[str, list[tuple[int, str | None]]]] = {}
        for scope in self.scopes():
            for node in self.ordered(scope):
                if not isinstance(node, ASSIGNMENTS) or node.value is None:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                self.filled.setdefault(scope, {})
                held = next(
                    (kind for inner in ast.walk(node.value) if (kind := self.clock(inner) or ("read" if self.read(inner) else None)) and not _names_zone(self, inner) and self.reaches(scope, inner, node.value)),
                    None,
                )
                if held in ("naive", "local") and _a_day(self, next(inner for inner in ast.walk(node.value) if self.clock(inner) == held)):
                    held = "date"
                if held == "aware":
                    held = None
                names = [inner for inner in ast.walk(node.value) if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)]
                if held is None and names and all(inner.id in self.typed(scope) for inner in names) and not any(isinstance(inner, ast.Call) for inner in ast.walk(node.value)):
                    held = "parameter"  # the parameter itself, or a sum of it: once a call has taken it, the call decides
                for target in targets:
                    if isinstance(target, ast.Name):
                        self.filled[scope].setdefault(target.id, []).append((node.lineno, held))

    def scopes(self) -> list[object]:
        return [self.tree] + [node for node in ast.walk(self.tree) if isinstance(node, SCOPES)]

    def typed(self, scope: object) -> tuple[str, ...]:
        """The parameters of a function typed ``datetime``: their clock is the caller's."""
        if not isinstance(scope, SCOPES):
            return ()
        arguments = scope.args
        return tuple(argument.arg for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs) if argument.annotation and DATETIME_ANNOTATION.search(ast.unparse(argument.annotation)))

    def scope_of(self, node: ast.AST) -> object:
        """The nearest function or lambda around ``node``, or the module."""
        current = node
        while current in self.parents:
            current = self.parents[current]
            if isinstance(current, SCOPES):
                return current
        return self.tree

    def ordered(self, scope: object) -> tuple[ast.AST, ...]:
        """The nodes that belong to a scope directly (not to a function nested in it), in the order of the source."""
        if scope not in self._ordered:
            self._ordered[scope] = tuple(sorted((node for node in ast.walk(scope) if hasattr(node, "lineno") and self.scope_of(node) is scope), key=lambda node: (node.lineno, node.col_offset)))
        return self._ordered[scope]

    def clock(self, node: ast.AST) -> str | None:
        """``"naive"``, ``"local"`` or ``"aware"`` for a call to a clock, and ``None`` for any other node."""
        if not isinstance(node, ast.Call):
            return None
        chain, leaf = _chain(node.func), _leaf(node.func)
        if leaf == NAIVE and not (isinstance(node.func, ast.Name) and node.func.id in self.defined):
            return "naive"  # the helper itself, or a method: a function of the module that carries the name is not a clock
        if leaf not in LOCAL or chain.endswith("utc_now"):
            return None
        if leaf == "today" and (chain.endswith("date.today") or isinstance(node.func, ast.Name)):
            return None  # a day, not an instant: the business day of a source is the one of its country
        if leaf == "fromtimestamp":
            return "local" if len(node.args) < 2 and not any(keyword.arg == "tz" for keyword in node.keywords) else "aware"
        if not node.args and not any(keyword.arg == "tz" for keyword in node.keywords):
            return "local"
        stripped = _method_on(self.parents.get(node), node) == "replace" and any(
            keyword.arg == "tzinfo" and isinstance(keyword.value, ast.Constant) and keyword.value.value is None for keyword in self.parents[node].keywords
        )
        return "naive" if stripped else "aware"  # ``datetime.now().replace(tzinfo=None)`` is the wall clock without its zone

    def read(self, node: ast.AST) -> bool:
        """A call that reads a date with ``fromisoformat()`` or ``strptime()``."""
        return isinstance(node, ast.Call) and _leaf(node.func) in READERS

    def holds(self, scope: object, name: ast.Name, kind: str) -> int:
        """The line where ``name`` was last filled with ``kind`` before its use; 0 when it was not."""
        line, held = max(((line, held) for line, held in self.filled.get(scope, {}).get(name.id, []) if line <= name.lineno), default=(0, None))
        return line if held == kind else 0

    def holds_a_moment(self, scope: object, expression: ast.AST) -> bool:
        """Whether an expression holds a moment: a clock, a date read, or a name filled with one."""
        for inner in ast.walk(expression):
            if isinstance(inner, ast.Call) and (self.clock(inner) or self.read(inner)):
                return True
            if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load) and any(self.holds(scope, inner, kind) for kind in ("naive", "aware", "local", "read")):
                return True
        return False

    def reaches(self, scope: object, clock: ast.AST, stop: ast.AST) -> bool:
        """Whether ``clock`` is what the expression ``stop`` holds: nothing made a number, a year, a text, a difference or a container of it."""
        if clock is stop:
            return True
        node, current = clock, self.parents.get(clock)
        while current is not None:
            if isinstance(current, ast.Attribute) and current.value is node:
                if _method_on(self.parents.get(current), current) not in STILL_A_CLOCK:
                    return False  # ``utc_now().year`` is not a clock
                node = self.parents[current]
                current = self.parents.get(node)
                if node is stop:
                    return True
                continue
            if isinstance(current, (*BLOCKS, ast.Call)):
                return False
            if isinstance(current, ast.BinOp) and isinstance(current.op, (ast.Add, ast.Sub)):
                other = current.right if current.left is node else current.left
                if self.holds_a_moment(scope, other):
                    return False  # the difference of two moments is a duration
            if current is stop:
                return True
            node, current = current, self.parents.get(current)
        return False


def _names_zone(module: Module, node: ast.AST) -> bool:
    """Whether the line gives the moment its zone before anything else is taken of it: ``.replace(tzinfo=UTC)`` on it, or a
    conditional that reads the zone and names it on both branches (``x.astimezone(UTC) if x.tzinfo else x.replace(tzinfo=UTC)``)."""
    far = node
    for _ in range(4):
        above = module.parents.get(far)
        if isinstance(above, ast.IfExp) and "tzinfo" in ast.unparse(above.test) and ("tzinfo=" in ast.unparse(above) or "astimezone(" in ast.unparse(above)):
            return True
        if (isinstance(above, ast.Attribute) and above.value is far) or (isinstance(above, ast.Call) and (above.func is far or (isinstance(above.func, ast.Attribute) and above.func.value is far))):
            far = above
            continue
        break
    current = module.parents.get(node)
    if isinstance(current, ast.Attribute) and current.value is node and _leaf(current) == "replace":
        call = module.parents.get(current)
        if isinstance(call, ast.Call) and call.func is current:
            zone = next((keyword.value for keyword in call.keywords if keyword.arg == "tzinfo"), None)
            return zone is not None and not (isinstance(zone, ast.Constant) and zone.value is None)
    return False


def _a_day(module: Module, node: ast.AST) -> bool:
    """Whether the clock is printed as a day alone (``strftime("%Y-%m-%d")``), through the methods that keep it a clock: no
    zone to name."""
    current = module.parents.get(node)
    while isinstance(current, ast.Attribute) and current.value is node:
        call = module.parents.get(current)
        if not isinstance(call, ast.Call) or call.func is not current or _leaf(current) not in STILL_A_CLOCK:
            return False
        if _leaf(current) == "strftime":
            return not _a_moment(call)
        node, current = call, module.parents.get(call)
    return False


def _read_as_a_day(module: Module, node: ast.AST) -> bool:
    """Whether a clock, or a name that holds one, is read as a day alone: ``.year``, ``.month``, ``.day``, ``.date()``,
    ``.weekday()``, or a ``strftime`` whose format has no time. ``.replace()`` on the way keeps it a clock."""
    current = module.parents.get(node)
    while isinstance(current, ast.Attribute) and current.value is node:
        call = module.parents.get(current)
        if not isinstance(call, ast.Call) or call.func is not current:
            return current.attr in PARTS_OF_A_DAY
        if _leaf(current) == "strftime":
            return not _a_moment(call)
        if _leaf(current) in DATES:
            return True
        if _leaf(current) not in STILL_A_CLOCK:
            return False
        node, current = call, module.parents.get(call)
    return False


def _bound_by_its_own_scope(module: Module, scope: object, read: ast.Name) -> bool:
    """Whether the function that holds ``read`` binds the name itself before the read: it is no read of the name filled in
    ``scope``."""
    own = module.scope_of(read)
    filled = any(line < read.lineno for line, _ in module.filled.get(own, {}).get(read.id, []))
    return own is not scope and (filled or any(isinstance(node, ast.arg) and node.arg == read.id for node in ast.walk(own.args)))


def _only_a_day_after(module: Module, scope: object, assignment: ast.AST) -> bool:
    """Whether the names that ``assignment`` fills are read after it, and every read is a day alone and nothing else. A name
    nobody reads in the module is not a day: who reads it elsewhere, the reader cannot see."""
    targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
    if not all(isinstance(target, ast.Name) for target in targets):
        return False
    reads = [
        read
        for target in targets
        for read in ast.walk(scope)
        if isinstance(read, ast.Name)
        and read.id == target.id
        and isinstance(read.ctx, ast.Load)
        and read.lineno > assignment.lineno
        and module.holds(scope, read, "local") == assignment.lineno
        and not _bound_by_its_own_scope(module, scope, read)
    ]
    return bool(reads) and all(_read_as_a_day(module, read) for read in reads)


def _in_the_name_of_a_file(module: Module, node: ast.AST) -> bool:
    """Whether a call is written straight into the name of a file: inside an f-string that names one, or joined, or divided
    into a path."""
    parent = module.parents.get(node)
    if isinstance(parent, ast.FormattedValue):
        whole = module.parents.get(parent)
        return isinstance(whole, ast.JoinedStr) and (_names_a_file(whole) or _in_a_path(module, whole))
    return _in_a_path(module, node)


class Source:
    """Every module walked, read once and parsed once.

    The text stays next to its tree, and a finding quotes it: a commit in another shell takes the unstaged changes out of
    the worktree while its hooks run and puts them back, and a module read in between gave the line of one text with the
    words of another (T-484).
    """

    def __init__(self, root: Path = CHECKOUT):
        self.root = root
        self.modules = walked(root)
        self.texts = {path: path.read_text(encoding="utf-8") for path in self.modules}
        self.stamped: set[tuple[str, str]] = set()  # (the class, the field) of every field typed ``Stamp``
        stamp_names: set[str] = set()
        trees = {path: ast.parse(text) for path, text in self.texts.items()}
        for tree in trees.values():
            for node in ast.walk(tree):
                for field in _stamp_fields(node):
                    self.stamped.add((getattr(node, "name", ""), field))
                    stamp_names.add(field)
        self.stamp_names = stamp_names  # a clock set on an attribute with one of these names lands in a field typed ``Stamp``
        self.trees: dict[Path, Module] = {path: Module(tree) for path, tree in trees.items()}

    def module(self, path: Path) -> Module:
        return self.trees[path]

    def findings(self, relative: str) -> list[Finding]:
        """The findings of a module, by line."""
        path = self.root / "src" / relative
        return _findings(self.module(path), self.texts[path].split("\n"), self.stamped, self.stamp_names)


def _findings(module: Module, lines: list[str], stamped: set[tuple[str, str]], stamp_names: set[str]) -> list[Finding]:
    found: dict[int, Finding] = {}

    def note(kind: str, node: ast.AST, why: str) -> None:
        line = getattr(node, "lineno", 0)
        if line:
            found.setdefault((line, kind), Finding(kind, line, lines[line - 1].strip() if line <= len(lines) else "", why))

    def holder(node: ast.AST):
        """The first parent that says what the value is for, the value it holds, whether that value is the text of the clock
        (``strftime``) or the clock after a ``replace()``, and whether it is the difference of two moments: past a sum,
        a subscript, a conditional."""
        scope = module.scope_of(node)
        current, text, difference = module.parents.get(node), False, False
        while True:
            if isinstance(current, ast.Attribute) and current.value is node:
                above = module.parents.get(current)
                method = _method_on(above, current)
                if method in STILL_A_CLOCK:
                    node, current, text = above, module.parents.get(above), text or method == "strftime"
                    continue
                if method:
                    return above, node, text, difference
                return current, node, text, difference
            if isinstance(current, (ast.BinOp, ast.UnaryOp, ast.FormattedValue, ast.BoolOp, ast.IfExp)) and not (isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div)):
                if isinstance(current, ast.BinOp) and isinstance(current.op, (ast.Add, ast.Sub)):
                    other = current.right if current.left is node else current.left
                    difference = difference or module.holds_a_moment(scope, other)
                node, current = current, module.parents.get(current)
                continue
            if isinstance(current, ast.keyword):
                return module.parents.get(current), current, text, difference
            return current, node, text, difference

    def use(node: ast.AST | None, value: ast.AST) -> tuple[str, str]:
        """What is done with ``value``, from its parent ``node``."""
        if _in_the_name_of_a_file(module, value) or (isinstance(node, ast.Call) and _in_the_name_of_a_file(module, node)):
            return "FILE", "the name of a file"
        if node is None:
            return "OTHER", "the module"
        if isinstance(node, ast.Attribute):
            return "OTHER", f".{node.attr}"
        if isinstance(node, ast.JoinedStr):
            if _names_a_file(node) or _in_a_path(module, node):
                return "FILE", "an f-string that names a file"
            if isinstance(value, ast.FormattedValue) and value.format_spec is not None and ast.unparse(value.format_spec) != "none":
                return "OTHER", "an f-string that shows the moment as text"
            return "WRITE", "an f-string"
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return "FILE", "a path"
        if isinstance(node, ast.Dict) and value in node.values:
            return "WRITE", "a value of a dict"
        if isinstance(node, ASSIGNMENTS) and node.value is value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Subscript) for target in targets):
                return "WRITE", "an item of a dict"
            return "NAME", "a name"
        if not isinstance(node, ast.Call) or node.func is value:
            return "OTHER", type(node).__name__
        if _leaf(node.func) in JOIN:
            return "FILE", "a path"
        method = _method_on(node, value)
        if method:
            if method in TEXT_OF:
                return "WRITE", f".{method}()"
            if method == "strftime":
                return "TEXT", f".{method}()"
            if method in ZONE_OR_EPOCH:
                return "EPOCH", f".{method}()"
            return "OTHER", f".{method}()"
        keyword = value if isinstance(value, ast.keyword) else next((item for item in node.keywords if item.value is value), None)
        name = _leaf(node.func)
        if name in LOOKS:
            return "OTHER", f"{name}()"
        if name.lstrip("_") in HELPERS:
            return "HELPER", f"{name}()"
        if name in TEXT_BY_CALL:
            return "WRITE", f"{name}()"
        if keyword is not None and (name, keyword.arg) in stamped:
            return "STAMPED", f"{name}({keyword.arg}=…)"
        return "HANDED", f"{name}({keyword.arg}=…)" if keyword is not None and keyword.arg else f"{name}(…)"

    def written(kind: str, node: ast.AST, what: str) -> None:
        """A clock, the text of one, a date read or a ``datetime`` received as a parameter, on its way to a file, an epoch or another holder."""
        if _names_zone(module, node) or (kind in ("naive", "local") and _a_day(module, node)):
            return  # the zone is named on the line, or the clock prints a day alone
        top, value, text, difference = holder(node)
        if difference:
            return  # the difference of two moments is a duration: the zone cancels
        verdict, why = use(top, value)
        if verdict in ("HELPER", "STAMPED", "FILE") or (verdict == "NAME" and text):
            return  # a helper, a field typed ``Stamp``, the name of a file; the text of a clock under a name is judged where the name is used
        if verdict == "EPOCH":
            if kind != "local":  # the epoch of the clock of the machine is right: it is read in the zone it was taken in
                note("NAKED_READ", node, f"{what} takes {why}: the zone of the machine")
            return
        if verdict == "OTHER" and why in READ_A_DAY:
            return  # the year, the month, the day of a clock: a day alone names no zone
        if kind == "local":
            if verdict == "NAME" and _only_a_day_after(module, module.scope_of(node), top):
                return  # the name is read as a day, and as nothing else
            note("LOCAL", node, f"{what} is the clock of the machine: it names no zone")
            return
        if kind == "read" or (verdict == "TEXT" and kind == "naive" and not _a_moment(top)):
            return  # a day alone, from the UTC clock: there is no zone to name
        if verdict in ("WRITE", "TEXT"):
            note("NAIVE", node, f"{what} written through {why}: no zone is named")
        elif verdict == "HANDED" and kind != "parameter":
            note("HANDED", node, f"{what} handed to {why}: what it lands in has to say the zone")
        elif verdict == "NAME":
            target = top.target if isinstance(top, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) else top.targets[0]
            if isinstance(target, ast.Attribute) and target.attr not in stamp_names:
                note("HANDED", node, f"{what} set on the attribute {target.attr}: the field has to say the zone")

    for scope in module.scopes():
        for node in module.ordered(scope):
            if isinstance(node, ast.Call) and _built_by_hand(node):
                note("BUILT", node, "a datetime built by hand, and the call names no zone")
            if isinstance(node, ast.Call):
                kind = module.clock(node)
                if kind == "naive" and isinstance(module.parents.get(node), ast.keyword) and module.parents[node].arg == "default_factory":
                    continue  # the default of a field typed ``Stamp``: the clock of the models
                if kind in ("naive", "local"):
                    written(kind, node, f"{_chain(node.func)}()")
                elif module.read(node):
                    written("read", node, f"a date read with {_leaf(node.func)}()")
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                for held, what in HELD:
                    filled = module.holds(scope, node, held)
                    if filled and node.lineno > filled:
                        written(held, node, f"{node.id} (line {filled}: {what})")
                if node.id in module.typed(scope) and not any(line <= node.lineno for line, _ in module.filled.get(scope, {}).get(node.id, [])):
                    written("parameter", node, f"{node.id} (a parameter typed datetime)")  # until the function fills the name with something else

    # A date read and a clock on the two sides of one comparison or subtraction.
    for node in ast.walk(module.tree):
        if not isinstance(node, (ast.Compare, ast.BinOp)):
            continue
        scope = module.scope_of(node)
        sides = [node.left] + (list(node.comparators) if isinstance(node, ast.Compare) else [node.right])

        def held_kind(inner: ast.AST, scope: object = scope) -> str | None:
            return next((held for held in ("read", *CLOCK_KINDS) if module.holds(scope, inner, held) and inner.lineno > module.holds(scope, inner, held)), None)

        read_names = {inner.id for side in sides for inner in ast.walk(side) if isinstance(inner, ast.Name) and held_kind(inner) == "read"}
        kinds: set[str] = set()
        for side in sides:
            for inner in ast.walk(side):
                if isinstance(inner, ast.Call):
                    kind = module.clock(inner)
                    if kind:
                        zone = inner.args[:1] + [keyword.value for keyword in inner.keywords if keyword.arg == "tz"]
                        if any(named.id in read_names for argument in zone for named in ast.walk(argument) if isinstance(named, ast.Name)):
                            continue  # the clock takes the zone of the date it is compared with
                        kinds.add(kind)
                    elif module.read(inner) and not (isinstance(module.parents.get(inner), ast.Call) and _leaf(module.parents[inner].func) in HELPERS):
                        kinds.add("read")
                elif isinstance(inner, ast.Name) and held_kind(inner):
                    kinds.add(held_kind(inner))
        if "read" in kinds and kinds & set(CLOCK_KINDS):
            note("MIXED", node, "a date read and a clock on the two sides of one operation")
    return [found[key] for key in sorted(found)]


def read(text: str, stamped: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(), stamp_names: set[str] | frozenset[str] = frozenset()) -> list[Finding]:
    """The findings of a snippet, for the tests of this reader: no field is typed ``Stamp`` unless the test says so."""
    return _findings(Module(ast.parse(text)), text.split("\n"), set(stamped), set(stamp_names))
