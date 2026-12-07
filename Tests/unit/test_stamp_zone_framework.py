"""The stamps the ETL framework writes name their zone, and its readers take a stamp with one and without (T-409).

Every ETL writes through these modules: ``BaseETL.run()`` its run summaries, its metrics, its checkpoints and the state
of its circuit breaker, ``record_run`` the aggregate of the runs, and the health of the dashboard and the Metrics tab read
them. All of them wrote ``utc_now()`` as it is, ``2026-12-06T06:00:04.500000``: the wall clock of UTC with no zone in it, so
whoever read it gave it a zone of their own. The files say UTC from now on, and a file that still holds a stamp without one
is read as UTC, as it always was.

The modules are given a clock in place of ``datetime``, Madrid's or UTC's (``Tests/etl/clocks``), and ``utc_now`` is frozen
by hand: a stamp has to name the instant whatever the zone of the machine. Every file is written under ``tmp_path``, on an
isolated root; nothing is read from or written to the ``data/`` of the checkout, and no request leaves this file.
"""

import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pytest

from src.config.settings import get_settings
from src.etl import base
from src.etl import circuit_breaker as breaker
from src.etl import run_summary as rs
from src.etl.base import ETLCheckpoint, ETLError, SimpleETL
from src.etl.circuit_breaker import CircuitBreaker
from src.utils import etl_runs
from src.web.dashboard import app as app_module
from src.web.dashboard import health_monitor as dashboard
from src.web.dashboard import models as dashboard_models
from src.web.dashboard.components import metrics_tab
from Tests.etl.clocks import MADRID, madrid_clock, utc_clock

MOMENT = datetime(2026, 12, 6, 6, 0, 4, 500000)  # what utc_now() gives: the wall clock of UTC, naive
STARTED = datetime(2026, 12, 6, 6, 0, 0)
ZONED = "2026-12-06T06:00:04.500000+00:00"
ZONED_TO_THE_SECOND = "2026-12-06T06:00:04+00:00"

CLOCKS: dict[str, Callable[[datetime], type[datetime]]] = {"in Madrid": madrid_clock, "in UTC": utc_clock}
CLOCK_IDS = list(CLOCKS)

# The same instant as a file says it: with its offset, with ``Z``, and as every file said it before, without its zone.
WAYS = [("with its offset", "+00:00"), ("with Z", "Z"), ("without its zone", "")]
WAY_IDS = [way for way, _ in WAYS]
SUFFIXES = [suffix for _, suffix in WAYS]


def said(moment: datetime, suffix: str) -> str:
    """``moment`` (naive, UTC) as a file says it, in one of ``WAYS``."""
    return moment.isoformat() + suffix


@pytest.fixture(autouse=True)
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project root under ``tmp_path``: everything the framework writes lands under it, never under the checkout's ``data/``."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    return tmp_path


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


# The wall clock alone, as the files held every stamp before; and a stamp of the shape ours take, whichever way it is written.
_NAKED = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?$")
_A_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00|Z)?$")


def _stamps(document: Any, where: str = "") -> list[tuple[str, str]]:
    """Every value of a JSON document that looks like a stamp of ours, with the path it sits at."""
    if isinstance(document, dict):
        return [found for key, value in document.items() for found in _stamps(value, f"{where}.{key}" if where else str(key))]
    if isinstance(document, list):
        return [found for index, value in enumerate(document) for found in _stamps(value, f"{where}[{index}]")]
    if isinstance(document, str) and _A_STAMP.fullmatch(document):
        return [(where, document)]
    return []


def assert_all_zoned(*documents: Any) -> None:
    """No stamp of these documents is written without its zone."""
    stamps = [found for document in documents for found in _stamps(document)]
    naked = [f"{where}: {text}" for where, text in stamps if _NAKED.fullmatch(text)]
    assert stamps and not naked, naked or "no stamp found"


def assert_is_utc(text: str, moment: datetime) -> None:
    """``text``, read back with the real ``datetime``, is ``moment`` and says so in UTC."""
    read = datetime.fromisoformat(text.replace("Z", "+00:00"))  # the stamp alone places the moment
    assert read.utcoffset() == timedelta(0) and read.replace(tzinfo=None) == moment, text


def assert_names_utc(document: Any, moment: datetime) -> None:
    """Every stamp of ``document`` names the zone, and each one is ``moment``."""
    assert_all_zoned(document)
    for _, text in _stamps(document):
        assert_is_utc(text, moment)


