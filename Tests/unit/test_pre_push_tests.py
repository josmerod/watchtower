"""The pre-push test run (``scripts/pre_push_tests.py``): two halves that together are all of ``Tests/``.

The hook runs the suite in two processes because one process of the whole suite peaks at 7-8 GB and the halves at
about 5 GB (T-343). A directory that slipped out of both halves would stop being tested before a push, so the
cover of the real tree is checked here, and the rest runs on a small tree of its own.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "pre_push_tests.py"


@pytest.fixture(scope="module")
def pre_push():
    spec = importlib.util.spec_from_file_location("pre_push_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tree(tmp_path):
    """A ``Tests/`` directory with two plain directories, the two of the browsers, and files of every kind."""
    tests = tmp_path / "Tests"
    for name in ("alpha", "e2e", "web", "zeta"):
        (tests / name).mkdir(parents=True)
    for name in ("__init__.py", "conftest.py", "helper.py", "notes.txt", "test_top.py", "lib_test.py", "test_notes.txt"):
        (tests / name).write_text("", encoding="utf-8")
    return tests


def test_the_real_tree_is_covered_and_the_halves_do_not_overlap(pre_push):
    halves = pre_push.halves()

    directories = {path.name for path in pre_push.TESTS.iterdir() if path.is_dir() and path.name != "__pycache__"}
    covered = {Path(path).name for _, paths in halves for path in paths}
    first = set(halves[0][1])
    second = set(halves[1][1])
    assert directories <= covered
    assert not first & second
    assert {Path(path).name for path in second} == {"e2e", "web"}
    assert all(Path(path).is_absolute() for _, paths in halves for path in paths)


def test_the_first_half_takes_every_directory_but_the_browsers_and_only_the_test_files(pre_push, tree):
    first, second = pre_push.halves(tree)

    assert first[0] == "without the browsers"
    assert [Path(path).name for path in first[1]] == ["alpha", "lib_test.py", "test_top.py", "zeta"]
    assert [Path(path).name for path in second[1]] == ["e2e", "web"]


def test_a_new_directory_joins_the_first_half_by_itself(pre_push, tree):
    (tree / "newthing").mkdir()

    assert "newthing" in {Path(path).name for path in pre_push.halves(tree)[0][1]}


def test_both_halves_run_with_the_arguments_and_the_first_failure_is_the_exit_code(pre_push, tree, monkeypatch):
    calls = []

    def call(command, cwd):
        calls.append((command, cwd))
        return 1 if len(calls) == 1 else 0

    monkeypatch.setattr(subprocess, "call", call)

    assert pre_push.main(["--tb=short", "-q"], tree) == 1
    assert len(calls) == 2
    for (command, cwd), (_, paths) in zip(calls, pre_push.halves(tree)):
        assert command == [sys.executable, "-m", "pytest", *paths, "--tb=short", "-q"]
        assert cwd == str(tree.parent)


def test_a_failing_second_half_is_noted_after_a_green_first_one(pre_push, tree, monkeypatch):
    codes = iter([0, 3])
    monkeypatch.setattr(subprocess, "call", lambda command, cwd: next(codes))

    assert pre_push.main(["-q"], tree) == 3


def test_a_green_run_exits_zero(pre_push, tree, monkeypatch):
    codes = iter([0, 0])
    monkeypatch.setattr(subprocess, "call", lambda command, cwd: next(codes))

    assert pre_push.main(["-q"], tree) == 0


def test_a_pytest_that_cannot_start_stops_the_run_with_two(pre_push, tree, monkeypatch):
    calls = []

    def call(command, cwd):
        calls.append(command)
        raise OSError("no such interpreter")

    monkeypatch.setattr(subprocess, "call", call)

    assert pre_push.main([], tree) == 2
    assert len(calls) == 1
