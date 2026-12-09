"""The repositories' cache ends when the file changes, not only when its hour is over (T-197).

Measured on 2026-11-27: BaseRepository cached for 3600 s by the clock alone (CacheEntry.is_expired() asked datetime.utcnow() and
nothing else; get_last_modified() was never consulted), so after a cycle rewrote a file the tab kept the previous data for up to an
hour. Knowledge Garden puts a 60 s cache on top and Tech Radar a 300 s one; Games, Scavenging, Valencia Events, Aid, Shortcuts and
4chan read the repositories directly. The entry now remembers the version of the file it was read from (mtime in nanoseconds and
size) and a different one ends it early. A file that is gone keeps the cache until the TTL, as before.
Fixtures only: files written under tmp_path, the clock in the test's hand, nothing under data/.

What a repository says of a file it cannot read is read here too (T-454): one line, at DEBUG, and an error whose message
carries what ``error_text`` keeps of what failed.
"""

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import requests

from src.repositories import base_repository
from src.repositories.base_repository import BaseRepository, DataFrameRepository, RepositoryError


class ListRepository(BaseRepository[list]):
    """The smallest concrete repository: a JSON list read as it is, counting its reads."""

    def __init__(self, path, **kwargs):
        super().__init__(data_path=path, **kwargs)
        self.reads = 0

    def transform_data(self, raw_data):
        """The list as it came from the file."""
        return raw_data

    def _load_from_file(self):
        self.reads += 1
        return super()._load_from_file()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The module's clock in the test's hand: it asks ``utc_now()`` for the time (T-243: no more ``datetime.utcnow()``)."""
    hand = SimpleNamespace(now=datetime(2026, 11, 27, 23, 0, 0))
    monkeypatch.setattr(base_repository, "utc_now", lambda: hand.now)
    return hand


def _write(path, rows) -> None:
    path.write_text(json.dumps(rows), encoding="utf-8")


def _write_same_time(path, before, rows) -> None:
    """Rewrite the file and put its modification time back where it was."""
    _write(path, rows)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def test_a_rewritten_file_is_read_again_within_the_hour(tmp_path) -> None:
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)
    assert repo.get() == [{"title": "Old deal"}]

    _write(path, [{"title": "Old deal"}, {"title": "New deal"}])  # the cycle wrote the file

    assert repo.get() == [{"title": "Old deal"}, {"title": "New deal"}]
    assert repo.reads == 2


def test_the_modification_time_of_a_file_comes_with_its_zone(tmp_path) -> None:
    """An instant with its zone (UTC): given without one, a reader took it for the local time of the machine, an hour off (T-390)."""
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])

    modified = ListRepository(path).get_last_modified()

    assert modified is not None and modified.utcoffset() == timedelta(0)
    assert modified == datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    assert ListRepository(tmp_path / "missing.json").get_last_modified() is None


def test_an_untouched_file_is_read_once(tmp_path) -> None:
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)

    first = repo.get()

    assert repo.get() is first
    assert repo.reads == 1


def test_the_time_alone_tells_a_rewritten_file_apart(tmp_path) -> None:
    """A pipeline may write the same bytes: the size would not move, the modification time does."""
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)
    first = repo.get()

    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000_000))

    second = repo.get()
    assert second == first and second is not first
    assert repo.reads == 2


def test_the_size_alone_tells_a_rewritten_file_apart(tmp_path) -> None:
    """A file system that keeps the same time when a file is rewritten within one tick still changes the size."""
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)
    first = repo.get()

    _write_same_time(path, path.stat(), [{"title": "Old deal"}, {"title": "New deal"}])

    second = repo.get()
    assert len(second) == 2 and second is not first
    assert repo.reads == 2


def test_a_deleted_file_keeps_serving_what_was_read_until_the_hour(tmp_path, clock) -> None:
    """Gone is not changed: the last good data is shown until the TTL, as before."""
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)
    first = repo.get()

    path.unlink()

    assert repo.get() is first
    assert repo.reads == 1
    clock.now += timedelta(hours=2)
    with pytest.raises(RepositoryError):
        repo.get()


def test_the_hour_still_ends_the_cache(tmp_path, clock) -> None:
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)
    first = repo.get()

    clock.now += timedelta(hours=2)

    second = repo.get()
    assert second == first and second is not first
    assert repo.reads == 2


def test_the_refresh_button_still_reads_again(tmp_path) -> None:
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path)

    repo.get()
    repo.get(force_refresh=True)

    assert repo.reads == 2


def test_without_cache_nothing_is_kept(tmp_path) -> None:
    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = ListRepository(path, enable_cache=False)

    first = repo.get()
    second = repo.get()

    assert second == first and second is not first
    assert repo.reads == 2


def test_a_csv_repository_is_told_apart_the_same_way(tmp_path) -> None:
    """The subclasses inherit it: a DataFrame repository over CSV."""
    path = tmp_path / "coins.csv"
    path.write_text("name\nBitcoin\n", encoding="utf-8")
    repo = DataFrameRepository(path)
    assert len(repo.get()) == 1

    path.write_text("name\nBitcoin\nEther\n", encoding="utf-8")

    assert len(repo.get()) == 2


class EmptyableRepository(ListRepository):
    """An optional repository: nothing saved yet reads as an empty list."""

    def load_empty(self):
        return []


def test_an_optional_file_that_is_not_there_yet_is_empty_not_an_error(tmp_path, caplog) -> None:
    """A file nothing has been saved under yet is the normal case, not a failure (T-270).

    Until T-270 the custom shortcuts repository logged an ERROR on every start of the dashboard, because the
    user's file does not exist until the first shortcut is saved. Nothing is cached on the way: the first save
    shows at the next call.
    """
    path = tmp_path / "custom.json"
    repo = EmptyableRepository(path, optional=True)

    with caplog.at_level(logging.DEBUG):
        assert repo.get() == []
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert repo._cache is None, "an empty result must not be cached: the first save would not show until the hour was over"
    assert repo.reads == 0

    _write(path, [{"title": "First shortcut"}])
    assert repo.get() == [{"title": "First shortcut"}]
    assert repo.reads == 1


def test_a_missing_file_still_fails_unless_the_repository_says_it_is_optional(tmp_path) -> None:
    """Only ``optional=True`` with a shape for "nothing" turns a missing file into an empty value."""
    with pytest.raises(RepositoryError):
        ListRepository(tmp_path / "missing.json").get()
    with pytest.raises(RepositoryError):  # optional, but the subclass never said what "nothing" looks like
        ListRepository(tmp_path / "missing.json", optional=True).get()
    with pytest.raises(FileNotFoundError):  # a direct read still says the file is not there
        EmptyableRepository(tmp_path / "missing.json", optional=True).load_data()


def test_the_custom_shortcuts_are_optional_and_the_catalog_is_not(tmp_path, caplog) -> None:
    """The tab's two repositories: the user's file may be missing, the catalog may not (T-270)."""
    from src.web.dashboard.components import shortcuts_tab

    assert shortcuts_tab.custom_shortcuts_repo.optional is True
    assert shortcuts_tab.predefined_shortcuts_repo.optional is False

    not_saved_yet = shortcuts_tab.ShortcutsRepository(str(tmp_path / "shortcuts" / "custom_shortcuts.json"), optional=True)
    with caplog.at_level(logging.DEBUG):
        assert not_saved_yet.get() == {}
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert shortcuts_tab.predefined_shortcuts_repo.get(), "the predefined catalog is a tracked file and must load"


def test_the_catalog_is_code_and_ships_with_it() -> None:
    """The catalog lives under config/, which the deploy ships; under data/ it never reached production (T-337).

    A deploy does not write the data volume, and in the container the volume hides ``/app/data`` of the image: the
    tracked file stayed at its copy of 2025-11 in production while the repository gained twenty shortcuts.
    """
    from deployment import deploy
    from src.web.dashboard.components import shortcuts_tab

    path = shortcuts_tab.predefined_shortcuts_repo.data_path.resolve()
    assert path.parts[-2:] == ("config", "predefined_shortcuts.json")
    assert "config" in deploy.INCLUDE_PATHS and "data" not in deploy.INCLUDE_PATHS
    assert "Valencia Tech" in shortcuts_tab.predefined_shortcuts_repo.get(), "a category of 2026-04, one of those production lacked"


# --- What a repository says of a file it cannot read (T-454) ---
# It wrote an ERROR line of its own and raised a RepositoryError that carried the message of the error as it came; the tab that
# caught it wrote its own line: two ERROR lines per unreadable file, and the first with the raw message. The tab's line stays the
# one: the repository's says the same at DEBUG, and the error it raises names the class of what failed.


def _said(caplog, name: str) -> list[tuple[int, str]]:
    """What the logger ``name`` wrote: (level, message)."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == name]


