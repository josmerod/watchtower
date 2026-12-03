"""The test run of the pre-push hook: the whole suite, in two sequential processes.

``pytest-check`` ran ``uv run pytest`` in one process, which peaks at 6.9-7.8 GB: the part without browsers keeps
about 5 GB, and the browsers of ``Tests/e2e`` and ``Tests/web`` come on top of it. On a laptop that already runs a
VM or a browser, that peak pages the disk for minutes, and a push that pages can outlive its SSH session (T-343).
Here the two halves run one after the other: the same tests, each half in pytest's own order, one exit code.

The halves are read from ``Tests/`` at run time, so a new directory joins the half without browsers by itself,
where a hand-written list would leave it out. A test file is named the way ``python_files`` says in
``pyproject.toml``: ``test_*.py`` or ``*_test.py``.

Usage (the hook's entry; pre-commit appends the pytest arguments):
    uv run python scripts/pre_push_tests.py --tb=short -q

Exit status: 0 when both halves passed; otherwise the exit code of the first half that did not, or 2 when pytest
could not start.
"""

import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "Tests"

#: The directories whose tests start a browser; they are the second half and run alone.
BROWSER_DIRS = ("e2e", "web")

HALVES = 2


def _is_test_file(path: Path) -> bool:
    return path.is_file() and path.name.endswith(".py") and (path.name.startswith("test_") or path.name.endswith("_test.py"))


def halves(tests: Path = TESTS) -> list[tuple[str, list[str]]]:
    """The two pytest invocations: everything but the browsers, then the directories of the browsers.

    Args:
        tests: The directory pytest collects (``testpaths``).

    Returns:
        For each half, its label and the paths to give pytest, in pytest's order.
    """
    entries = sorted(path for path in tests.iterdir() if path.name != "__pycache__")
    plain = [path for path in entries if (path.is_dir() and path.name not in BROWSER_DIRS) or _is_test_file(path)]
    browsers = [path for path in entries if path.is_dir() and path.name in BROWSER_DIRS]
    return [("without the browsers", [path.as_posix() for path in plain]), ("the browsers' directories", [path.as_posix() for path in browsers])]


def main(argv: list[str] | None = None, tests: Path = TESTS) -> int:
    """Run both halves; the exit code is the first one that is not 0.

    Args:
        argv: The arguments meant for pytest.
        tests: The directory pytest collects.

    Returns:
        0 when both halves passed, otherwise the exit code of the first half that did not, or 2.
    """
    args = sys.argv[1:] if argv is None else argv
    outcome = 0
    for number, (label, paths) in enumerate(halves(tests), 1):
        print(f"== pytest-check, half {number} of {HALVES} ({label}): {len(paths)} path(s)", flush=True)
        try:
            code = subprocess.call([sys.executable, "-m", "pytest", *paths, *args], cwd=str(tests.parent))
        except OSError as error:
            print(f"pytest could not start: {error}", file=sys.stderr)
            return 2
        if code != 0 and outcome == 0:
            outcome = code
    print(f"== pytest-check: {'both halves passed' if outcome == 0 else f'exit {outcome}'}", flush=True)
    return outcome


if __name__ == "__main__":
    raise SystemExit(main())
