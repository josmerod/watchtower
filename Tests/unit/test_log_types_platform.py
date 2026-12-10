"""A log line of the platform names the type of a request error, never its message, and never an address; and the API hands the client no message of an error (T-474, T-479).

The guardians of T-410 read ``src/etl`` package by package, the dashboard and the repositories. Nothing read ``src/api``, ``src/watchers``,
``src/services``, ``src/utils``, ``src/data_quality``, ``src/intelligence`` and ``src/miners``: the Microsoft skills watcher wrote the
exception of the browser as it was in its log lines and in its result, and in the other modules of the seven folders many lines at
WARNING or above quoted one.

This guard reads the source, as ``Tests/unit/test_etl_log_types.py`` does, and on the walker it is built on
(``Tests/etl/etl_log_types_support.py``): the syntax tree of every module under the seven folders is read, each log call is placed in
its handler, and the ``try`` of the handler is read for a request, straight in its body or followed through a helper into the module
it comes from. Five kinds of line fail, with their line:

- ``REQUEST``: in a handler whose ``try`` holds a request, or that catches an error whose message carries the address
  (``SourceError``, the ``ETLError`` of the base class), the call quotes the exception.
- ``TRACEBACK``: there, the call prints a traceback (``exc_info``, or the ``exception`` level).
- ``WRAPPER``: in the catch-all handler that closes an entry point (``main()``, ``run()``, the ``__main__`` block), the call quotes the
  exception or prints a traceback. The run dies there: the interpreter prints the traceback.
- ``ADDRESS``: at WARNING, ERROR or CRITICAL, the call interpolates a name that is an address (``url``, ``skill_url``, ``item.url``).
- ``CLIENT``: in ``src/api``, what a handler hands to the browser built from the exception as it is: the ``detail`` of the
  ``HTTPException`` it raises, or what it returns, the body of a response. There the message leaves the process, whatever the ``try``
  holds: it is read in every handler that names its exception.

What is left as it is stays on ``ALLOWED``, by module, by the function that holds the line and by the start of its message, with its
reason: a line the walker fails and that stays for a said reason. A line that no longer fails, or that moved or changed its message,
fails the second test: the list cannot rot. A log call that quotes a local exception in a handler whose ``try`` holds no request is no
finding here, as in the other guardians: ``local_quotes`` of the walker lists those.

The modules nothing runs and nothing imports are retired, not repaired: they are on ``DEAD``, and what the walker fails in one stays
on ``ALLOWED`` as dead. A test holds that each is still dead.

What the walker does not see: a request made through an object a library made (``self.client.chat.completions.create`` of the OpenAI
SDK, ``gfile.Upload()`` of PyDrive2). Those lines are held by the tests of their modules, and not by this guard.
"""

import ast
import os
from pathlib import Path

import pytest

from Tests.etl import etl_log_types_support as s

CHECKOUT = Path(__file__).resolve().parents[2]
SRC = CHECKOUT / "src"
# The seven folders no other guardian reads. ``src/etl`` has its own, package by package; the dashboard and the repositories theirs.
FOLDERS = ("api", "data_quality", "intelligence", "miners", "services", "utils", "watchers")
# Every other folder of ``src``: nothing under them is read here.
OTHERS = {"etl", "web", "repositories", "models", "exceptions", "config", "alerts", "launcher", "constants"}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

CLIENT = "CLIENT"
DETAIL = "detail"  # the keyword of HTTPException FastAPI turns into the body of the answer
RETURNED = "return"  # what the handler returns: the body of the response
DEAD_REASON = "dead: candidate for retirement"

# The modules of the seven folders that nothing runs and nothing imports outside the tests (T-479). A dead module is retired, not
# repaired: its lines stay as they are, and each one the walker fails is on ALLOWED below as dead. ``test_a_dead_module_is_still_dead``
# holds that nothing of the checkout names one outside the tests and the documents: the day something does, the module is alive and its
# lines are repaired.
#
# ``watchers/courses_watcher.py`` was on the list of the dead of T-479 and is not one of them: the cycle runs it (``ETL_SCRIPTS`` of
# ``run_all_etl_orchestrator.py``), and the digest of the week and its tab read what it writes. ``watchers/update_ms_skills.py`` was
# the third of the list and is retired (PR of wave N8): it edited a list of known skills the watcher no longer has, and nothing named it.
DEAD: dict[str, str] = {
    "miners/crypto_sentiment_miner.py": "out of the cycle since PR #107 and nothing imports it; CODEBASE_SUMMARY.md:34 names it, and Tests/etl/test_run_all_etl_orchestrator.py holds that it is not in ETL_SCRIPTS",
    # ``intelligence/ai_engines.py`` was the second of the list and is alive since the ArXiv Research tab plugged
    # ``AITrendDetector`` in (its lines are repaired and read like any other module's now).
}

