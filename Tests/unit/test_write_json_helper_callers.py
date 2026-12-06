"""The ETL modules outside ``news`` that carry a ``_write_json`` write through ``write_json_whole`` (T-392).

Twelve definitions of ``_write_json`` were under ``src``: the eight here, and four in ``news``, which call
``write_json_whole`` where their copy stood since T-392 (2) and are gone. Each of the eight keeps its name, so its
callers are as they were, and hands the write to ``src.utils.file_system.write_json_whole``. What each did on
its own before:

- ``livebench``, ``model_leaderboard`` and ``openrouter_models`` dumped straight onto the file, which truncates
  it first: a dump that failed halfway left an empty file where the previous one was.
- ``bridgebench``, ``cinema_sessions``, ``trendshift`` and the two ``common`` modules wrote a sibling temporary
  file first, then replaced the target with a bare ``os.replace``: on Windows a reader holding the file for a
  few milliseconds (T-357) failed the write instead of delaying it.

Fixtures only: every file lives under ``tmp_path`` and nothing is read from ``data/``.
"""

import ast
import importlib
import json
from pathlib import Path

import pytest

from src.utils import file_system

MODULES = [
    "src.etl.benchmarks.bridgebench_etl",
    "src.etl.benchmarks.livebench_etl",
    "src.etl.benchmarks.model_leaderboard_etl",
    "src.etl.benchmarks.openrouter_models_etl",
    "src.etl.cinema.cinema_sessions_etl",
    "src.etl.github.trendshift_etl",
    "src.etl.skills_mcp.common",
    "src.etl.stl.common",
]
LABELS = ["bridgebench", "livebench", "model_leaderboard", "openrouter_models", "cinema_sessions", "trendshift", "skills_mcp.common", "stl.common"]
REPO_ROOT = Path(__file__).resolve().parents[2]


def _module(name: str):
    return importlib.import_module(name)


def _entries(folder: Path) -> list[str]:
    """The names under ``folder``: a temporary file left behind shows here."""
    return sorted(entry.name for entry in folder.iterdir())


def _definitions() -> set[str]:
    """Every module under ``src/etl`` outside ``news`` that defines a ``_write_json`` of its own."""
    found = set()
    for file in (REPO_ROOT / "src" / "etl").rglob("*.py"):
        relative = file.relative_to(REPO_ROOT)
        if "news" in relative.parts[2:-1]:  # src/etl/<package...>/<module>.py
            continue
        tree = ast.parse(file.read_text(encoding="utf-8"))
        if any(isinstance(node, ast.FunctionDef) and node.name == "_write_json" for node in tree.body):
            found.add(".".join(relative.with_suffix("").parts))
    return found


@pytest.mark.parametrize("module", MODULES, ids=LABELS)
def test_write_json_hands_the_write_to_the_shared_helper(monkeypatch, tmp_path, module):
    """With the path and the data it was given: the caller's path is the one replaced at the end."""
    etl = _module(module)
    handed = []
    monkeypatch.setattr(etl, "write_json_whole", lambda path, data: handed.append((path, data)), raising=False)
    path, data = tmp_path / "out.json", {"a": 1}

    etl._write_json(path, data)

    assert handed == [(path, data)]


@pytest.mark.parametrize("module", MODULES, ids=LABELS)
def test_the_file_holds_the_text_the_helper_writes(tmp_path, module):
    """Indented by two, the non-ASCII kept, nothing after the closing brace, and no temporary file left."""
    path, data = tmp_path / "out.json", {"models": [{"name": "Ñandú · 木", "score": 1.5}]}

    _module(module)._write_json(path, data)

    assert path.read_text(encoding="utf-8") == json.dumps(data, indent=2, ensure_ascii=False)
    assert _entries(tmp_path) == ["out.json"]


@pytest.mark.parametrize("module", MODULES, ids=LABELS)
def test_data_that_cannot_be_encoded_keeps_the_previous_file(tmp_path, module):
    """The error is raised as it was, the previous file stays byte for byte, and no temporary file is left behind."""
    path = tmp_path / "out.json"
    path.write_bytes(b'{"previous": true}')

    with pytest.raises(TypeError):
        _module(module)._write_json(path, {"records": [{"title": "long " * 50}] * 3, "broken": {1, 2}})

    assert path.read_bytes() == b'{"previous": true}'
    assert _entries(tmp_path) == ["out.json"]


@pytest.mark.parametrize("module", MODULES, ids=LABELS)
def test_a_rename_refused_once_delays_the_write_and_does_not_fail_it(monkeypatch, tmp_path, module):
    """Windows refuses to rename over a file a reader has open: ``replace_file`` tries again (T-357)."""
    path = tmp_path / "out.json"
    path.write_text("{}", encoding="utf-8")
    real_replace, refused = file_system.os.replace, []

    def held_once(source, target):
        if Path(target) == path and not refused:
            refused.append(target)
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_replace(source, target)

    monkeypatch.setattr(file_system.os, "replace", held_once)
    monkeypatch.setattr(file_system.time, "sleep", lambda seconds: None)

    _module(module)._write_json(path, {"a": 1})

    assert len(refused) == 1, "the write never came to a rename"
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    assert _entries(tmp_path) == ["out.json"]


def test_the_eight_are_every_write_json_outside_news():
    """A module that copies the helper again shows here until it hands its write to the shared one too."""
    assert _definitions() == set(MODULES)
