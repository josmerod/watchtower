"""The run summary of the ETLs that are plain modules: built, written whole and noted on a failure in one module (T-392).

``BaseETL.run()`` writes the summary of its runs itself. Three ETLs are plain modules with ``main()`` — the stack
releases, the stack EOL cycles and the weekly digest — and each wrote its own copy of the same functions.
:mod:`src.etl.run_summary` is the one copy. The tests of the three ETLs stay as they were: what they write under
``output/``, its bytes and their log lines are the same through this module.

Since T-410 what the summary says of the error that ended a run goes through ``error_text``
(:mod:`src.exceptions.base`): the class of the error with its HTTP status, and its message only when the error is a
local one. The message of a request error repeats the address that was asked for, key included, and the summary is
a file the Metrics tab reads.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``); no request
leaves this file.

Since T-409 the two times of a run and the stamp of its error name their zone (``+00:00``): a caller that keeps an aware
clock is brought to UTC, and ``duration_seconds`` is the difference of the two in one kind. What the three ETLs keep
from the summary of the run before (``last_records_at``) is published again as it came.
"""

import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests

import src.utils.file_system as file_system
from src.etl import run_summary as rs
from src.etl.analytics import weekly_digest_etl as wde
from src.etl.github import stack_eol_etl as eol
from src.etl.github import stack_releases_etl as srl

ADDRESS = "https://example.invalid/feed?key=NOT-A-REAL-KEY"  # the address asked for, with the key in its query string
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"

# The fields ``BaseETL.run()`` writes to each of its run summaries, in its order (``run()`` of ``src/etl/base.py``).
# An ETL adds ``output_dir`` and its own figures after them.
BASE_FIELDS = [
    "etl_name",
    "start_time",
    "end_time",
    "duration_seconds",
    "records_extracted",
    "records_transformed",
    "records_loaded",
    "records_failed",
    "error_count",
    "errors_detail",
    "checkpoint_status",
    "success",
    "status",
    "empty_streak",
    "last_records_at",
]
STARTED = datetime(2026, 12, 5, 6, 0, 0, tzinfo=UTC)  # aware: ``main()`` of the stack ETLs reads the clock so
NAIVE_STARTED = datetime(2026, 12, 5, 6, 0, 0)  # what ``utc_now()`` gives the digest
ENDED = datetime(2026, 12, 5, 6, 0, 4, 500000)  # the end of every run of this file, naive
ONE_ERROR = [{"type": "TimeoutError", "message": "no answer"}]


def _built(**overrides: Any) -> dict[str, Any]:
    """A summary of a run that loaded seven records and failed two, as the shared module builds it."""
    said = {"etl_name": "an_etl", "started": STARTED, "ended": ENDED, "status": "ok", "records": 7, "records_failed": 2, "errors": ONE_ERROR, "last_records_at": "2026-12-05T06:00:04.500000"}
    return rs.build_run_summary(**{**said, **overrides})


# --- The summary itself ---


def test_a_summary_holds_the_fields_of_the_base_class_in_its_order_and_in_utc():
    summary = _built()

    assert list(summary) == BASE_FIELDS
    assert summary == {
        "etl_name": "an_etl",
        "start_time": "2026-12-05T06:00:00+00:00",  # the aware start is brought to UTC, and the summary names the zone (T-409)
        "end_time": "2026-12-05T06:00:04.500000+00:00",
        "duration_seconds": 4.5,
        "records_extracted": 7,
        "records_transformed": 7,
        "records_loaded": 7,
        "records_failed": 2,
        "error_count": 1,
        "errors_detail": ONE_ERROR,
        "checkpoint_status": None,
        "success": True,
        "status": "ok",
        "empty_streak": 0,
        "last_records_at": "2026-12-05T06:00:04.500000",
    }


def test_only_an_ok_run_is_a_success_and_the_streak_and_the_last_records_are_what_the_run_says():
    empty = _built(status="empty", records=0, records_failed=0, errors=[], last_records_at=None, empty_streak=4)
    failed = _built(status="failed")

    assert (empty["success"], empty["status"], empty["empty_streak"], empty["last_records_at"], empty["error_count"]) == (False, "empty", 4, None, 0)
    assert failed["success"] is False
    assert _built(empty_streak=2, last_records_at="2026-11-30T06:00:00")["last_records_at"] == "2026-11-30T06:00:00"  # an empty run keeps the last one that loaded something


