"""What every test in the suite shares."""

import asyncio
import atexit
import logging
import os
import shutil
import tempfile
from collections.abc import Coroutine, Iterator, MutableMapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

import pytest

# --- Nothing the suite runs stays under data/ or logs/ of the checkout (T-218) ---
#
# data/ holds the historical output of the ETLs. A test that writes there, as the deduplication
# tests of BaseETL did for months, mixes fixtures with real data and dirties the tree a deploy is
# packed from. The logs of the session go to a temporary directory, and every test is checked
# against a snapshot of both trees: the first snapshot is taken in pytest_configure, before any
# test module is imported, so that what an import creates is caught too. An empty data/ or logs/
# is a tree left behind as well (T-241): the two folders are part of the snapshot. Since T-461 the
# root of the session is a temporary folder, so the reads go elsewhere too (Tests/unit/test_session_root.py).

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARDED_TREES = ("data", "logs")
TREE_DEPTH = 5  # deep enough for data/<etl>/output/run_summary_<ts>.json and data/watchers/<name>/events/<file>
_TREE_AT_START: frozenset[str] | None = None


def _tree() -> frozenset[str]:
    """What is under data/ and logs/ of the checkout, the two folders themselves included when they exist, even empty.

    Every path is relative to the checkout.
    """
    found: set[str] = set()
    for name in GUARDED_TREES:
        base = REPO_ROOT / name
        if not base.is_dir():
            continue
        found.add(name)
        for root, dirs, files in os.walk(base):
            here = Path(root)
            if len(here.relative_to(base).parts) >= TREE_DEPTH:
                dirs[:] = []
            found.update(f"{name}/{(here / entry).relative_to(base).as_posix()}" for entry in dirs + files)
    return frozenset(found)


def _left_behind(before: frozenset[str]) -> list[str]:
    return sorted(_tree() - before)


LEFT_BEHIND = "left under data/ or logs/ of the checkout, or an empty one of the two: {listed}. A test writes under tmp_path (see the autouse fixture of Tests/etl/test_base_etl.py, T-108); a log goes where conftest.py sends it."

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


# --- The one way the suite runs a coroutine (T-321) ---
_T = TypeVar("_T")
_ASYNCIO_RUN = asyncio.run  # taken once: a test may replace asyncio.run with the helper below


def run_coroutine(coroutine: Coroutine[Any, Any, _T]) -> _T:
    """Run a coroutine to completion in a thread of its own, as ``asyncio.run`` would in a plain session.

    The browser specs (Tests/e2e) keep Playwright's sync client started for the whole session, and between its two
    sync calls the "running loop" marker of asyncio stays set in pytest's thread: from then on ``asyncio.run()``
    there fails with "cannot be called from a running event loop". The marker alone could be cleared, but a plain
    ``asyncio.run()`` in that thread while the client is alive breaks it: the next launch fails with TargetClosedError
    and the session ends in "I/O operation on closed pipe" (probed). So the loop runs in a fresh thread; and the real
    ``asyncio.run`` is taken once, above, because a test that replaces ``asyncio.run`` with this helper would else
    make it call itself.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_ASYNCIO_RUN, coroutine).result()


# The files of the repository the code reads by their name from the project root: the modal of the changelog, the tab of
# the shortcuts and the health monitor, and the registry of the scripts (imported by its path).
ROOT_FILES = ("changelog.json", "config/predefined_shortcuts.json", "run_all_etl_orchestrator.py")


def _root_elsewhere() -> None:
    """Name a temporary folder as the project root of the session, instead of the checkout (T-461).

    The guards below keep the suite from leaving anything under data/ and logs/ of the checkout, and they did
    not say where its reads and its writes should go: ``get_data_path()`` kept reading in the checkout, so in
    one that holds data (the main one does) a test read what the ETLs left, and a test outside ``Tests/etl/``
    that built a ``BaseETL`` wrote its folders there. ``find_project_root()`` reads ``WATCHTOWER_PROJECT_ROOT``
    on every call (T-323), and the settings, the file-system manager and the dashboard all stand on it.

    Runs in ``pytest_configure``, before any test module is imported: the paths of ``data_loader`` are built
    when it is imported, and the settings are built once. The variable is set and not defaulted: a root the
    environment already names may be a checkout with data, and the suite never reads one. The tests that start
    a process of the project with a root of their own name it in the environment of that process.

    The folder goes away at exit, after what the session wrote into it is closed.

    Three files of the repository are read by their name from the root: a copy of each goes into the folder
    (``ROOT_FILES``). Under a root that holds none of them the registry of the scripts read as unknown, and the
    tests of the readers of the changelog, of the shortcuts and of the registry failed. A copy, and not a link:
    what a test writes into one is not the file of the repository.
    """
    root = tempfile.mkdtemp(prefix="watchtower-test-root-")
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    checkout = Path(__file__).resolve().parents[1]
    for relative in ROOT_FILES:
        target = Path(root) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout / relative, target)
    os.environ["WATCHTOWER_PROJECT_ROOT"] = root


def _logs_elsewhere() -> None:
    """Send the logs of the session to a temporary directory instead of logs/ of the checkout.

    Settings resolves both paths relative to the project root unless they are absolute, and
    logging opens ``<logging.file_path>/watchtower.log`` with the first record, which the
    modules that log while they are imported write. What the environment already says is kept.
    ``WATCHTOWER_LOGS_DIR`` is the name ``Settings`` reads for ``logs_dir``: its prefix is
    ``WATCHTOWER_``, so ``WATCHTOWER__LOGS_DIR`` matched no field and ``logs_dir`` kept its
    default, under the checkout (T-241).

    The folder goes away at exit, once the log file is closed. ``logging`` registers its own
    ``shutdown`` when it is first imported, long before this runs, and ``atexit`` calls the last
    registered first: registering it again here puts it ahead of the removal (a second call
    closes nothing more). Without that, the removal ran with the file still open, which on
    Windows keeps the folder, and one ``watchtower-test-logs-*`` stayed behind per session.
    """
    logs = tempfile.mkdtemp(prefix="watchtower-test-logs-")
    atexit.register(shutil.rmtree, logs, ignore_errors=True)
    atexit.register(logging.shutdown)
    os.environ.setdefault("WATCHTOWER_LOGS_DIR", logs)
    os.environ.setdefault("WATCHTOWER_LOGGING__FILE_PATH", logs)


def _logging_configured_first() -> None:
    """Configure the project's logging here, before any test can be the first ``get_logger`` of the process (T-463).

    The first ``get_logger`` of a process configures the root logger and clears its handlers (AGENTS.md). Under
    pytest that first call fell inside whichever test first imported a module of the project or built an ETL: by
    then ``caplog`` had put its handler on the root, the clear dropped it, and that one test captured nothing
    while its line went out. It passed in its file and failed alone (the test of T-397 in the event pages,
    2026-12-07). Configured here, before any handler of pytest exists, no test is the first.

    Runs after ``_logs_elsewhere``: the file handler, opened with its first record, goes to the folder of the session.
    """
    from src.utils.logging import WatchtowerLogger

    WatchtowerLogger.configure_logging()


def pytest_configure(config: pytest.Config) -> None:
    """Run the session as if started from a plain shell, whatever started it, configure the project's logging before any test, and remember the tree before any import."""
    global _TREE_AT_START
    drop_repo_env(os.environ)
    _root_elsewhere()
    _logs_elsewhere()
    _logging_configured_first()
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
