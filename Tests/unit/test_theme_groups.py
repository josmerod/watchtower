"""Tests for the groups the goldigging YouTube ETL is run in, one process per group (T-174).

``theme_groups.GROUPS`` says which themes of ``channels.json`` one process fetches together, and each group has an entry script
that calls the ETL's ``main`` with the group's themes and the group's own state file. The guard here is the point of the
module: a theme added to ``channels.json`` and to no group would never be fetched once the orchestrator runs the groups, so
this file fails until it has a group.

Reads the real ``channels.json`` and the real entry scripts: tracked files, not data. No network: the one test that runs an
entry script replaces ``main`` with a function that records its arguments.
"""

import importlib
import logging
import runpy
from pathlib import Path

import pytest

import src.etl.goldigging.goldigging_youtube_posts as etl
from src.etl.goldigging import channel_topics, theme_groups
from src.etl.goldigging.channel_topics import load_channel_topics
from src.etl.goldigging.theme_groups import GROUPS, coverage_problems

GOLDIGGING_DIR = Path(theme_groups.__file__).resolve().parent


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    """A temporary project root for the ETL's paths: no test reads or writes a ``data/`` folder."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def real_file() -> None:
    """The real channels.json behind ``coverage_problems()``, read afresh."""
    channel_topics._read_topics.cache_clear()
    yield
    channel_topics._read_topics.cache_clear()


@pytest.fixture
def recorded_main(monkeypatch) -> list[tuple]:
    """``main`` replaced by a function that records how it was called."""
    calls: list[tuple] = []
    monkeypatch.setattr(etl, "main", lambda *args, **kwargs: calls.append((args, kwargs)))
    return calls


def _run_entry(group: str, monkeypatch) -> dict:
    """Run a group's entry script as ``__main__``; returns the names it bound at module level."""
    return runpy.run_path(str(GOLDIGGING_DIR / theme_groups.entry_script(group)), run_name="__main__")


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


def test_every_theme_of_the_real_file_belongs_to_exactly_one_group(real_file):
    """The guard: a theme of channels.json that is in no group would never be fetched, one in two groups twice."""
    assert coverage_problems() == []
    grouped = [theme for themes in GROUPS.values() for theme in themes]
    assert sorted(grouped) == sorted(load_channel_topics())


def test_a_group_holds_main_themes_only_or_daily_themes_only(real_file):
    """A main theme is fetched every cycle and a daily one once a day: a group mixes them only to confuse its own cadence."""
    assert GROUPS
    for group, themes in GROUPS.items():
        main = [channel_topics.is_main_theme(theme) for theme in themes]
        if group.startswith(theme_groups.MAIN_GROUP_PREFIX):
            assert all(main), group
        elif group.startswith(theme_groups.DAILY_GROUP_PREFIX):
            assert not any(main), group
        else:
            raise AssertionError(f"{group}: a group is named {theme_groups.MAIN_GROUP_PREFIX}* or {theme_groups.DAILY_GROUP_PREFIX}*")


def test_every_group_is_a_module_name_and_lists_its_themes_once():
    """The entry script of a group is ``goldigging_youtube_<group>.py``: the group has to be a module name."""
    for group, themes in GROUPS.items():
        assert group.isidentifier() and themes and len(set(themes)) == len(themes), group


def test_a_theme_in_no_group_is_named_with_what_it_costs(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}, "zz-new": {"description": "n", "channels": []}}
    with monkeypatch.context() as patch:
        patch.setattr(theme_groups, "GROUPS", {"main_1": ("aa-dev",)})

        assert coverage_problems(topics) == ["Tema zz-new: no está en ningún grupo, no se descargaría nunca; añádelo a un grupo en theme_groups.GROUPS"]


def test_a_theme_in_two_groups_is_named_with_both(monkeypatch):
    topics = {"zz-x": {"description": "x", "channels": []}}
    with monkeypatch.context() as patch:
        patch.setattr(theme_groups, "GROUPS", {"daily_1": ("zz-x",), "daily_2": ("zz-x",), "daily_3": ("zz-x",)})

        assert coverage_problems(topics) == ["Tema zz-x: está en 3 grupos (daily_1, daily_2, daily_3), se descargaría una vez por grupo"]


def test_a_theme_a_group_lists_that_the_file_no_longer_has_is_named(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}}
    with monkeypatch.context() as patch:
        patch.setattr(theme_groups, "GROUPS", {"main_1": ("aa-dev", "zz-gone")})

        assert coverage_problems(topics) == ["Tema zz-gone: está en el grupo main_1 pero ya no está en channels.json"]


def test_the_real_file_is_read_when_no_table_is_given(monkeypatch):
    seen = []

    def loader():
        seen.append(1)
        return {"aa-dev": {"description": "d", "channels": []}}

    with monkeypatch.context() as patch:
        patch.setattr(theme_groups, "load_channel_topics", loader)
        patch.setattr(theme_groups, "GROUPS", {"main_1": ("aa-dev",)})
        assert coverage_problems() == [] and seen == [1]


# ---------------------------------------------------------------------------
# The state file and the entry scripts
# ---------------------------------------------------------------------------


def test_the_state_file_of_a_group_is_an_etl_state_json_in_a_folder_of_its_own(project):
    """Named like the single-process file, so retention protects it by name; in a folder of its own, so no two groups share a path."""
    name = etl.group_state_file("main_1")
    assert name == "etl_state/main_1/etl_state.json" and Path(name).name == etl.STATE_FILE_NAME
    assert etl.fetch_state_path(name) == project / "data" / "youtube" / "etl_state" / "main_1" / "etl_state.json"
    assert etl.fetch_state_path() == project / "data" / "youtube" / "etl_state.json"  # the single-process path is the default


def test_every_group_has_its_entry_script_and_no_script_names_no_group():
    """One script per group, next to the single-process ETL; a leftover script of a group that no longer exists would be listed nowhere."""
    scripts = sorted(path.name for path in GOLDIGGING_DIR.glob("goldigging_youtube_*.py") if path.name != "goldigging_youtube_posts.py")
    assert scripts == sorted(theme_groups.entry_script(group) for group in GROUPS)


def test_each_entry_script_calls_main_with_its_groups_themes_and_state_file(monkeypatch, recorded_main):
    for group in GROUPS:
        recorded_main.clear()
        names = _run_entry(group, monkeypatch)

        assert names["GROUP"] == group
        assert recorded_main == [((), {"topics": list(GROUPS[group]), "state_file": etl.group_state_file(group), "due_only": True})]


def test_an_entry_script_exits_non_zero_when_a_theme_is_in_no_group_but_runs_all_the_same(monkeypatch, recorded_main, caplog):
    """The data is fetched first; the failure comes after, so the orchestrator counts the script as failed and someone looks."""
    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stopped:
        patch.setattr(theme_groups, "coverage_problems", lambda topics=None: ["Tema zz-new: no está en ningún grupo, no se descargaría nunca; añádelo a un grupo en theme_groups.GROUPS"])
        _run_entry(next(iter(GROUPS)), monkeypatch)
    assert stopped.value.code == 1
    assert len(recorded_main) == 1 and "Tema zz-new: no está en ningún grupo" in caplog.text


def test_importing_an_entry_script_runs_nothing(monkeypatch, recorded_main):
    for group in GROUPS:
        importlib.import_module(f"src.etl.goldigging.goldigging_youtube_{group}")
    assert recorded_main == []