def _freeze(monkeypatch: pytest.MonkeyPatch, clock: Callable[[datetime], type[datetime]]) -> None:
    """Give the three modules the clock of ``clock`` and stop ``utc_now`` at ``MOMENT``."""
    for module in (base, breaker, etl_runs):
        if hasattr(module, "datetime"):  # the breaker reads no clock but utc_now()
            monkeypatch.setattr(module, "datetime", clock(MOMENT.replace(tzinfo=UTC)))
        monkeypatch.setattr(module, "utc_now", lambda: MOMENT)


class _ETL(SimpleETL):
    """``SimpleETL`` with the records of ``payload``, without retries: its load fails while ``fails`` says."""

    def __init__(self, name: str, payload: list[dict] | None = None) -> None:
        super().__init__(name=name, max_retries=0, retry_delay=0)
        self.payload = [{"id": 1}, {"id": 2}] if payload is None else payload
        self.fails = False

    def extract(self) -> list[dict]:
        return self.payload

    def transform(self, data: list[dict]) -> list[dict]:
        return data

    def load(self, data: list[dict]) -> None:
        if self.fails:
            raise ValueError("the load failed")
        super().load(data)


def _files(tmp_path: Path) -> dict[str, Any]:
    """What a run of ``stamp_zone`` left, read back: the latest summary, the latest metrics of the ETL and the aggregate."""
    data = tmp_path / "data"
    return {
        "summary": _read(data / "stamp_zone" / "output" / "run_summary_latest.json"),
        "metrics": _read(data / "metrics" / "stamp_zone" / "latest_metrics.json"),
        "runs": _read(data / "metrics" / "etl_runs_latest.json"),
    }


def assert_the_files_name_utc(files: dict[str, Any]) -> None:
    """Every stamp of the three files names UTC and says the frozen instant.

    The two stamps the aggregate writes itself (``generated_at`` and ``last_updated``) keep their seconds, as they always
    did; the row is the summary of the ETL, as the ETL wrote it.
    """
    for document in (files["summary"], files["metrics"]):
        assert_names_utc(document, MOMENT)
    runs = files["runs"]
    assert_all_zoned(runs)
    assert_is_utc(runs["generated_at"], MOMENT.replace(microsecond=0))
    for row in runs["runs"].values():
        assert_is_utc(row["last_updated"], MOMENT.replace(microsecond=0))
        for key in ("start_time", "end_time", "last_records_at"):
            if row.get(key):
                assert_is_utc(row[key], MOMENT)


# --- What a run writes ---


@pytest.mark.parametrize("clock", CLOCKS.values(), ids=CLOCK_IDS)
def test_the_files_of_a_run_name_utc_and_the_instant_of_the_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """The summary, the metrics of the ETL and the aggregate said the wall clock alone. Under either clock the texts are the same."""
    _freeze(monkeypatch, clock)
    output = tmp_path / "data" / "stamp_zone" / "output"
    metrics_folder = tmp_path / "data" / "metrics" / "stamp_zone"

    _ETL("stamp_zone").run()

    files = _files(tmp_path)
    summary, metrics, runs = files["summary"], files["metrics"], files["runs"]
    assert (summary["start_time"], summary["end_time"], summary["last_records_at"]) == (ZONED, ZONED, ZONED)
    assert (metrics["timestamp"], metrics["start_time"], metrics["end_time"], metrics["last_records_at"]) == (ZONED, ZONED, ZONED, ZONED)
    dated_summary = [path for path in output.iterdir() if path.name.startswith("run_summary_") and path.name != "run_summary_latest.json"]
    assert len(dated_summary) == 1 and dated_summary[0].read_bytes() == (output / "run_summary_latest.json").read_bytes()
    dated_metrics = [path for path in metrics_folder.iterdir() if path.name != "latest_metrics.json"]
    assert [path.name for path in dated_metrics] == ["20261206_060004_metrics.json"]  # the name of a file keeps the clock it has
    assert dated_metrics[0].read_bytes() == (metrics_folder / "latest_metrics.json").read_bytes()
    assert runs["generated_at"] == runs["runs"]["stamp_zone"]["last_updated"] == ZONED_TO_THE_SECOND  # the aggregate keeps its seconds
    assert (runs["runs"]["stamp_zone"]["start_time"], runs["runs"]["stamp_zone"]["end_time"]) == (ZONED, ZONED)
    assert_the_files_name_utc(files)


