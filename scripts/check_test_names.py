"""Name the tests that pytest never collects: a module under ``Tests/`` that holds them under another name.

pytest collects a file only when its name is ``test_*.py`` or ``*_test.py`` (``python_files`` in
``pyproject.toml``), so a helper that grows a ``def test_...`` stays green while nothing runs it. This is the
hook ``check-test-names`` of ``.pre-commit-config.yaml`` (T-442). It replaced ``name-tests-test``, whose pattern
looks for ``tests/`` in lower case and never matched a file of this tree.

Usage, from the root of the repository (pre-commit runs it there):
    uv run --no-project --offline python scripts/check_test_names.py

The tracked ``.py`` files under ``Tests/`` are read and parsed. One line is written per test found in a module
whose name does not start with ``test_``, naming the file, the test and its line; a source that does not parse
has its line too.

Exit status: 0 when no module offends, 1 when one does and when the files could not be listed or read.

Standard library only: the hook runs it without the environment of the project.
"""

import ast
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

TESTS = "Tests/"
#: The files that hold fixtures and imports: they never offend, whatever they define.
EXEMPT = frozenset({"conftest.py", "__init__.py"})
NEVER_RUN = "is never run: a module under Tests/ that holds tests must be named test_*.py"


def modules_under_tests(paths: Iterable[str]) -> list[str]:
    """Keep the Python files under ``Tests/``: the only ones the hook reads.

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


def main() -> int:
    """Run the check over the tracked files under ``Tests/`` of the repository of the current directory.

    Returns:
        0 when no module offends, 1 when one does and when the files could not be listed or read.
    """
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--", "Tests"], capture_output=True, check=True, encoding="utf-8", errors="surrogateescape").stdout
    except OSError as error:
        print(f"check_test_names: git ls-files -- Tests could not run, so no module under Tests/ was checked: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"check_test_names: git ls-files -- Tests failed with exit {error.returncode}, so no module under Tests/ was checked: {(error.stderr or '').strip()}", file=sys.stderr)
        return 1
    files: list[tuple[str, str]] = []
    for path in modules_under_tests(path for path in listed.split("\0") if path):
        try:
            files.append((path, Path(path).read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeDecodeError) as error:
            print(f"check_test_names: {path} could not be read: {error}", file=sys.stderr)
            return 1
    lines = find_offenders(files)
    for line in lines:
        print(line)
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
