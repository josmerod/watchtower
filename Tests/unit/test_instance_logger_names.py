"""The name of a logger that a class builds for each of its instances (T-497): the dotted path of the module of its class, first.

Seven loggers in six files took a name built at run time: the name of the class alone (``KnowledgeGardenRepository``), a prefix
and the name of the instance (``Watcher_arxiv``, ``NLP_arxiv_classifier``), a prefix and the name of a manager
(``RepositoryManager.courses``), or a prefix in front of the path of the module (``watchtower.src.utils.backup_utils``). In the
common log no line said which module spoke, and no guard read them: a literal is all the guard of T-472 reads.

An instance logger names now the path of the module of its class, and after it what tells one instance from another: the name
the instance was given, or the name of its class where it has none. The record of a line carries the name. The two utilities
name their path like every module. The scripts of the root and of ``scripts/`` are read by the guard of
``Tests/unit/test_etl_logger_names.py`` since T-497.

Nothing is read or written under the checkout's ``data/``: every object is built under ``tmp_path``, and nothing is asked of the
network.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

import src.utils.file_system as file_system
from src.repositories import base_repository, repository_manager
from src.repositories.repository_manager import AggregatedRepository, RepositoryManager
from src.utils import backup_utils, snapshot_retention
from src.utils.nlp_classifier import NLPContentClassifier
from src.watchers import arxiv_watcher, base_watcher
from src.watchers.arxiv_watcher import ArxivWatcher
from src.web.dashboard.components import fourchan_tab, knowledge_garden_tab

NAME = "made_up"


class Repository(base_repository.BaseRepository[list[dict[str, Any]]]):
    """A repository of the test: where its logger says it is from is the question."""

    def _load_from_file(self) -> Any:
        return []

    def transform_data(self, raw_data: Any) -> list[dict[str, Any]]:
        return list(raw_data)


class Watcher(base_watcher.BaseWatcher):
    """A watcher of the test, as ``Tests/unit/test_base_watcher_log_types.py`` builds one."""

    def extract_value(self, html_content: str) -> str:
        return "a value"

    def has_changed(self, old_value: Any, new_value: Any) -> bool:
        return old_value != new_value


@pytest.fixture
def under_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path an object built in a test resolves lands under ``tmp_path``, and no folder is made for it."""
    monkeypatch.setattr(base_watcher, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(base_watcher, "ensure_directories", lambda asked: None)
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


def test_the_logger_of_a_repository_names_the_module_of_its_class_and_the_class() -> None:
    """The path is the one of the class that asks, not the one of the base: a repository of a tab names its tab."""
    repository = Repository(Path("nothing.json"), optional=True)
    assert repository._logger.name == f"{Repository.__module__}.Repository"
    garden = knowledge_garden_tab.KnowledgeGardenRepository("missing.json", optional=True)
    assert garden._logger.name == f"{knowledge_garden_tab.__name__}.KnowledgeGardenRepository"
    assert fourchan_tab.FourChanRepository()._logger.name == f"{fourchan_tab.__name__}.FourChanRepository"


def test_a_line_of_a_repository_carries_the_name_of_its_module(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """In the common log the line says which module spoke: the record carries the whole name."""
    repository = Repository(tmp_path / "nothing.json")
    caplog.set_level(logging.DEBUG, logger=repository._logger.name)

    assert repository.get(force_refresh=True) == []

    lines = [record for record in caplog.records if "nothing.json" in record.getMessage()]
    assert lines and {record.name for record in lines} == {repository._logger.name}


def test_the_logger_of_a_watcher_names_the_module_of_its_class_and_the_watcher(under_tmp: Path) -> None:
    """The lines of the watchers came under ``Watcher_<name>``: the module of the watcher is said now, before its name."""
    watcher = Watcher(name=NAME, url="https://example.invalid/page")
    assert watcher.logger.name == f"{Watcher.__module__}.{NAME}"
    assert ArxivWatcher(name=NAME).logger.name == f"{arxiv_watcher.__name__}.{NAME}"


def test_the_loggers_of_the_managers_name_the_module_the_class_and_the_name() -> None:
    """What named them before stays, after the path: the class, and the name each was given."""
    assert RepositoryManager("courses")._logger.name == f"{repository_manager.__name__}.RepositoryManager.courses"
    assert AggregatedRepository("news", {})._logger.name == f"{repository_manager.__name__}.AggregatedRepository.news"


def test_the_logger_of_the_classifier_names_its_module_and_the_classifier(under_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(NLPContentClassifier, "_download_nltk_resources", lambda self: None)  # nothing is asked of the index of NLTK

    assert NLPContentClassifier(NAME).logger.name == f"{NLPContentClassifier.__module__}.{NAME}"


def test_the_two_utilities_name_their_path_like_every_module() -> None:
    """``watchtower.src.utils.backup_utils`` carried a prefix in front of its path; and the retention, that the orchestrator runs
    as a module, wrote under ``watchtower.__main__``."""
    assert backup_utils.module_logger.name == backup_utils.__name__
    assert snapshot_retention.logger.name == snapshot_retention.__name__
