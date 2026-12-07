"""The hook ``check-test-names`` (``scripts/check_test_names.py``): a module under ``Tests/`` that holds tests
under another name is never collected (T-442), and a module named like a test is never collected outside
``Tests/`` (T-450).

pytest collects a file only when its name is ``test_*.py`` or ``*_test.py``, so a helper that grows a
``def test_...`` stays green while nothing runs it. The hook lists the tracked files with git, parses each one and
names the test. The hook that stood here, ``name-tests-test``, never saw one: its pattern looks for ``tests/`` in
lower case. pytest also collects under ``Tests/`` alone (``testpaths``), so the second rule names every module
outside it whose name is one pytest would look for, unless the allowlist of the script holds it. The functions are
driven here with paths and sources, and ``main()`` against a repository of its own under ``tmp_path``.
"""

import importlib.util
import re
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_test_names.py"
CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
ENTRY = "uv run --no-project --offline python scripts/check_test_names.py"
NEVER_RUN = "is never run: a module under Tests/ that holds tests must be named test_*.py"
OUTSIDE = "pytest never collects it: it lives outside Tests/"
A_TEST = "def test_x():\n    pass\n"


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_test_names", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    """Write LF text: in text mode Windows would silently store CRLF."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def git(cwd: Path, *args: str) -> None:
    """Run ``git`` in a repository under ``tmp_path``, as nobody in particular: it never commits."""
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], capture_output=True, check=True)


# ---------------------------------------------------------------------------
# The function: a path and a source, no git and no file
# ---------------------------------------------------------------------------


def test_a_helper_that_defines_a_test_is_named(checker: ModuleType) -> None:
    lines = checker.find_offenders([("Tests/unit/helper.py", A_TEST)])

    assert lines == [f"Tests/unit/helper.py:1: test_x {NEVER_RUN}"]


def test_an_async_test_counts_too(checker: ModuleType) -> None:
    lines = checker.find_offenders([("Tests/unit/helper.py", "async def test_x():\n    pass\n")])

    assert lines == [f"Tests/unit/helper.py:1: test_x {NEVER_RUN}"]


def test_a_test_inside_a_test_class_is_named_with_its_class(checker: ModuleType) -> None:
    with_test = "class TestThing:\n    def test_it(self):\n        pass\n"

    assert checker.find_offenders([("Tests/unit/helper.py", with_test)]) == [f"Tests/unit/helper.py:2: TestThing.test_it {NEVER_RUN}"]


def test_a_test_class_with_no_test_is_not_a_test(checker: ModuleType) -> None:
    no_test = "class TestThing:\n    def helper(self):\n        pass\n"

    assert checker.find_offenders([("Tests/unit/helper.py", no_test)]) == []


def test_a_class_pytest_does_not_collect_is_not_a_test(checker: ModuleType) -> None:
    """pytest collects no class whose name does not start with ``Test``, whatever its methods are called."""

    assert checker.find_offenders([("Tests/unit/helper.py", "class Thing:\n    def test_it(self):\n        pass\n")]) == []


@pytest.mark.parametrize("name", ["latest", "testing"])
def test_a_function_that_only_starts_like_a_test_is_not_one(checker: ModuleType, name: str) -> None:
    """pytest collects ``test_*``: ``latest`` and ``testing`` are plain helpers."""

    assert checker.find_offenders([("Tests/unit/helper.py", f"def {name}():\n    pass\n")]) == []


@pytest.mark.parametrize("path", ["Tests/__init__.py", "Tests/conftest.py", "Tests/unit/conftest.py", "Tests/unit/__init__.py"])
def test_the_files_that_hold_fixtures_and_imports_never_offend(checker: ModuleType, path: str) -> None:
    whatever = "def test_x():\n    pass\n\n\nclass TestThing:\n    def test_it(self):\n        pass\n"

    assert checker.find_offenders([(path, whatever)]) == []


