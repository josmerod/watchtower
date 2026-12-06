"""The load of the Metrics tab is cached and redone only when its files change (T-180).

The tab rebuilt its data on every render and on every tick of its interval: the orchestrator's runs file and every run
summary inside the seven-day window were read again each time (832 events in production, 4.26 s during a stall). The
load is kept now and repeated only when one of those files changes (path, size and mtime), as the repositories do; the
former five-minute TTL stays as the upper bound.

The run history counts each run once. ``BaseETL`` leaves every run twice, as ``run_summary_<timestamp>.json`` and
again, with the same content, as ``run_summary_latest.json``, and the newest run of every source counted twice: in
``runs_7d``, in the success rate, in the errors and in the mean duration.

Fixtures only: a temporary data root built here, stamped with the current time. Nothing under ``data/`` is read or
written, and the files the loader opens are counted by patching ``open`` in the tab's module alone.
"""

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dash
import pytest
from dash import html

from src.web.dashboard.components import metrics_tab as tab

TICK_OUTPUT = "..metrics-time-series-chart.figure...metrics-error-chart.figure...metrics-table-container.children.."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    """The naive ISO stamp BaseETL writes (``utcnow().isoformat()``): the loader reads it as UTC."""
    return moment.replace(tzinfo=None).isoformat()


def _write(path: Path, payload: object, age: timedelta | None = None) -> None:
    """Write JSON and set its mtime ``age`` before now (now by default)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    stamp = int((_now() - (age or timedelta(0))).timestamp()) * 1_000_000_000
    os.utime(path, ns=(stamp, stamp))


def _record(name: str, end: str, *, success: bool = True, errors: int = 0, loaded: int = 10, duration: float = 2.5) -> dict:
    """A run record with the fields the orchestrator's summary and the run summaries carry."""
    return {"etl_name": name, "start_time": end, "end_time": end, "duration_seconds": duration, "records_loaded": loaded, "error_count": errors, "errors_detail": [], "success": success}


class Root:
    """A temporary data root with the files the loader reads, and the list of what it opens."""

    def __init__(self, base: Path) -> None:
        self.path = base / "data"
        self.runs = self.path / "metrics" / "etl_runs_latest.json"
        self.alpha = self.path / "alpha" / "output"
        self.beta = self.path / "beta" / "output"
        (self.path / "gamma").mkdir(parents=True)  # a component without an output folder
        self.opened: list[Path] = []
        self.write_runs({"alpha": _record("alpha", _iso(_now() - timedelta(hours=2))), "beta": _record("beta", _iso(_now() - timedelta(hours=1)), success=False, errors=2)})
        _write(self.alpha / "run_summary_1.json", _record("alpha", _iso(_now() - timedelta(hours=30)), loaded=100))
        _write(self.alpha / "run_summary_2.json", _record("alpha", _iso(_now() - timedelta(hours=6)), loaded=200, errors=1))
        _write(self.beta / "run_summary_1.json", _record("beta", _iso(_now() - timedelta(hours=1)), success=False, errors=2))
        _write(self.beta / "run_summary_old.json", _record("beta", _iso(_now() - timedelta(days=20)), loaded=999), age=timedelta(days=20))  # outside the window

    def write_runs(self, runs: dict) -> None:
        _write(self.runs, {"generated_at": _iso(_now()), "runs": runs})

    def opened_names(self) -> list[str]:
        return sorted(path.name for path in self.opened)