# Why a line of the public API that hands the exception to the client stays: the handler quotes a local error alone.
PUBLIC_LOCAL = "reads local files alone, makes no request and builds no model out of a record: what it raises is local (the decoder, the reader of JSON, the type of a payload, a record that is not an object) (T-479; Tests/api/test_public_log_types.py pins it)"

# What stays, by module, by the function that holds the line and by the start of its message, with the reason. A line that no longer
# fails, or that moved or changed its message, fails the second test: the list cannot rot.
ALLOWED: dict[tuple[str, str, str], str] = {
    ("miners/crypto_sentiment_miner.py", "mine_reddit_sentiment", "f'Error fetching Reddit data for r/{subreddit}: {e}'"): f"{DEAD_REASON}: {DEAD['miners/crypto_sentiment_miner.py']}",
    ("miners/crypto_sentiment_miner.py", "main", "f'Error in cryptocurrency sentiment mining: {e}'"): f"{DEAD_REASON}: {DEAD['miners/crypto_sentiment_miner.py']}",
    # ``/benchmarks`` reads local files alone and builds no model: the reader answers an empty list when a file cannot be read, and
    # the one error its handler can meet is a record that is not an object, a ``TypeError`` whose message is a type name. The nine
    # routes next to it build ``UnifiedItem`` records out of the files and say ``error_text`` (T-479).
    ("api/routers.py", "get_benchmarks", "str(e)"): "reads local files alone and builds no model: the only error left is a TypeError of a record that is not an object, whose message is a type name (T-479; Tests/api/test_routers_log_types.py pins it)",
    # The public API reads files under data/ alone and makes no request, and no handler of it builds a model out of what a record
    # holds (the one model it builds, of the markets, takes fields the code typed itself). What its handlers raise is local: the
    # decoder, the reader of JSON, the type of a payload, a record that is not an object. Asked over doubles that held a made-up
    # address with its key in seventeen shapes, none raised an error that quoted it (T-479). The five lines of the log next to
    # these are local quotes, no finding.
    ("api/public.py", "get_markets", "str(e)"): PUBLIC_LOCAL,
    ("api/public.py", "get_freshness", "str(e)"): PUBLIC_LOCAL,
    ("api/public.py", "get_digest", "str(e)"): PUBLIC_LOCAL,
    ("api/public.py", "get_security_kev", "str(e)"): PUBLIC_LOCAL,
    ("api/public.py", "get_valencia_events", "str(e)"): PUBLIC_LOCAL,
    # The search reads the index, and the index (``src/services/content_search.py``) makes no request: it skips a file it cannot
    # read with a WARNING of its own and turns every field of a record into a string, so the model of an item cannot fail. What the
    # handler can raise is local (T-479).
    ("api/search.py", "global_search", "str(e)"): "reads the index, which makes no request, skips what it cannot read and turns every field of a record into a string: the model of an item cannot fail, and what the handler raises is local (T-479; Tests/api/test_search_log_types.py pins it)",
    # The handler catches the error of the limiter of the module alone, ``GitHubQuotaExhausted``, built from two numbers: a local
    # error, at DEBUG, in a ``try`` that holds a request. The three lines of the errors next to it say ``error_text`` (T-479).
    ("utils/github_utils.py", "get_github_repo_info", "f'Skipped GitHub repo {owner}/{repo}: {e}'"): "catches GitHubQuotaExhausted alone, the error of the limiter of the module, built from two numbers: a local error, at DEBUG (T-479; Tests/unit/test_github_utils_log_types.py pins it)",
}

SOURCE = s.Source()


def _walked() -> list[Path]:
    """Every module under the seven folders."""
    return sorted(path for folder in FOLDERS for path in (SRC / folder).rglob("*.py") if "__pycache__" not in path.parts)


def _relative(path: Path) -> str:
    """How a finding names a module of the checkout: its path under ``src``."""
    return path.relative_to(SRC).as_posix()


# --- The fifth kind: what a handler of the API hands to the client ---


def _own_nodes(scope: ast.AST, stop: type):
    """Every node of the body of ``scope`` (a module, a function or a handler); what a nested ``stop`` holds is read on its own."""
    pending = list(scope.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, stop):
            pending.extend(ast.iter_child_nodes(node))


