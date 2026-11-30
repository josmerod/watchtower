"""What every test in the suite shares."""

import atexit
import os
import shutil
import tempfile
from collections.abc import Iterator, MutableMapping
from pathlib import Path

import pytest

# --- Nothing the suite runs stays under data/ or logs/ of the checkout (T-218) ---
#
# data/ holds the historical output of the ETLs. A test that writes there, as the deduplication
# tests of BaseETL did for months, mixes fixtures with real data and dirties the tree a deploy is
# packed from. The logs of the session go to a temporary directory, and every test is checked
# against a snapshot of both trees: the first snapshot is taken in pytest_configure, before any
# test module is imported, so that what an import creates is caught too.

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARDED_TREES = ("data", "logs")
TREE_DEPTH = 5  # deep enough for data/<etl>/output/run_summary_<ts>.json and data/watchers/<name>/events/<file>
_TREE_AT_START: frozenset[str] | None = None


def _tree() -> frozenset[str]:
    """What is under data/ and logs/ of the checkout: every file and folder, as a path relative to the checkout."""
    found: set[str] = set()
    for name in GUARDED_TREES:
        base = REPO_ROOT / name
        if not base.is_dir():
            continue
        for root, dirs, files in os.walk(base):
            here = Path(root)
            if len(here.relative_to(base).parts) >= TREE_DEPTH:
                dirs[:] = []
            found.update(f"{name}/{(here / entry).relative_to(base).as_posix()}" for entry in dirs + files)
    return frozenset(found)


def _left_behind(before: frozenset[str]) -> list[str]:
    return sorted(_tree() - before)


LEFT_BEHIND = "left under data/ or logs/ of the checkout: {listed}. A test writes under tmp_path (see the autouse fixture of Tests/etl/test_base_etl.py, T-108); a log goes where conftest.py sends it."

# The variables that tie a git process to one repository: git's own list
# (``local_repo_env`` in environment.c). A git hook exports them for
# everything it starts, the pre-push test run included, and a ``git`` started
# by a test then follows ``GIT_DIR`` into this repository instead of the
# throwaway one the test just made.
REPO_ENV = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_INTERNAL_SUPER_PREFIX",
    "GIT_SUPER_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)


def drop_repo_env(environ: MutableMapping[str, str]) -> None:
    """Remove the repository-scoped git variables from ``environ``."""
    for name in REPO_ENV:
        environ.pop(name, None)


def _logs_elsewhere() -> None:
    """Send the logs of the session to a temporary directory instead of logs/ of the checkout.

    Settings resolves both paths relative to the project root unless they are absolute, and the
    first module that asks for a logger opens logs/watchtower.log at import. What the environment
    already says is kept.
    """
    logs = tempfile.mkdtemp(prefix="watchtower-test-logs-")
    atexit.register(shutil.rmtree, logs, ignore_errors=True)
    os.environ.setdefault("WATCHTOWER__LOGS_DIR", logs)
    os.environ.setdefault("WATCHTOWER_LOGGING__FILE_PATH", logs)


def pytest_configure(config: pytest.Config) -> None:
    """Run the session as if started from a plain shell, whatever started it, and remember the tree before any import."""
    global _TREE_AT_START
    drop_repo_env(os.environ)
    _logs_elsewhere()
    _TREE_AT_START = _tree()


@pytest.fixture(scope="session", autouse=True)
def _trees_as_they_were() -> Iterator[None]:
    """At the end of the session nothing may be under data/ or logs/ that was not there before collection.

    The per-test check below starts with the first test; what the imports of collection created
    is only seen here.
    """
    yield
    new = _left_behind(_TREE_AT_START or frozenset())
    assert not new, "the session " + LEFT_BEHIND.format(listed=", ".join(new[:30]))


@pytest.fixture(autouse=True)
def _nothing_left_behind() -> Iterator[None]:
    """Fail the test that leaves a file or a folder under data/ or logs/ of the checkout."""
    before = _tree()
    yield
    new = _left_behind(before)
    assert not new, "this test " + LEFT_BEHIND.format(listed=", ".join(new[:30]))
