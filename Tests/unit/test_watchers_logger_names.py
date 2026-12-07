"""The name a watcher script gives its logger: its own dotted path.

A script that has an entry point is run by its path, and there ``__name__`` is ``__main__``: in the common log its
lines would carry no module, and two scripts would share one name. Such a script names its logger with its own dotted
path (T-388, for the scripts of the cycle). Under ``src/watchers/`` three named it by hand: ``run_watcher.py``
``WatcherRunner``, and the two scripts of the cycle ``CoursesWatcher`` and ``DataFreshnessWatcher``. Each takes its
path now. These tests read the name off the logger of each module and off a record that one of its lines sends.

``update_ms_skills.py`` names its logger ``MSSkillsUpdater`` too, and is not read here: nothing imports it outside
Tests, and it is a candidate for retirement, not a module to repair.

Nothing is read under the checkout's ``data/``: the files are under ``tmp_path``.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from src.watchers import run_watcher


def _runner_line(tmp_path: Path) -> tuple[int, str]:
    """A name no watcher has: ``get_watcher_instance`` answers None and says so at ERROR."""
    assert run_watcher.get_watcher_instance("made-up") is None
    return logging.ERROR, "Unknown watcher: made-up"


def _courses_line(tmp_path: Path) -> tuple[int, str]:
    """A catalog that is a JSON object and not a list: the loader says so and treats the provider as missing."""
    from src.watchers import courses_watcher

    path = tmp_path / courses_watcher.COURSE_SOURCES["aws_skill_builder"]["path"]
    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")
    assert courses_watcher.load_catalogs(tmp_path) == ({}, list(courses_watcher.COURSE_SOURCES))
    return logging.WARNING, f"Catalog {path} is not a JSON list — treating aws_skill_builder as missing"


def _freshness_line(tmp_path: Path) -> tuple[int, str]:
    """A file that cannot be read dates nothing: the reader says so and answers None."""
    from src.watchers import data_freshness_watcher

    assert data_freshness_watcher.newest_item_epoch(tmp_path / "nothing.json", "published_at") is None
    return logging.WARNING, "Could not read nothing.json to date its content"


# Each script: its dotted path, and a call of it that sends one line through the logger of the module.
CASES: list[tuple[str, Callable[[Path], tuple[int, str]]]] = [
    ("src.watchers.run_watcher", _runner_line),
    ("src.watchers.courses_watcher", _courses_line),
    ("src.watchers.data_freshness_watcher", _freshness_line),
]


def _module(dotted: str) -> ModuleType:
    return importlib.import_module(dotted)


@pytest.mark.parametrize(("dotted", "sends_a_line"), CASES, ids=[dotted for dotted, _ in CASES])
def test_the_logger_of_the_module_carries_its_path(dotted: str, sends_a_line: Callable[[Path], tuple[int, str]]) -> None:
    """The logger the module takes at import is named with its path, and with nothing else."""
    assert _module(dotted).logger.name == dotted


@pytest.mark.parametrize(("dotted", "sends_a_line"), CASES, ids=[dotted for dotted, _ in CASES])
def test_a_line_of_the_module_is_sent_under_its_path(dotted: str, sends_a_line: Callable[[Path], tuple[int, str]], tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The record of a line of the module carries the path: in the common log, the line says which module spoke.

    The level and the words of the line are the ones they always were.
    """
    module = _module(dotted)
    caplog.set_level(logging.INFO, logger=module.logger.name)

    level, message = sends_a_line(tmp_path)

    assert [(record.levelno, record.getMessage()) for record in caplog.records if record.getMessage() == message] == [(level, message)]
    assert {record.name for record in caplog.records if record.getMessage() == message} == {dotted}
