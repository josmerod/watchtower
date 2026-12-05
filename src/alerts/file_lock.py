"""A lock taken through a file next to the one several writers change.

Made for the producers of the alert-rule store (T-386.4), who work at once:
the workers of an ETL cycle and the dashboard, on Windows as on Linux, with
nothing beyond the standard library. The lock is a file beside the guarded
one, created alone or not at all (``open(..., "x")``): the writer that creates
it holds the lock, and the others wait.

A waiter waits a bounded time, then raises :class:`LockBusy`, and looks every
``poll`` seconds at the age of the lock file, never at its text. A lock older
than ``stale_after`` seconds belongs to a process that died holding it (a kill
leaves no time for ``finally``), and the next waiter breaks it. The holder
writes its own mark in the lock and, on leaving, removes it only while it still
carries that mark: a holder taken for dead leaves alone the lock of the writer
that broke it.

Windows refuses a file that is being removed instead of saying it exists, and
for a moment: a waiter that meets a refusal keeps waiting, and the wait ends
as any other. A folder where the lock should be is a lock nobody can break.

Two waiters that break the same dead lock in the same instant can still undo
each other: the second removes the lock the first has just taken, and the two
are inside together for as long as the first one works (milliseconds). The
window is between reading the age and removing the file. A writer reads again
and writes once inside the lock, so the most it costs is one change of the
first writer, which its producer makes again in the next cycle.
"""

from __future__ import annotations

import contextlib
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

# Removing the lock is tried again while Windows refuses it (another process holds the
# file open for a moment: an indexer, an antivirus): the attempts and the pause after
# each failure, as ``replace_file`` does for a rename.
RELEASE_ATTEMPTS = 20
RELEASE_PAUSE = 0.05


class LockBusy(TimeoutError):
    """The lock stayed taken for the whole wait, or nobody could break it. The message names no file."""

    def __init__(self, timeout: float) -> None:
        super().__init__(f"the lock was still taken after {timeout:g} s")


def lock_path_of(path: Path) -> Path:
    """The file that locks ``path``: the same name with ``.lock`` after it, in the same folder."""
    return path.with_name(f"{path.name}.lock")


def _is_there(path: Path) -> bool:
    """Whether ``path`` can be seen right now. What cannot be read as a file or a folder is not there: on Windows a
    file being removed stays a moment in between, seen by nobody."""
    try:
        return path.exists()
    except OSError:
        return False


def _age_of(lock: Path) -> float | None:
    """Seconds since the lock file was last written; ``None`` when there is no lock file to read."""
    try:
        return max(0.0, time.time() - lock.stat().st_mtime)
    except OSError:  # gone or unreadable at this moment: for here, there is none
        return None


def _break(lock: Path, stale_after: float) -> bool:
    """Remove a lock older than ``stale_after`` and return whether it was there to remove.

    The age is read once more right before: another waiter may have broken the same lock and taken its own.
    """
    age = _age_of(lock)
    if age is None or age <= stale_after:
        return False
    try:
        lock.unlink()
    except OSError:
        # Gone already, or going (another waiter broke it): the lock there now, if any, is that one's. Or it is not a
        # file to remove (a folder sits there): the waiter goes on waiting, and gives up in time.
        return not _is_there(lock)
    return True


def _remove(lock: Path) -> None:
    """Remove the lock file, waiting out a momentary refusal of Windows; the error of the last attempt is raised as it was."""
    for attempt in range(RELEASE_ATTEMPTS):
        try:
            lock.unlink()
            return
        except FileNotFoundError:
            return  # gone already
        except PermissionError:
            if attempt == RELEASE_ATTEMPTS - 1:
                raise
            time.sleep(RELEASE_PAUSE * (attempt + 1))


def _release(lock: Path, mark: str) -> None:
    """Remove the lock while it still carries the mark of its holder; a lock another writer took meanwhile stays."""
    try:
        if lock.read_text(encoding="utf-8") != mark:
            return
    except FileNotFoundError:
        return  # broken already
    except OSError:
        pass  # unreadable at this moment: the lock was taken in this block, and it is removed all the same
    _remove(lock)


@contextmanager
def file_lock(path: Path, *, timeout: float, poll: float, stale_after: float) -> Iterator[None]:
    """Hold the lock of ``path`` for the block that follows.

    Args:
        path: The file the writers change. Its folder exists, or the error of the missing folder is the caller's.
        timeout: Seconds to wait for another holder before raising.
        poll: Seconds between two looks at the lock.
        stale_after: Seconds after which a lock is taken for the remains of a process that died holding it.

    Raises:
        LockBusy: The lock stayed taken for the whole ``timeout``, or it could not be broken.
        OSError: The lock file could not be created (the folder is missing or refuses it, the disk is full...) or
            removed. A failure of the block itself leaves no lock behind.
    """
    lock = lock_path_of(path)
    mark = f"{os.getpid()} {uuid.uuid4().hex} {datetime.now(UTC).isoformat()}"
    deadline = time.monotonic() + timeout
    refusal: OSError | None = None  # the last error of the lock file that was not "it exists" (None when it was)
    while True:
        created = False
        try:
            with open(lock, "x", encoding="utf-8") as handle:
                created = True  # from here the lock is this writer's
                handle.write(mark)
        except FileNotFoundError:
            raise  # the folder of the lock is missing: the error is the caller's, at once
        except OSError as error:
            if created:
                with contextlib.suppress(OSError):
                    lock.unlink()  # taken, and not marked: it must not block the next writer
                raise
            # Not taken. On Windows the refusal stands for a folder in the way, or for a lock its holder is removing
            # at this very moment.
            refusal = None if isinstance(error, FileExistsError) else error
        else:
            break
        if _break(lock, stale_after):
            continue  # the dead lock is gone: this writer takes its own now
        if time.monotonic() >= deadline:
            if refusal is not None and not _is_there(lock):
                raise refusal  # nothing in the way after the whole wait, and the file is still refused: its folder refuses it
            raise LockBusy(timeout)
        time.sleep(poll)
    try:
        yield
    finally:
        _release(lock, mark)
