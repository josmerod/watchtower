"""Tests of the lock the producers of one file take (src/alerts/file_lock.py).

Two writers at once, under ``tmp_path``: the lock is the creation of a file next to the one they change, so one of them
enters and the other waits. Nothing here reaches a network or a real store, and no lock outlives its block.
"""

import os
import threading
import time
from pathlib import Path

import pytest

from src.alerts.file_lock import LockBusy, file_lock, lock_path_of

HELD = "another writer holds it"


def _lock(path: Path, **timing):
    """The lock with the timing of the store, or with the timing given."""
    return file_lock(path, **{"timeout": 5.0, "poll": 0.01, "stale_after": 120.0, **timing})


def _aged(lock: Path, seconds: float) -> None:
    """Make the lock look ``seconds`` seconds old."""
    old = time.time() - seconds
    os.utime(lock, (old, old))


def _start(*workers) -> list[threading.Thread]:
    threads = [threading.Thread(target=worker) for worker in workers]
    for thread in threads:
        thread.start()
    return threads


def _join(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads), "a writer never ended: the lock was neither taken nor given up"


def test_the_lock_is_a_file_next_to_the_one_it_guards():
    assert lock_path_of(Path("data") / "alerts" / "rules.json") == Path("data") / "alerts" / "rules.json.lock"


def test_the_lock_is_there_while_held_and_gone_after(tmp_path: Path):
    guarded = tmp_path / "rules.json"

    with _lock(guarded):
        assert lock_path_of(guarded).is_file()

    assert list(tmp_path.iterdir()) == []  # released: nothing is left behind


def test_an_error_inside_releases_the_lock(tmp_path: Path):
    guarded = tmp_path / "rules.json"

    with pytest.raises(ValueError), _lock(guarded):
        raise ValueError("the work inside failed")

    assert list(tmp_path.iterdir()) == []


def test_two_writers_at_once_never_are_inside_together(tmp_path: Path):
    """Both ask for the lock at the same moment and go in as many times as there are writers of them: never two inside."""
    guarded = tmp_path / "rules.json"
    writers = 5
    gate = threading.Barrier(writers)  # every writer asks at the same moment
    inside: list[int] = []
    errors: list[BaseException] = []
    watchdog = threading.Lock()

    def writer(number: int) -> None:
        try:
            gate.wait(timeout=30)
            for turn in range(3):
                with _lock(guarded):
                    with watchdog:
                        if inside:  # somebody else is inside: the lock lets two writers work at once
                            raise AssertionError(f"writer {number} entered over writer {inside}")
                        inside.append(number)
                    time.sleep(0.01)
                    with watchdog:
                        inside.remove(number)
        except BaseException as error:  # reported in the main thread
            errors.append(error)

    _join(_start(*[lambda number=number: writer(number) for number in range(writers)]))

    assert not errors, errors
    assert list(tmp_path.iterdir()) == []


def test_a_writer_waits_for_the_one_inside(tmp_path: Path):
    """The wait is real: a second writer does not enter while the first holds the lock, and enters once it has left."""
    guarded = tmp_path / "rules.json"
    entered = threading.Event()
    waited: list[float] = []

    def holder() -> None:
        with _lock(guarded):
            entered.set()
            time.sleep(0.2)

    def waiter() -> None:
        entered.wait(timeout=30)
        started = time.monotonic()
        with _lock(guarded):
            waited.append(time.monotonic() - started)

    _join(_start(holder, waiter))

    assert waited and waited[0] >= 0.15  # the holder keeps the lock for 0.2 s: the waiter cannot have entered before


def test_a_writer_that_cannot_enter_in_time_gives_up_and_leaves_the_lock(tmp_path: Path):
    """A lock taken now is left to its holder: the wait is bounded, and it ends with an error that names no file."""
    guarded = tmp_path / "rules.json"
    lock = lock_path_of(guarded)
    lock.write_text(HELD, encoding="utf-8")

    with pytest.raises(LockBusy) as failed:
        with _lock(guarded, timeout=0.1):
            pytest.fail("it entered a lock another writer held")

    assert isinstance(failed.value, TimeoutError) and "rules.json" not in str(failed.value)
    assert lock.read_text(encoding="utf-8") == HELD


