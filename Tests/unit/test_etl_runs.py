"""The runs aggregate ``data/metrics/etl_runs_latest.json``: one writer at a time (T-300) and no row without a
registered script (T-303)."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.utils import etl_runs
from src.utils.etl_runs import dead_rows, entry_script, read_runs, record_run, registered_scripts, runs_file

ORCHESTRATOR = """
ETL_SCRIPTS = [
    "src/etl/alpha_etl.py",
    "src/etl/beta_etl.py",
]
"""


@pytest.fixture()
def root(tmp_path):
    """A project root with an orchestrator that registers two scripts."""
    (tmp_path / "run_all_etl_orchestrator.py").write_text(ORCHESTRATOR, encoding="utf-8")
    return tmp_path


def _summary(name):
    return {"etl_name": name, "success": True, "records_loaded": 3}


# --- T-300: concurrent writers ---


def test_eight_writers_ending_together_keep_every_row(root):
    """Four workers end at once in production; eight here, released by a barrier so that every read-modify-write
    overlaps another. Before the lock the last writer put back the file it had read and the row of the other was
    gone until its next run."""
    writers = 8
    rounds = 12
    barrier = threading.Barrier(writers)

    def write(writer):
        barrier.wait()
        for round_number in range(rounds):
            record_run(root, f"etl_{writer}", _summary(f"etl_{writer}") | {"round": round_number}, "src/etl/alpha_etl.py")

    with ThreadPoolExecutor(max_workers=writers) as pool:
        list(pool.map(write, range(writers)))

    runs = read_runs(runs_file(root))
    assert sorted(runs) == sorted(f"etl_{writer}" for writer in range(writers))
    for writer in range(writers):
        assert runs[f"etl_{writer}"]["round"] == rounds - 1  # the last write of each writer is the one kept


def test_a_reader_never_sees_the_file_half_written(root):
    """The file is replaced whole (a temporary file renamed over it), so a reader that reads while others write
    always gets a whole JSON document. On Windows a reader can be refused the file for an instant while it is being
    renamed (a sharing violation): that is the reader's lot on that platform, not a half file."""
    stop = threading.Event()
    errors = []
    refused = []

    def reader():
        while not stop.is_set():
            try:
                json.loads(runs_file(root).read_text(encoding="utf-8"))
            except PermissionError as error:  # Windows only: the rename holds the file for an instant
                refused.append(error)
            except (OSError, ValueError) as error:
                errors.append(error)

    record_run(root, "seed", _summary("seed"), None)
    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for round_number in range(60):
            record_run(root, f"etl_{round_number % 4}", _summary("x") | {"round": round_number}, None)
    finally:
        stop.set()
        thread.join()

    assert errors == []
    assert len(read_runs(runs_file(root))) == 5
    assert not runs_file(root).with_name("etl_runs_latest.json.tmp").exists()


def test_the_aggregate_keeps_the_shape_the_readers_know(root):
    record_run(root, "alpha", _summary("alpha"), None)
    path = runs_file(root)
    assert path.name == "etl_runs_latest.json" and path.parent.name == "metrics"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert set(payload) == {"generated_at", "runs"}
    assert payload["runs"]["alpha"]["etl_name"] == "alpha"
    assert payload["runs"]["alpha"]["records_loaded"] == 3
    assert payload["runs"]["alpha"]["last_updated"] == payload["generated_at"]


def test_an_unreadable_file_starts_a_new_one(root):
    runs_file(root).parent.mkdir(parents=True)
    runs_file(root).write_text("{not json", encoding="utf-8")
    record_run(root, "alpha", _summary("alpha"), None)
    assert sorted(read_runs(runs_file(root))) == ["alpha"]


# --- T-303: rows without a registered script ---


def test_the_registry_is_read_from_the_orchestrator_and_none_when_it_is_missing(tmp_path):
    assert registered_scripts(tmp_path / "nowhere") is None
    (tmp_path / "run_all_etl_orchestrator.py").write_text(ORCHESTRATOR, encoding="utf-8")
    assert registered_scripts(tmp_path) == ["src/etl/alpha_etl.py", "src/etl/beta_etl.py"]


