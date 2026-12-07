"""Name the tests that pytest never collects: a module under ``Tests/`` that holds them under another name, and a
module named like a test that lives outside ``Tests/``.

pytest collects a file only when its name is ``test_*.py`` or ``*_test.py`` (``python_files`` in
``pyproject.toml``), so a helper that grows a ``def test_...`` stays green while nothing runs it. And it collects
under ``Tests/`` alone (``testpaths``), so a module named like a test anywhere else is never collected either,
whatever it holds. This is the hook ``check-test-names`` of ``.pre-commit-config.yaml`` (T-442, T-450). It replaced
``name-tests-test``, whose pattern looks for ``tests/`` in lower case and never matched a file of this tree.

Usage, from the root of the repository (pre-commit runs it there):
    uv run --no-project --offline python scripts/check_test_names.py

Two rules over the tracked files, each with its line:
- A ``.py`` file under ``Tests/`` whose name does not start with ``test_`` and that defines a test: one line per
  test, naming the file, the test and its line; a source that does not parse has its line too.
- A ``.py`` file outside ``Tests/`` whose name is ``test_*.py`` or ``*_test.py``: one line naming the file, unless
  ``ALLOWED_OUTSIDE`` holds it.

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


def main() -> int:
    """Run the two rules over the tracked files of the repository of the current directory.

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
    lines = find_offenders(files) + find_outside_offenders(tracked, ALLOWED_OUTSIDE)
    for line in lines:
        print(line)
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