def _what_json_says_of(text: str) -> str:
    """The class of the JSON error and its words, as a repository writes them since T-454."""
    with pytest.raises(json.JSONDecodeError) as decode_error:
        json.loads(text)
    return f"JSONDecodeError: {decode_error.value}"


def test_a_file_that_cannot_be_read_is_one_debug_line_and_an_error_that_names_what_failed(tmp_path, caplog) -> None:
    """And the path once: the read says it, and ``get()`` wrapped its error again with the path in front (found while integrating T-454)."""
    path = tmp_path / "deals.json"
    path.write_text("{not json", encoding="utf-8")
    repo = ListRepository(path)
    failed = f"Failed to read file {path}: {_what_json_says_of('{not json')}"

    with caplog.at_level(logging.DEBUG), pytest.raises(RepositoryError) as raised:
        repo.get()

    assert _said(caplog, repo._logger.name) == [(logging.INFO, f"Loading data from {path}"), (logging.DEBUG, failed)]
    assert str(raised.value) == failed and str(raised.value).count(str(path)) == 1
    assert isinstance(raised.value.__cause__, json.JSONDecodeError)  # what the JSON module raised, beneath the error of the repository


def test_the_repository_writes_no_line_at_warning_or_above_for_a_file_it_cannot_read(tmp_path, caplog) -> None:
    """One ERROR line per unreadable file, and it is the tab's: a broken file and a missing one are said at DEBUG here (T-454)."""
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    said_as = ListRepository(tmp_path / "none.json")._logger.name  # read off the class, never typed (T-491): the path of its module since T-497
    with caplog.at_level(logging.DEBUG):
        for repo in (ListRepository(broken), ListRepository(tmp_path / "missing.json")):
            with pytest.raises(RepositoryError):
                repo.get()

    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING] == []
    assert [message for level, message in _said(caplog, said_as) if level == logging.DEBUG] == [
        f"Failed to read file {broken}: {_what_json_says_of('{not json')}",
        f"Failed to load data from {tmp_path / 'missing.json'}: FileNotFoundError",  # its message only repeated the path that opens this one
    ]


def test_a_failed_request_inside_a_repository_is_named_by_its_class_in_the_line_and_in_the_error(tmp_path, caplog) -> None:
    """No repository asks anything today; should one fail as a request fails, the message names its class and keeps nothing of
    its address (T-410)."""
    address = "https://example.invalid/catalog.json?key=NOT-A-REAL-KEY"  # made up for this test

    class AskingRepository(ListRepository):
        """Its transform fails as a request fails."""

        def transform_data(self, raw_data):
            raise requests.exceptions.ConnectionError(f"Failed to establish a new connection to {address}")

    path = tmp_path / "deals.json"
    _write(path, [{"title": "Old deal"}])
    repo = AskingRepository(path)

    with caplog.at_level(logging.DEBUG), pytest.raises(RepositoryError) as raised:
        repo.get()

    assert _said(caplog, repo._logger.name) == [(logging.INFO, f"Loading data from {path}"), (logging.DEBUG, f"Failed to load data from {path}: ConnectionError")]
    assert str(raised.value) == f"Failed to load data from {path}: ConnectionError"
    assert address not in caplog.text + str(raised.value) and "NOT-A-REAL-KEY" not in caplog.text + str(raised.value)