def test_a_module_named_test_something_never_offends(checker: ModuleType) -> None:
    assert checker.find_offenders([("Tests/unit/test_ok.py", A_TEST)]) == []


def test_a_module_named_test_something_is_not_parsed(checker: ModuleType) -> None:
    """What ruff reads is ruff's: the name is right, so the file is none of this hook's business."""

    assert checker.find_offenders([("Tests/unit/test_ok.py", "def broken(:\n")]) == []


def test_a_name_pytest_collects_and_the_convention_rejects_offends(checker: ModuleType) -> None:
    """``*_test.py`` is collected, but the convention here is ``test_`` first, as the hook that went asked."""

    assert checker.find_offenders([("Tests/unit/suite_test.py", A_TEST)]) == [f"Tests/unit/suite_test.py:1: test_x {NEVER_RUN}"]


def test_a_source_that_does_not_parse_offends_and_says_so(checker: ModuleType) -> None:
    lines = checker.find_offenders([("Tests/unit/helper.py", "import os\n\ndef broken(:\n")])

    assert len(lines) == 1
    # The words of the syntax error are Python's and change between versions; the file, the line and the verdict are not.
    assert lines[0].startswith("Tests/unit/helper.py:3: the file cannot be read as Python: ")


def test_one_line_per_test_at_the_line_of_its_def(checker: ModuleType) -> None:
    source = (
        "import pytest\n"
        "\n"
        '@pytest.mark.parametrize("x", [1])\n'
        "def test_first(x):\n"
        "    pass\n"
        "\n"
        "\n"
        "class TestThing:\n"
        "    async def test_second(self):\n"
        "        pass\n"
    )

    assert checker.find_offenders([("Tests/unit/helper.py", source)]) == [
        f"Tests/unit/helper.py:4: test_first {NEVER_RUN}",
        f"Tests/unit/helper.py:9: TestThing.test_second {NEVER_RUN}",
    ]


def test_a_test_nested_in_a_function_is_not_a_test_of_the_module(checker: ModuleType) -> None:
    """pytest collects nothing that is not at the top level of the module or of a ``Test*`` class."""

    assert checker.find_offenders([("Tests/unit/helper.py", "def make():\n    def test_inner():\n        pass\n    return test_inner\n")]) == []


def test_a_file_that_is_not_python_is_never_handed_to_the_function(checker: ModuleType) -> None:
    """The caller keeps the ``.py`` files under ``Tests/``: a JSON file is nobody's business here."""

    paths = ["Tests/unit/data.json", "Tests/unit/helper.py", "Tests/conftest.py", "Tests/unit/notes.txt", "docs/example.py", "scripts/pre_push_tests.py"]

    assert checker.modules_under_tests(paths) == ["Tests/unit/helper.py", "Tests/conftest.py"]


# ---------------------------------------------------------------------------
# The second rule: a module named like a test outside ``Tests/`` (T-450)
# ---------------------------------------------------------------------------


def test_a_module_named_like_a_test_outside_tests_is_named(checker: ModuleType) -> None:
    """Whatever it holds, pytest never collects it: ``testpaths`` is ``Tests/``, and CI runs ``pytest Tests/``."""

    assert checker.find_outside_offenders(["scripts/tests/test_never_runs.py"], {}) == [f"scripts/tests/test_never_runs.py: {OUTSIDE}"]


@pytest.mark.parametrize("path", ["test_root.py", "src/pkg/test_x.py", "tools/suite_test.py", "docs/example_test.py", "scripts/tests/test_never_runs.py"])
def test_the_rule_sees_every_folder_and_both_names(checker: ModuleType, path: str) -> None:
    """The two names of ``python_files``, anywhere in the tree: at the root or in a folder of any depth."""

    assert checker.find_outside_offenders([path], {}) == [f"{path}: {OUTSIDE}"]