def _refused() -> requests.exceptions.HTTPError:
    """The error of a 503, as ``requests`` raises it: its message repeats the address asked for."""
    answer = requests.Response()
    answer.status_code = 503
    answer.reason = "Service Unavailable"
    answer.url = ADDRESS
    with pytest.raises(requests.exceptions.HTTPError) as raised:
        answer.raise_for_status()
    return raised.value


def _says_nothing_of_it(text: str) -> None:
    """``text`` holds neither the address, nor the key, nor the reason of the answer: nothing of the message of the request error."""
    assert HOST not in text and KEY not in text and "Service Unavailable" not in text, text


def test_the_error_of_the_run_is_one_entry_of_the_detail_when_nothing_failed_before_it():
    """A local error keeps its message, behind its class: what ``error_text`` says of it (T-410)."""
    assert rs.the_error_itself(TypeError("a changed input"), ENDED) == {"timestamp": "2026-12-05T06:00:04.500000+00:00", "message": "TypeError: a changed input", "type": "TypeError"}


def test_the_error_of_a_failed_request_says_its_class_and_its_status_and_never_the_address(tmp_path: Path):
    """T-410: the entry of the detail, and the files the three ETLs write a run that raised into."""
    refused = _refused()
    assert HOST in str(refused) and KEY in str(refused)  # the premise

    entry = rs.the_error_itself(refused, ENDED)

    assert entry == {"timestamp": "2026-12-05T06:00:04.500000+00:00", "message": "HTTPError 503", "type": "HTTPError"}

    out = tmp_path / "data" / "github"
    rs.write_run_summaries(out, {**_built(status="failed", errors=[entry]), "output_dir": str(out)})

    dated, latest = sorted((out / "output").iterdir())
    assert re.fullmatch(r"run_summary_\d{8}_\d{6}\.json", dated.name) and latest.name == "run_summary_latest.json"
    for path in (dated, latest):
        _says_nothing_of_it(path.read_text(encoding="utf-8"))


# --- The files ---


def test_the_summary_goes_where_the_metrics_tab_reads_it_with_its_latest_twin_and_the_same_bytes(tmp_path: Path):
    out = tmp_path / "data" / "github"  # nothing of it exists yet: the folder is made
    summary = {**_built(), "output_dir": str(out), "note": "café — ñ"}

    dated, latest = rs.write_run_summaries(out, summary)

    assert dated.parent == latest.parent == out / "output" and latest.name == "run_summary_latest.json"
    assert re.fullmatch(r"run_summary_\d{8}_\d{6}\.json", dated.name)  # the moment of the write, in UTC, as the base class names it
    text = json.dumps(summary, indent=2, ensure_ascii=False)  # what the three ETLs wrote before, character for character
    assert dated.read_bytes() == latest.read_bytes() == text.replace("\n", os.linesep).encode("utf-8")
    assert "café — ñ".encode("utf-8") in latest.read_bytes()  # the non-ASCII is kept as it is
    assert sorted(path.name for path in (out / "output").iterdir()) == [dated.name, latest.name]  # no temporary file is left behind


def test_a_summary_is_written_whole_so_one_that_cannot_be_finished_leaves_the_previous_one_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    out = tmp_path / "data" / "stack"
    rs.write_run_summaries(out, {"status": "ok"})
    before = {path.name: path.read_bytes() for path in (out / "output").iterdir()}

    def half_way(data: Any, handle: Any, **options: Any) -> None:
        handle.write("{")
        raise OSError("disk full")

    monkeypatch.setattr(file_system.json, "dump", half_way)  # ``json`` is one module object: every dump fails from here on, as on a full disk
    with pytest.raises(OSError, match="disk full"):
        rs.write_run_summaries(out, {"status": "failed"})

    assert {path.name: path.read_bytes() for path in (out / "output").iterdir()} == before  # nothing half, nothing new, no temporary file


