"""Name the tests that pytest never collects: a module under ``Tests/`` that holds them under another name, and a
module named like a test that lives outside ``Tests/``; and name a test that runs a coroutine with ``asyncio.run``.

pytest collects a file only when its name is ``test_*.py`` or ``*_test.py`` (``python_files`` in
``pyproject.toml``), so a helper that grows a ``def test_...`` stays green while nothing runs it. And it collects
under ``Tests/`` alone (``testpaths``), so a module named like a test anywhere else is never collected either,
whatever it holds. This is the hook ``check-test-names`` of ``.pre-commit-config.yaml`` (T-442, T-450). It replaced
``name-tests-test``, whose pattern looks for ``tests/`` in lower case and never matched a file of this tree.

Usage, from the root of the repository (pre-commit runs it there):
    uv run --no-project --offline python scripts/check_test_names.py

Three rules over the tracked files, each with its line:
- A ``.py`` file under ``Tests/`` whose name does not start with ``test_`` and that defines a test: one line per
  test, naming the file, the test and its line; a source that does not parse has its line too.
- A ``.py`` file outside ``Tests/`` whose name is ``test_*.py`` or ``*_test.py``: one line naming the file, unless
  ``ALLOWED_OUTSIDE`` holds it.
- A ``.py`` file under ``Tests/`` that calls ``asyncio.run(...)``: one line per call, unless ``ALLOWED_ASYNCIO_RUN``
  holds it; and an import that brings the function or the module in under another name, which hides the calls
  (T-481).

Exit status: 0 when no module offends, 1 when one does and when the files could not be listed or read.

Standard library only: the hook runs it without the environment of the project.
"""

import ast
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

TESTS = "Tests/"
#: The files that hold fixtures and imports: they never offend, whatever they define.
EXEMPT = frozenset({"conftest.py", "__init__.py"})
NEVER_RUN = "is never run: a module under Tests/ that holds tests must be named test_*.py"
OUTSIDE = "pytest never collects it: it lives outside Tests/"
#: The modules named like a test that live outside ``Tests/`` and stay: their path from the root of the repository,
#: as git prints it, and the reason. Empty since T-450 retired the three that were there. An entry that names a file
#: the tree no longer holds fails ``Tests/unit/test_check_test_names.py``.
ALLOWED_OUTSIDE: dict[str, str] = {}

#: The third rule (T-481). The browser specs of ``Tests/e2e`` keep Playwright's sync client started for the whole
#: session, and between its two sync calls the "running loop" marker of asyncio stays set in pytest's thread: a plain
#: ``asyncio.run()`` there passes when its file runs alone and fails, or breaks the client, in the whole suite.
RUNS_A_LOOP = "runs a coroutine in the thread of pytest: a test takes run_coroutine() from Tests/conftest (T-321)"
ANOTHER_NAME = f"brings asyncio.run under another name, and its calls escape this rule; {RUNS_A_LOOP}"
#: The calls of ``asyncio.run`` under ``Tests/`` that stay: the path of the file, as git prints it, and the start of
#: the line of the call (its text without the indentation), each with its reason. An entry spares one call. An entry
#: that names a call the tree no longer holds fails the hook and ``Tests/unit/test_check_test_names.py``.
ALLOWED_ASYNCIO_RUN: dict[tuple[str, str], str] = {
    ("Tests/unit/test_conftest.py", "asyncio.run(refused)"): (
        "the test of run_coroutine itself: it proves that a plain run is refused in a thread pytest marked as running a loop, and the call is inside a function started in another thread"
    ),
    ("Tests/etl/test_goldigging_deals_stamps.py", "etl.extract = lambda: asyncio.run(etl._extract_product_data("): (
        "the lambda calls asyncio.run by name when etl.extract runs, one line before monkeypatch.setattr redirects asyncio.run to run_coroutine"
    ),
    ("Tests/etl/test_goldigging_deals_stamps.py", "etl.extract = lambda: asyncio.run(_read_cards("): ("the same, one line before its own redirect of asyncio.run to run_coroutine"),
}


def named_like_a_test(name: str) -> bool:
    """Whether a base name is one pytest looks for: ``test_*.py`` or ``*_test.py``, the two patterns of ``python_files``."""
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def modules_under_tests(paths: Iterable[str]) -> list[str]:
    """Keep the Python files under ``Tests/``: the only ones the first rule reads.

    Args:
        paths: Paths relative to the root of the repository, as git prints them.

    Returns:
        The ones under ``Tests/`` whose name ends in ``.py``, in the order given.
    """
    return [path for path in paths if path.startswith(TESTS) and path.endswith(".py")]


def find_offenders(files: Iterable[tuple[str, str]]) -> list[str]:
    """Name the tests that lie in a module under ``Tests/`` that pytest would never collect.

    A module offends when its name does not start with ``test_`` and its body defines a function named ``test_*``
    (``def`` or ``async def``) or a class named ``Test*`` with a method named ``test_*``: the two rules of
    ``python_functions`` and ``python_classes``. ``conftest.py`` and ``__init__.py`` never offend.

    Args:
        files: Pairs of a path relative to the root of the repository and the text of the module.

    Returns:
        One line per test, in the order of ``files`` and of the lines of each module, and one for a source that
        does not parse.
    """
    lines: list[str] = []
    for path, source in files:
        name = path.rsplit("/", 1)[-1]
        if name in EXEMPT or name.startswith("test_"):
            continue
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as error:
            lines.append(f"{path}:{error.lineno or 1}: the file cannot be read as Python: {error.msg}")
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
                lines.append(f"{path}:{node.lineno}: {node.name} {NEVER_RUN}")
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                for method in node.body:
                    if isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef) and method.name.startswith("test_"):
                        lines.append(f"{path}:{method.lineno}: {node.name}.{method.name} {NEVER_RUN}")
    return lines