@pytest.mark.parametrize("clock", CLOCKS.values(), ids=CLOCK_IDS)
def test_the_error_of_a_failed_run_is_stamped_in_utc_and_the_breaker_names_the_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """The detail of an error carries its own stamp and the metrics of the run in its context; the breaker the moment of the failure."""
    _freeze(monkeypatch, clock)
    etl = _ETL("stamp_zone")
    etl.run()

    etl.fails = True
    with pytest.raises(ETLError, match="the load failed"):
        etl.run()

    files = _files(tmp_path)
    summary = files["summary"]
    assert summary["status"] == "failed" and summary["error_count"] == 1
    detail = summary["errors_detail"][0]
    assert detail["timestamp"] == ZONED
    # The metrics in the context of the error are dumped as the error is caught: the run has not ended yet
    assert (detail["context"]["metrics"]["start_time"], detail["context"]["metrics"]["end_time"]) == (ZONED, None)
    assert summary["last_records_at"] == ZONED  # kept from the run before, which named its zone
    assert_the_files_name_utc(files)
    state = _read(tmp_path / "data" / "stamp_zone" / "circuit_breaker.json")
    assert (state["failure_count"], state["is_open"], state["recovery_time"]) == (1, False, None)
    assert state["last_failure_time"] == ZONED


def test_what_a_skipped_run_returns_names_utc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An open breaker skips the run before any file is written: what it leaves is the state of the breaker and the metrics it returns.

    The recovery time went into the context of the error as ``str()`` writes a datetime: the wall clock alone.
    """
    _freeze(monkeypatch, utc_clock)
    etl = _ETL("stamp_zone")
    etl.circuit_breaker.state.is_open = True
    etl.circuit_breaker.state.recovery_time = MOMENT + timedelta(minutes=30)
    etl.circuit_breaker._save_state()

    metrics = etl.run()  # an open breaker skips the run without raising

    assert metrics.records_extracted == 0
    assert not (etl.output_dir / "run_summary_latest.json").exists()  # a skipped run writes no summary
    detail = metrics.model_dump()["errors_detail"][0]
    assert detail["type"] == "CircuitBreakerOpen"
    assert detail["timestamp"] == ZONED
    assert detail["context"]["recovery_time"] == "2026-12-06T06:30:04.500000+00:00"
    assert_is_utc(metrics.model_dump()["start_time"], MOMENT)
    assert_is_utc(metrics.model_dump()["end_time"], MOMENT)
    assert_all_zoned(metrics.model_dump())
    state = _read(tmp_path / "data" / "stamp_zone" / "circuit_breaker.json")
    assert_all_zoned(state)
    assert_is_utc(state["recovery_time"], MOMENT + timedelta(minutes=30))


@pytest.mark.parametrize("clock", CLOCKS.values(), ids=CLOCK_IDS)
def test_the_retention_purge_measures_the_age_of_a_file_from_the_epoch_of_utc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """``utc_now().timestamp()`` reads the wall clock of UTC in the zone of the machine: in the container it is an hour early in winter, and a file half an hour past its time stayed."""
    etl = _ETL("stamp_zone")
    cutoff = MOMENT.replace(tzinfo=UTC).timestamp() - etl.settings.etl.cleanup_old_data_days * 86400  # the epoch of the instant, in UTC

    def aged(name: str, seconds_before_cutoff: float) -> Path:
        """A file whose modification time is that many seconds before the cutoff (a negative number: after it)."""
        path = etl.output_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
        epoch = cutoff - seconds_before_cutoff
        os.utime(path, (epoch, epoch))
        return path

    gone = [aged("run_1.json", 6 * 3600), aged("run_2.json", 1800)]  # six hours past its time, and half an hour
    kept = [aged("run_3.json", -1800), aged("run_latest.json", 6 * 3600)]  # not yet, and one that is never purged

    # The clock answers a date parsed with the clock of the zone, one of its instances: a timestamp read without a zone is the one
    # CPython takes there (``now()`` of these clocks answers a plain ``datetime``, read in the zone of the machine that runs the test)
    monkeypatch.setattr(base, "utc_now", lambda: clock(MOMENT.replace(tzinfo=UTC)).fromisoformat(MOMENT.isoformat()))

    etl._purge_old_artifacts()

    assert [path.exists() for path in gone] == [False, False]
    assert [path.exists() for path in kept] == [True, True]


# --- The checkpoint ---


def test_a_checkpoint_names_utc_and_one_written_before_comes_back_with_its_zone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkpoint is a record the run keeps from its previous file: read without a zone, it is written again with it."""
    _freeze(monkeypatch, utc_clock)
    etl = _ETL("stamp_zone")
    path = tmp_path / "data" / "stamp_zone" / "checkpoints" / "latest.json"

    etl._save_checkpoint(ETLCheckpoint(etl_name="stamp_zone", checkpoint_id="c1", timestamp=MOMENT, last_processed_timestamp=MOMENT - timedelta(minutes=5), metadata={"page": 3}))

    written = _read(path)
    assert (written["timestamp"], written["last_processed_timestamp"]) == (ZONED, "2026-12-06T05:55:04.500000+00:00")
    assert_names_utc({"timestamp": written["timestamp"]}, MOMENT)

    _write(path, {"etl_name": "stamp_zone", "checkpoint_id": "c0", "timestamp": "2026-12-06T05:00:00.123456", "last_processed_timestamp": "2026-12-06T05:00:00", "processed_count": 40})
    kept = etl._load_checkpoint()
    assert (kept.checkpoint_id, kept.processed_count) == ("c0", 40)
    etl._save_checkpoint(kept)

    again = _read(path)
    assert (again["timestamp"], again["last_processed_timestamp"]) == ("2026-12-06T05:00:00.123456+00:00", "2026-12-06T05:00:00+00:00")


