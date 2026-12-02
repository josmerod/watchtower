"""The dashboard reads its data files through one cache of text: from memory while the file does not change, from the
disk the moment it does, and a WARNING names a slow read (T-180)."""

import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.web.dashboard.components import changelog_modal
from src.web.dashboard.components.shared import cache as cache_module
from src.web.dashboard.components.shared.cache import FileContentCache, read_text

COMPONENTS = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "components"


@pytest.fixture()
def disk_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The reads that reached the disk: ``Path.read_text`` replaced by a recorder over the real one."""
    reads: list[Path] = []
    real = Path.read_text

    def counting(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
        reads.append(self)
        return real(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", counting)
    return reads


def write(path: Path, text: str, stamp: tuple[int, int] | None = None) -> None:
    """Write a file and, with ``stamp`` (seconds, nanoseconds), set its modification time for the test."""
    path.write_text(text, encoding="utf-8")
    if stamp is not None:
        moment = stamp[0] * 1_000_000_000 + stamp[1]
        os.utime(path, ns=(moment, moment))


def test_the_second_read_of_an_unchanged_file_does_not_touch_the_disk(tmp_path: Path, disk_reads: list[Path]) -> None:
    cache = FileContentCache()
    path = tmp_path / "data.json"
    write(path, '{"a": 1}')

    assert cache.read_text(path) == '{"a": 1}'
    assert cache.read_text(path) == '{"a": 1}'
    assert cache.read_text(str(path)) == '{"a": 1}'  # the same file spelled as a string is the same entry
    assert disk_reads == [path]


def test_a_rewritten_file_is_read_again(tmp_path: Path, disk_reads: list[Path]) -> None:
    cache = FileContentCache()
    path = tmp_path / "data.json"
    write(path, '{"a": 1}', stamp=(1_800_000_000, 0))
    assert cache.read_text(path) == '{"a": 1}'

    write(path, '{"a": 2}', stamp=(1_800_000_001, 0))  # an ETL wrote it: a later modification time
    assert cache.read_text(path) == '{"a": 2}'
    assert disk_reads == [path, path]


def test_a_file_that_grew_is_read_again_under_the_same_second(tmp_path: Path, disk_reads: list[Path]) -> None:
    """Two writes inside the resolution of the time stamp still part by their size."""
    cache = FileContentCache()
    path = tmp_path / "data.json"
    write(path, '{"a": 1}', stamp=(1_800_000_000, 0))
    cache.read_text(path)

    write(path, '{"a": 12}', stamp=(1_800_000_000, 0))
    assert cache.read_text(path) == '{"a": 12}'
    assert disk_reads == [path, path]


def test_a_file_that_vanished_raises_as_read_text_would_and_forgets_its_text(tmp_path: Path, disk_reads: list[Path]) -> None:
    cache = FileContentCache()
    path = tmp_path / "data.json"
    write(path, "first")
    cache.read_text(path)

    path.unlink()
    with pytest.raises(FileNotFoundError):
        cache.read_text(path)
    write(path, "second")  # a new file under the same name, with a new stamp
    assert cache.read_text(path) == "second"
    assert disk_reads == [path, path]


def test_the_least_recently_read_file_goes_first_when_the_cache_is_full(tmp_path: Path, disk_reads: list[Path]) -> None:
    cache = FileContentCache(max_entries=2)
    first, second, third = (tmp_path / f"{number}.json" for number in range(3))
    for path in (first, second, third):
        write(path, path.stem)
    cache.read_text(first)
    cache.read_text(second)
    cache.read_text(first)  # first is now the most recent: second is the one to go
    cache.read_text(third)
    assert len(disk_reads) == 3

    cache.read_text(first)
    cache.read_text(third)
    assert len(disk_reads) == 3  # both still cached
    cache.read_text(second)
    assert len(disk_reads) == 4  # second went to the disk again


def test_each_encoding_is_an_entry_of_its_own(tmp_path: Path, disk_reads: list[Path]) -> None:
    cache = FileContentCache()
    path = tmp_path / "data.txt"
    path.write_bytes("café".encode("latin-1"))

    assert cache.read_text(path, "latin-1") == "café"
    assert cache.read_text(path, "latin-1") == "café"
    assert len(disk_reads) == 1
    with pytest.raises(UnicodeDecodeError):  # the default encoding reads it again, and fails as read_text would
        cache.read_text(path)
    assert len(disk_reads) == 2


def test_a_slow_read_leaves_a_warning_with_its_milliseconds(tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The evidence the stalls of T-180 never had: the read that took four seconds says so, with its name."""
    cache = FileContentCache(slow_seconds=0.05)
    path = tmp_path / "big.json"
    write(path, "{}" * 300)  # 600 bytes
    clock = iter((0.0, 4.261))
    monkeypatch.setattr(cache_module, "time", SimpleNamespace(perf_counter=lambda: next(clock)))

    with caplog.at_level(logging.WARNING, logger=cache_module.logger.name):
        cache.read_text(path)

    assert "reading big.json took 4261 ms (0.6 KB)" in caplog.text


def test_a_quick_read_says_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileContentCache()
    clock = iter((0.0, 0.001))
    monkeypatch.setattr(cache_module, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    path = tmp_path / "quiet.json"
    write(path, "{}")

    with caplog.at_level(logging.WARNING, logger=cache_module.logger.name):
        cache.read_text(path)

    assert caplog.text == ""


def test_threads_reading_one_file_at_once_all_get_its_text(tmp_path: Path, disk_reads: list[Path]) -> None:
    """Flask answers each callback in a thread of its own: a miss shared by many threads reads, and nobody gets a torn entry."""
    cache = FileContentCache()
    path = tmp_path / "data.json"
    write(path, '{"a": 1}')
    answers: list[str] = []
    barrier = threading.Barrier(16)

    def worker() -> None:
        barrier.wait()
        answers.append(cache.read_text(path))

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert answers == ['{"a": 1}'] * 16
    assert len(disk_reads) >= 1


def test_the_dashboard_reads_through_one_cache_of_its_own(tmp_path: Path, disk_reads: list[Path]) -> None:
    path = tmp_path / "data.json"
    write(path, "shared")

    assert read_text(path) == "shared"
    assert read_text(path) == "shared"
    assert disk_reads == [path]


def test_a_loader_reads_its_file_once_for_two_renders(tmp_path: Path, disk_reads: list[Path]) -> None:
    """The changelog, which every layout render reads: two renders, one disk read, the same content."""
    path = tmp_path / "changelog.json"
    write(path, '{"version": "1.2.3", "entries": []}')

    assert changelog_modal.load_changelog(path) == {"version": "1.2.3", "entries": []}
    assert changelog_modal.load_changelog(path) == {"version": "1.2.3", "entries": []}
    assert disk_reads == [path]


def test_every_file_read_of_the_components_goes_through_the_cache() -> None:
    """A loader that reads its data file by itself again is the uncached one the row asked to put in common.

    Two files stay on the disk path on purpose: the saved stars and the custom shortcuts, which the dashboard
    itself writes, so that a write of its own is never answered from a stamp that has not moved yet. The run
    summaries of Metrics are read inside its own cache, stamped by a sweep of the directory.
    """
    written_by_the_dashboard = {"saved_items.py", "shortcuts_tab.py"}
    stragglers = [path.name for path in sorted(COMPONENTS.glob("*.py")) if path.name not in {"cache.py", *written_by_the_dashboard} and ".read_text(" in path.read_text(encoding="utf-8")]

    assert stragglers == [], f"read through shared.cache.read_text instead of Path.read_text: {stragglers}"
