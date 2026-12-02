"""One lookup for the project root (T-323): the settings, the file-system manager and the dashboard agree.

Until T-323 ``Settings`` followed ``WATCHTOWER_PROJECT_ROOT`` and the other two found the checkout from the
location of their own file, so a launcher that redirected only one half read the real ``data/`` and wrote into
the checkout. The three agree under the variable and without it; the proof runs in a subprocess, because the
global manager and the cached settings are made once per process.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.utils.file_system import PROJECT_MARKERS, FileSystemManager, find_project_root
from src.web.dashboard.utils import get_config_path, get_data_path

CHECKOUT = Path(__file__).resolve().parents[2]

# What a plain process resolves, printed one per line: the settings, the file-system manager, the dashboard.
THE_THREE = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from src.config.settings import Settings
from src.utils.file_system import get_project_root
from src.web.dashboard.utils import get_project_root as dashboard_root

print(Path(Settings().project_root), Path(get_project_root()), Path(dashboard_root()), sep="\\n")
"""


def _roots(cwd: Path, variable: str | None) -> list[Path]:
    """The three roots of a process started in ``cwd`` with ``WATCHTOWER_PROJECT_ROOT=<variable>`` (None: not set)."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    if variable is not None:
        environment["WATCHTOWER_PROJECT_ROOT"] = variable
    process = subprocess.run([sys.executable, "-X", "utf8", "-c", THE_THREE, str(CHECKOUT)], cwd=cwd, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert process.returncode == 0, f"the subprocess ended with {process.returncode}\nstdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    return [Path(line) for line in process.stdout.splitlines()]


def test_the_three_agree_under_the_variable(tmp_path: Path):
    """The root the variable names is the one the settings, the manager and the dashboard use."""
    root = tmp_path / "elsewhere"
    root.mkdir()
    assert _roots(tmp_path, str(root)) == [root] * 3


def test_a_relative_value_is_the_same_for_the_three(tmp_path: Path):
    """A relative root is taken as written, as the settings always read it: the folder of the process that asks."""
    assert _roots(tmp_path, "elsewhere") == [Path("elsewhere")] * 3


def test_without_the_variable_the_three_agree_on_the_checkout(tmp_path: Path):
    """No root named: the folder of the package, the one that holds the project markers."""
    assert _roots(tmp_path, None) == [CHECKOUT] * 3
    assert (CHECKOUT / PROJECT_MARKERS[0]).is_file()


def test_an_empty_value_counts_as_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An empty variable names nothing: the package's own folder, as with no variable at all."""
    monkeypatch.setenv("WATCHTOWER_PROJECT_ROOT", str(tmp_path))
    assert find_project_root() == tmp_path
    monkeypatch.setenv("WATCHTOWER_PROJECT_ROOT", "")
    assert find_project_root() == CHECKOUT


def test_the_dashboard_paths_follow_the_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """``get_data_path`` and ``get_config_path`` are built on the shared lookup, so they follow it on every call."""
    root = tmp_path / "elsewhere"
    monkeypatch.setenv("WATCHTOWER_PROJECT_ROOT", str(root))
    assert Path(get_data_path("youtube", "a.json")) == root / "data" / "youtube" / "a.json"
    assert Path(get_config_path("predefined_shortcuts.json")) == root / "config" / "predefined_shortcuts.json"


def test_a_manager_keeps_the_root_it_was_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An explicit root wins over the variable, as it always did."""
    monkeypatch.setenv("WATCHTOWER_PROJECT_ROOT", str(tmp_path / "named"))
    assert FileSystemManager(project_root=tmp_path / "given").project_root == tmp_path / "given"
    assert FileSystemManager().project_root == tmp_path / "named"
