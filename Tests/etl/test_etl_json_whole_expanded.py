"""The JSON of the six ETLs of ``expanded`` is written whole: a dump that cannot be finished leaves the previous files as they were.

``load`` writes three files under ``output/``: the dated copy, the ``_latest`` one the dashboard and the API read, and the metrics.
Until now each was dumped straight onto its path, which empties it first. Fixtures only: ``load`` is called on an ETL built with
``__new__``, with a folder under ``tmp_path``.
"""

from datetime import datetime

import importlib
import json
import logging

import pytest

from Tests.etl import etl_json_whole_support as whole

# The module, its class and the stem of its files: ``<stem>_<timestamp>.json``, ``<stem>_latest.json``, ``<stem>_metrics.json``.
ETLS = {
    "github_analytics": ("src.etl.expanded.github_analytics_etl", "GithubAnalyticsETL", "github_analytics"),
    "hashnode": ("src.etl.expanded.hashnode_etl", "HashnodeETL", "hashnode"),
    "kaggle": ("src.etl.expanded.kaggle_etl", "KaggleETL", "kaggle"),
    "openalex": ("src.etl.expanded.openalex_etl", "OpenAlexETL", "openalex"),
    "package_registry": ("src.etl.expanded.package_registry_etl", "PackageRegistryETL", "packages"),
    "stackexchange": ("src.etl.expanded.stackexchange_etl", "StackExchangeETL", "stackexchange"),
}
GOOD = [whole.record(url="https://example.test/1", categories=["nlp"], total_downloads=5, total_views=9)]
STAMP = datetime(2026, 12, 6, 6, 0, 0)  # the dated copy keeps one name from one run to the other


def _etl(key: str, folder, monkeypatch):
    """The ETL with only what ``load`` reads: where it writes, its metrics, its name and its logger. No request leaves: ``load`` makes none."""
    module = importlib.import_module(ETLS[key][0])
    cls = getattr(module, ETLS[key][1])
    etl = cls.__new__(cls)
    etl.output_dir = folder / "out"
    etl.output_dir.mkdir()
    etl.name = key  # the registry names itself when its file of the run before cannot be read (T-496)
    etl.logger = logging.getLogger(f"test.json_whole.{key}")
    etl.api_metrics = getattr(module, next(name for name in vars(module) if name.endswith("MetricsModel")))()
    monkeypatch.setattr(module, "utc_now", lambda: STAMP)
    return etl


def _every_file_is_whole(files: dict[str, bytes]) -> None:
    for name, content in files.items():
        json.loads(content)


@pytest.mark.parametrize("key", sorted(ETLS))
def test_a_good_run_writes_the_three_files_whole(tmp_path, monkeypatch, key):
    """The dated copy and the latest one hold the same text the dump in place wrote; no temporary file is left behind."""
    stem = ETLS[key][2]
    etl = _etl(key, tmp_path, monkeypatch)
    latest = etl.output_dir / f"{stem}_latest.json"
    whole.previous(latest)
    if key == "package_registry":
        latest.write_bytes(b"[]")  # its latest file is a list of rows, and one of another shape ends the load (T-496)

    etl.load(GOOD)

    (dated,) = etl.output_dir.glob(f"{stem}_2*.json")
    assert latest.read_text(encoding="utf-8") == whole.text_of([GOOD[0].model_dump(mode="json")])
    assert dated.read_bytes() == latest.read_bytes()
    assert json.loads((etl.output_dir / f"{stem}_metrics.json").read_text(encoding="utf-8")) == etl.api_metrics.model_dump(mode="json")
    assert whole.temporary_files(etl.output_dir) == []


@pytest.mark.parametrize("key", sorted(ETLS))
def test_a_dump_that_fails_in_the_middle_leaves_every_previous_file_as_it_was(tmp_path, monkeypatch, key):
    """On a full disk the dump stops after one brace. For each of the three writes in turn, the dated copy, the latest one and
    the metrics, the files under ``output/`` are then the ones of the run before, byte for byte, and no temporary file is left."""
    etl = _etl(key, tmp_path, monkeypatch)
    etl.load(GOOD)
    before = whole.json_files(etl.output_dir)
    assert len(before) == 3

    for call in range(1, 4):
        names = whole.writes_fail_on(monkeypatch, call)

        with pytest.raises(OSError, match="disk full"):
            etl.load(GOOD)

        assert whole.json_files(etl.output_dir) == before, f"write {call} left a file half written"
        assert whole.temporary_files(etl.output_dir) == [], f"write {call} left a temporary file behind"
        assert names[call - 1].startswith(ETLS[key][2]), names  # the dated copy, then the latest one, then the metrics


@pytest.mark.parametrize("key", sorted(ETLS))
def test_records_that_cannot_be_encoded_leave_the_previous_files_as_they_were(tmp_path, monkeypatch, key):
    """The error is raised, every file under ``output/`` is still a whole document, the latest one is the one of the run before,
    and no temporary file is left behind."""
    stem = ETLS[key][2]
    etl = _etl(key, tmp_path, monkeypatch)
    etl.load(GOOD)
    before = whole.json_files(etl.output_dir)

    with pytest.raises(TypeError):
        etl.load([*GOOD, whole.refused(url="https://example.test/2", categories=[], total_downloads=0, total_views=0)])

    after = whole.json_files(etl.output_dir)
    _every_file_is_whole(after)
    assert after[f"{stem}_latest.json"] == before[f"{stem}_latest.json"]
    assert after[f"{stem}_metrics.json"] == before[f"{stem}_metrics.json"]
    assert whole.temporary_files(etl.output_dir) == []
