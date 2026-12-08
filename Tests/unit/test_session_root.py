"""The project root of a test session is a folder of its own, never the checkout (T-461).

Until T-461 the conftest kept the suite from leaving anything under ``data/`` and ``logs/`` of the checkout and sent the
logs elsewhere, but it named no root: ``get_data_path()`` kept reading in the checkout, so in one that holds data (the
main one does) the tests read what the ETLs left, and a test outside ``Tests/etl/`` that built a ``BaseETL`` wrote its
folders there. ``pytest_configure`` names a temporary folder as the root before any module is imported (the paths of
``data_loader`` are built at import), and every reader follows it (T-323).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from src.config.settings import get_settings
from src.utils.file_system import FileSystemManager, find_project_root
from src.web.dashboard.utils import get_data_path
from src.web.dashboard.utils import get_project_root as dashboard_root

from Tests.conftest import REPO_ROOT

DECOY = "t461_decoy"


def _resolve(path: Path | str) -> Path:
    return Path(path).resolve()


def test_the_root_of_the_session_is_a_folder_outside_the_checkout():
    """The settings, the lookup, the manager and the dashboard all stand on one folder, and it is not the checkout."""
    named = _resolve(os.environ["WATCHTOWER_PROJECT_ROOT"])
    assert named.is_dir()
    assert named != _resolve(REPO_ROOT) and _resolve(REPO_ROOT) not in named.parents
    roots = [find_project_root(), get_settings().project_root, FileSystemManager().project_root, dashboard_root()]
    assert [_resolve(root) for root in roots] == [named] * 4, roots


def test_the_data_of_the_settings_is_under_that_folder():
    """``data_dir`` of the settings is under the root of the session, and neither it nor ``logs_dir`` is under the checkout.

    The logs go to a folder of their own (``_logs_elsewhere``, T-241): the path is absolute, so the root moves it not.
    """
    named = _resolve(os.environ["WATCHTOWER_PROJECT_ROOT"])
    settings = get_settings()
    data = _resolve(settings.data_dir)
    logs = _resolve(settings.logs_dir)
    assert data == named or named in data.parents
    for folder in (data, logs):
        assert folder != _resolve(REPO_ROOT) and _resolve(REPO_ROOT) not in folder.parents


def test_a_file_under_data_of_the_checkout_is_not_the_one_the_readers_look_for():
    """A file where an ETL of the checkout would have left it is not read: the path a reader builds is under the root of the session.

    The decoy is written under ``data/`` of the checkout and removed before the test ends, so the guard of the trees
    sees the checkout as it was, with or without a ``data/`` of its own.
    """
    data = REPO_ROOT / "data"
    data_was_there = data.is_dir()
    folder = data / DECOY
    folder.mkdir(parents=True, exist_ok=False)
    try:
        (folder / "latest.json").write_text(json.dumps({"decoy": True}), encoding="utf-8")
        looked = _resolve(get_data_path(DECOY, "latest.json"))
        assert not looked.exists()
        assert looked != _resolve(folder / "latest.json")
        assert _resolve(REPO_ROOT) not in looked.parents
    finally:
        (folder / "latest.json").unlink()
        folder.rmdir()
        if not data_was_there:
            data.rmdir()


def test_the_root_of_the_session_holds_a_copy_of_the_files_the_code_reads_by_their_name():
    """Three files of the repository are read by their name from the root: a copy of each is in the root of the session.

    ``changelog.json`` (the modal of the changelog), ``config/predefined_shortcuts.json`` (the tab of the shortcuts and
    the health monitor) and ``run_all_etl_orchestrator.py`` (the registry of the scripts, imported by its path). Under a
    root that holds none of them the registry read as unknown and the tests of those readers failed. A copy, and not
    the file: one that a test writes into is not the file of the repository.
    """
    named = _resolve(os.environ["WATCHTOWER_PROJECT_ROOT"])
    checkout = _resolve(REPO_ROOT)

    for relative in ("changelog.json", "config/predefined_shortcuts.json", "run_all_etl_orchestrator.py"):
        copy = named / relative
        assert copy.is_file() and checkout not in copy.parents, copy
        assert copy.read_bytes() == (checkout / relative).read_bytes(), relative

    from src.utils.etl_runs import registered_scripts
    from src.web.dashboard.components.changelog_modal import _changelog_path
    from src.web.dashboard.utils import get_config_path

    assert _resolve(_changelog_path()) == named / "changelog.json"
    assert _resolve(get_config_path("predefined_shortcuts.json")) == named / "config" / "predefined_shortcuts.json"
    assert registered_scripts(Path(os.environ["WATCHTOWER_PROJECT_ROOT"])) == registered_scripts(REPO_ROOT)
    assert registered_scripts(REPO_ROOT)  # the list is not empty: the comparison above says something