def _called_by(node: ast.AST) -> str:
    """The name ``node`` calls, when it is a name or an attribute: ``HTTPException``, ``fastapi.HTTPException``."""
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _assigned(node: ast.AST) -> tuple[ast.AST | None, frozenset[str]]:
    """The value a statement fills names from, and those names."""
    if isinstance(node, ast.Assign):
        return node.value, frozenset(target.id for target in node.targets if isinstance(target, ast.Name))
    if isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
        return node.value, frozenset({node.target.id}) if isinstance(node.target, ast.Name) else frozenset()
    return None, frozenset()


def _names_filled_from(handler: ast.ExceptHandler) -> frozenset[str]:
    """The exception of ``handler`` and every name its body filled from its text: ``message = str(e)``."""
    names: set[str] = {handler.name} if handler.name else set()
    changed = True
    while changed:
        changed = False
        for node in _own_nodes(handler, FUNCTIONS):
            value, targets = _assigned(node)
            if value is None or targets <= names or not s.quotes(value, frozenset(names)):
                continue
            names |= targets
            changed = True
    return frozenset(names)


def _raised_as_detail(tree: ast.AST) -> frozenset[str]:
    """``HTTPException`` and every class of the module built on one: what a route raises to answer with a ``detail``."""
    names = {"HTTPException"}
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name not in names and any(_called_by(base) in names for base in node.bases):
                names.add(node.name)
                changed = True
    return frozenset(names)


def _handed(node: ast.AST, raised: frozenset[str]) -> tuple[ast.AST, str] | None:
    """What ``node`` hands to the client: the ``detail`` of an exception it raises, or what it returns. None when it hands nothing."""
    if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and _called_by(node.exc.func) in raised:
        detail = next((keyword.value for keyword in node.exc.keywords if keyword.arg == DETAIL), node.exc.args[1] if len(node.exc.args) > 1 else None)
        return (detail, DETAIL) if detail is not None else None
    if isinstance(node, ast.Return) and node.value is not None:
        return node.value, RETURNED
    return None


def _carried(value: ast.AST) -> list[ast.AST]:
    """Where ``value``, a returned one, may quote the exception: what a response it builds is given with, else the value itself."""
    if isinstance(value, ast.Call) and _called_by(value.func).endswith("Response"):
        return [*value.args, *(keyword.value for keyword in value.keywords)]
    return [value]


def client_lines(tree: ast.AST) -> list[s.LogCall]:
    """The lines of a module of the API that hand the exception of a handler to the client as it is.

    In the module and in every function of it: a ``raise X(..., detail=...)`` and a ``return`` that quote the exception of a handler that
    holds them or that closed before them, straight or through a name the handler filled from its text first; of a response the
    handler returns (``JSONResponse(content=...)``), what it is given with. A handler that does not name its exception has nothing
    to quote.
    """
    raised = _raised_as_detail(tree)
    found: list[s.LogCall] = []
    for scope in (tree, *(node for node in ast.walk(tree) if isinstance(node, FUNCTIONS))):
        own = list(_own_nodes(scope, FUNCTIONS))
        filled = [(handler, _names_filled_from(handler)) for handler in own if isinstance(handler, ast.ExceptHandler) and handler.name]
        if not filled:
            continue
        holder = scope.name if isinstance(scope, FUNCTIONS) else None
        for node in own:
            handed = _handed(node, raised)
            if handed is None:
                continue
            value, how = handed
            names = frozenset().union(*(filled_names for handler, filled_names in filled if handler.lineno <= node.lineno))
            if names and any(s.quotes(carried, names) for carried in _carried(value)):
                found.append(s.LogCall(node.lineno, node.end_lineno, how, None, holder, value, (), ()))
    return sorted(found, key=lambda call: call.line)


def failures(path: Path, source: s.Source | None = None) -> list[s.Finding]:
    """What the guard says about ``path``: the four kinds of the walker, and the fifth under ``src/api``."""
    source = source or SOURCE
    name = path.relative_to(source.root / "src").as_posix()
    said = s.say(name, s.place(path, source))
    if name.startswith("api/"):
        said += [s.Finding(CLIENT, f"{name}:{call.line}: {call.text()}", f"hands the exception to the client as it is ({call.method})", call) for call in client_lines(source.module_at(path).tree)]
    return said


# --- The real tree ---


def _line_of(finding: s.Finding) -> str:
    """A finding as one line: its kind, its line, and what makes it one."""
    return f"{finding.kind} {finding.where}: {finding.evidence}"


def _said(path: Path, source: s.Source | None = None) -> list[s.Finding]:
    """The findings of the module, less the ones allowed. An entry allows a line in its own module alone."""
    allowed = {key[1:] for key in ALLOWED if key[0] == _relative(path)}
    return [finding for finding in failures(path, source) if finding.call.key() not in allowed]