def test_the_previous_summary_is_the_latest_one_under_output(tmp_path: Path):
    rs.write_run_summaries(tmp_path, {"status": "empty", "empty_streak": 3, "last_records_at": None})

    assert rs.previous_run_summary(tmp_path) == {"status": "empty", "empty_streak": 3, "last_records_at": None}


@pytest.mark.parametrize("broken", ["absent", "not json", "a list", "a folder"])
def test_a_previous_summary_that_is_not_there_or_cannot_be_read_is_no_previous_summary(tmp_path: Path, broken: str):
    latest = tmp_path / "output" / "run_summary_latest.json"
    latest.parent.mkdir(parents=True)
    if broken == "not json":
        latest.write_text("{not json", encoding="utf-8")
    elif broken == "a list":
        latest.write_text("[]", encoding="utf-8")
    elif broken == "a folder":
        latest.mkdir()

    assert rs.previous_run_summary(tmp_path) == {}


def test_the_summary_of_a_failed_run_is_noted_and_one_that_cannot_be_written_is_logged_never_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    logger = logging.getLogger("test.run_summary")
    out = tmp_path / "data" / "github"
    summary = {**_built(status="failed"), "output_dir": str(out)}

    rs.note_failed_run(logger, out, summary)

    assert json.loads((out / "output" / "run_summary_latest.json").read_text(encoding="utf-8")) == summary

    def refused(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(rs, "write_run_summaries", refused)
    with caplog.at_level(logging.ERROR, logger=logger.name):
        rs.note_failed_run(logger, out, summary)  # the error of the run stays the one the caller sees

    assert caplog.messages == ["Could not write the run summary of the failed run: OSError: disk full"]  # a local error keeps its message, behind its class


def test_the_line_of_a_summary_that_cannot_be_written_says_the_class_of_the_error_and_never_its_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """T-410: an OS error names the place it could not write to, and that place can be an address with a key in it."""
    logger = logging.getLogger("test.run_summary")
    denied = PermissionError(13, "Permission denied", ADDRESS)
    assert HOST in str(denied) and KEY in str(denied)  # the premise

    def refusing(*args: Any) -> None:
        raise denied

    monkeypatch.setattr(rs, "write_run_summaries", refusing)
    with caplog.at_level(logging.ERROR, logger=logger.name):
        rs.note_failed_run(logger, tmp_path, {"status": "failed"})  # the error of the run stays the one the caller sees

    assert caplog.messages == ["Could not write the run summary of the failed run: PermissionError"]
    _says_nothing_of_it(caplog.text)
    _says_nothing_of_it(str(caplog.records[0].__dict__))


# --- The three ETLs, through the module ---


def test_the_three_etls_keep_the_summary_they_wrote_field_for_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """What each of the three wrote before the module existed: the base fields, then its own figures, where it put ``output_dir``."""
    frozen = datetime(2026, 12, 5, 6, 0, 4, 500000)
    for module in (srl, eol, wde):
        monkeypatch.setattr(module, "get_project_root", lambda: str(tmp_path))
        monkeypatch.setattr(module, "utc_now", lambda: frozen)
    one_error = [{"timestamp": "2026-12-05T06:00:02.000000", "message": "no answer", "type": "TimeoutError", "context": {"repo": "a/b"}}]

    assert srl.save_stack_releases([{"repo": "a/b", "tag": "v1"}], {"repos_total": 6, "repos_ok": 5, "releases_per_repo": {"b": 1}, "errors_detail": one_error}, start_time=STARTED)
    assert eol.save_stack_eol([{"product": "debian", "cycles": []}], {"products_total": 3, "products_tracked_expected": 3, "products_ok": 2, "errors": {"ubuntu": "TimeoutError"}, "errors_detail": one_error}, start_time=STARTED)
    assert wde.save_digest(wde.build_digest(data_root=tmp_path / "nowhere", now=ENDED), output_dir=tmp_path / "insights", start_time=NAIVE_STARTED)

    def written(folder: Path) -> dict[str, Any]:
        return json.loads((folder / "output" / "run_summary_latest.json").read_text(encoding="utf-8"))

    releases, cycles, digest = written(tmp_path / "data" / "github"), written(tmp_path / "data" / "stack"), written(tmp_path / "insights")

    assert list(releases) == [*BASE_FIELDS, "repos_total", "repos_ok", "releases_per_repo", "repos", "output_dir"]
    assert list(cycles) == [*BASE_FIELDS, "products_total", "products_tracked_expected", "products_ok", "errors", "output_dir"]
    assert list(digest) == [*BASE_FIELDS, "output_dir", "ran_at", "period_days", "sections", "missing_inputs", "outputs"]
    # The stack ETLs count the failed readings their own way; the digest of this test read nothing, and says ``empty``.
    assert (releases["records_failed"], releases["error_count"], releases["success"]) == (0, 1, True)
    assert (cycles["records_failed"], cycles["error_count"], cycles["success"]) == (1, 1, True)
    assert (digest["records_failed"], digest["error_count"], digest["status"], digest["empty_streak"], digest["last_records_at"]) == (0, 0, "empty", 1, None)
    for summary in (releases, cycles, digest):  # the aware start of the stack ETLs and the naive one of the digest end the same way, naming UTC
        assert (summary["start_time"], summary["end_time"], summary["duration_seconds"]) == ("2026-12-05T06:00:00+00:00", "2026-12-05T06:00:04.500000+00:00", 4.5)
    assert releases["last_records_at"] == cycles["last_records_at"] == "2026-12-05T06:00:04.500000+00:00"


# --- The stamps the three write themselves name their zone (T-409) ---

ZONED_END = "2026-12-05T06:00:04.500000+00:00"  # ``ENDED`` in UTC, with its zone


@pytest.mark.parametrize("module", [srl, eol, wde], ids=["the stack releases", "the stack EOL cycles", "the weekly digest"])
def test_the_end_of_the_last_run_with_records_names_utc_with_its_zone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module):
    """``last_records_at`` of a run that saved something is an aware instant in UTC. It was ``utc_now()`` written as it is."""
    monkeypatch.setattr(module, "utc_now", lambda: ENDED)
    if module is wde:
        summary = wde._run_summary(tmp_path, NAIVE_STARTED, 3, {})
    else:
        summary = module._run_summary("ok", STARTED, 3, [], {}, str(tmp_path))

    assert summary["last_records_at"] == ZONED_END


