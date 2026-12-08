"""The launcher runs the orchestrator's list, from the repository root, and never touches ``data/``.

No ETL, dashboard or child process runs here. ``psutil.Popen`` is replaced by
a recorder that keeps the command, the working directory and the output
handle of every start, and hands back a fake child whose end the test
decides. ``project_root()`` points at ``tmp_path``, so nothing lands under
the checkout's ``data/`` or ``logs/``.
"""

import asyncio
import inspect
import json
import logging
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from Tests.conftest import run_coroutine
from Tests.etl.clocks import madrid_clock, utc_clock
from src.launcher import health_monitor
from src.launcher import main as launcher
from src.utils.datetime_utils import utc_now

REPO_ROOT = Path(__file__).resolve().parents[2]
ORCHESTRATOR = REPO_ROOT / "run_all_etl_orchestrator.py"

# How a run of ``script`` ends: its exit code, or None while it is still
# running. ``attempt`` is 1 for the first run of that script, 2 for its first
# restart, and so on.
Outcome = Callable[[str, int], int | None]


def ends_well(script: str, attempt: int) -> int | None:
    """Every run ends with 0 as soon as the launcher looks."""
    return 0


def fails_always(script: str, attempt: int) -> int | None:
    """Every run ends with 1."""
    return 1


def fails_twice(script: str, attempt: int) -> int | None:
    """The first two runs fail, the third ends well."""
    return 1 if attempt <= 2 else 0


def runs_forever(script: str, attempt: int) -> int | None:
    """Never ends on its own."""
    return None


def fails_only(script: str) -> Outcome:
    """Everything ends well but ``script``, which always ends with 1."""

    def outcome(other: str, attempt: int) -> int | None:
        return 1 if other == script else 0

    return outcome


class FakeChild:
    """What the launcher asks of a child process."""

    def __init__(self, script: str, attempt: int, outcome: Outcome, timeline: list[tuple[str, str]], pid: int):
        self.script = script
        self.attempt = attempt
        self.outcome = outcome
        self.timeline = timeline
        self.pid = pid
        self.code: int | None = None
        self.stopped = False

    def is_running(self) -> bool:
        if self.code is None:
            self.code = self.outcome(self.script, self.attempt)
            if self.code is not None:
                self.timeline.append(("end", self.script))
        return self.code is None

    def status(self) -> str:
        return psutil.STATUS_RUNNING if self.code is None else psutil.STATUS_STOPPED

    def poll(self) -> int | None:
        return self.code

    def wait(self, timeout: float | None = None) -> int | None:
        return self.code

    def children(self, recursive: bool = False) -> list["FakeChild"]:
        return []

    def terminate(self) -> None:
        self.stopped = True
        self.code = -15 if self.code is None else self.code

    def kill(self) -> None:
        self.stopped = True
        self.code = -9 if self.code is None else self.code


class Recorder:
    """Stands in for ``psutil.Popen``: every start is written down, no process is created."""

    def __init__(self, outcome: Outcome = ends_well):
        self.outcome = outcome
        self.starts: list[dict] = []
        self.timeline: list[tuple[str, str]] = []  # ("start" | "end", script), in order
        self.children: list[FakeChild] = []

    def __call__(self, cmd: list[str], **kwargs) -> FakeChild:
        script = cmd[-1]
        attempt = len(self.started(script)) + 1  # counted before the start is written down
        self.timeline.append(("start", script))
        self.starts.append({"cmd": cmd, **kwargs})
        child = FakeChild(script, attempt, self.outcome, self.timeline, pid=4242 + len(self.children))
        self.children.append(child)
        return child

    def started(self, script: str | None = None) -> list[str]:
        """The scripts started so far, in order; only ``script``'s runs when it is given."""
        return [start["cmd"][-1] for start in self.starts if script is None or start["cmd"][-1] == script]