@pytest.fixture
def root(tmp_path, monkeypatch) -> Root:
    """The tab reads a temporary data root; every file its loader opens is recorded."""
    data = Root(tmp_path)
    monkeypatch.setattr(tab, "DATA_DIR", str(data.path))
    real_open = open

    def counting_open(file, *args, **kwargs):
        data.opened.append(Path(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(tab, "open", counting_open, raising=False)
    return data


def _names(manager) -> list[str]:
    return sorted(metric["name"] for metric in manager.metrics_data)


def _runs(manager, name: str) -> list[dict]:
    """The events of one source in the history, oldest first."""
    return [event for event in manager.get_time_series_data(days=7) if event["name"] == name]


class TestWhatIsRead:
    def test_the_first_load_reads_the_runs_file_and_the_summaries_in_the_window(self, root):
        manager = tab.MetricsManager()

        manager.load_data()

        assert root.opened_names() == ["etl_runs_latest.json", "run_summary_1.json", "run_summary_1.json", "run_summary_2.json"]  # not the one from 20 days ago
        assert _names(manager) == ["alpha", "beta"]
        assert manager.get_source_by_name("alpha")["runs_7d"] == 2 and manager.get_source_by_name("beta")["runs_7d"] == 1

    def test_the_next_load_opens_nothing(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        root.opened.clear()

        manager.load_data()

        assert root.opened == []
        assert _names(manager) == ["alpha", "beta"]

    def test_rendering_the_tab_twice_reads_once(self, root, monkeypatch):
        monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())

        tab.render_metrics_tab()
        root.opened.clear()
        layout = tab.render_metrics_tab()

        assert root.opened == []
        assert tab.metrics_manager.get_metrics_summary()["total_sources"] == 2 and layout is not None

    def test_a_new_summary_is_picked_up(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        _write(root.beta / "run_summary_2.json", _record("beta", _iso(_now()), success=True))
        root.opened.clear()

        manager.load_data()

        assert (root.beta / "run_summary_2.json") in root.opened
        assert manager.get_source_by_name("beta")["runs_7d"] == 2

    def test_a_rewritten_summary_is_picked_up(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        _write(root.alpha / "run_summary_1.json", _record("alpha", _iso(_now() - timedelta(hours=30)), loaded=100, errors=50000))
        root.opened.clear()

        manager.load_data()

        assert (root.alpha / "run_summary_1.json") in root.opened
        assert manager.get_source_by_name("alpha")["error_count"] == 50001  # the new one plus the other summary's

    def test_a_change_in_the_runs_file_is_picked_up(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        root.write_runs({"alpha": _record("alpha", _iso(_now() - timedelta(hours=2)), success=False), "beta": _record("beta", _iso(_now() - timedelta(hours=1)), success=False, errors=2)})
        root.opened.clear()

        manager.load_data()

        assert root.runs in root.opened
        assert manager.get_source_by_name("alpha")["status"] == "failed"

    def test_a_deleted_summary_is_picked_up(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        (root.alpha / "run_summary_2.json").unlink()
        root.opened.clear()

        manager.load_data()

        assert root.opened_names() == ["etl_runs_latest.json", "run_summary_1.json", "run_summary_1.json"]
        assert manager.get_source_by_name("alpha")["runs_7d"] == 1

    def test_the_same_bytes_with_the_same_stamp_are_not_read_again(self, root):
        target = root.alpha / "run_summary_1.json"
        before, content = target.stat(), target.read_bytes()
        manager = tab.MetricsManager()
        manager.load_data()
        target.write_bytes(content)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        root.opened.clear()

        manager.load_data()

        assert root.opened == []

    def test_another_data_root_is_not_served_from_the_cache(self, root, monkeypatch, tmp_path):
        manager = tab.MetricsManager()
        manager.load_data()
        monkeypatch.setattr(tab, "DATA_DIR", str(tmp_path / "elsewhere"))
        root.opened.clear()

        manager.load_data()

        assert _names(manager) == []  # the stamp names the files: another root is another stamp


class TestRunHistory:
    """One event per run: BaseETL leaves every run twice, as run_summary_<timestamp>.json and again as run_summary_latest.json."""

    def test_a_run_left_twice_counts_once(self, root):
        newest = json.loads((root.alpha / "run_summary_2.json").read_text(encoding="utf-8"))
        _write(root.alpha / "run_summary_latest.json", newest)  # the same run, as BaseETL.run() writes it right after the timestamped one
        manager = tab.MetricsManager()

        manager.load_data()

        assert len(_runs(manager, "alpha")) == 2  # not 3: its newest run once

    def test_a_lone_latest_summary_still_counts_once(self, root):
        _write(root.path / "delta" / "output" / "run_summary_latest.json", _record("delta", _iso(_now() - timedelta(hours=3))))  # no timestamped file beside it
        manager = tab.MetricsManager()

        manager.load_data()

        assert len(_runs(manager, "delta")) == 1

    def test_the_latest_summary_counts_though_its_timestamped_file_is_gone(self, root):
        output = root.path / "delta" / "output"
        _write(output / "run_summary_1.json", _record("delta", _iso(_now() - timedelta(hours=30))))
        _write(output / "run_summary_latest.json", _record("delta", _iso(_now() - timedelta(hours=6)), success=False))  # a later run, known by this file alone
        manager = tab.MetricsManager()

        manager.load_data()

        assert len(_runs(manager, "delta")) == 2  # a run is told by its name and time, never by the name of its file

    def test_the_table_counts_each_run_once(self, root):
        output = root.path / "delta" / "output"
        for hours in (50, 26):
            _write(output / f"run_summary_{hours}.json", _record("delta", _iso(_now() - timedelta(hours=hours)), duration=2.0))  # two runs with records
        empty = {**_record("delta", _iso(_now() - timedelta(hours=2)), success=False, errors=1, loaded=0, duration=8.0), "status": "empty"}
        _write(output / "run_summary_2.json", empty)
        _write(output / "run_summary_latest.json", empty)
        root.write_runs({"delta": empty})
        manager = tab.MetricsManager()

        manager.load_data()

        metric = manager.get_source_by_name("delta")
        assert (metric["success_rate"], metric["runs_7d"], metric["error_count"], metric["avg_duration"]) == (66.7, 3, 1, 4.0)

    def test_a_run_left_twice_in_two_shapes_of_one_stamp_counts_once(self, root):
        """T-409: the run summaries say ``…+00:00`` since the wave, next to the stamps without their zone the files keep.

        The timestamped file of alpha keeps the stamp as it was written, and its ``run_summary_latest.json`` says the
        same instant with its zone; for beta it is the other way round, with ``Z``. A run is told by its instant.
        """
        ended = _now().replace(microsecond=0) - timedelta(hours=6)
        _write(root.alpha / "run_summary_2.json", _record("alpha", ended.replace(tzinfo=None).isoformat(), loaded=200, errors=1))
        _write(root.alpha / "run_summary_latest.json", _record("alpha", ended.isoformat(), loaded=200, errors=1))
        beta_run = json.loads((root.beta / "run_summary_1.json").read_text(encoding="utf-8"))
        zoned = beta_run["end_time"] + "Z"  # the run beta already left, as its latest file says it
        _write(root.beta / "run_summary_latest.json", {**beta_run, "start_time": zoned, "end_time": zoned})
        manager = tab.MetricsManager()

        manager.load_data()

        assert len(_runs(manager, "alpha")) == 2  # not 3: the run of six hours ago once
        assert len(_runs(manager, "beta")) == 1  # not 2
        assert manager.get_source_by_name("alpha")["error_count"] == 1


class TestBounds:
    def test_after_the_ttl_it_loads_again_though_nothing_changed(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        root.opened.clear()

        manager.last_updated -= timedelta(seconds=tab.MetricsManager.RELOAD_TTL_SECONDS + 1)
        manager.load_data()

        assert root.runs in root.opened

    def test_force_refresh_loads_again(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        root.opened.clear()

        manager.load_data(force_refresh=True)

        assert root.runs in root.opened


class TestWhatIsLogged:
    """One line per load for the count of latest-run records: it came out twice when the runs file existed (T-385)."""

    PREFIX = "Latest-run records from orchestrator summary"

    def _lines(self, caplog) -> list[str]:
        return [record.getMessage() for record in caplog.records if record.getMessage().startswith(self.PREFIX)]

    def test_the_count_of_latest_run_records_is_logged_once(self, root, caplog):
        with caplog.at_level(logging.INFO, logger=tab.logger.name):
            tab.MetricsManager().load_data()

        assert self._lines(caplog) == [f"{self.PREFIX}: 2"]

    def test_the_rows_left_out_are_counted_in_that_one_line(self, root, caplog):
        """The line kept is the one that says what was left out (T-303): the other said the count and nothing more."""
        gone = {**_record("gone", _iso(_now())), "script": "src/etl/gone/gone_etl.py"}  # a row whose script left the cycle
        root.write_runs({"alpha": _record("alpha", _iso(_now() - timedelta(hours=2))), "gone": gone})

        with caplog.at_level(logging.INFO, logger=tab.logger.name):
            tab.MetricsManager().load_data()

        assert self._lines(caplog) == [f"{self.PREFIX}: 1; 1 left out, no registered script"]


class TestFailures:
    def test_a_failed_load_keeps_the_previous_data_and_is_retried(self, root):
        manager = tab.MetricsManager()
        manager.load_data()
        good = root.runs.read_bytes()
        root.runs.write_text("{", encoding="utf-8")  # a file caught half-written
        root.opened.clear()

        manager.load_data()

        assert _names(manager) == ["alpha", "beta"]  # the tab keeps what it had

        root.runs.write_bytes(good)
        root.opened.clear()
        manager.load_data()
        assert root.runs in root.opened  # the failed load left no stamp behind: the next call tries again

    def test_a_first_load_that_fails_leaves_an_empty_tab_and_does_not_raise(self, root):
        root.runs.write_text("{", encoding="utf-8")
        manager = tab.MetricsManager()

        manager.load_data()

        assert _names(manager) == [] and manager.loaded is True


class TestConcurrency:
    def test_two_loads_at_once_read_once_and_readers_keep_the_previous_data(self, root, monkeypatch):
        manager = tab.MetricsManager()
        manager.load_data()
        _write(root.beta / "run_summary_2.json", _record("beta", _iso(_now()), success=True))
        started, release = threading.Event(), threading.Event()
        real_load = tab.json.load

        def slow_load(fp, *args, **kwargs):
            started.set()
            assert release.wait(10)
            return real_load(fp, *args, **kwargs)

        monkeypatch.setattr(tab.json, "load", slow_load)
        root.opened.clear()
        first = threading.Thread(target=manager.load_data)
        second = threading.Thread(target=manager.load_data)

        first.start()
        assert started.wait(10)
        assert _names(manager) == ["alpha", "beta"] and manager.get_source_by_name("beta")["runs_7d"] == 1  # the previous data while the load runs
        second.start()
        time.sleep(0.1)  # the second load reaches the lock
        release.set()
        first.join(10)
        second.join(10)

        assert not first.is_alive() and not second.is_alive()
        assert root.opened.count(root.runs) == 1  # the second load found the result of the first
        assert manager.get_source_by_name("beta")["runs_7d"] == 2


def _tick_app() -> dash.Dash:
    """A bare Dash app with the tab's callbacks registered, to fire the interval's callback the way the browser does."""
    app = dash.Dash("test-metrics", suppress_callback_exceptions=True)
    app.layout = html.Div(id="root")
    tab.register_metrics_callbacks(app)
    return app


def _fire_tick(app: dash.Dash, n_intervals: int):
    body = {
        "output": TICK_OUTPUT,
        "outputs": [{"id": "metrics-time-series-chart", "property": "figure"}, {"id": "metrics-error-chart", "property": "figure"}, {"id": "metrics-table-container", "property": "children"}],
        "inputs": [{"id": "metrics-update-interval", "property": "n_intervals", "value": n_intervals}],
        "changedPropIds": ["metrics-update-interval.n_intervals"],
        "state": [],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-500:]
    return response.get_json()["response"]


class TestTheTab:
    def test_a_tick_rebuilds_the_views_without_reading_the_files_again(self, root, monkeypatch):
        monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())
        app = _tick_app()
        tab.render_metrics_tab()
        root.opened.clear()

        response = _fire_tick(app, 1)

        assert root.opened == []
        assert "metrics-table-container" in response

    def test_a_tick_after_a_change_reads_the_files_once(self, root, monkeypatch):
        monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())
        app = _tick_app()
        tab.render_metrics_tab()
        _write(root.beta / "run_summary_2.json", _record("beta", _iso(_now()), success=True))
        root.opened.clear()

        _fire_tick(app, 1)

        assert root.opened.count(root.runs) == 1

    def test_the_interval_does_not_fire_on_mount(self, root, monkeypatch):
        """The render fills the three outputs already: a fire on mount would build them twice per opening."""
        monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())

        app = _tick_app()

        (callback,) = [entry for entry in app._callback_list if entry["output"] == TICK_OUTPUT]
        assert callback["prevent_initial_call"] is True