@pytest.mark.parametrize("kept", ["2026-11-30T06:00:00", "2026-11-30T06:00:00+00:00"], ids=["without its zone", "with it"])
def test_an_empty_run_of_the_digest_keeps_the_stamp_of_the_run_before_as_it_came(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept):
    """A stamp kept from the summary of the run before is published again as it came: a reader takes one without a zone as UTC."""
    monkeypatch.setattr(wde, "utc_now", lambda: ENDED)
    monkeypatch.setattr(wde, "previous_run_summary", lambda output_dir: {"empty_streak": 1, "last_records_at": kept})

    summary = wde._run_summary(tmp_path, NAIVE_STARTED, 0, {})

    assert (summary["status"], summary["empty_streak"], summary["last_records_at"]) == ("empty", 2, kept)


def test_the_stamp_of_a_failed_reading_names_utc_with_its_zone(monkeypatch: pytest.MonkeyPatch):
    """When a feed could not be read is an aware instant in UTC, as the Metrics tab shows it. It was ``utc_now()`` written as it is."""
    monkeypatch.setattr(srl, "utc_now", lambda: ENDED)
    monkeypatch.setattr(eol, "utc_now", lambda: ENDED)
    releases: dict[str, Any] = {"errors_detail": []}
    cycles: dict[str, Any] = {"errors": {}, "errors_detail": []}

    srl._note_error(releases, {"owner": "a", "repo": "b"}, TimeoutError("no answer"))
    eol._note_error(cycles, "debian", TimeoutError("no answer"), "no answer")

    assert (releases["errors_detail"][0]["timestamp"], cycles["errors_detail"][0]["timestamp"]) == (ZONED_END, ZONED_END)