def test_the_entry_script_is_the_registered_one_and_none_otherwise(root):
    assert entry_script(root, "src/etl/alpha_etl.py") == "src/etl/alpha_etl.py"
    assert entry_script(root, str(root / "src" / "etl" / "alpha_etl.py")) == "src/etl/alpha_etl.py"  # absolute
    assert entry_script(root, "src/etl/retired_etl.py") is None  # a script that is not registered
    assert entry_script(root, "") is None
    assert entry_script(root / "nowhere", "src/etl/alpha_etl.py") is None  # no orchestrator: no registry


def test_a_row_whose_script_is_not_registered_is_dead(root):
    now = datetime(2026, 12, 2, 16, tzinfo=UTC)
    registered = registered_scripts(root)
    runs = {
        "alpha": {"script": "src/etl/alpha_etl.py"},
        "retired": {"script": "src/etl/retired_etl.py", "last_updated": now.isoformat()},
        "legacy_fresh": {"last_updated": (now - timedelta(hours=3)).isoformat()},
        "legacy_old": {"last_updated": (now - timedelta(days=3)).isoformat()},
        "legacy_unstamped": {},
        "not_a_row": "garbage",
    }
    assert dead_rows(runs, registered, now) == ["legacy_old", "legacy_unstamped", "not_a_row", "retired"]
    assert dead_rows(runs, None, now) == []  # an unknown registry drops nothing


def test_writing_drops_the_dead_rows_and_keeps_the_live_ones(root, monkeypatch):
    now = datetime(2026, 12, 2, 16, tzinfo=UTC)
    monkeypatch.setattr(etl_runs, "utc_now", lambda: now.replace(tzinfo=None))  # the grace is measured from this moment, whatever the day (T-320)
    path = runs_file(root)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "generated_at": "x",
                "runs": {
                    "retired": {"script": "src/etl/retired_etl.py"},
                    "legacy_old": {"last_updated": (now - timedelta(days=3)).isoformat()},
                    "legacy_fresh": {"last_updated": (now - timedelta(hours=1)).isoformat()},
                    "beta": {"script": "src/etl/beta_etl.py"},
                },
            }
        ),
        encoding="utf-8",
    )

    record_run(root, "alpha", _summary("alpha"), "src/etl/alpha_etl.py")

    runs = read_runs(path)
    assert sorted(runs) == ["alpha", "beta", "legacy_fresh"]
    assert runs["alpha"]["script"] == "src/etl/alpha_etl.py"


def test_nothing_is_dropped_when_the_registry_is_unknown(tmp_path):
    """A test root holds no orchestrator: then no row is dead, whatever it says, and the file is only added to."""
    path = runs_file(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"runs": {"retired": {"script": "src/etl/retired_etl.py"}}}), encoding="utf-8")
    record_run(tmp_path, "alpha", _summary("alpha"), None)
    assert sorted(read_runs(path)) == ["alpha", "retired"]


def test_a_baseetl_run_names_its_script_when_started_as_one(root, monkeypatch):
    """A BaseETL started as a registered script writes its row with ``script``; under pytest it goes without it."""
    from src.config.settings import get_settings
    from src.etl.base import SimpleETL

    monkeypatch.setattr(get_settings(), "project_root", str(root))
    etl = SimpleETL(name="alpha_etl")
    etl.extract = lambda: [{"data": "a"}]
    etl.transform = lambda data: data
    monkeypatch.setattr(etl_runs.sys, "argv", ["src/etl/alpha_etl.py"])
    etl.run()

    row = read_runs(runs_file(root))["alpha_etl"]
    assert row["script"] == "src/etl/alpha_etl.py" and row["success"] is True


def test_a_baseetl_run_under_pytest_writes_its_row_without_a_script(root, monkeypatch):
    from src.config.settings import get_settings
    from src.etl.base import SimpleETL

    monkeypatch.setattr(get_settings(), "project_root", str(root))
    etl = SimpleETL(name="beta_etl")
    etl.extract = lambda: [{"data": "a"}]
    etl.transform = lambda data: data
    etl.run()

    row = read_runs(runs_file(root))["beta_etl"]
    assert "script" not in row and row["success"] is True
