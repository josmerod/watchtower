"""The rotation of the common log file while other processes write it (T-352).

``logs/watchtower.log`` is written by every process that imports ``src``: the API, the dashboard and the scripts the
orchestrator runs, five at a time. ``RotatingFileHandler`` rotates by renaming the file, and a rename does not move
what the other processes hold open: they go on writing to the renamed copy and, at their next record, each one finds
the size over the limit and rotates too, renaming the new file over the copy the first process had just made. What
the first had put aside goes with it: in production, read on 2026-12-03 at 15:37 CET, the five copies held 425,
82, 117, 18 and 15 lines, the first line of each written between 21:52:02 and 21:52:28 of the evening before, where
each should hold the 10 MB of a full file.

The handler is driven directly, on a temporary folder: the session of the suite configured its logging long ago,
and what runs in other processes runs with a project root of its own.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import subprocess
import sys
import textwrap
import threading
import time
import typing
import warnings
from pathlib import Path

import pytest

from src.utils import logging as logging_module
from src.utils.logging import _FolderMakingRotatingFileHandler

REPO_ROOT = Path(__file__).resolve().parents[2]
LIMIT = 960  # 19 records of 48 bytes stay under it with the newline of Linux (49) and the one of Windows (50), 20 go over


def _handler(path: Path, limit: int = LIMIT, backups: int = 3) -> _FolderMakingRotatingFileHandler:
    handler = _FolderMakingRotatingFileHandler(path, maxBytes=limit, backupCount=backups, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(message)s"))
    return handler


def _text(label: str, index: int) -> str:
    return f"{label} {index:04d} ".ljust(48, ".")


def _record(label: str, index: int) -> logging.LogRecord:
    return logging.LogRecord("test", logging.INFO, __file__, 1, _text(label, index), None, None)


def _write(handler: logging.Handler, label: str, first: int, count: int) -> None:
    for index in range(first, first + count):
        handler.handle(_record(label, index))


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _names(log: Path) -> list[str]:
    return sorted(path.name for path in log.parent.iterdir())


def test_a_process_whose_file_another_process_rotated_opens_the_new_one_and_leaves_the_copy(tmp_path: Path) -> None:
    """After another process rotated the file, this one's open stream is the renamed copy and the path holds a new,
    empty file: its next record goes to the new file, and the copy stays where the other process put it."""
    log = tmp_path / "logs" / "watchtower.log"
    copy = log.with_name("watchtower.log.1")
    handler = _handler(log)
    _write(handler, "first", 0, 18)
    handler.stream.close()
    os.rename(log, copy)  # what the other process's rotation did to the file…
    log.write_text("", encoding="utf-8")  # …and the new file it then opened
    handler.stream = copy.open("a", encoding="utf-8")  # this process's handle never moved: it still is the renamed copy

    handler.handle(_record("first", 18))

    assert _lines(log) == [_text("first", 18)]
    assert _lines(copy) == [_text("first", index) for index in range(18)]
    assert _names(log) == ["watchtower.log", "watchtower.log.1"]

    # With the new file under the limit, this process rotates it as always when it gets over it: the other
    # process's copy goes one down, whole.
    _write(handler, "first", 19, 20)

    assert _names(log) == ["watchtower.log", "watchtower.log.1", "watchtower.log.2"]
    assert _lines(log.with_name("watchtower.log.2")) == [_text("first", index) for index in range(18)]
    assert sorted(_lines(log) + _lines(log.with_name("watchtower.log.1"))) == sorted(_text("first", index) for index in range(18, 39))
    assert all(path.stat().st_size <= LIMIT for path in log.parent.iterdir())
    handler.close()


def test_a_file_rotated_while_this_process_waited_for_its_lock_is_not_rotated_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Two processes are over the limit together. This one takes the lock first in its turn, and by then the other
    one has rotated the file: this one opens the new file and writes there, and the copy stays whole."""
    log = tmp_path / "logs" / "watchtower.log"
    copy = log.with_name("watchtower.log.1")
    handler = _handler(log)
    _write(handler, "both", 0, 19)

    def the_other_process_rotates_meanwhile() -> None:
        # Windows does not rename a file this process holds open: the stream is closed for the rename and given
        # back to the handler on the renamed copy, which is what a rename leaves in the other processes.
        handler.stream.close()
        os.rename(log, copy)
        log.write_text("", encoding="utf-8")
        handler.stream = copy.open("a", encoding="utf-8")

    monkeypatch.setattr(handler, "_lock_rotation", the_other_process_rotates_meanwhile)

    handler.handle(_record("both", 19))

    assert _lines(log) == [_text("both", 19)]
    assert _lines(copy) == [_text("both", index) for index in range(19)]
    assert _names(log) == ["watchtower.log", "watchtower.log.1"]
    assert "Logging error" not in capsys.readouterr().err
    handler.close()