@pytest.mark.parametrize("suffix", SUFFIXES, ids=WAY_IDS)
def test_a_checkpoint_is_read_at_one_instant_whichever_way_its_file_says_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    """A zoned stamp read with ``datetime`` is aware, and the checkpoint of a file written before is naive: one clock for both, or no subtraction goes."""
    _freeze(monkeypatch, utc_clock)
    path = tmp_path / "data" / "stamp_zone" / "checkpoints" / "latest.json"
    _write(path, {"etl_name": "stamp_zone", "checkpoint_id": "c0", "timestamp": said(MOMENT, suffix), "last_processed_timestamp": said(STARTED, suffix)})

    checkpoint = _ETL("stamp_zone")._load_checkpoint()

    assert checkpoint.timestamp.tzinfo is None and checkpoint.timestamp == MOMENT
    assert checkpoint.last_processed_timestamp == STARTED and checkpoint.last_processed_timestamp.tzinfo is None
    assert checkpoint.last_processed_timestamp < checkpoint.timestamp <= base.utc_now()  # against the clock, without a TypeError


# --- The circuit breaker ---


@pytest.mark.parametrize("clock", CLOCKS.values(), ids=CLOCK_IDS)
def test_the_state_of_a_tripped_breaker_names_utc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """A state written before, without a zone, is counted and written again with it."""
    _freeze(monkeypatch, clock)
    state_file = tmp_path / "data" / "stamp_zone" / "circuit_breaker.json"
    _write(state_file, {"etl_name": "stamp_zone", "failure_count": 1, "last_failure_time": "2026-12-05T06:00:00", "is_open": False, "recovery_time": None, "total_trips": 0})
    etl = _ETL("stamp_zone")
    etl.circuit_breaker.failure_threshold = 2
    assert etl.circuit_breaker.state.failure_count == 1 and etl.circuit_breaker.state.last_failure_time == STARTED - timedelta(days=1)
    etl.fails = True

    with pytest.raises(ETLError, match="the load failed"):
        etl.run()

    state = _read(state_file)
    assert (state["failure_count"], state["is_open"], state["total_trips"]) == (2, True, 1)
    assert state["last_failure_time"] == ZONED
    assert state["recovery_time"] == "2026-12-06T06:30:04.500000+00:00"  # half an hour from the frozen moment


@pytest.mark.parametrize("suffix", SUFFIXES, ids=WAY_IDS)
@pytest.mark.parametrize(("minutes", "proceeds"), [(30, False), (-1, True)], ids=["the recovery is to come", "the recovery time has passed"])
def test_an_open_breaker_is_read_at_one_instant_whichever_way_its_file_says_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str, minutes: int, proceeds: bool) -> None:
    """The breaker compares its recovery time with ``utc_now()``: a zoned stamp read with ``datetime`` raised there."""
    monkeypatch.setattr(breaker, "utc_now", lambda: MOMENT)
    folder = tmp_path / "data" / "stamp_zone"
    _write(folder / "circuit_breaker.json", {"etl_name": "stamp_zone", "failure_count": 5, "last_failure_time": said(MOMENT, suffix), "is_open": True, "recovery_time": said(MOMENT + timedelta(minutes=minutes), suffix), "total_trips": 1})

    state = CircuitBreaker("stamp_zone", base_path=folder).state

    assert state.last_failure_time == MOMENT and state.last_failure_time.tzinfo is None
    assert state.recovery_time == MOMENT + timedelta(minutes=minutes) and state.recovery_time.tzinfo is None
    assert CircuitBreaker("stamp_zone", base_path=folder).can_proceed() is proceeds


