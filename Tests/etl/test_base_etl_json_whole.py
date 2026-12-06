"""The JSON of the base ETL class is written whole or not at all.

The guard under ``Tests/unit/test_base_json_written_whole.py`` reads the source of ``src/etl/base.py``; these run it. The base class
dumped five files of JSON onto the previous one: the dated run summary and ``run_summary_latest.json``, the per-ETL
``<timestamp>_metrics.json`` and ``latest_metrics.json``, and the output file of ``SimpleETL.load``. ``open(path, "w")`` empties a
file before the first byte of its new text is there, so a write that failed in the middle left half a file where the previous one
was, and the Metrics tab reads the summaries by exact path. Now each goes through ``write_json_whole``. Three things are pinned:

  - a disk that fails halfway under one of the five writes: the file is the one of the run before, byte for byte, or does not
    appear at all where there was none, and no temporary file stays;
  - the writes before the failing one are whole files of the new run, and the run stops at the failing one;
  - the bytes of a file written well are the ones the dump in place wrote: two-space indent, the non-ASCII kept, and the
    datetimes of a failed run's summary written by ``str`` through the ``default`` of the helper.

The failure is brought under ``open``, the one call every write of text goes through: the builtin for the helper, ``io.open`` for
``Path.write_text``. A replacement of ``json.dump`` would not reach the write in place, which dumps first and opens the file after.

The checkpoint (``_save_checkpoint``) is not here: its text is pydantic's and it is still written in place, as the guard says.

No test touches the network. No test reads or writes a real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py``
gives every ETL test.
"""

from __future__ import annotations

import builtins
import errno
import io
import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from src.config.settings import get_settings
from src.etl import base
from src.etl.base import BaseETL, ETLError, SimpleETL

# The clock of the base class reads this second for the whole test: the dated files of a second run have the name of the first.
FROZEN = datetime(2026, 1, 1, 12, 0, 0)
STAMP = "20260101_120000"
REAL_OPEN = open


class _FrozenDatetime(datetime):
    """``datetime`` for the base class, whose ``now()`` reads the frozen second: ``SimpleETL.load`` names its file by it."""

    @classmethod
    def now(cls, tz=None):
        return FROZEN


class _ETL(BaseETL[dict[str, Any], dict[str, Any]]):
    """An ETL that asks nothing and writes nothing of its own: it loads the records the test gave, or fails its load when told."""

    def __init__(self, records: list[dict[str, Any]], *, fails: bool = False) -> None:
        super().__init__(name="whole_etl", retry_delay=0)
        self.records, self.fails = records, fails

    def extract(self) -> list[dict[str, Any]]:
        return list(self.records)

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return list(data)

    def load(self, data: list[dict[str, Any]]) -> None:
        if self.fails:
            raise ETLError("falló la carga ñ")