@pytest.mark.skipif(sys.platform == "win32", reason="no flock on Windows: the rotation runs there without its lock")
def test_the_lock_is_held_while_the_file_is_rotated_and_released_after(tmp_path: Path) -> None:
    """From inside the rotation, through another open file description (as another process would come), the file
    cannot be locked; once the rotation is over, the renamed copy can."""
    fcntl = pytest.importorskip("fcntl")
    log = tmp_path / "logs" / "watchtower.log"
    handler = _handler(log)
    locked_from_outside: list[bool] = []
    rotate = handler.rotate

    def locked_while_rotating(source: str, destination: str) -> None:
        descriptor = os.open(source, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked_from_outside.append(False)
        except BlockingIOError:
            locked_from_outside.append(True)
        finally:
            os.close(descriptor)
        rotate(source, destination)

    handler.rotate = locked_while_rotating
    _write(handler, "lock", 0, 20)

    assert locked_from_outside == [True]
    assert _names(log) == ["watchtower.log", "watchtower.log.1"]
    descriptor = os.open(log.with_name("watchtower.log.1"), os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(descriptor)
    handler.close()


@pytest.mark.skipif(sys.platform == "win32", reason="no fcntl on Windows: the rotation runs there without its lock")
def test_a_filesystem_that_refuses_the_lock_still_gets_its_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``flock`` fails, as it does where the filesystem holds no locks: the file is rotated all the same and the
    record is written, and a warning names the file and the error, where a lost record on every rotation would end
    the log."""

    def no_locks_here(descriptor: int, operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(logging_module.fcntl, "flock", no_locks_here)
    log = tmp_path / "logs" / "watchtower.log"
    handler = _handler(log)

    with pytest.warns(RuntimeWarning, match=re.escape(f"{log}: no lock for its rotation (No locks available): rotating without it")):
        _write(handler, "nolock", 0, 20)

    assert sorted(_lines(log) + _lines(log.with_name("watchtower.log.1"))) == [_text("nolock", index) for index in range(20)]
    assert all(path.stat().st_size <= LIMIT for path in log.parent.iterdir())
    handler.close()


@pytest.mark.skipif(sys.platform == "win32", reason="no flock on Windows: the rotation runs there without its lock")
def test_a_lock_held_a_moment_is_waited_for_and_then_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other process's rotation is a matter of milliseconds: this one asks again and gets the lock, with no
    warning, and rotates under it. Rotating without it here would rename what the other one had just renamed, and
    lose the copy: the wait is what keeps the lock worth taking."""
    fcntl = pytest.importorskip("fcntl")
    log = tmp_path / "logs" / "watchtower.log"
    handler = _handler(log)
    _write(handler, "brief", 0, 19)
    flock, asked, taken = fcntl.flock, [], threading.Event()

    def its_rotation() -> None:
        descriptor = os.open(log, os.O_RDONLY)
        try:
            flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            taken.set()
            time.sleep(0.3)
        finally:
            os.close(descriptor)  # the lock goes with the descriptor

    def flock_while_the_other_process_rotates(descriptor: int, operation: int) -> None:
        asked.append(operation)
        if len(asked) == 1:  # the other process is in the middle of its rotation
            threading.Thread(target=its_rotation, daemon=True).start()
            assert taken.wait(10), "the other process never took the lock"
        flock(descriptor, operation)

    monkeypatch.setattr(logging_module.fcntl, "flock", flock_while_the_other_process_rotates)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        _write(handler, "brief", 19, 1)

    assert len(asked) >= 2, "the lock was not asked for again"
    assert _names(log) == ["watchtower.log", "watchtower.log.1"]
    assert sorted(_lines(log) + _lines(log.with_name("watchtower.log.1"))) == [_text("brief", index) for index in range(20)]
    handler.close()


@pytest.mark.skipif(sys.platform == "win32", reason="no flock on Windows: the rotation runs there without its lock")
def test_a_lock_held_for_longer_than_the_wait_ends_in_a_rotation_without_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another process holds the lock and does not let go, as one stuck in a filesystem stall does not: after
    ``LOCK_WAIT_SECONDS`` the file is rotated all the same and the record is written, and the warning says how long
    the lock was held, where a wait without an end would stop every logging thread with the first one."""
    fcntl = pytest.importorskip("fcntl")
    monkeypatch.setattr(logging_module, "LOCK_WAIT_SECONDS", 0.05)
    log = tmp_path / "logs" / "watchtower.log"
    handler = _handler(log)
    _write(handler, "held", 0, 19)
    holder = os.open(log, os.O_RDONLY)  # another open file description, as another process comes
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.warns(RuntimeWarning, match=re.escape(f"{log}: no lock for its rotation (held by another process for 0.05 s): rotating without it")):
            _write(handler, "held", 19, 1)
    finally:
        os.close(holder)

    assert _names(log) == ["watchtower.log", "watchtower.log.1"]
    assert sorted(_lines(log) + _lines(log.with_name("watchtower.log.1"))) == [_text("held", index) for index in range(20)]
    handler.close()


def test_a_file_that_cannot_be_reopened_is_tried_again_at_the_next_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """After another process rotated the file, the new one cannot be opened once: the record is reported on stderr,
    the handler keeps no closed stream for ``flush`` and ``close`` to stumble on, and the next record opens the file."""
    log = tmp_path / "logs" / "watchtower.log"
    copy = log.with_name("watchtower.log.1")
    handler = _handler(log)
    _write(handler, "again", 0, 3)
    handler.stream.close()
    os.rename(log, copy)  # what the other process's rotation did to the file
    handler.stream = copy.open("a", encoding="utf-8")  # this process's handle never moved
    open_the_file, failures = handler._open, [OSError(errno.ENOENT, "No such file or directory")]

    def failing_once() -> typing.TextIO:
        if failures:
            raise failures.pop()
        return open_the_file()

    monkeypatch.setattr(handler, "_open", failing_once)

    handler.handle(_record("again", 3))

    assert "Logging error" in capsys.readouterr().err
    assert handler.stream is None
    handler.flush()  # neither flush nor close stumble on a stream that was left closed
    _write(handler, "again", 4, 2)

    assert _lines(log) == [_text("again", index) for index in range(4, 6)]
    assert _lines(copy) == [_text("again", index) for index in range(3)]
    handler.close()


CHILD = textwrap.dedent(
    """
    import logging, sys, time
    from pathlib import Path
    from src.utils.logging import _FolderMakingRotatingFileHandler

    path, who, count = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    sys.stdin.buffer.read(1)  # nobody writes until the eight are up: started one after another, each one would finish before the next begins
    handler = _FolderMakingRotatingFileHandler(path, maxBytes=4000, backupCount=20, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(message)s"))
    followed, reopen = 0, getattr(handler, "_open_the_file", None)
    def following():
        global followed
        reopen()
        followed += 1
    if reopen is not None:
        handler._open_the_file = following
    for index in range(count):
        handler.handle(logging.LogRecord(who, logging.INFO, "child", 1, f"{who} {index:04d} ".ljust(48, "."), None, None))
        time.sleep(0.001)  # a millisecond between records: none of the eight runs alone, whatever the scheduler does
    handler.close()
    print(followed)
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not rename a file that another process holds open: there the other processes cannot rotate first")
def test_eight_processes_writing_one_file_lose_no_record_and_rotate_it_between_them(tmp_path: Path) -> None:
    """Every process is over the limit at the same records, time and again: one of them rotates, and the others follow
    it to the new file. Nothing is written twice and nothing is lost, with room for twenty copies so that none is
    dropped: 78 KB over a limit of 4 KB, about nineteen rotations. The eight wait for a word and write from it
    together, a millisecond between records, and each one tells how many times it opened the file after another's
    rotation: at least once per rotation. A run where the processes took turns would lose nothing with any handler,
    and would prove nothing."""
    log = tmp_path / "logs" / "watchtower.log"
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["WATCHTOWER_PROJECT_ROOT"] = str(tmp_path)
    environment["PYTHONPATH"] = str(REPO_ROOT)
    children = [
        subprocess.Popen([sys.executable, "-X", "utf8", "-c", CHILD, str(log), f"p{process}", "200"], cwd=tmp_path, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        for process in range(8)
    ]
    try:
        for child in children:  # the eight are up: let them write together
            try:
                child.stdin.write("g")
                child.stdin.flush()
            except OSError:  # it ended on its own: its stderr says why
                pass
        followed = 0
        for process, child in enumerate(children):
            stdout, stderr = child.communicate(timeout=120)
            assert child.returncode == 0 and stderr == "", f"process {process} ended with {child.returncode}: {stderr[-800:]}"
            followed += int(stdout.strip() or 0)
    finally:
        for child in children:  # a failed assertion must not leave a child behind
            if child.poll() is None:
                child.kill()
                child.wait(timeout=30)
            child.stdin.close()

    copies = sorted(log.parent.iterdir())
    found = sorted(line for path in copies for line in _lines(path))
    assert found == sorted(_text(f"p{process}", index) for process in range(8) for index in range(200))
    assert 2 <= len(copies) <= 21  # rotated a few times at least, and none dropped
    assert followed >= 19, f"only {followed} times did a process open the file after another one's rotation, in about nineteen: the eight did not write together"
    # A copy takes the limit and little more: each of the seven other writers may add one record before the
    # rotation and one into the renamed copy before it notices.
    assert all(path.stat().st_size <= 4000 + 16 * 64 for path in copies)
