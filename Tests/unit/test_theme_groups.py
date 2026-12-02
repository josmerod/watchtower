"""Tests for the groups the goldigging YouTube ETL is run in, one process per group (T-174, T-327).

``theme_groups.GROUPS`` says which themes of ``channels.json`` one process fetches together, and each group has an entry script
that calls the ETL's ``main`` with the group's themes, the group's own state file and the shards it fetches. The guard here is
the point of the module: a theme added to ``channels.json`` and to no group would never be fetched once the orchestrator runs
the groups, so this file fails until it has a group.

A theme in ``theme_groups.SHARDS`` costs more than one process should spend alone (aa-dev: 981 to 1,031 s a cycle, measured
on 2026-12-02), so its channels are dealt among its shards and each shard is a group of its own. The guard fails until every
shard of it has a group, and while a group still holds the theme whole.

Reads the real ``channels.json`` and the real entry scripts: tracked files, not data. No network: the tests that run an
entry script replace ``main`` with a function that records its arguments or returns a code.
"""

import importlib
import logging
from contextlib import contextmanager
from pathlib import Path

import pytest

import src.etl.goldigging.goldigging_youtube_posts as etl
from src.etl.goldigging import channel_topics, theme_groups
from src.etl.goldigging.channel_topics import load_channel_topics
from src.etl.goldigging.theme_groups import GROUPS, SHARDS, Part, coverage_problems, entry_script, shard_requests, themes_of

GOLDIGGING_DIR = Path(theme_groups.__file__).resolve().parent

NO_GROUP = "no está en ningún grupo, no se descargaría nunca; añádelo a un grupo en theme_groups.GROUPS"
TWO_GROUPS = "está en 3 grupos (daily_1, daily_2, daily_3), se descargaría una vez por grupo"
SHARDS_MISSING = "se parte en 2 fragmentos en theme_groups.SHARDS pero los grupos dan {found}; hace falta un grupo por fragmento, del 0 al 1"
TWICE = "está dos veces en el grupo {group}, y una ejecución solo descarga una de sus partes"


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


@contextmanager
def _groups(monkeypatch, groups: dict[str, tuple[Part, ...]], shards: dict[str, int] | None = None):
    """``GROUPS`` and ``SHARDS`` replaced for the ``with`` block: nothing is sharded unless the test says so."""
    with monkeypatch.context() as patch:
        patch.setattr(theme_groups, "GROUPS", groups)
        patch.setattr(theme_groups, "SHARDS", shards or {})
        yield


def _run_entry(group: str) -> tuple[dict, int]:
    """Run a group's entry script as ``__main__``: the names it bound at module level, and the code it exited with."""
    path = GOLDIGGING_DIR / entry_script(group)
    namespace = {"__name__": "__main__"}
    with pytest.raises(SystemExit) as stopped:  # every entry script ends with ``raise SystemExit``, so ``runpy.run_path`` returns nothing
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
    return namespace, stopped.value.code


# ---------------------------------------------------------------------------
# The guard: every theme fetched once, whole or in every shard
# ---------------------------------------------------------------------------


def test_every_theme_of_the_real_file_is_in_exactly_one_group_whole_or_in_every_shard(real_file):
    """The guard: a theme of channels.json that is in no group would never be fetched, one in two groups twice, a shard without a group never."""
    themes = load_channel_topics()
    assert coverage_problems() == []
    for theme in themes:
        shards = [part.shard for parts in GROUPS.values() for part in parts if part.theme == theme]
        expected = list(range(SHARDS[theme])) if theme in SHARDS else [None]
        assert sorted(shards, key=str) == expected, theme


def test_the_shards_of_the_real_theme_are_two_groups_that_together_hold_every_channel(real_file):
    """aa-dev alone took a whole process for close to a thousand seconds a cycle: in two shards, each of its channels in one."""
    channels = load_channel_topics()["aa-dev"]["channels"]
    assert SHARDS == {"aa-dev": 2}
    assert themes_of("main_0") == themes_of("main_1") == ["aa-dev"]
    assert shard_requests("main_0") == {"aa-dev": (0, 2)} and shard_requests("main_1") == {"aa-dev": (1, 2)}
    assert shard_requests("main_2") == {} and "aa-dev" not in themes_of("main_2")  # the group that held it whole keeps the other four main themes

    first = etl.channels_of_shard(channels, *shard_requests("main_0")["aa-dev"])
    second = etl.channels_of_shard(channels, *shard_requests("main_1")["aa-dev"])
    assert first == channels[0::2] and second == channels[1::2]  # dealt by place: a channel goes to the same shard on every run
    assert len(first) + len(second) == len(set(first) | set(second)) == len(channels)