def test_a_lock_older_than_the_limit_is_taken_for_dead_and_broken(tmp_path: Path):
    """A process killed holding its lock leaves it: after ``stale_after`` seconds the next writer removes it and takes its own."""
    guarded = tmp_path / "rules.json"
    lock = lock_path_of(guarded)
    lock.write_text(HELD, encoding="utf-8")
    _aged(lock, 600)

    with _lock(guarded, timeout=1.0, stale_after=120.0):
        assert lock.is_file() and lock.read_text(encoding="utf-8") != HELD  # the lock of the writer that broke it

    assert list(tmp_path.iterdir()) == []


def test_a_lock_nobody_can_break_ends_in_the_same_error(tmp_path: Path):
    """A folder where the lock should be is a lock nobody can remove: the writer waits its bounded time and gives up, as with any lock."""
    guarded = tmp_path / "rules.json"
    lock = lock_path_of(guarded)
    lock.mkdir()
    _aged(lock, 600)

    with pytest.raises(LockBusy):
        with _lock(guarded, timeout=0.2, poll=0.02):
            pytest.fail("it entered a lock it could not break")

    assert lock.is_dir()


def test_a_missing_folder_is_the_callers_error(tmp_path: Path):
    """The lock is a file in the folder of the guarded file, and the lock makes no folder: the one missing is an error at once."""
    with pytest.raises(FileNotFoundError):
        with _lock(tmp_path / "alerts" / "rules.json"):
            pytest.fail("it entered a lock in a folder that does not exist")

    assert list(tmp_path.iterdir()) == []


def _refusing(monkeypatch: pytest.MonkeyPatch, refusals: int | None) -> list:
    """Make the creation of the lock file be refused ``refusals`` times (for good when ``None``); return the attempts refused."""
    real_open = open
    refused: list = []

    def refusing(target, mode="r", encoding=None):
        if "x" in mode and (refusals is None or len(refused) < refusals):
            refused.append(target)
            raise PermissionError(13, "Permission denied")
        return real_open(target, mode, encoding=encoding)

    monkeypatch.setattr("src.alerts.file_lock.open", refusing, raising=False)
    return refused


def test_a_refusal_of_the_lock_file_that_passes_is_waited_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Windows refuses the lock file while its last holder removes it. The waiter keeps trying, and takes the lock after."""
    guarded = tmp_path / "rules.json"
    refused = _refusing(monkeypatch, 3)

    with _lock(guarded, timeout=1.0, poll=0.01):
        assert lock_path_of(guarded).is_file()

    assert len(refused) == 3
    assert list(tmp_path.iterdir()) == []


def test_a_folder_that_refuses_the_lock_for_good_answers_with_its_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Nothing in the way and the file never created: after the whole wait the refusal itself is raised, not a lock taken."""
    _refusing(monkeypatch, None)

    with pytest.raises(PermissionError):
        with _lock(tmp_path / "rules.json", timeout=0.1, poll=0.02):
            pytest.fail("it entered a lock that was never created")

    assert list(tmp_path.iterdir()) == []


def test_a_holder_taken_for_dead_leaves_the_lock_of_who_broke_it(tmp_path: Path):
    """Inside the block another writer broke the lock and took its own: the first holder's release does not remove that one."""
    guarded = tmp_path / "rules.json"
    lock = lock_path_of(guarded)

    with _lock(guarded):
        lock.unlink()
        lock.write_text(HELD, encoding="utf-8")

    assert lock.read_text(encoding="utf-8") == HELD


def test_a_lock_whose_text_cannot_be_written_is_not_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The lock file was created and its text could not go in: the error is the caller's, and the lock does not stay to block the next writer."""
    real_open = open

    def full(path, mode="r", encoding=None):
        handle = real_open(path, mode, encoding=encoding)

        def refuse(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        if "x" in mode:
            handle.write = refuse
        return handle

    monkeypatch.setattr("src.alerts.file_lock.open", full, raising=False)

    with pytest.raises(OSError):
        with _lock(tmp_path / "rules.json"):
            pytest.fail("it entered a lock it could not mark")

    assert list(tmp_path.iterdir()) == []