def test_a_module_under_tests_is_not_reported_by_this_rule(checker: ModuleType) -> None:
    """``Tests/unit/test_x.py`` is where a test belongs. The first rule reads what lies under ``Tests/``: this one leaves it alone."""

    assert checker.find_outside_offenders(["Tests/unit/test_x.py", "Tests/conftest.py", "Tests/unit/suite_test.py"], {}) == []


def test_the_script_itself_is_not_reported_by_this_rule(checker: ModuleType) -> None:
    """``check_test_names.py`` ends in ``names.py`` and ``pre_push_tests.py`` in ``tests.py``: pytest's second name is ``*_test.py``, and none of these is one."""

    paths = ["scripts/check_test_names.py", "scripts/pre_push_tests.py", "scripts/manual_demo_tests/manual_test_deduplicate.py"]

    assert checker.find_outside_offenders(paths, {}) == []


def test_a_name_that_only_looks_like_a_test_is_not_one(checker: ModuleType) -> None:
    """pytest looks for ``test_`` first or ``_test.py`` last: ``tests_config.py``, ``testing_helpers.py``, ``contest.py`` and ``latest.py`` are plain modules."""

    paths = ["src/tests_config.py", "src/testing_helpers.py", "src/contest.py", "src/latest.py"]

    assert checker.find_outside_offenders(paths, {}) == []


def test_a_file_that_is_not_python_is_not_reported_by_this_rule(checker: ModuleType) -> None:
    assert checker.find_outside_offenders(["docs/test.md", "Tests.7z", "test_results.json"], {}) == []


def test_one_line_per_module_in_the_order_of_the_tree(checker: ModuleType) -> None:
    paths = ["README.md", "src/test_b.py", "Tests/unit/test_ok.py", "a/test_a.py"]

    assert checker.find_outside_offenders(paths, {}) == [f"src/test_b.py: {OUTSIDE}", f"a/test_a.py: {OUTSIDE}"]


def test_an_allowed_module_is_spared_and_the_others_are_not(checker: ModuleType) -> None:
    """The allowlist is read by path, as git prints it: a module it names is not reported, wherever it lies."""

    allowed = {"tools/legacy_test.py": "kept until the tool that imports it is rewritten"}

    assert checker.find_outside_offenders(["tools/legacy_test.py", "src/test_x.py"], allowed) == [f"src/test_x.py: {OUTSIDE}"]


def test_an_allowance_whose_file_is_gone_is_stale(checker: ModuleType) -> None:
    """A stale entry would spare the next module of that name for a reason that is gone."""

    allowed = {"a/test_x.py": "why it stays", "b/suite_test.py": "why it stays"}

    assert checker.stale_allowances(["a/test_x.py", "b/suite_test.py", "c/other.py"], allowed) == []
    assert checker.stale_allowances(["a/test_x.py", "c/other.py"], allowed) == ["b/suite_test.py"]
    assert checker.stale_allowances(["c/other.py"], allowed) == ["a/test_x.py", "b/suite_test.py"]
    assert checker.stale_allowances([], {}) == []


def test_the_allowlist_names_files_the_tree_holds(checker: ModuleType) -> None:
    """The table of the script against the tracked files of this repository: an entry that names a file the tree no longer holds fails here."""

    listed = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout

    assert checker.stale_allowances([path for path in listed.decode("utf-8").split("\0") if path], checker.ALLOWED_OUTSIDE) == []


# ---------------------------------------------------------------------------
# main(): the tracked files of the repository it runs in
# ---------------------------------------------------------------------------