def test_a_group_holds_main_themes_only_or_daily_themes_only(real_file):
    """A main theme is fetched every cycle and a daily one once a day: a group mixes them only to confuse its own cadence."""
    assert GROUPS
    for group in GROUPS:
        main = [channel_topics.is_main_theme(theme) for theme in themes_of(group)]
        if group.startswith(theme_groups.MAIN_GROUP_PREFIX):
            assert all(main), group
        elif group.startswith(theme_groups.DAILY_GROUP_PREFIX):
            assert not any(main), group
        else:
            raise AssertionError(f"{group}: a group is named {theme_groups.MAIN_GROUP_PREFIX}* or {theme_groups.DAILY_GROUP_PREFIX}*")


def test_every_group_is_a_module_name_and_lists_each_theme_once():
    """The entry script of a group is ``goldigging_youtube_<group>.py``: the group has to be a module name, and a theme one part in it."""
    for group, parts in GROUPS.items():
        assert group.isidentifier() and parts and len({part.theme for part in parts}) == len(parts), group


def test_a_theme_in_no_group_is_named_with_what_it_costs(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}, "zz-new": {"description": "n", "channels": []}}
    with _groups(monkeypatch, {"main_1": (Part("aa-dev"),)}):
        assert coverage_problems(topics) == [f"Tema zz-new: {NO_GROUP}"]


def test_a_theme_in_two_groups_is_named_with_both(monkeypatch):
    topics = {"zz-x": {"description": "x", "channels": []}}
    with _groups(monkeypatch, {"daily_1": (Part("zz-x"),), "daily_2": (Part("zz-x"),), "daily_3": (Part("zz-x"),)}):
        assert coverage_problems(topics) == [f"Tema zz-x: {TWO_GROUPS}"]


def test_a_theme_a_group_lists_that_the_file_no_longer_has_is_named(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}}
    with _groups(monkeypatch, {"main_1": (Part("aa-dev"), Part("zz-gone"))}):
        assert coverage_problems(topics) == ["Tema zz-gone: está en el grupo main_1 pero ya no está en channels.json"]


def test_the_real_file_is_read_when_no_table_is_given(monkeypatch):
    seen = []

    def loader():
        seen.append(1)
        return {"aa-dev": {"description": "d", "channels": []}}

    with _groups(monkeypatch, {"main_1": (Part("aa-dev"),)}):
        monkeypatch.setattr(theme_groups, "load_channel_topics", loader)
        assert coverage_problems() == [] and seen == [1]


def test_a_theme_in_two_parts_of_one_group_is_named(monkeypatch):
    """A run fetches one part of a theme and drops the other: the second part needs a group of its own."""
    topics = {"aa-dev": {"description": "d", "channels": []}, "zz-x": {"description": "x", "channels": []}}
    with _groups(monkeypatch, {"main_0": (Part("aa-dev", 0), Part("aa-dev", 1), Part("zz-x"), Part("zz-x"))}):
        assert coverage_problems(topics) == [f"Tema aa-dev: {TWICE.format(group='main_0')}", f"Tema zz-x: {TWICE.format(group='main_0')}"]


# ---------------------------------------------------------------------------
# The guard: a theme in shards
# ---------------------------------------------------------------------------


def test_a_theme_in_shards_whose_parts_are_not_all_in_a_group_is_named(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}}
    with _groups(monkeypatch, {"main_0": (Part("aa-dev", 0),)}, {"aa-dev": 2}):
        assert coverage_problems(topics) == [f"Tema aa-dev: {SHARDS_MISSING.format(found='[0]')}"]


def test_a_theme_that_a_group_holds_whole_and_another_holds_as_a_shard_is_named(monkeypatch):
    """Two processes would fetch it, one the whole of it and one a shard: not the split ``SHARDS`` describes, and said once."""
    topics = {"aa-dev": {"description": "d", "channels": []}}
    with _groups(monkeypatch, {"main_0": (Part("aa-dev", 0),), "main_1": (Part("aa-dev"),)}, {"aa-dev": 2}):
        assert coverage_problems(topics) == [f"Tema aa-dev: {SHARDS_MISSING.format(found='[0, None]')}"]


