"""The suite runs as if from a plain shell, even when a git hook started it, configures the project's logging before
any test, and leaves nothing behind: not under ``data/`` or ``logs/`` of the checkout, not in the temporary folder of
the session's logs. And it starts a coroutine through the one helper that still works after the browser specs."""

import asyncio
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from src.config.settings import Settings, get_settings
from src.utils.logging import WatchtowerLogger

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"
REPO_ROOT = CONFTEST.parent.parent

# A session in miniature: the conftest by path, its logs sent elsewhere, one record to the file, then the exit.
SESSION = r'''
import importlib.util
import os
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("root_conftest", sys.argv[1])
conftest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conftest)
conftest._logs_elsewhere()
folder = Path(os.environ["WATCHTOWER_LOGGING__FILE_PATH"])

from src.utils.logging import get_logger

get_logger("logs-elsewhere").warning("one record to the file")
print("records in the file:", (folder / "watchtower.log").read_text(encoding="utf-8").count("one record to the file"))
print("folder:", folder)
'''

# A session in miniature, as pytest sees one: the handler of ``caplog`` goes on the root logger when a test starts,
# and then comes the first ``get_logger`` of that test. The same again without the configuration of ``pytest_configure``.
FIRST_GET_LOGGER = r'''
import importlib.util
import logging
import sys

spec = importlib.util.spec_from_file_location("root_conftest", sys.argv[1])
conftest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conftest)
conftest._logs_elsewhere()
conftest._logging_configured_first()

from src.utils.logging import WatchtowerLogger, get_logger


class Capture(logging.Handler):
    """What ``caplog`` puts on the root logger: it counts the records and writes nowhere."""

    def __init__(self) -> None:
        super().__init__()
        self.seen = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.seen += 1


root = logging.getLogger()
capture = Capture()
root.addHandler(capture)
get_logger("the.first.module.a.test.imports").warning("one line")
print("with the hook, the capture saw:", capture.seen)
WatchtowerLogger._configured = False  # a session whose first get_logger falls inside a test
get_logger("the.first.module.of.another.session").warning("one line")
print("without it, the capture saw:", capture.seen - 1)
'''