def test_main_names_the_tracked_offender_until_it_is_renamed(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A repository of two files under ``tmp_path``: a test module and a helper that holds a test."""
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-b", "main", str(repo))
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.invalid")  # made up, and this repository's alone
    write(repo / "Tests" / "test_ok.py", A_TEST)
    write(repo / "Tests" / "helper.py", A_TEST)
    git(repo, "add", ".")
    monkeypatch.chdir(repo)

    assert checker.main() == 1
    assert capsys.readouterr().out == f"Tests/helper.py:1: test_x {NEVER_RUN}\n"

    git(repo, "mv", "Tests/helper.py", "Tests/test_helper.py")

    assert checker.main() == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_main_says_so_when_git_cannot_list_the_files(checker: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Not a repository, or no git: nothing was checked, and that is a failure rather than a pass."""

    def failing(command: list[str], **kwargs: object) -> None:
        raise subprocess.CalledProcessError(128, command, stderr=b"fatal: not a git repository")

    monkeypatch.setattr(subprocess, "run", failing)

    assert checker.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "git ls-files" in captured.err and "not a git repository" in captured.err and "128" in captured.err


def test_main_says_so_when_a_tracked_module_cannot_be_read(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Staged, then deleted from the tree without ``git rm``: the file is listed and cannot be read."""
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-b", "main", str(repo))
    write(repo / "Tests" / "helper.py", A_TEST)
    git(repo, "add", ".")
    (repo / "Tests" / "helper.py").unlink()
    monkeypatch.chdir(repo)

    assert checker.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Tests/helper.py" in captured.err


def test_main_names_a_test_module_outside_tests_until_the_allowlist_holds_it(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The second rule reads the same list as the first: a module named like a test outside ``Tests/`` is named without being opened."""
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-b", "main", str(repo))
    write(repo / "Tests" / "test_ok.py", A_TEST)
    write(repo / "tools" / "test_never_runs.py", A_TEST)
    git(repo, "add", ".")
    monkeypatch.chdir(repo)

    assert checker.main() == 1
    assert capsys.readouterr().out == f"tools/test_never_runs.py: {OUTSIDE}\n"

    # The table is read at every run: what the hook is given is what it applies.
    monkeypatch.setattr(checker, "ALLOWED_OUTSIDE", {"tools/test_never_runs.py": "a reason made up for the test"})

    assert checker.main() == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


# ---------------------------------------------------------------------------
# The hook in the configuration
# ---------------------------------------------------------------------------


def test_the_hook_is_wired_and_sees_tests() -> None:
    """The defect of T-442 was a hook whose pattern matched no file of this tree: the wiring is read here."""
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"]]

    assert "name-tests-test" not in {hook["id"] for hook in hooks}
    (hook,) = [hook for hook in hooks if hook["id"] == "check-test-names"]
    assert hook["entry"] == ENTRY
    assert (hook["language"], hook["pass_filenames"]) == ("system", False)
    assert re.search(hook["files"], "Tests/unit/test_api.py")
    assert re.search(hook["files"], "Tests/conftest.py")
    assert re.search(hook["files"], "scripts/check_test_names.py")
    assert not re.search(hook["files"], "README.md")


def test_the_hook_runs_when_a_module_named_like_a_test_appears_anywhere() -> None:
    """The second rule reads the whole tree, but pre-commit runs a hook on the files that match its pattern: one that does not match a new ``test_*.py`` outside ``Tests/`` would never run on the commit that adds it (T-450)."""
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    (hook,) = [hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == "check-test-names"]

    for path in ["scripts/tests/test_never_runs.py", "test_root.py", "src/pkg/test_x.py", "docs/example_test.py"]:
        assert re.search(hook["files"], path), path
    for path in ["scripts/pre_push_tests.py", "pyproject.toml", "docs/test.md"]:
        assert not re.search(hook["files"], path), path


def test_a_push_that_changes_only_the_hook_script_runs_the_suite() -> None:
    """The remark of T-450: the hook that runs the suite before a push looks at the files of the push, and the script of the test-name hook was in none of its names, so a push that changed it alone ran no test."""
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    (hook,) = [hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == "pytest-check"]

    assert re.search(hook["files"], "scripts/check_test_names.py")
    assert re.search(hook["files"], "scripts/pre_push_tests.py")
    assert not re.search(hook["files"], "README.md")