def test_a_shard_that_two_groups_would_fetch_is_named_once(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}}
    with _groups(monkeypatch, {"main_0": (Part("aa-dev", 0),), "main_1": (Part("aa-dev", 0),)}, {"aa-dev": 2}):
        assert coverage_problems(topics) == [f"Tema aa-dev: {SHARDS_MISSING.format(found='[0, 0]')}"]


def test_a_theme_in_shards_that_no_group_holds_is_named_twice_once_for_each_rule(monkeypatch):
    """Left out of ``GROUPS`` while ``SHARDS`` still names it: both rules see it, and the entry scripts say both."""
    topics = {"aa-dev": {"description": "d", "channels": []}, "aa-economics": {"description": "e", "channels": []}}
    with _groups(monkeypatch, {"main_2": (Part("aa-economics"),)}, {"aa-dev": 2}):
        assert coverage_problems(topics) == [f"Tema aa-dev: {NO_GROUP}", f"Tema aa-dev: {SHARDS_MISSING.format(found='[]')}"]


def test_a_theme_of_shards_that_the_file_no_longer_has_is_still_named(monkeypatch):
    topics = {"aa-economics": {"description": "e", "channels": []}}
    with _groups(monkeypatch, {"main_2": (Part("aa-economics"),)}, {"aa-dev": 2}):
        assert coverage_problems(topics) == [f"Tema aa-dev: {SHARDS_MISSING.format(found='[]')}"]


# ---------------------------------------------------------------------------
# The state file and the entry scripts
# ---------------------------------------------------------------------------


def test_the_state_file_of_a_group_is_an_etl_state_json_in_a_folder_of_its_own(project):
    """Named like the single-process file, so retention protects it by name; in a folder of its own, so no two groups share a path."""
    name = etl.group_state_file("main_1")
    assert name == "etl_state/main_1/etl_state.json" and Path(name).name == etl.STATE_FILE_NAME
    assert etl.fetch_state_path(name) == project / "data" / "youtube" / "etl_state" / "main_1" / "etl_state.json"
    assert etl.fetch_state_path() == project / "data" / "youtube" / "etl_state.json"  # the single-process path is the default
    assert etl.group_state_file("main_0") == "etl_state/main_0/etl_state.json"  # a shard's group dates its part in a file of its own too


def test_every_group_has_its_entry_script_and_no_script_names_no_group():
    """One script per group, next to the single-process ETL; a leftover script of a group that no longer exists would be listed nowhere."""
    scripts = sorted(path.name for path in GOLDIGGING_DIR.glob("goldigging_youtube_*.py") if path.name != "goldigging_youtube_posts.py")
    assert scripts == sorted(entry_script(group) for group in GROUPS)


def test_each_entry_script_calls_main_with_its_groups_themes_state_file_and_shards(monkeypatch, recorded_main):
    for group in GROUPS:
        recorded_main.clear()
        names, code = _run_entry(group)

        assert code == 0 and names["GROUP"] == group  # the run counts and no theme is left out: the script succeeds
        assert recorded_main == [((), {"topics": themes_of(group), "state_file": etl.group_state_file(group), "due_only": True, "shards": shard_requests(group)})]


def test_an_entry_script_exits_non_zero_when_a_theme_is_in_no_group_but_runs_all_the_same(monkeypatch, recorded_main, caplog):
    """The data is fetched first; the failure comes after, so the orchestrator counts the script as failed and someone looks."""
    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR):
        patch.setattr(theme_groups, "coverage_problems", lambda topics=None: [f"Tema zz-new: {NO_GROUP}"])
        names, code = _run_entry(next(iter(GROUPS)))
    assert names["GROUP"] == next(iter(GROUPS)) and code == 1
    assert len(recorded_main) == 1 and "Tema zz-new: no está en ningún grupo" in caplog.text


@pytest.mark.parametrize(("code", "exit_code"), [(0, 0), (1, 1)])
def test_an_entry_script_exits_with_the_code_of_its_run(monkeypatch, code, exit_code):
    """The exit code of the ETL (T-326) is the entry script's: the orchestrator counts a group as failed when no theme it attempted counts."""
    monkeypatch.setattr(etl, "main", lambda *args, **kwargs: code)
    assert _run_entry("main_2")[1] == exit_code


def test_importing_an_entry_script_runs_nothing(monkeypatch, recorded_main):
    for group in GROUPS:
        importlib.import_module(f"src.etl.goldigging.goldigging_youtube_{group}")
    assert recorded_main == []
