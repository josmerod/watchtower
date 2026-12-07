"""The hook ``check-test-names`` (``scripts/check_test_names.py``): a module under ``Tests/`` that holds tests
under another name is never collected (T-442).

pytest collects a file only when its name is ``test_*.py`` or ``*_test.py``, so a helper that grows a
``def test_...`` stays green while nothing runs it. The hook lists the tracked files with git, parses each one and
names the test. The hook that stood here, ``name-tests-test``, never saw one: its pattern looks for ``tests/`` in
lower case. The function is driven here with pairs of a path and a source, and ``main()`` against a repository
of its own under ``tmp_path``.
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

    paths = ["Tests/unit/data.json", "Tests/unit/helper.py", "Tests/conftest.py", "Tests/unit/notes.txt", "docs/example.py", "scripts/tests/test_e2e.py"]

    assert checker.modules_under_tests(paths) == ["Tests/unit/helper.py", "Tests/conftest.py"]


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
    assert not re.search(hook["files"], "scripts/tests/test_e2e.py")