# --- The run summary of the ETLs that are plain modules ---


@pytest.mark.parametrize(
    ("started", "ended", "start_text", "end_text"),
    [
        (STARTED, MOMENT, "2026-12-06T06:00:00+00:00", ZONED),
        (STARTED.replace(tzinfo=UTC), MOMENT, "2026-12-06T06:00:00+00:00", ZONED),
        (STARTED, MOMENT.replace(tzinfo=UTC), "2026-12-06T06:00:00+00:00", ZONED),
        (STARTED.replace(tzinfo=UTC), MOMENT.replace(tzinfo=UTC), "2026-12-06T06:00:00+00:00", ZONED),
        (STARTED.replace(tzinfo=MADRID), MOMENT.replace(tzinfo=MADRID), "2026-12-06T05:00:00+00:00", "2026-12-06T05:00:04.500000+00:00"),  # Madrid is an hour ahead of UTC in winter
    ],
    ids=["naive", "an aware start", "an aware end", "both aware in UTC", "both aware in the hour of Madrid"],
)
def test_a_summary_names_utc_whatever_clock_the_caller_keeps(started: datetime, ended: datetime, start_text: str, end_text: str) -> None:
    """The three ETLs pass ``utc_now()``; a value with a zone is converted, and the two ends of the duration are of one kind."""
    error = rs.the_error_itself(ValueError("a changed input"), ended)

    summary = rs.build_run_summary(etl_name="an_etl", started=started, ended=ended, status="ok", records=7, records_failed=0, errors=[error], last_records_at=STARTED.isoformat())

    assert (summary["start_time"], summary["end_time"], summary["duration_seconds"]) == (start_text, end_text, 4.5)
    assert summary["errors_detail"][0]["timestamp"] == end_text
    assert summary["last_records_at"] == "2026-12-06T06:00:00"  # a stamp kept from the summary of the run before is published again as it came


def test_the_summary_is_written_to_its_files_with_its_zone(tmp_path: Path) -> None:
    summary = rs.build_run_summary(etl_name="an_etl", started=STARTED, ended=MOMENT, status="ok", records=7, records_failed=0, errors=[], last_records_at=None)

    dated, latest = rs.write_run_summaries(tmp_path, summary)

    assert_all_zoned(_read(dated))
    assert_is_utc(_read(dated)["end_time"], MOMENT)
    assert_is_utc(_read(dated)["start_time"], STARTED)
    assert dated.read_bytes() == latest.read_bytes()
    assert rs.previous_run_summary(tmp_path)["end_time"] == ZONED


# --- The aggregate of the runs ---


def test_the_aggregate_names_utc_and_keeps_its_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(etl_runs, "utc_now", lambda: MOMENT)

    written = etl_runs.record_run(tmp_path, "alpha", {"etl_name": "alpha", "end_time": ZONED, "records_loaded": 3}, "src/etl/alpha_etl.py")

    assert written["generated_at"] == written["runs"]["alpha"]["last_updated"] == ZONED_TO_THE_SECOND
    on_disk = _read(etl_runs.runs_file(tmp_path))
    assert on_disk["generated_at"] == on_disk["runs"]["alpha"]["last_updated"] == ZONED_TO_THE_SECOND
    assert on_disk["runs"]["alpha"]["end_time"] == ZONED  # the row is the ETL's summary, as the ETL wrote it


@pytest.mark.parametrize("zone", [None, UTC], ids=["a naive clock", "an aware clock"])
@pytest.mark.parametrize("suffix", SUFFIXES, ids=WAY_IDS)
def test_a_row_without_a_script_is_dated_the_same_whichever_way_its_stamps_say_it(suffix: str, zone) -> None:
    """The grace of the rows written before the field ``script`` existed is measured from ``last_updated``, ``end_time`` or ``start_time``."""
    now = datetime(2026, 12, 2, 16, tzinfo=zone)
    fresh = datetime(2026, 12, 2, 13)
    old = datetime(2026, 11, 29, 16)
    runs = {
        "by_last_updated": {"last_updated": said(fresh, suffix)},
        "by_end_time": {"end_time": said(fresh, suffix)},
        "by_start_time": {"start_time": said(fresh, suffix)},
        "old": {"last_updated": said(old, suffix)},
        "registered": {"script": "src/etl/alpha_etl.py"},
        "legacy_unstamped": {},
    }

    assert etl_runs.dead_rows(runs, ["src/etl/alpha_etl.py"], now) == ["legacy_unstamped", "old"]