def use_recorder(monkeypatch: pytest.MonkeyPatch, outcome: Outcome = ends_well) -> Recorder:
    """From now on the launcher starts fake children that end as ``outcome`` says."""
    fake = Recorder(outcome)
    stand_in = SimpleNamespace(Popen=fake, NoSuchProcess=psutil.NoSuchProcess, AccessDenied=psutil.AccessDenied, STATUS_ZOMBIE=psutil.STATUS_ZOMBIE)
    monkeypatch.setattr(launcher, "psutil", stand_in)
    return fake


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    return use_recorder(monkeypatch)


def write_orchestrator(root: Path, scripts: list[str]) -> None:
    """A stand-in orchestrator in ``root`` whose list is ``scripts``, each of them an empty file."""
    entries = ",\n".join(f'    "{script}"' for script in scripts)
    (root / ORCHESTRATOR.name).write_text(f'"""Stand-in for the root orchestrator."""\n\nETL_SCRIPTS = [\n{entries},\n]\n', encoding="utf-8")
    for script in scripts:
        path = root / script
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


@pytest.fixture
def fake_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``project_root()`` is ``tmp_path/repo`` for the launcher and its health monitor."""
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(launcher, "project_root", lambda: root)
    monkeypatch.setattr(health_monitor, "project_root", lambda: root)
    return root


TEN_SCRIPTS = [f"src/etl/area{i // 4}/script_{i}.py" for i in range(10)]


def batches_of(scripts: list[str], size: int) -> list[list[str]]:
    return [scripts[start : start + size] for start in range(0, len(scripts), size)]


def no_main_loop_error(caplog: pytest.LogCaptureFixture) -> None:
    assert "Error in main loop" not in caplog.text, caplog.text


# ---------------------------------------------------------------------------
# The list: the orchestrator's, read at run time, never a copy
# ---------------------------------------------------------------------------


def test_the_plan_is_the_orchestrator_list_whatever_its_length(monkeypatch: pytest.MonkeyPatch):
    """Whatever ``ETL_SCRIPTS`` holds today, the plan is that list, in that order, ``DEFAULT_ETL_WORKERS`` per batch.

    The length is not written here: the list grows with every registered
    source, and the launcher used to run a hand copy of it that had drifted
    to 38 of the registered scripts.
    """
    # Other tests of the session import the orchestrator by name. Take the cached module away, so that
    # "nothing is left behind" below holds in any order and not only when this file runs alone.
    monkeypatch.delitem(sys.modules, "run_all_etl_orchestrator", raising=False)
    path_before = list(sys.path)
    scripts = launcher.load_etl_scripts()
    assert scripts, "ETL_SCRIPTS is empty"
    assert len(scripts) == len(set(scripts))
    plan = launcher.ETLScheduler({}).plan()
    assert [script for batch in plan for script in batch] == list(scripts)
    assert all(len(batch) == launcher.DEFAULT_ETL_WORKERS for batch in plan[:-1]) and 0 < len(plan[-1]) <= launcher.DEFAULT_ETL_WORKERS

    # Read from the file itself, independently: the same list. The read leaves
    # nothing behind in the interpreter: no cached module, no new entry on sys.path.
    namespace = {"__name__": "orchestrator_read_by_the_test"}
    exec(compile(ORCHESTRATOR.read_text(encoding="utf-8"), str(ORCHESTRATOR), "exec"), namespace)
    assert scripts == list(namespace["ETL_SCRIPTS"])
    assert "run_all_etl_orchestrator" not in sys.modules
    assert sys.path == path_before


def test_the_launcher_names_no_script_of_its_own():
    """No script path is written in the launcher: the list lives in one place."""
    scripts = launcher.load_etl_scripts()
    for module in (launcher, health_monitor):
        named = [script for script in scripts if script in inspect.getsource(module)]
        assert not named, f"{module.__name__} names: {named}"
    assert not hasattr(launcher.ETLScheduler, "etl_categories")


def test_a_changed_copy_of_the_list_changes_the_plan(fake_root: Path):
    """The list is read where ``project_root()`` points, each time a cycle is planned.

    A copy of the orchestrator with one more entry, first in the list, makes
    the launcher plan one more script, first in the first batch.
    """
    added = "src/etl/new_area/new_etl.py"
    (fake_root / added).parent.mkdir(parents=True)
    (fake_root / added).touch()
    source = ORCHESTRATOR.read_text(encoding="utf-8")
    marker = "ETL_SCRIPTS = ["
    assert marker in source, "the orchestrator no longer declares ETL_SCRIPTS as a list literal"
    (fake_root / ORCHESTRATOR.name).write_text(source.replace(marker, f'{marker}\n    "{added}",', 1), encoding="utf-8")

    namespace = {"__name__": "orchestrator_read_by_the_test"}
    exec(compile(source, str(ORCHESTRATOR), "exec"), namespace)
    today = list(namespace["ETL_SCRIPTS"])
    scripts = launcher.load_etl_scripts()
    assert scripts == [added, *today]
    plan = launcher.ETLScheduler({}).plan()
    assert plan[0] == [added, *today[: launcher.DEFAULT_ETL_WORKERS - 1]]
    assert [script for batch in plan for script in batch] == scripts


# ---------------------------------------------------------------------------
# A cycle: every script, from the root, five at a time, its output in a file
# ---------------------------------------------------------------------------


def test_a_cycle_starts_every_script_from_the_root_five_at_a_time(fake_root: Path, recorder: Recorder):
    """Each script runs once, as ``uv run python <script>`` from the root, after the batch before it ended.

    The old launcher started every script of a category at once, with pipes
    nobody read: a chatty child filled its pipe and blocked for good.
    """
    write_orchestrator(fake_root, TEN_SCRIPTS)
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    run_coroutine(scheduler.start_all_processes())

    assert recorder.started() == TEN_SCRIPTS
    assert [start["cmd"] for start in recorder.starts] == [[sys.executable, "-m", "uv", "run", "python", script] for script in TEN_SCRIPTS]
    assert {start["cwd"] for start in recorder.starts} == {str(fake_root)}
    for start, script in zip(recorder.starts, TEN_SCRIPTS, strict=True):
        assert start["stdout"] is not subprocess.PIPE and start["stderr"] is not subprocess.PIPE
        assert Path(start["stdout"].name) == fake_root / "logs" / "launcher" / f"{Path(script).stem}.log"

    events = recorder.timeline
    batches = batches_of(TEN_SCRIPTS, launcher.DEFAULT_ETL_WORKERS)
    for number, batch in enumerate(batches[1:], start=1):
        first_start = events.index(("start", batch[0]))
        assert all(events.index(("end", script)) < first_start for script in batches[number - 1]), f"batch {number + 1} started before batch {number} ended"


def test_a_script_that_fails_is_restarted_up_to_three_times(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """A non-zero exit is restarted in the same batch, three times at most; the others are left alone."""
    failing = TEN_SCRIPTS[1]
    write_orchestrator(fake_root, TEN_SCRIPTS)
    recorder = use_recorder(monkeypatch, fails_only(failing))
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    run_coroutine(scheduler.start_all_processes())

    assert recorder.started(failing) == [failing] * 4
    assert [script for script in recorder.started() if script != failing] == [script for script in TEN_SCRIPTS if script != failing]
    assert scheduler.failed() == []  # its restarts are spent: the health monitor will not add more


def test_a_script_that_recovers_is_restarted_only_until_it_ends_well(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """Two failures, then a clean run: three starts, and the batch moves on."""

    def flaky(script: str, attempt: int) -> int | None:
        return fails_twice(script, attempt) if script == TEN_SCRIPTS[5] else 0

    write_orchestrator(fake_root, TEN_SCRIPTS)
    recorder = use_recorder(monkeypatch, flaky)
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    run_coroutine(scheduler.start_all_processes())

    assert recorder.started(TEN_SCRIPTS[5]) == [TEN_SCRIPTS[5]] * 3
    assert len(recorder.starts) == len(TEN_SCRIPTS) + 2
    assert scheduler.failed() == []


def test_a_script_that_ends_well_is_never_restarted(fake_root: Path, recorder: Recorder):
    """Finishing is not dying: a cycle of scripts that end with 0 starts each once, and nothing at recovery time."""
    write_orchestrator(fake_root, TEN_SCRIPTS)
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    run_coroutine(scheduler.start_all_processes())
    run_coroutine(scheduler.restart_failed())
    assert recorder.started() == TEN_SCRIPTS
    assert scheduler.failed() == []


def test_a_missing_or_broken_orchestrator_starts_nothing_and_says_why(fake_root: Path, recorder: Recorder, caplog: pytest.LogCaptureFixture):
    """No orchestrator file, or a broken one: one error line, no start, no exception out of the cycle."""
    scheduler = launcher.ETLScheduler({})
    with caplog.at_level(logging.ERROR, logger=launcher.logger.name):
        assert run_coroutine(scheduler.start_all_processes()) == {}
    assert recorder.starts == []
    assert any("run_all_etl_orchestrator" in record.getMessage() for record in caplog.records), caplog.text

    (fake_root / ORCHESTRATOR.name).write_text("ETL_SCRIPTS = [", encoding="utf-8")  # a syntax error
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger=launcher.logger.name):
        assert run_coroutine(scheduler.start_all_processes()) == {}
    assert recorder.starts == []
    assert "SyntaxError" in caplog.text


def test_a_script_that_is_gone_is_skipped_not_started(fake_root: Path, recorder: Recorder, caplog: pytest.LogCaptureFixture):
    """A listed file that does not exist is one warning, and the cycle goes on."""
    write_orchestrator(fake_root, TEN_SCRIPTS[:3])
    (fake_root / TEN_SCRIPTS[1]).unlink()
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    with caplog.at_level(logging.WARNING, logger=launcher.logger.name):
        started = run_coroutine(scheduler.start_all_processes())
    assert recorder.started() == [TEN_SCRIPTS[0], TEN_SCRIPTS[2]]
    assert len(started["batch 1"]) == 2
    assert "script_1.py" in caplog.text


def test_a_script_that_hangs_is_stopped_and_not_restarted(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """Past the timeout a script is stopped, counts as spent, and the cycle goes on.

    Without it one hung script would hold its batch for ever, and with it
    every cycle after that.
    """
    write_orchestrator(fake_root, TEN_SCRIPTS[:2])
    clock = [1_000.0]
    monkeypatch.setattr(launcher, "time", SimpleNamespace(time=lambda: clock[0]))

    def hangs(script: str, attempt: int) -> int | None:
        clock[0] += 10  # every look at the children takes ten seconds
        return None if script == TEN_SCRIPTS[0] else 0

    recorder = use_recorder(monkeypatch, hangs)
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    scheduler.script_timeout = 60
    run_coroutine(scheduler.start_all_processes())

    assert recorder.children[0].stopped
    assert recorder.started() == TEN_SCRIPTS[:2]  # stopped, not restarted
    assert scheduler.failed() == []  # spent: the next cycle runs it again


# ---------------------------------------------------------------------------
# Defaults and places: the same cadence and ports as the container
# ---------------------------------------------------------------------------


def test_defaults_match_the_container(monkeypatch: pytest.MonkeyPatch):
    """One cadence and one port everywhere: the container's scheduler, the orchestrator, the dashboard script."""
    from deployment import etl_scheduler

    monkeypatch.delenv("WATCHTOWER_ETL_INTERVAL", raising=False)
    monkeypatch.delenv("WATCHTOWER_DASHBOARD_PORT", raising=False)
    assert launcher.DEFAULT_ETL_INTERVAL == etl_scheduler.get_interval() == 7200
    assert "--workers 5" in (REPO_ROOT / "run_all_etl.sh").read_text(encoding="utf-8")  # five since T-327: the orchestrator's own default too
    assert launcher.DEFAULT_ETL_WORKERS == 5
    assert '--workers", type=int, default=5' in (REPO_ROOT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8")
    assert '"7780"' in (REPO_ROOT / "run_watchtower_dashboard.py").read_text(encoding="utf-8")
    assert launcher.DEFAULT_DASHBOARD_PORT == 7780

    config = launcher.WatchtowerLauncher(launcher.ExecutionMode.DEVELOPMENT).config
    assert config["etl_interval"] == 7200 and config["dashboard_port"] == 7780


def test_logs_go_under_the_repository_root(fake_root: Path, recorder: Recorder):
    """Nothing is written relative to the current directory: ``logs/`` is the root's."""
    write_orchestrator(fake_root, TEN_SCRIPTS[:1])
    launcher_object = launcher.WatchtowerLauncher(launcher.ExecutionMode.DEVELOPMENT)
    assert not (fake_root / "logs").exists()  # building one writes nothing: logging starts with run()
    assert launcher_object.log_file == fake_root / "logs" / "launcher.log"
    scheduler = launcher.ETLScheduler({})
    assert scheduler.log_file(TEN_SCRIPTS[0]) == fake_root / "logs" / "launcher" / "script_0.log"

    # The dashboard's output goes to a file too, not to a pipe nobody reads.
    dashboard = run_coroutine(launcher_object.start_dashboard())
    assert recorder.starts[-1]["cmd"] == [sys.executable, "-m", "uv", "run", "python", "run_watchtower_dashboard.py"]
    assert recorder.starts[-1]["cwd"] == str(fake_root)
    assert Path(recorder.starts[-1]["stdout"].name) == fake_root / "logs" / "launcher" / "dashboard.log"
    assert dashboard.name == "dashboard"


def test_a_stopped_launcher_terminates_what_is_still_running(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """Shutdown stops the children instead of leaving them write into ``data/`` with nobody watching."""
    write_orchestrator(fake_root, TEN_SCRIPTS[:1])
    recorder = use_recorder(monkeypatch, runs_forever)
    scheduler = launcher.ETLScheduler({})
    info = scheduler._start_etl_process(TEN_SCRIPTS[0])
    assert info is not None and info.is_alive()

    run_coroutine(scheduler.shutdown())

    assert recorder.children[0].stopped
    assert scheduler.etl_processes == {}


# ---------------------------------------------------------------------------
# The main loop: one cycle at start, the next one interval seconds after it ends
# ---------------------------------------------------------------------------


class FakeMonitor:
    """Stands in for the health monitor: keeps its config, does nothing."""

    def __init__(self, config: dict):
        self.config = config
        self.running = True

    async def run_monitoring_loop(self, etl_scheduler=None):
        return None


def test_one_cycle_at_start_then_one_per_interval_from_the_end(fake_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """The first cycle runs at start; the next one when the interval has passed since it ended.

    The old loop compared the clock with a zero, so a second full cycle began
    the moment the first one ended: every source was asked twice at each start.
    """
    interval = 7200
    start = 1_000_000.0
    monkeypatch.setenv("WATCHTOWER_ETL_INTERVAL", str(interval))
    write_orchestrator(fake_root, TEN_SCRIPTS[:1])
    recorder = use_recorder(monkeypatch)
    clock = [start]
    monkeypatch.setattr(launcher, "time", SimpleNamespace(time=lambda: clock[0]))
    cycle_ends: list[float] = []
    real_cycle = launcher.ETLScheduler.start_all_processes

    async def counting_cycle(self):
        result = await real_cycle(self)
        cycle_ends.append(clock[0])
        return result

    async def jump(self, seconds: float) -> None:
        """The loop's wait, with a clock that moves: the launcher stops once the second cycle is long over."""
        clock[0] += seconds
        if clock[0] >= start + interval + 10:
            self.running = False

    monkeypatch.setattr(launcher.ETLScheduler, "start_all_processes", counting_cycle)
    monkeypatch.setattr(launcher.WatchtowerLauncher, "_sleep", jump)
    monkeypatch.setattr(launcher.signal, "signal", lambda signum, handler: None)  # the test process keeps its own handlers
    monkeypatch.setattr(launcher, "HealthMonitor", FakeMonitor)

    launcher_object = launcher.WatchtowerLauncher(launcher.ExecutionMode.ETL_ONLY)
    run_coroutine(launcher_object.run())

    no_main_loop_error(caplog)
    assert cycle_ends == [start, start + interval]
    assert recorder.started() == TEN_SCRIPTS[:1] * 2
    assert launcher_object.monitor.config["dashboard"] is False  # this mode runs no dashboard: the monitor is told so
    assert launcher_object.dashboard_process is None


def test_an_explicit_mode_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch):
    """``--mode`` beats ``WATCHTOWER_MODE``, which beats development.

    The old entry point read the variable over the flag, so ``--mode
    production`` silently started whatever the environment said.
    """
    started: list[launcher.ExecutionMode] = []

    class FakeLauncher:
        def __init__(self, mode):
            started.append(mode)

        async def run(self):
            return None

    monkeypatch.setattr(asyncio, "run", run_coroutine)  # main() runs its loop through the same helper, in a thread
    monkeypatch.setattr(launcher, "WatchtowerLauncher", FakeLauncher)
    monkeypatch.setenv("WATCHTOWER_MODE", "production")

    monkeypatch.setattr(sys, "argv", ["main.py", "--mode", "etl_only"])
    launcher.main()
    monkeypatch.setattr(sys, "argv", ["main.py"])
    launcher.main()
    monkeypatch.delenv("WATCHTOWER_MODE")
    launcher.main()

    assert started == [launcher.ExecutionMode.ETL_ONLY, launcher.ExecutionMode.PRODUCTION, launcher.ExecutionMode.DEVELOPMENT]

    monkeypatch.setattr(sys, "argv", ["main.py", "--mode", "no_such_mode"])
    with pytest.raises(SystemExit) as stopped:
        launcher.main()
    assert stopped.value.code == 2  # argparse says what the valid modes are


def test_a_fatal_error_is_said_by_the_module_logger_never_by_the_root_one(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """The last line of the entry point says who speaks: ``src.launcher.main``.

    It went through the root logger, which carries no name, until T-472.
    """

    class BrokenLauncher:
        def __init__(self, mode):
            pass

        async def run(self):
            raise RuntimeError("the loop broke")

    monkeypatch.setattr(asyncio, "run", run_coroutine)
    monkeypatch.setattr(launcher, "WatchtowerLauncher", BrokenLauncher)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    monkeypatch.delenv("WATCHTOWER_MODE", raising=False)

    with pytest.raises(SystemExit) as stopped:
        launcher.main()
    assert stopped.value.code == 1
    fatal = [record for record in caplog.records if record.getMessage() == "Fatal error: the loop broke"]
    assert [record.name for record in fatal] == ["src.launcher.main"]


# ---------------------------------------------------------------------------
# The health monitor: recovery restarts what failed, and never deletes data
# ---------------------------------------------------------------------------


def test_finished_scripts_are_healthy_and_recovery_starts_nothing(fake_root: Path, recorder: Recorder):
    """Between cycles nothing runs: that is healthy, and no recovery starts a new cycle.

    The old check counted finished scripts as unhealthy (fewer than 80 %
    of them alive), and its recovery ran the whole list again.
    """
    write_orchestrator(fake_root, TEN_SCRIPTS)
    scheduler = launcher.ETLScheduler({})
    scheduler.poll_interval = 0
    run_coroutine(scheduler.start_all_processes())
    monitor = health_monitor.HealthMonitor({"dashboard_port": 7780})

    assert run_coroutine(monitor.check_etl_processes_health(scheduler)) == (True, 0, len(TEN_SCRIPTS))
    run_coroutine(monitor.trigger_recovery_actions(health_monitor.HealthMetrics(etl_processes_healthy=False), scheduler))
    assert recorder.started() == TEN_SCRIPTS


def test_recovery_restarts_only_a_script_that_died_with_an_error(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """A watcher that ends with an error between cycles is started again, once per failure."""
    dying, living = "src/watchers/w.py", "src/etl/area0/ok.py"
    write_orchestrator(fake_root, [dying, living])
    recorder = use_recorder(monkeypatch, runs_forever)
    scheduler = launcher.ETLScheduler({})
    assert scheduler._start_etl_process(dying) is not None and scheduler._start_etl_process(living) is not None
    assert scheduler.failed() == []  # both run

    scheduler.etl_processes[dying].process.code = 1  # it dies while nothing is watching
    assert scheduler.failed() == [dying]
    run_coroutine(scheduler.restart_failed())
    assert recorder.started() == [dying, living, dying]
    assert scheduler.failed() == []  # the new run is alive

    scheduler.etl_processes[dying].process.code = 1  # the new run dies too: restarted again
    scheduler.etl_processes[living].process.code = 0  # one that finished well is not
    assert scheduler.failed() == [dying]
    run_coroutine(scheduler.restart_failed())
    assert recorder.started() == [dying, living, dying, dying]
    assert scheduler.failed() == []


def test_disk_cleanup_removes_old_logs_and_never_data(fake_root: Path):
    """At 97 % disk the recovery deletes week-old logs, and not one file of ``data/``.

    The old cleanup also deleted every file under ``data/`` older than 30
    days that was not a checkpoint, on any machine above 85 % full.
    """
    logs, data = fake_root / "logs", fake_root / "data" / "news"
    logs.mkdir()
    data.mkdir(parents=True)
    forty_days_ago = time.time() - 40 * 24 * 3600
    old = [logs / "old.log", data / "old.json", data / "old.parquet", fake_root / "data" / "old_state.json"]
    for path in old:
        path.write_text("x", encoding="utf-8")
        os.utime(path, (forty_days_ago, forty_days_ago))
    fresh = [logs / "new.log", data / "new.json"]
    for path in fresh:
        path.write_text("x", encoding="utf-8")

    monitor = health_monitor.HealthMonitor({"dashboard_port": 7780})
    run_coroutine(monitor.trigger_recovery_actions(health_monitor.HealthMetrics(disk_usage_percent=97.0)))

    assert not (logs / "old.log").exists()
    assert all(path.exists() for path in old[1:]), "the cleanup touched data/"
    assert all(path.exists() for path in fresh)


class RefusedSocket:
    """A socket nothing listens on."""

    def __init__(self, *args, **kwargs):
        pass

    def connect_ex(self, address) -> int:
        return 111  # ECONNREFUSED

    def close(self) -> None:
        pass


def test_a_mode_without_a_dashboard_has_nothing_to_check_there(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """In ETL-only mode the dashboard check is not a failure, and a missing ``data/`` is not corruption.

    The old monitor called an ETL-only launcher unhealthy on every check,
    and logged a system restart every two hours.
    """

    async def no_network(*args, **kwargs):
        raise AssertionError("the monitor went to the network")

    # Only the monitor's own names are replaced: the interpreter's socket stays whole (asyncio needs it).
    monkeypatch.setattr(health_monitor, "requests", SimpleNamespace(get=no_network))
    monkeypatch.setattr(health_monitor, "socket", SimpleNamespace(AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM, socket=RefusedSocket))

    without = health_monitor.HealthMonitor({"dashboard_port": 7780, "dashboard": False})
    assert run_coroutine(without.check_dashboard_health()) is True
    assert run_coroutine(without.check_data_integrity()) is True  # no data/ yet: nothing to be corrupt

    with_dashboard = health_monitor.HealthMonitor({"dashboard_port": 7780, "dashboard": True})
    assert run_coroutine(with_dashboard.check_dashboard_health()) is False  # nothing answers on the port: a real finding

    # A record that says the dashboard is down is unhealthy only for a launcher that has one.
    record = health_monitor.HealthMetrics(etl_processes_healthy=True, system_resources_ok=True, data_integrity_ok=True)
    without.metrics_history.append(record)
    with_dashboard.metrics_history.append(record)
    assert with_dashboard.is_system_healthy(record) is False
    assert without.is_system_healthy(record) is True
    assert "Dashboard" in with_dashboard.get_health_summary()["message"]
    assert without.get_health_summary()["status"] == "healthy"


def test_the_network_is_probed_only_when_asked(fake_root: Path, monkeypatch: pytest.MonkeyPatch):
    """The health monitor asks nothing outside the machine unless ``WATCHTOWER_NETWORK_CHECK`` is true.

    Until T-319 every launcher resolved a name and fetched a URL from a third party every 30 seconds,
    on the machine of whoever was developing. Not probing is not a failure.
    """
    asked: list[str] = []

    def resolve(name: str) -> str:
        asked.append(f"resolve {name}")
        return "resolved"

    def fetch(url: str, timeout: int) -> SimpleNamespace:
        asked.append(f"fetch {url}")
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(health_monitor, "socket", SimpleNamespace(gethostbyname=resolve))
    monkeypatch.setattr(health_monitor, "requests", SimpleNamespace(get=fetch))

    assert run_coroutine(health_monitor.HealthMonitor({"dashboard_port": 7780}).check_network_connectivity()) is True
    assert run_coroutine(health_monitor.HealthMonitor({"dashboard_port": 7780, "network_check": False}).check_network_connectivity()) is True
    assert asked == []

    probing = health_monitor.HealthMonitor({"dashboard_port": 7780, "network_check": True})
    assert run_coroutine(probing.check_network_connectivity()) is True
    assert asked == ["resolve google.com", "fetch https://httpbin.org/get"]

    # The launcher reads the variable the same way as its others: off unless it says "true".
    monkeypatch.delenv("WATCHTOWER_NETWORK_CHECK", raising=False)
    assert launcher.WatchtowerLauncher(launcher.ExecutionMode.DEVELOPMENT).config["network_check"] is False
    monkeypatch.setenv("WATCHTOWER_NETWORK_CHECK", "true")
    assert launcher.WatchtowerLauncher(launcher.ExecutionMode.DEVELOPMENT).config["network_check"] is True


# --- The stamp of a health check (T-409) ---
# ``HealthMetrics.timestamp`` is the clock of UTC in memory, and the file the launcher writes (``logs/health_metrics.jsonl``)
# and its summary say the zone, whatever the clock of the machine is. Until T-409 the check was dated by the clock of the
# machine, without a zone.


def test_the_stamp_of_a_health_check_names_utc_and_its_zone():
    text = health_monitor.HealthMetrics().to_dict()["timestamp"]

    assert text.endswith("+00:00")
    assert abs((datetime.fromisoformat(text) - utc_now().replace(tzinfo=UTC)).total_seconds()) < 60  # read back with the real reader


@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["Madrid's clock", "UTC's clock"])
def test_the_file_of_the_launcher_says_the_instant_whatever_the_clock(fake_root: Path, monkeypatch: pytest.MonkeyPatch, clock):
    evening = datetime(2026, 12, 6, 18, 0)
    monkeypatch.setattr(health_monitor, "datetime", clock(evening.replace(tzinfo=UTC)))
    monkeypatch.setattr(health_monitor, "utc_now", lambda: evening, raising=False)
    monitor = health_monitor.HealthMonitor({"dashboard_port": 7780})

    record = health_monitor.HealthMetrics()  # dated when the check is made
    run_coroutine(monitor.save_metrics(record))
    monitor.metrics_history.append(record)

    written = json.loads((fake_root / "logs" / "health_metrics.jsonl").read_text(encoding="utf-8"))["timestamp"]
    assert written == "2026-12-06T18:00:00+00:00"
    assert datetime.fromisoformat(written) == evening.replace(tzinfo=UTC)  # the frozen instant
    assert monitor.get_health_summary()["timestamp"] == "2026-12-06T18:00:00+00:00"