@pytest.mark.parametrize("path", _walked(), ids=_relative)
def test_no_error_line_of_the_platform_quotes_a_request_error_or_names_an_address(path: Path) -> None:
    """A log call that quotes the exception of a request, prints a traceback where a request failed or the run dies, or names an
    address at WARNING, ERROR or CRITICAL; and in the API, a line that hands the exception to the client as it is.
    The type of the error, and the HTTP status when there is one: ``{error_text(e)}``."""
    said = _said(path)
    assert not said, "\n".join(_line_of(finding) for finding in said)


@pytest.mark.parametrize("key", sorted(ALLOWED), ids=" ".join)
def test_an_allowed_line_is_still_there_and_allowed_for_a_said_reason(key: tuple[str, str, str]) -> None:
    """Each entry of ALLOWED names a finding that is there: one that no longer fails, or that moved or changed its message, is an
    entry to remove. And the reason is said."""
    findings = [finding for finding in failures(SRC / key[0]) if finding.call.key() == (key[1], key[2])]

    assert findings, f"{key}: nothing to allow; remove the entry"
    assert len(ALLOWED[key]) > 20, f"{key}: say why it stays"


def test_the_seven_folders_alone_are_walked() -> None:
    """``src/etl`` has its guardians, package by package; the dashboard and the repositories theirs. Nothing under the other folders
    of ``src`` is read here, and every module of the seven folders is, ``__init__.py`` included."""
    walked = [(path.relative_to(SRC).parts[0], path.relative_to(SRC).as_posix()) for path in _walked()]

    assert sorted({folder for folder, _ in walked}) == sorted(FOLDERS)
    assert not {folder for folder, _ in walked} & OTHERS
    assert len(walked) == sum(1 for folder in FOLDERS for path in (SRC / folder).rglob("*.py") if "__pycache__" not in path.parts)
    assert ("api", "api/routers.py") in walked and ("watchers", "watchers/ms_skills_watcher.py") in walked and ("miners", "miners/__init__.py") in walked


# --- The dead modules ---

# What can run or import a module of this checkout. The documents and the tests name the dead modules and say so on DEAD.
CODED = (".py", ".sh", ".yml", ".yaml", ".toml")
NOT_CODE = {"Tests", "docs", ".git", "data", "logs", ".venv", "node_modules", "__pycache__"}


def _mentions(module: str) -> list[str]:
    """The lines of the checkout that can run or import something and name the stem of ``module``, outside the tests, the documents
    and the module itself."""
    stem = Path(module).stem
    found = []
    for folder, subfolders, files in os.walk(CHECKOUT):
        subfolders[:] = sorted(name for name in subfolders if name not in NOT_CODE)
        for name in files:
            path = Path(folder) / name
            if (path.suffix not in CODED and name != "Dockerfile") or path == SRC / module:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            found += [f"{path.relative_to(CHECKOUT).as_posix()}:{number}" for number, line in enumerate(text.splitlines(), 1) if stem in line]
    return sorted(found)