def find_outside_offenders(paths: Iterable[str], allowed: Mapping[str, str]) -> list[str]:
    """Name the modules outside ``Tests/`` whose name is one pytest looks for, minus the allowed ones.

    pytest collects under ``Tests/`` alone, so such a module is never run whatever it holds: its content is not
    read, the name is the whole defect.

    Args:
        paths: Paths relative to the root of the repository, as git prints them.
        allowed: The allowlist: the paths that stay, each with its reason.

    Returns:
        One line per module, in the order given.
    """
    return [f"{path}: {OUTSIDE}" for path in paths if not path.startswith(TESTS) and path not in allowed and named_like_a_test(path.rsplit("/", 1)[-1])]


def stale_allowances(tracked: Iterable[str], allowed: Mapping[str, str]) -> list[str]:
    """Name the entries of the allowlist whose file is not among the tracked paths.

    Such an entry spares nothing today, and it would spare the next module of that name for a reason that is gone.

    Args:
        tracked: The tracked paths, as git prints them.
        allowed: The allowlist: the paths that stay, each with its reason.

    Returns:
        The allowed paths that the tree no longer holds, in the order of ``allowed``.
    """
    present = set(tracked)
    return [path for path in allowed if path not in present]


def _names_of_asyncio_run(tree: ast.AST) -> list[tuple[int, bool]]:
    """Where the module calls ``asyncio.run``, and where it brings that function or the module in under another name.

    A call is read as a tree, never as text: the same words in a docstring, in a comment or in a string are no call.
    ``import asyncio`` and ``from asyncio import sleep`` are left alone: what follows them is read by the first kind.

    Returns:
        Pairs of a line and whether it is such an import, in the order of the lines.
    """
    found: list[tuple[int, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run" and isinstance(node.func.value, ast.Name) and node.func.value.id == "asyncio":
            found.append((node.lineno, False))
        elif (isinstance(node, ast.Import) and any(alias.name == "asyncio" and alias.asname for alias in node.names)) or (
            isinstance(node, ast.ImportFrom) and node.module == "asyncio" and any(alias.name == "run" for alias in node.names)
        ):
            found.append((node.lineno, True))
    return sorted(found)


def find_asyncio_run_offenders(files: Iterable[tuple[str, str]], allowed: Mapping[tuple[str, str], str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Name the calls of ``asyncio.run`` in the modules under ``Tests/`` that no entry of the allowlist spares.

    A test runs a coroutine through ``run_coroutine()`` (``Tests/conftest``, T-321). A call is matched to an entry by
    the path of its file and the start of its line, each entry to one call alone, in the order of ``allowed``. A
    module that does not parse gives nothing here: the first rule names it.

    Args:
        files: Pairs of a path relative to the root of the repository and the text of the module.
        allowed: The allowlist: ``(path, start of the line)`` and its reason.

    Returns:
        One line per call and per import that is not spared, in the order of ``files`` and of the lines of each
        module; and the entries of the allowlist that matched no call.
    """
    lines: list[str] = []
    spared: set[tuple[str, str]] = set()
    for path, source in files:
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError:
            continue
        rows = source.split("\n")
        for line, is_import in _names_of_asyncio_run(tree):
            start = rows[line - 1].strip() if line <= len(rows) else ""
            entry = next((key for key in allowed if key[0] == path and key not in spared and start.startswith(key[1])), None)
            if is_import:
                lines.append(f"{path}:{line}: {ANOTHER_NAME}")
            elif entry is None:
                lines.append(f"{path}:{line}: asyncio.run {RUNS_A_LOOP}")
            else:
                spared.add(entry)
    return lines, [key for key in allowed if key not in spared]


def main() -> int:
    """Run the three rules over the tracked files of the repository of the current directory.

    Returns:
        0 when no module offends, 1 when one does and when the files could not be listed or read.
    """
    try:
        listed = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True, encoding="utf-8", errors="surrogateescape").stdout
    except OSError as error:
        print(f"check_test_names: git ls-files could not run, so no module was checked: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"check_test_names: git ls-files failed with exit {error.returncode}, so no module was checked: {(error.stderr or '').strip()}", file=sys.stderr)
        return 1
    tracked = [path for path in listed.split("\0") if path]
    files: list[tuple[str, str]] = []
    for path in modules_under_tests(tracked):
        try:
            files.append((path, Path(path).read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeDecodeError) as error:
            print(f"check_test_names: {path} could not be read: {error}", file=sys.stderr)
            return 1
    not_spared, stale = find_asyncio_run_offenders(files, ALLOWED_ASYNCIO_RUN)
    stale_lines = [f"{path}: the allowlist names a call of asyncio.run the file no longer holds: {start}" for path, start in stale]
    lines = find_offenders(files) + not_spared + stale_lines + find_outside_offenders(tracked, ALLOWED_OUTSIDE)
    for line in lines:
        print(line)
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
