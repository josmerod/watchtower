"""The JSON of an ETL is written whole, or not at all: a write that cannot be finished leaves the previous files as they were.

``BUILDERS`` has an entry per module: how to run its save step with its output under ``tmp_path``, and the folder its JSON
files land in. The tests run for every entry, so no write is left untested: one run after the other, each JSON write of the
module is the one that fails, the dated copy, the latest one and whatever else the run writes. (A first version of these tests
failed the first write only, and a dump in place of the latest file survived it.) No request leaves: a save step makes none,
and a step that reads the network gets it faked.
"""

import importlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from Tests.etl import etl_json_whole_support as whole

STAMP = datetime(2026, 12, 6, 6, 0, 0)


def _module(dotted: str):
    return importlib.import_module(dotted)


def _under(root: Path, module, monkeypatch) -> Path:
    """Point a module that writes under ``get_project_root()`` at ``root``."""
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    return root


# --- ai_platforms ---


def _ollama_library(root: Path, monkeypatch) -> whole.Saver:
    """``save_ollama_library``: a dated copy and the latest one under ``data/ai_platforms/``."""
    module = _module("src.etl.ai_platforms.ollama_library_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_ollama_library, root / "data" / "ai_platforms")


def _replicate_models(root: Path, monkeypatch) -> whole.Saver:
    """``save_replicate``: a dated copy and the latest one under ``data/ai_platforms/``."""
    module = _module("src.etl.ai_platforms.replicate_models_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_replicate, root / "data" / "ai_platforms")


def _replicate_explore(root: Path, monkeypatch) -> whole.Saver:
    """``save_replicate_explore``: a dated copy and the latest one under ``data/ai_platforms/``."""
    module = _module("src.etl.ai_platforms.replicate_explore_playwright_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_replicate_explore, root / "data" / "ai_platforms")


# --- analytics ---


def _trends(root: Path, monkeypatch) -> whole.Saver:
    """``save_trends``: a dated copy and the latest one. Its folder is a constant of the module, taken from the root at import."""
    module = _module("src.etl.analytics.trends_etl")
    out = root / "data" / "analytics" / "trends"
    monkeypatch.setattr(module, "OUTPUT_DIR", out)
    return whole.saver(module.save_trends, out)


def _weekly_digest(root: Path, monkeypatch) -> whole.Saver:
    """``save_digest``: the dated copy, the latest one and its summary under ``data/insights/``, then the run summary of the base
    class under ``output/``. The digest is built once, without inputs (every section degrades to empty), and only its top terms
    change from one run to the other: a digest built per run would carry a new ``generated_at``, and the latest file would
    rightly differ from the one of the run before. Its clocks are frozen for the same reason: the run summary carries the time
    of the run, and names its dated copy after it."""
    module = _module("src.etl.analytics.weekly_digest_etl")
    for clock in (module, _module("src.etl.run_summary")):
        monkeypatch.setattr(clock, "utc_now", lambda: STAMP)
    out = root / "data" / "insights"
    digest = module.build_digest(data_root=root / "nowhere")
    assert digest["top_terms"] == []  # the records of the test are its only items
    return whole.saver(lambda records: module.save_digest({**digest, "top_terms": records}, output_dir=out), out)


BUILDERS = {
    "ai_platforms/ollama_library_etl.py": _ollama_library,
    "ai_platforms/replicate_models_etl.py": _replicate_models,
    "ai_platforms/replicate_explore_playwright_etl.py": _replicate_explore,
    "analytics/trends_etl.py": _trends,
    "analytics/weekly_digest_etl.py": _weekly_digest,
}


def _saver(key: str, tmp_path: Path, monkeypatch) -> whole.Saver:
    root = tmp_path / "project"
    return BUILDERS[key](root, monkeypatch)


@pytest.mark.parametrize("key", sorted(BUILDERS))
def test_a_good_run_writes_whole_documents_and_no_temporary_file(tmp_path, monkeypatch, key):
    """Every file under the folder parses, one holds the non-ASCII as it is (two-space indent, nothing escaped), and no
    temporary file is left anywhere under the root."""
    saver = _saver(key, tmp_path, monkeypatch)

    saver.run(saver.good())

    files = whole.json_files(saver.folder)
    assert files, "nothing was written"
    for name, content in files.items():
        json.loads(content)
    assert any(whole.TITLE.encode("utf-8") in content for content in files.values()), "the non-ASCII was escaped"
    assert whole.temporary_files(tmp_path) == []


@pytest.mark.parametrize("key", sorted(BUILDERS))
def test_every_write_that_cannot_be_finished_leaves_the_previous_files_as_they_were(tmp_path, monkeypatch, key):
    """On a full disk a write stops after one brace. One run after the other, each JSON write of the module is the one that
    fails. The files of the run before are then whole and as they were; a file of the failing run written before the failure
    is whole; no temporary file is left behind."""
    saver = _saver(key, tmp_path, monkeypatch)
    good = saver.good()
    names = whole.writes_fail_on(monkeypatch, None)  # from here on every JSON write is counted

    saver.run(good)
    before = whole.json_files(saver.folder)
    assert len(names) >= 1, "no JSON write was seen: the module writes another way, and this test would see nothing"

    for call in range(1, len(names) + 1):
        names = whole.writes_fail_on(monkeypatch, call)

        with pytest.raises(OSError, match="disk full"):
            saver.run(good)

        after = whole.json_files(saver.folder)
        for name, content in before.items():
            assert after.get(name) == content, f"write {call} ({names[call - 1]}) left {name} other than it was"
        for name in after.keys() - before.keys():
            json.loads(after[name])
        assert whole.temporary_files(tmp_path) == [], f"write {call} left a temporary file behind"


@pytest.mark.parametrize("key", sorted(BUILDERS))
def test_data_that_cannot_be_encoded_leaves_the_previous_files_as_they_were(tmp_path, monkeypatch, key):
    """The error is raised, every file of the run before is still there as it was, and no temporary file is left behind."""
    saver = _saver(key, tmp_path, monkeypatch)
    assert saver.refused is not None, "the module writes a value json does not know through str: it has its own test"
    saver.run(saver.good())
    before = whole.json_files(saver.folder)

    with pytest.raises(TypeError):
        saver.run(saver.refused())

    after = whole.json_files(saver.folder)
    for name, content in before.items():
        assert after.get(name) == content, f"{name} was written up to the value json refused"
    assert whole.temporary_files(tmp_path) == []