class _OutputETL(SimpleETL):
    """``SimpleETL`` with records to load: its ``load`` is the one of the base class, which writes the output file."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        super().__init__(name="whole_output", retry_delay=0)
        self.records = records

    def extract(self) -> list[dict[str, Any]]:
        return list(self.records)


DATED_SUMMARY, LATEST_SUMMARY, DATED_METRICS, LATEST_METRICS, OUTPUT = range(5)


def _metrics_dir(etl: BaseETL) -> Path:
    return Path(get_settings().project_root) / "data" / "metrics" / etl.name


# What a run writes, in the order ``run()`` writes it. The output file is written in ``load``, before any of the others.
WRITES: list[tuple[str, Callable[[BaseETL], Path]]] = [
    ("dated summary", lambda etl: etl.output_dir / f"run_summary_{STAMP}.json"),
    ("latest summary", lambda etl: etl.output_dir / "run_summary_latest.json"),
    ("dated metrics", lambda etl: _metrics_dir(etl) / f"{STAMP}_metrics.json"),
    ("latest metrics", lambda etl: _metrics_dir(etl) / "latest_metrics.json"),
    ("output data", lambda etl: etl.output_dir / f"{etl.name}_{STAMP}.json"),
]
LABELS = [label for label, _ in WRITES]


class _FailsHalfway:
    """A text file open for writing whose next write sends half of its text and then fails, as on a disk that is full."""

    def __init__(self, handle: io.TextIOBase) -> None:
        self.handle = handle

    def __enter__(self) -> _FailsHalfway:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.handle.close()

    def write(self, text: str) -> int:
        self.handle.write(text[: len(text) // 2])
        raise OSError(errno.ENOSPC, "No space left on device")


class _Disk:
    """A disk that gets full under every text written to the files it was given, or to the ``.tmp`` the helper writes first."""

    def __init__(self, *targets: Path) -> None:
        self.paths = {os.path.normcase(os.path.abspath(f"{target}{suffix}")) for target in targets for suffix in ("", ".tmp")}
        self.refused: list[str] = []

    def open(self, file, mode: str = "r", *args, **kwargs):
        handle = REAL_OPEN(file, mode, *args, **kwargs)
        if "w" in mode and not isinstance(file, int) and os.path.normcase(os.path.abspath(os.fspath(file))) in self.paths:
            self.refused.append(os.fspath(file))
            return _FailsHalfway(handle)
        return handle


@pytest.fixture(autouse=True)
def _one_second(monkeypatch: pytest.MonkeyPatch) -> None:
    """The base class reads one second for the whole test: a second run finds the dated files of the first under their names."""
    monkeypatch.setattr(base, "utc_now", lambda: FROZEN)
    monkeypatch.setattr(base, "datetime", _FrozenDatetime)


@pytest.fixture
def full_disk(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Disk]:
    """Install a disk that fails halfway under the files given: under ``open``, where every write of text passes, whichever code writes it."""

    def install(*targets: Path) -> _Disk:
        disk = _Disk(*targets)
        monkeypatch.setattr(builtins, "open", disk.open)
        monkeypatch.setattr(io, "open", disk.open)  # Path.open goes through io.open, another name of the builtin
        return disk

    return install


def _etl_of(write: int, records: list[dict[str, Any]]) -> BaseETL:
    """The ETL whose run writes file ``write``: the output data comes from ``SimpleETL``, the summaries and the metrics from any ETL."""
    return _OutputETL(records) if write == OUTPUT else _ETL(records)


def _run_on_a_full_disk(full_disk: Callable[..., _Disk], write: int, *, after_a_good_run: bool, caplog: pytest.LogCaptureFixture) -> tuple[Path, bytes | None, _Disk]:
    """Run the ETL once when ``after_a_good_run``; then run it with a record more and the disk full under file ``write``.

    Returns the file, what it held before the run on the full disk (None when it did not exist) and the disk.
    """
    etl = _etl_of(write, [{"id": 1}])
    if after_a_good_run:
        etl.run()
    target = WRITES[write][1](etl)
    before = target.read_bytes() if target.exists() else None
    disk = full_disk(target)
    etl.records = [{"id": 1}, {"id": 2}]

    if write == OUTPUT:
        with pytest.raises(ETLError, match="No space left on device"):  # the load is tried four times and the disk is full each time
            etl.run()
    else:
        etl.run()
        assert "Failed to write ETL run summary: OSError: [Errno 28] No space left on device" in caplog.text  # said, never raised
    return target, before, disk


def _no_temporary_file(target: Path) -> None:
    assert not list(target.parent.glob("*.tmp"))


@pytest.mark.parametrize("write", range(len(WRITES)), ids=LABELS)
def test_a_write_that_fails_halfway_leaves_the_previous_file_whole(full_disk, caplog, write: int) -> None:
    """A good run, then a run with the disk full under that write, halfway through its text: the file is the one of the run before, byte for byte.

    Until now the failing write left half of the new text in place of the file: a summary the Metrics tab reads, a metrics file, or the output of the ETL.
    """
    target, before, disk = _run_on_a_full_disk(full_disk, write, after_a_good_run=True, caplog=caplog)

    assert disk.refused, "the run never came to that write"
    assert before is not None and target.read_bytes() == before, f"half a file where the previous one was: {target.name}"
    _no_temporary_file(target)


@pytest.mark.parametrize("write", range(len(WRITES)), ids=LABELS)
def test_no_half_file_appears_where_there_was_none(full_disk, caplog, write: int) -> None:
    """The first run of an ETL, with the disk full under one of its writes: nothing half is left where no file was."""
    target, _, disk = _run_on_a_full_disk(full_disk, write, after_a_good_run=False, caplog=caplog)

    assert disk.refused, "the run never came to that write"
    assert not target.exists(), f"a half file where there was none: {target.name}"
    _no_temporary_file(target)


ORDER = [(DATED_SUMMARY, 0), (LATEST_SUMMARY, 1), (DATED_METRICS, 3), (LATEST_METRICS, 4)]


@pytest.mark.parametrize(("write", "position"), ORDER, ids=[LABELS[write] for write, _ in ORDER])
def test_the_writes_before_the_failing_one_are_whole_and_the_run_stops_there(full_disk, caplog, write: int, position: int) -> None:
    """A good run, then a run with the disk full under one of the four writes of ``run()``: the files written before it hold the new run, whole; that one and the ones after it are the files of the run before.

    The aggregate of the runs (``data/metrics/etl_runs_latest.json``) is written between the summaries and the metrics, whole since T-300: it is here for the order.
    """
    etl = _ETL([{"id": 1}])
    etl.run()
    order = [WRITES[write][1](etl) for write in (DATED_SUMMARY, LATEST_SUMMARY)]
    order.append(Path(get_settings().project_root) / "data" / "metrics" / "etl_runs_latest.json")
    order.extend(WRITES[write][1](etl) for write in (DATED_METRICS, LATEST_METRICS))
    before = {path: path.read_bytes() for path in order}
    etl.records = [{"id": 1}, {"id": 2}]
    full_disk(order[position])

    etl.run()

    after = {path: path.read_bytes() for path in order}
    assert {path.name for path in order if after[path] != before[path]} == {path.name for path in order[:position]}
    for path in order[:position]:
        assert b'"records_extracted": 2' in after[path], f"{path.name} does not hold the new run"
    for path, content in after.items():
        assert json.loads(content), f"half a file: {path.name}"


@pytest.fixture
def dumped_in_place(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, bytes]:
    """What the dump in place wrote for the data of every file the base class hands to the helper, by file name.

    The helper the base class calls is wrapped: the file is written as the new path writes it, and the data it was given
    goes through the old formula too, ``write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str))``, into
    a file next to the others. The two are compared byte for byte.
    """
    written: dict[str, bytes] = {}
    helper = base.write_json_whole

    def both_ways(path: Path, data: Any, **kwargs: Any) -> None:
        helper(path, data, **kwargs)
        elsewhere = tmp_path / "dumped in place" / path.name
        elsewhere.parent.mkdir(exist_ok=True)
        elsewhere.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        written[path.name] = elsewhere.read_bytes()

    monkeypatch.setattr(base, "write_json_whole", both_ways)
    return written


def test_the_summaries_and_the_metrics_hold_the_bytes_the_dump_in_place_wrote(dumped_in_place: dict[str, bytes]) -> None:
    """A run with records, then a run that fails its load: each file is what ``write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str))`` wrote for the data the base class gave the helper.

    The summary of the failed run is why the helper takes ``default``: the context of its error holds the metrics with their datetimes, which ``str`` writes as the dump in place did. Its message keeps its «ñ» as it is.
    """
    etl = _ETL([{"id": 1, "title": "Una niña — café y 木"}])
    files = [WRITES[write][1](etl) for write in (DATED_SUMMARY, LATEST_SUMMARY, DATED_METRICS, LATEST_METRICS)]
    etl.run()
    for path in files:
        assert path.read_bytes() == dumped_in_place[path.name], path.name
        assert json.loads(path.read_bytes())["error_count"] == 0

    etl.records, etl.fails = [{"id": 1}], True
    with pytest.raises(ETLError):
        etl.run()

    for path in files:
        content = path.read_bytes()
        assert content == dumped_in_place[path.name], path.name
        # The file is the failed run's, its datetimes as str() writes them: without ``default`` that write fails and the file of the run before stays
        document = json.loads(content)
        assert document["error_count"] == 1, f"{path.name} is not the file of the failed run"
        assert document["errors_detail"][0]["context"]["metrics"]["start_time"] == "2026-01-01T12:00:00+00:00", path.name  # a stamp of the metrics names its zone (T-409)
    assert files[DATED_SUMMARY].read_bytes() == files[LATEST_SUMMARY].read_bytes()  # the dated file and its latest twin
    assert files[DATED_METRICS].read_bytes() == files[LATEST_METRICS].read_bytes()
    latest = files[LATEST_SUMMARY].read_bytes()
    assert b'"status": "failed"' in latest
    assert '"ETLError: falló la carga ñ"'.encode() in latest  # the class of the local error, and its message with its «ñ» as it is


def test_the_output_file_holds_the_bytes_the_dump_in_place_wrote(dumped_in_place: dict[str, bytes]) -> None:
    """``SimpleETL.load`` through ``run``: the file is what ``write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str))`` wrote for the records, a datetime of them included."""
    records = [{"id": 1, "title": "Una niña — café y 木", "seen": datetime(2026, 1, 1, 12, 0, 0)}]
    etl = _OutputETL(records)

    etl.run()

    output = WRITES[OUTPUT][1](etl)
    assert output.read_bytes() == dumped_in_place[output.name]
    assert '"seen": "2026-01-01 12:00:00"' in output.read_text(encoding="utf-8")