# --- The health of the dashboard ---


def _three_etls(tmp_path: Path) -> dict[str, str]:
    """Three sources under ``tmp_path/data`` whose last run ended at ``MOMENT``, each said in one of the ``WAYS``; their names."""
    data = tmp_path / "data" / "metrics"
    runs = {}
    for suffix, name in zip(SUFFIXES, ("alpha", "bravo", "charlie")):
        _write(data / name / "latest_metrics.json", {"etl_name": name, "end_time": said(MOMENT, suffix), "records_loaded": 3, "success_rate": 100.0})
        runs[name] = {"etl_name": name, "end_time": said(MOMENT, suffix), "records_loaded": 3, "success": True}
    _write(data / "etl_runs_latest.json", {"generated_at": "2026-12-06T06:00:04", "runs": runs})
    return runs


@pytest.mark.parametrize("clock", CLOCKS.values(), ids=CLOCK_IDS)
def test_the_health_of_the_dashboard_reads_every_way_and_answers_naming_utc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """``last_run_time`` and the times of the summary were read with ``datetime``, aware for a zoned stamp and naive for one without.

    The fields are ``Stamp``: the model brought both to the clock of ``utc_now()``, and a dump writes the zone. Since T-428
    ``health_monitor`` reads through ``read_stamp()`` before the model sees the value; the answer is the same, and the clock
    patched on the module decides nothing any more.
    """
    monkeypatch.setattr(dashboard, "datetime", clock(MOMENT.replace(tzinfo=UTC)))
    monkeypatch.setattr(dashboard, "utc_now", lambda: MOMENT)
    monkeypatch.setattr(dashboard, "registered_scripts", lambda project_root: None)  # a test root has no orchestrator: no row is dead
    runs = _three_etls(tmp_path)
    monitor = dashboard.HealthMonitor(str(tmp_path / "data"))

    health = [monitor.calculate_etl_health(name) for name in runs]

    assert [entry.status for entry in health] == ["healthy"] * 3
    assert [entry.last_run_time for entry in health] == [MOMENT] * 3 and all(entry.last_run_time.tzinfo is None for entry in health)
    summary = monitor.generate_metrics_summary()
    assert summary.generated_at == MOMENT and summary.last_etl_run_times == {name: MOMENT for name in runs}
    dumped = summary.model_dump()
    assert dumped["generated_at"] == ZONED and dumped["last_etl_run_times"] == {name: ZONED for name in runs}
    assert [entry["last_run_time"] for entry in dumped["etl_health"]] == [ZONED] * 3
    assert json.loads(summary.model_dump_json())["last_etl_run_times"] == {name: ZONED for name in runs}
    overall = monitor.calculate_overall_health()
    assert overall.timestamp == MOMENT
    assert overall.model_dump()["timestamp"] == ZONED and json.loads(overall.model_dump_json())["timestamp"] == ZONED