@pytest.mark.parametrize("module", sorted(DEAD), ids=lambda module: module)
def test_a_dead_module_is_still_dead(module: str) -> None:
    """Nothing lists or names a dead module outside the tests and the documents. The day something does, it is alive: take it out of
    DEAD, repair its lines as any other module's, and remove its entries from ALLOWED."""
    assert f"src/{module}" not in (CHECKOUT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8"), f"{module} is in ETL_SCRIPTS: it is alive"
    assert _mentions(module) == [], f"{module} is named outside the tests and the documents: it is alive"


def test_the_reader_names_a_module_that_is_alive() -> None:
    """``courses_watcher`` was on the list of the dead and the cycle runs it: the reader names the line that lists it, and the test
    above would fail on it. A reader that finds nothing anywhere holds nothing dead."""
    mentioned = _mentions("watchers/courses_watcher.py")

    assert "run_all_etl_orchestrator.py:103" in mentioned
    assert not any(line.startswith(("Tests/", "docs/")) for line in mentioned)


def test_every_line_of_a_dead_module_that_fails_is_allowed_as_dead() -> None:
    """A dead module is repaired the day it is alive, and not before: what the walker fails in one stays, said as dead, and nothing
    else is said dead."""
    dead_entries = {key for key in ALLOWED if key[0] in DEAD}

    assert all(ALLOWED[key].startswith(DEAD_REASON) for key in dead_entries)
    assert all(key[0] in DEAD for key, reason in ALLOWED.items() if reason.startswith(DEAD_REASON))
    for module in DEAD:
        failing = {finding.call.key() for finding in failures(SRC / module)}
        assert failing == {key[1:] for key in dead_entries if key[0] == module}, f"{module}: {sorted(failing)}"


# --- The fifth kind, on a sample module. The names ``error_text`` and ``error_frames`` are those of src/exceptions/base.py ---

SAMPLE = '''
import logging

from fastapi import HTTPException
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


def reads_a_file(path):
    try:
        return _read_json_file(path)
    except (OSError, ValueError) as e:
        logger.error(f"Error fetching markets: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


def through_a_name(path):
    try:
        return _read_json_file(path)
    except OSError as error:
        message = f"unreadable: {error}"
        return JSONResponse(status_code=500, content={"error": message}, headers={"Cache-Control": "no-store"})


def filled_in_the_handler_and_returned_after(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        body = {"error": str(e)}
    return body


def by_position(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        raise HTTPException(500, f"failed: {e}")


def through_a_subclass(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        raise Refused(500, f"failed: {e}")


def says_what_may_be_said(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        logger.error(f"Error fetching markets: {error_text(e)}")
        raise HTTPException(status_code=500, detail=error_text(e)) from e


def a_response_saying_the_frames(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        return JSONResponse(status_code=500, content={"error": error_frames(e)})


def a_response_saying_what_may_be_said(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        return PlainTextResponse(error_text(e), status_code=500)


def without_a_name(path):
    try:
        return _read_json_file(path)
    except OSError:
        return JSONResponse(status_code=500, content={"error": "unreadable"})


def raises_something_else(path):
    try:
        return _read_json_file(path)
    except OSError as e:
        logger.error("the file could not be read (%s)", type(e).__name__)
        raise RuntimeError("unreadable") from e


class Refused(HTTPException):
    pass
'''

# (the function, what it hands as the source has it, how), by line.
EXPECTED = [
    ("reads_a_file", "str(e)", DETAIL, "detail=str(e)"),
    ("through_a_name", "JSONResponse(status_code=500, content={'error': message}, headers={'Cache-Control': 'no-store'})", RETURNED, "return JSONResponse("),
    ("filled_in_the_handler_and_returned_after", "body", RETURNED, "return body"),
    ("by_position", "f'failed: {e}'", DETAIL, "raise HTTPException(500,"),
    ("through_a_subclass", "f'failed: {e}'", DETAIL, "raise Refused(500,"),
]


def _line(fragment: str) -> int:
    """The line of SAMPLE where ``fragment`` stands."""
    return next(number for number, text in enumerate(SAMPLE.split("\n"), 1) if fragment in text)


def test_a_detail_and_a_body_built_from_the_exception_fail_and_what_error_text_says_passes() -> None:
    """``detail=str(e)``, a body built through a name, one filled in the handler and returned after it, a ``detail`` by position and
    one through a subclass: five lines. Through ``error_text`` and ``error_frames``, a handler that names no exception and a raise of
    another error: none."""
    said = client_lines(ast.parse(SAMPLE))

    assert [(call.holder, call.method) for call in said] == [(holder, how) for holder, _, how, _ in EXPECTED]
    assert [call.line for call in said] == [_line(fragment) for _, _, _, fragment in EXPECTED]
    assert [call.last_line for call in said] == [call.line for call in said]
    assert [call.text() for call in said] == [text for _, text, _, _ in EXPECTED]
    assert [call.key() for call in said][:2] == [("reads_a_file", "str(e)"), ("through_a_name", "JSONResponse(status_code=500, content={'error': message}, he")]


def test_the_fifth_kind_reads_src_api_alone(tmp_path: Path) -> None:
    """The same lines under ``src/api`` fail as ``CLIENT``; under ``src/services`` they give no finding: there nothing is handed to
    a browser."""
    source = s.Source(tmp_path / "tree")
    written = {}
    for relative in ("api/sample.py", "services/sample.py"):
        (source.root / "src" / relative).parent.mkdir(parents=True, exist_ok=True)
        (source.root / "src" / relative).write_text(SAMPLE, encoding="utf-8")
        written[relative] = source.root / "src" / relative

    in_api = [finding for finding in failures(written["api/sample.py"], source) if finding.kind == CLIENT]
    elsewhere = [finding for finding in failures(written["services/sample.py"], source) if finding.kind == CLIENT]

    assert len(in_api) == len(EXPECTED) and elsewhere == []
    assert _line_of(in_api[0]) == f"CLIENT api/sample.py:{_line('detail=str(e)')}: str(e): hands the exception to the client as it is (detail)"