@pytest.fixture(scope="module")
def conftest() -> ModuleType:
    """The root conftest as a module: loading it by path runs nothing."""
    spec = importlib.util.spec_from_file_location("root_conftest", CONFTEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_repository_of_a_hook_does_not_reach_a_test(conftest: ModuleType) -> None:
    """A pre-push hook from a linked worktree exports ``GIT_DIR`` with an absolute path: the ``git`` of a test then
    commits into the repository being pushed instead of into its throwaway one (2026-11-27)."""
    environ = {"GIT_DIR": "C:/repo/.git/worktrees/wt", "GIT_INDEX_FILE": "C:/repo/.git/worktrees/wt/index", "GIT_PREFIX": "", "GIT_EDITOR": "true", "PATH": "/usr/bin"}

    conftest.drop_repo_env(environ)

    assert environ == {"GIT_EDITOR": "true", "PATH": "/usr/bin"}


def test_this_session_runs_without_them(conftest: ModuleType) -> None:
    """Fails under a hook if ``pytest_configure`` stops dropping them."""
    assert sorted(set(os.environ) & set(conftest.REPO_ENV)) == []


def test_a_coroutine_runs_where_asyncio_run_refuses_to(conftest: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_coroutine`` is the one way the suite starts a coroutine (T-321).

    After a browser spec, asyncio's marker says a loop is running in pytest's thread, and ``asyncio.run`` fails there
    from then on. The helper runs the loop in a thread of its own, and took the real ``asyncio.run`` once: a test that
    replaces ``asyncio.run`` with the helper (the launcher's mode test) does not make it call itself. The marker here
    is planted in a thread that ends with the test, never in the one of the session.
    """
    seen: list[object] = []
    loop = asyncio.new_event_loop()  # stands for a loop that is running: never started, closed below

    async def thread_name() -> str:
        return threading.current_thread().name

    def in_a_marked_thread() -> None:
        asyncio.events._set_running_loop(loop)
        seen.append(threading.current_thread().name)
        refused = thread_name()
        try:
            asyncio.run(refused)
        except RuntimeError as exc:
            seen.append(str(exc))
        finally:
            refused.close()  # never awaited: closed, so that nothing warns at its collection
        seen.append(conftest.run_coroutine(thread_name()))

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(in_a_marked_thread).result()
    loop.close()

    assert seen[1] == "asyncio.run() cannot be called from a running event loop"
    assert seen[2] != seen[0]  # the helper ran it in another thread all the same

    monkeypatch.setattr(asyncio, "run", conftest.run_coroutine)  # as the launcher's mode test does
    assert conftest.run_coroutine(thread_name()) != threading.main_thread().name  # the real one was taken once: no recursion


def test_the_logs_of_the_session_go_where_settings_reads_them(conftest: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Both variables carry a name ``Settings`` reads, and the folder is removed at exit once the log file is closed (T-241).

    ``WATCHTOWER__LOGS_DIR`` matched no field: the prefix of ``Settings`` is ``WATCHTOWER_``, so ``logs_dir`` kept its
    default under the checkout.
    """
    folder = tmp_path / "logs-of-the-session"
    registered: list[tuple] = []
    monkeypatch.setattr(conftest.tempfile, "mkdtemp", lambda prefix: str(folder))
    monkeypatch.setattr(conftest.atexit, "register", lambda function, *args, **kwargs: registered.append((function, args, kwargs)))
    for name in ("WATCHTOWER_LOGS_DIR", "WATCHTOWER_LOGGING__FILE_PATH"):
        monkeypatch.delenv(name, raising=False)

    conftest._logs_elsewhere()

    assert os.environ["WATCHTOWER_LOGS_DIR"] == str(folder)
    assert os.environ["WATCHTOWER_LOGGING__FILE_PATH"] == str(folder)
    assert Path(Settings(_env_file=None, project_root=str(tmp_path)).logs_dir) == folder  # the variable reaches logs_dir

    # atexit runs the last registered first: closing the file is registered after the removal, so it runs before it.
    assert registered[-1] == (logging.shutdown, (), {})
    assert registered[-2] == (shutil.rmtree, (str(folder),), {"ignore_errors": True})


def test_an_empty_data_or_logs_of_the_checkout_is_left_behind(conftest: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The guard used to look only inside the two folders: an empty ``logs/`` in the checkout, the very thing of T-241, was invisible."""
    monkeypatch.setattr(conftest, "REPO_ROOT", tmp_path)

    assert conftest._tree() == frozenset()

    (tmp_path / "logs").mkdir()
    assert conftest._tree() == frozenset({"logs"})
    assert conftest._left_behind(frozenset()) == ["logs"]

    (tmp_path / "data" / "etl" / "output").mkdir(parents=True)
    assert conftest._left_behind(frozenset()) == ["data", "data/etl", "data/etl/output", "logs"]
    assert conftest._left_behind(frozenset({"logs"})) == ["data", "data/etl", "data/etl/output"]  # a logs/ from before the session is no leftover


def test_the_folder_of_the_logs_is_gone_after_the_session(tmp_path: Path) -> None:
    """A session that wrote to the log file leaves no ``watchtower-test-logs-*`` in the temporary folder.

    The removal used to run before ``logging.shutdown`` closed the file, which on Windows keeps the folder:
    one stayed behind per session, 533 when this was written.
    """
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["WATCHTOWER_PROJECT_ROOT"] = str(tmp_path / "root")  # nothing of the settings points at the checkout
    environment["PYTHONPATH"] = str(REPO_ROOT)
    process = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", SESSION, str(CONFTEST)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert process.returncode == 0, f"the session ended with {process.returncode}\nstdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    assert "records in the file: 1" in process.stdout, process.stdout  # the file was written, so it was open
    folder = Path(next(line[len("folder: ") :] for line in process.stdout.splitlines() if line.startswith("folder: ")))
    assert folder.name.startswith("watchtower-test-logs-"), folder
    assert not folder.exists(), f"the folder of the logs stayed behind: {folder}"


def test_pytest_configure_configures_the_project_s_logging(conftest: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The project's logging is configured before any test, not by the first test that asks for a logger (T-463).

    The first ``get_logger`` of a process configures the root logger and clears its handlers. Under pytest that first
    call fell inside a test, after ``caplog`` had put its handler on the root: the clear dropped it, and that test
    captured nothing while its line went out. It passed in its file and failed alone (the test of T-397 in
    ``test_valencia_events_pages.py``, 2026-12-07).

    ``pytest_configure`` does more than configure the logging: it names a root for the session, keeps the tree of its
    start, and asks for the settings of the project. Until 2026-12-08 this test gave back the handlers and the level
    and nothing else: from then on, in a whole run, the variable named the folder of this test as the root of the
    session, and ``get_settings()``, which keeps one instance for the process, was built under that folder when a test
    before this one had emptied it (``test_config_comprehensive.py``, which runs first): the tests of the root of the
    session (T-461), which ran after it, failed on a root that was not theirs. The two monkeypatch lines give the
    variable and the tree back, and ``undo`` runs here, where the test can see it. The settings are asked for before
    the hook runs again, with the root of the session: asked for inside it, the instance would be built under the
    other root and stay.
    """
    cache_was_empty = get_settings.cache_info().currsize == 0
    settings_of_the_session = get_settings()
    root = logging.getLogger()
    handlers_before, level_before = list(root.handlers), root.level
    root_of_the_session, tree_of_the_session = os.environ["WATCHTOWER_PROJECT_ROOT"], conftest._TREE_AT_START
    monkeypatch.setenv("WATCHTOWER_PROJECT_ROOT", root_of_the_session)  # whatever the hook names, the session keeps its own
    monkeypatch.setattr(conftest, "_TREE_AT_START", tree_of_the_session)
    monkeypatch.setattr(conftest.tempfile, "mkdtemp", lambda prefix: str(tmp_path / "logs-of-the-session"))
    monkeypatch.setattr(conftest.atexit, "register", lambda function, *args, **kwargs: None)
    monkeypatch.setattr(WatchtowerLogger, "_configured", False)  # a process where nothing has configured logging yet
    try:
        conftest.pytest_configure(SimpleNamespace())

        assert WatchtowerLogger._configured is True
        assert os.environ["WATCHTOWER_PROJECT_ROOT"] == str(tmp_path / "logs-of-the-session")  # the hook named another root
        assert conftest._TREE_AT_START is not tree_of_the_session  # and kept another tree
    finally:
        for handler in root.handlers:
            if handler not in handlers_before:
                handler.close()  # the ones this configuration added: closed, so that no file stays open
        root.handlers = handlers_before
        root.setLevel(level_before)
    monkeypatch.undo()  # what the fixture does when the test ends
    assert os.environ["WATCHTOWER_PROJECT_ROOT"] == root_of_the_session
    assert conftest._TREE_AT_START is tree_of_the_session
    assert get_settings() is settings_of_the_session  # the hook asked for the settings and found these: none was built under the other root
    if cache_was_empty:
        get_settings.cache_clear()  # as it was before the test


def test_the_first_get_logger_of_a_test_spares_the_handler_of_caplog(tmp_path: Path) -> None:
    """The proof in a fresh process: with the configuration of ``pytest_configure``, the handler ``caplog`` puts on the
    root logger survives the first ``get_logger`` of a test and sees its line; without it, the clear drops it (T-463)."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["WATCHTOWER_PROJECT_ROOT"] = str(tmp_path / "root")  # nothing of the settings points at the checkout
    environment["PYTHONPATH"] = str(REPO_ROOT)
    process = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", FIRST_GET_LOGGER, str(CONFTEST)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert process.returncode == 0, f"the session ended with {process.returncode}\nstdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    seen = [line for line in process.stdout.splitlines() if "the capture saw:" in line]
    assert seen == ["with the hook, the capture saw: 1", "without it, the capture saw: 0"], process.stdout