def test_the_health_of_the_dashboard_reads_a_stamp_of_another_offset_as_the_instant_it_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``2026-12-06T08:00:04.500000+02:00`` is 06:00:04.5 in UTC: the clock of the models keeps the instant, and the dump names UTC (T-428)."""
    monkeypatch.setattr(dashboard, "utc_now", lambda: MOMENT)
    monkeypatch.setattr(dashboard, "registered_scripts", lambda project_root: None)
    two_hours_ahead = "2026-12-06T08:00:04.500000+02:00"
    metrics = tmp_path / "data" / "metrics"
    _write(metrics / "alpha" / "latest_metrics.json", {"etl_name": "alpha", "end_time": two_hours_ahead, "records_loaded": 3, "success_rate": 100.0})
    _write(metrics / "etl_runs_latest.json", {"generated_at": "2026-12-06T06:00:04", "runs": {"alpha": {"etl_name": "alpha", "end_time": two_hours_ahead, "records_loaded": 3, "success": True}}})
    monitor = dashboard.HealthMonitor(str(tmp_path / "data"))

    health = monitor.calculate_etl_health("alpha")
    summary = monitor.generate_metrics_summary()

    assert health.last_run_time == MOMENT and health.last_run_time.tzinfo is None
    assert summary.last_etl_run_times == {"alpha": MOMENT}
    assert health.model_dump()["last_run_time"] == ZONED
    assert summary.model_dump()["last_etl_run_times"] == {"alpha": ZONED}


def test_an_entry_of_the_cache_read_from_a_dump_with_its_zone_expires_against_the_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The entry compares its stamp with ``utc_now()``: read from a dump that names the zone, the subtraction raised."""
    monkeypatch.setattr(dashboard, "utc_now", lambda: MOMENT)
    monkeypatch.setattr(dashboard_models, "utc_now", lambda: MOMENT)
    monitor = dashboard.HealthMonitor(str(tmp_path / "data"))

    entry = dashboard_models.MetricsCacheEntry(data={"status": "ok"}, timestamp=ZONED)

    assert entry.timestamp == MOMENT and entry.timestamp.tzinfo is None
    assert entry.is_expired() is False
    monitor.set_cached_response("health", {"status": "ok"})
    assert monitor._cache["health"].model_dump()["timestamp"] == ZONED
    monkeypatch.setattr(dashboard_models, "utc_now", lambda: MOMENT + timedelta(minutes=6))
    assert entry.is_expired() is True
    monkeypatch.setattr(dashboard, "utc_now", lambda: MOMENT + timedelta(minutes=6))
    assert monitor.get_cached_response("health") is None  # six minutes later, past its five


@pytest.mark.parametrize("suffix", SUFFIXES, ids=WAY_IDS)
def test_the_models_of_the_dashboard_read_every_way_and_write_one(suffix: str) -> None:
    """A field that holds a stamp of ours: the clock of ``utc_now()`` in memory, whichever way the value came, and the zone in a dump."""
    fields = [
        (dashboard_models.HealthStatus, "timestamp", {"status": "ok"}),
        (dashboard_models.MetricsSummary, "generated_at", {"total_sources": 1, "total_items": 1, "last_etl_run_times": {}, "error_rates_per_source": {}}),
        (dashboard_models.ETLHealthMetrics, "last_run_time", {"etl_name": "alpha"}),
        (dashboard_models.MetricsCacheEntry, "timestamp", {"data": {}}),
    ]
    for klass, name, required in fields:
        built = klass(**required, **{name: MOMENT})
        assert getattr(built, name) == MOMENT and getattr(built, name).tzinfo is None, f"{klass.__name__}.{name} built with the clock"
        assert built.model_dump()[name] == ZONED and json.loads(built.model_dump_json())[name] == ZONED, f"{klass.__name__}.{name} written"
        read = klass(**required, **{name: said(MOMENT, suffix)})
        assert getattr(read, name) == MOMENT and getattr(read, name).tzinfo is None, f"{klass.__name__}.{name} read {suffix!r}"


def test_the_times_of_the_summary_read_every_way_and_write_one() -> None:
    times = {"offset": said(MOMENT, "+00:00"), "zulu": said(MOMENT, "Z"), "naked": MOMENT, "never": None}
    required = {"generated_at": MOMENT, "total_sources": 4, "total_items": 9, "error_rates_per_source": {}}

    summary = dashboard_models.MetricsSummary(**required, last_etl_run_times=times)

    assert summary.last_etl_run_times == {"offset": MOMENT, "zulu": MOMENT, "naked": MOMENT, "never": None}
    assert all(moment is None or moment.tzinfo is None for moment in summary.last_etl_run_times.values())
    assert summary.model_dump()["last_etl_run_times"] == {"offset": ZONED, "zulu": ZONED, "naked": ZONED, "never": None}
    assert json.loads(summary.model_dump_json())["last_etl_run_times"] == {"offset": ZONED, "zulu": ZONED, "naked": ZONED, "never": None}


# --- The health of the dashboard: where it looks for its data (T-462) ---
#
# ``HealthMonitor()`` took ``data`` from the folder the process was started in, and the dashboard builds it with the default:
# started from anywhere else, ``/health`` and ``/metrics`` read no run. A relative ``data_dir`` is the one under the project root
# now; an absolute one is taken as it is. The root the monitor reads is the name of its own module, and the client is the one
# ``test_log_types_app_and_utilities`` builds: Flask's, on the server of the dashboard's own app.


def test_a_relative_data_dir_of_the_health_monitor_is_under_the_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-462: the default is the ``data`` of the project root, wherever the current directory is."""
    project = tmp_path / "project"
    started_from = tmp_path / "started_from" / "data" / "metrics"
    started_from.mkdir(parents=True)
    monkeypatch.chdir(started_from)
    monkeypatch.setattr(dashboard, "get_project_root", lambda: str(project))

    monitor = dashboard.HealthMonitor()

    assert monitor.data_dir == project / "data"
    assert monitor.metrics_dir == project / "data" / "metrics"


def test_an_absolute_data_dir_of_the_health_monitor_is_taken_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests of the stamps above hand ``str(tmp_path / "data")``: an absolute path names its own root."""
    monkeypatch.setattr(dashboard, "get_project_root", lambda: str(tmp_path / "project"))
    given = tmp_path / "given"

    monitor = dashboard.HealthMonitor(str(given))

    assert monitor.data_dir == given and monitor.metrics_dir == given / "metrics"


def test_the_health_and_metrics_routes_read_the_data_of_the_project_wherever_the_process_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-462: started from a folder that holds a ``data`` of its own, with no run in it, the two routes answer with the runs of the project."""
    project = tmp_path / "project"
    runs = _three_etls(project)
    started_from = tmp_path / "started_from"
    _write(started_from / "data" / "metrics" / "etl_runs_latest.json", {"generated_at": "2026-12-06T06:00:04", "runs": {}})
    monkeypatch.setattr(dashboard, "get_project_root", lambda: str(project))
    monkeypatch.chdir(started_from)
    monkeypatch.setattr(app_module, "health_monitor", dashboard.HealthMonitor())  # the app built its own when it was imported
    client = app_module.server.test_client()

    health = client.get("/health").get_json()
    metrics = client.get("/metrics").get_json()

    assert health["status"] == "ok" and health["details"]["total_etl_runs"] == 3
    assert metrics["total_sources"] == 3 and sorted(metrics["last_etl_run_times"]) == sorted(runs)


# --- The Metrics tab reads the summaries: a reader that changes nothing and takes every way ---


@pytest.mark.parametrize("suffix", SUFFIXES, ids=WAY_IDS)
def test_the_metrics_tab_shows_one_text_for_the_instant_whichever_way_the_file_says_it(suffix: str) -> None:
    text = said(MOMENT, suffix)

    parsed = metrics_tab.MetricsManager()._parse_datetime(text)

    assert parsed == MOMENT.replace(tzinfo=UTC) and parsed.utcoffset() == timedelta(0)
    shown = metrics_tab._format_datetime(text)
    assert shown == "6 dic 2026 06:00 UTC"  # the day and the hour as the tab writes them
    assert shown == metrics_tab._format_datetime(parsed) == metrics_tab._format_datetime(ZONED)


def test_the_metrics_tab_orders_the_sources_by_their_instants_whatever_kind_of_stamp_each_row_carries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sorting of the courses broke on a file that mixed both kinds (PR 133): three sources, each with its own kind, newest first."""
    now = datetime.now(UTC)
    truncated = now.replace(tzinfo=None, microsecond=0)
    data = tmp_path / "data"
    runs = {}
    for name, hours, suffix in zip(("oldest", "middle", "newest"), (3, 2, 1), SUFFIXES):
        ended = (truncated - timedelta(hours=hours)).isoformat() + suffix
        record = {"etl_name": name, "start_time": ended, "end_time": ended, "duration_seconds": 1.0, "records_loaded": 3, "error_count": 0, "errors_detail": [], "success": True}
        _write(data / name / "output" / "run_summary_latest.json", record)
        runs[name] = record
    _write(data / "metrics" / "etl_runs_latest.json", {"generated_at": truncated.isoformat(), "runs": runs})
    monkeypatch.setattr(metrics_tab, "DATA_DIR", str(data))
    manager = metrics_tab.MetricsManager()

    manager.load_data()

    assert [metric["name"] for metric in manager.metrics_data] == ["newest", "middle", "oldest"]
    assert [metric["last_run_time"] for metric in manager.metrics_data] == [truncated.replace(tzinfo=UTC) - timedelta(hours=hours) for hours in (1, 2, 3)]
    assert manager.get_metrics_summary()["last_24h_errors"] == 0  # against ``datetime.now(UTC)``: no subtraction raises
    assert [event["name"] for event in manager.get_time_series_data(days=7)] == ["oldest", "middle", "newest"]  # by the instants, oldest first
    assert manager.get_error_counts() == {}
