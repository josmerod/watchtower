#!/usr/bin/env python3
"""Watchtower launcher: the dashboard and the ETL cycle on a developer's machine or a plain host.

Run through ``src/launcher/cli.py``, by the files in ``services/``, or by
hand as ``uv run python src/launcher/main.py --mode <mode>``. The production
container does not start it: ``deployment/supervisord.conf`` runs the
dashboard, the API and ``deployment/etl_scheduler.py``, so it never ships in
the image.

Modes:

- ``development``: dashboard and ETLs, DEBUG logs, a watcher on ``src/``.
- ``production``: the same, INFO logs.
- ``etl_only``: ETLs only.
- ``dashboard_only``: the dashboard only.

The ETL step runs exactly ``ETL_SCRIPTS``, the list of
``run_all_etl_orchestrator.py``: it is imported from that file each time a
cycle is planned and never copied here, so a source registered for
production runs here too. The scripts go five at a time, as the orchestrator
runs them (``DEFAULT_ETL_WORKERS``, the launcher's own default: the five that
``run_all_etl.sh`` passes to the orchestrator), each as ``uv run python
<script>`` from the repository root, with its output in
``logs/launcher/<script>.log``. One that exits with an error is restarted at
once, three times at most; one that exits with 0 is done.
"""

import argparse
import asyncio
import importlib.util
import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import psutil
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver

from src.launcher import project_root
from src.launcher.health_monitor import HealthMonitor
from src.utils.logging import get_logger

# One logger for the scheduler and the launcher (T-472). The literal path, not ``__name__``: the launcher is
# imported by ``cli.py`` and run by its own path, where ``__name__`` is ``__main__``.
logger = get_logger("src.launcher.main")

ORCHESTRATOR = "run_all_etl_orchestrator"  # the root script that holds ETL_SCRIPTS
# The cadence of the container: deployment/etl_scheduler.py defaults to 7200 s
# and run_all_etl.sh passes --workers 5 (T-327: with four, the YouTube groups took the whole pool on the day the
# daily themes are due). The dashboard script listens on 7780.
DEFAULT_ETL_INTERVAL = 7200
DEFAULT_ETL_WORKERS = 5
DEFAULT_DASHBOARD_PORT = 7780


class ExecutionMode(Enum):
    """What the launcher starts: the dashboard and the ETLs, or one of them."""

    DEVELOPMENT = "development"
    PRODUCTION = "production"
    ETL_ONLY = "etl_only"
    DASHBOARD_ONLY = "dashboard_only"

    @property
    def runs_dashboard(self) -> bool:
        """Whether this mode starts the dashboard."""
        return self is not ExecutionMode.ETL_ONLY

    @property
    def runs_etls(self) -> bool:
        """Whether this mode runs the ETL cycle."""
        return self is not ExecutionMode.DASHBOARD_ONLY


@dataclass
class ProcessInfo:
    """One child of the launcher: the dashboard, or one run of an ETL script."""

    name: str
    process: psutil.Popen
    start_time: float = field(default_factory=time.time)
    restart_count: int = 0
    max_restarts: int = 3

    def is_alive(self) -> bool:
        """Whether the process still runs (a zombie does not)."""
        try:
            return self.process.is_running() and self.process.status() != psutil.STATUS_ZOMBIE
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False

    def exit_code(self) -> int | None:
        """The exit status once the process ended; ``None`` while it runs."""
        return self.process.poll()

    def ended_with_error(self) -> bool:
        """Whether the process ended with a status other than 0: that, and only that, is worth a restart."""
        code = self.exit_code()
        return code is not None and code != 0

    def stop(self) -> None:
        """Terminate the process and whatever it spawned; kill what is still there ten seconds later."""
        try:
            for child in self.process.children(recursive=True):
                child.terminate()
            self.process.terminate()
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass  # already gone


def load_etl_scripts() -> list[str]:
    """``ETL_SCRIPTS`` as ``run_all_etl_orchestrator.py`` holds it right now.

    The orchestrator is a root script, not part of the ``src`` package, so it
    is imported by its path, and again on every call: a source registered
    while the launcher runs is picked up at its next cycle. Nothing stays in
    ``sys.modules`` or on ``sys.path``; the orchestrator does nothing at
    import time beyond importing the standard library.
    """
    path = project_root() / f"{ORCHESTRATOR}.py"
    spec = importlib.util.spec_from_file_location(ORCHESTRATOR, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path}")
    orchestrator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(orchestrator)
    return list(orchestrator.ETL_SCRIPTS)


class ETLScheduler:
    """Runs the orchestrator's list in batches, and restarts a script that fails."""

    def __init__(self, config: dict):
        self.config = config
        self.max_workers = max(1, int(config.get("etl_workers", DEFAULT_ETL_WORKERS)))
        self.etl_processes: dict[str, ProcessInfo] = {}  # script path -> its last run
        self.running = False
        self.poll_interval = 5  # seconds between two looks at a batch
        self.script_timeout = 1800  # as the orchestrator: a script still running is stopped
        self.logger = logger

    def plan(self, scripts: list[str] | None = None) -> list[list[str]]:
        """The batches of the next cycle: every script, in the orchestrator's order, ``max_workers`` per batch."""
        scripts = load_etl_scripts() if scripts is None else scripts
        return [scripts[start : start + self.max_workers] for start in range(0, len(scripts), self.max_workers)]

    def log_file(self, script_path: str) -> Path:
        """Where the output of ``script_path`` goes: rewritten at each run."""
        return project_root() / "logs" / "launcher" / f"{Path(script_path).stem}.log"

    def _start_etl_process(self, script_path: str, restart_count: int = 0) -> ProcessInfo | None:
        """Start one script with ``uv run python`` from the repository root, its output in its log file."""
        root = project_root()
        if not (root / script_path).is_file():
            self.logger.warning("ETL script not found: %s", script_path)
            return None
        log = self.log_file(script_path)
        log.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Not a pipe: nobody would read it, and a child that fills one blocks for good.
            with log.open("w", encoding="utf-8") as output:
                process = psutil.Popen([sys.executable, "-m", "uv", "run", "python", script_path], stdout=output, stderr=subprocess.STDOUT, cwd=str(root))
        except OSError as error:
            self.logger.error("Failed to start ETL process %s: %s", script_path, error)
            return None
        info = ProcessInfo(name=script_path, process=process, start_time=time.time(), restart_count=restart_count)
        self.etl_processes[script_path] = info
        self.logger.info("Started ETL process: %s", script_path)
        return info

    def failed(self) -> list[str]:
        """Scripts whose last run ended with an error and still have restarts left."""
        return [script for script, info in self.etl_processes.items() if info.ended_with_error() and info.restart_count < info.max_restarts]

    async def restart_failed(self) -> list[ProcessInfo]:
        """Start again the scripts in ``failed()``; what ended well, or spent its restarts, is left alone."""
        restarted = []
        for script in self.failed():
            info = self._start_etl_process(script, self.etl_processes[script].restart_count + 1)
            if info is not None:
                restarted.append(info)
        return restarted

    async def start_all_processes(self) -> dict[str, list[ProcessInfo]]:
        """Run one cycle: each batch in turn, a script that fails restarted in its batch, up to three times."""
        try:
            batches = self.plan()
        except Exception as error:  # the orchestrator is missing or broken: say it, and start nothing
            self.logger.error("Cannot read ETL_SCRIPTS from %s.py: %s: %s", ORCHESTRATOR, type(error).__name__, error)
            return {}
        self.running = True
        started: dict[str, list[ProcessInfo]] = {}
        for number, batch in enumerate(batches, start=1):
            self.logger.info("Batch %d of %d", number, len(batches))
            started[f"batch {number}"] = await self._run_batch(batch)
        self.logger.info("Cycle finished: %d scripts", sum(len(infos) for infos in started.values()))
        return started

    async def _run_batch(self, batch: list[str]) -> list[ProcessInfo]:
        """Start the batch and wait for it; restart a failed script in place until it ends well or spends its restarts."""
        processes = [info for script in batch if (info := self._start_etl_process(script)) is not None]
        while True:
            await self._wait_for(processes)
            due = [info for info in processes if info.ended_with_error() and info.restart_count < info.max_restarts]
            if not due:
                return processes
            for failed in due:
                failed.restart_count += 1
                self.logger.warning("%s exited with code %s: restart %d of %d", failed.name, failed.exit_code(), failed.restart_count, failed.max_restarts)
                again = self._start_etl_process(failed.name, failed.restart_count)
                if again is not None:
                    processes[processes.index(failed)] = again

    async def _wait_for(self, processes: list[ProcessInfo]) -> None:
        """Wait until nothing of the batch runs; a script past the timeout is stopped and counts as spent."""
        while True:
            alive = [info for info in processes if info.is_alive()]
            if not alive:
                return
            now = time.time()
            for info in alive:
                if now - info.start_time >= self.script_timeout:
                    self.logger.error("%s still running after %d s: stopping it", info.name, self.script_timeout)
                    info.restart_count = info.max_restarts  # not restarted: the next cycle runs it again
                    info.stop()
            await asyncio.sleep(self.poll_interval)

    async def shutdown(self) -> None:
        """Stop every child that still runs."""
        self.logger.info("Shutting down ETL processes...")
        self.running = False
        for script, info in self.etl_processes.items():
            if info.is_alive():
                self.logger.info("Terminating process %s", script)
                info.stop()
        self.etl_processes.clear()


class HotReloadHandler(FileSystemEventHandler):
    """File system event handler for hot reload."""

    def __init__(self, callback):
        self.callback = callback
        self.last_reload = 0

    def on_modified(self, event):
        if event.is_directory:
            return

        # Only reload Python files
        if event.src_path.endswith(".py"):
            current_time = time.time()
            # Debounce rapid changes
            if current_time - self.last_reload > 2:
                self.last_reload = current_time
                self.callback(event.src_path)


def _env_int(name: str, default: int) -> int:
    """An integer setting from the environment; an invalid value keeps the default, as in the container."""
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


class WatchtowerLauncher:
    """Starts what the mode asks for and keeps the ETL cycle going."""

    loop_interval = 10  # seconds between two looks at the clock

    def __init__(self, mode: ExecutionMode = ExecutionMode.DEVELOPMENT):
        self.mode = mode
        self.etl_scheduler: ETLScheduler | None = None
        self.dashboard_process: ProcessInfo | None = None
        # watchdog's Observer is a platform-dependent factory binding, so annotate with its base class
        self.hot_reload_observer: BaseObserver | None = None
        self.monitor: HealthMonitor | None = None
        self.monitor_task: asyncio.Task | None = None
        self.running = False

        self.config: dict[str, Any] = {
            "etl_interval": _env_int("WATCHTOWER_ETL_INTERVAL", DEFAULT_ETL_INTERVAL),
            "dashboard_port": _env_int("WATCHTOWER_DASHBOARD_PORT", DEFAULT_DASHBOARD_PORT),
            "log_level": os.getenv("WATCHTOWER_LOG_LEVEL", "INFO"),
            "hot_reload": os.getenv("WATCHTOWER_HOT_RELOAD", "false").lower() == "true",
            "network_check": os.getenv("WATCHTOWER_NETWORK_CHECK", "false").lower() == "true",  # the health monitor's probe of a third party, off by default (T-319)
            "dashboard": mode.runs_dashboard,  # tells the health monitor whether there is a dashboard to check
        }
        self.log_file = project_root() / "logs" / "launcher.log"
        self.logger = logger

    def setup_logging(self) -> None:
        """Log to the console and to ``logs/launcher.log`` under the repository root.

        Called by ``run()``: building a launcher writes nothing, so a test can
        read its configuration without leaving a file under the checkout.
        """
        level = getattr(logging, self.config["log_level"].upper(), logging.INFO)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        # ``force``: ``get_logger`` has configured the root at import (stdout and ``logs/watchtower.log``), and
        # ``basicConfig`` leaves alone a root that already has handlers. The launcher is the entry point of its
        # process and decides where its logs go: the console and its own file, at its own level (T-333).
        logging.basicConfig(
            force=True,
            level=level,
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            handlers=[logging.StreamHandler(), logging.FileHandler(self.log_file, encoding="utf-8")],
        )

    def dashboard_log_file(self) -> Path:
        """Where the dashboard's output goes: rewritten at each start."""
        return project_root() / "logs" / "launcher" / "dashboard.log"

    async def start_dashboard(self) -> ProcessInfo:
        """Start the dashboard with ``uv run python run_watchtower_dashboard.py``, from the repository root."""
        self.logger.info("Starting Watchtower Dashboard...")
        log = self.dashboard_log_file()
        log.parent.mkdir(parents=True, exist_ok=True)
        # Not a pipe: the dashboard's output would fill it and block the server.
        with log.open("w", encoding="utf-8") as output:
            process = psutil.Popen([sys.executable, "-m", "uv", "run", "python", "run_watchtower_dashboard.py"], stdout=output, stderr=subprocess.STDOUT, cwd=str(project_root()))
        self.logger.info("Dashboard started with PID %d on port %d", process.pid, self.config["dashboard_port"])
        return ProcessInfo(name="dashboard", process=process, start_time=time.time())

    async def run(self) -> None:
        """Start what the mode asks for, run a first ETL cycle, then one every ``etl_interval`` seconds.

        The interval counts from the end of a cycle, as in the container's
        scheduler: a cycle that takes an hour is followed by another two
        hours after it ended, not after it began.
        """
        self.setup_logging()
        self.logger.info("Starting Watchtower in %s mode", self.mode.value)
        self.running = True
        try:
            # Signal handlers for a graceful shutdown
            signal.signal(signal.SIGTERM, self.signal_handler)
            signal.signal(signal.SIGINT, self.signal_handler)
            self.setup_hot_reload()

            last_cycle_end: float | None = None
            if self.mode.runs_dashboard:
                self.dashboard_process = await self.start_dashboard()
            if self.mode.runs_etls:
                self.etl_scheduler = ETLScheduler(self.config)
                await self.etl_scheduler.start_all_processes()  # a full cycle at start, as the container does
                last_cycle_end = time.time()
            self.monitor = HealthMonitor(self.config)
            self.monitor_task = asyncio.create_task(self.monitor.run_monitoring_loop(self.etl_scheduler))

            while self.running:
                if last_cycle_end is not None and self.etl_scheduler is not None and time.time() - last_cycle_end >= self.config["etl_interval"]:
                    self.logger.info("Running scheduled ETL processes...")
                    await self.etl_scheduler.start_all_processes()
                    last_cycle_end = time.time()
                await self._sleep(self.loop_interval)
        except KeyboardInterrupt:
            self.logger.info("Received shutdown signal")
        except Exception as error:
            self.logger.error("Error in main loop: %s", error)
        finally:
            await self.shutdown()

    async def _sleep(self, seconds: float) -> None:
        """Wait before the next look at the clock; a test replaces it to move the clock."""
        await asyncio.sleep(seconds)

    async def shutdown(self) -> None:
        """Stop everything this launcher started."""
        self.logger.info("Shutting down Watchtower...")
        self.running = False

        if self.hot_reload_observer:
            self.hot_reload_observer.stop()
            self.hot_reload_observer.join()
        if self.monitor_task:
            self.monitor_task.cancel()
        if self.monitor:
            self.monitor.running = False
        if self.etl_scheduler:
            await self.etl_scheduler.shutdown()
        if self.dashboard_process and self.dashboard_process.is_alive():
            self.logger.info("Terminating dashboard process...")
            self.dashboard_process.stop()

    def setup_hot_reload(self) -> None:
        """Watch ``src/`` in development mode when ``WATCHTOWER_HOT_RELOAD`` is true."""
        if not self.config["hot_reload"] or self.mode != ExecutionMode.DEVELOPMENT:
            return

        def on_file_change(file_path):
            self.logger.info("File changed: %s, triggering reload...", file_path)
            # For now, just log the change
            # In a full implementation, this would restart relevant processes

        event_handler = HotReloadHandler(on_file_change)
        self.hot_reload_observer = Observer()
        self.hot_reload_observer.schedule(event_handler, str(project_root() / "src"), recursive=True)
        self.hot_reload_observer.start()
        self.logger.info("Hot reload enabled for development mode")

    def signal_handler(self, signum, frame) -> None:
        """Stop at the next look: the loop ends and ``shutdown`` stops the children."""
        self.logger.info("Received signal %s", signum)
        self.running = False


def main() -> None:
    """Entry point: ``--mode``, or ``WATCHTOWER_MODE``, or development."""
    parser = argparse.ArgumentParser(description="Watchtower launcher")
    parser.add_argument(
        "--mode",
        type=str,
        choices=[mode.value for mode in ExecutionMode],
        default=os.getenv("WATCHTOWER_MODE", ExecutionMode.DEVELOPMENT.value),
        help="Execution mode (default: WATCHTOWER_MODE, else development)",
    )
    launcher = WatchtowerLauncher(ExecutionMode(parser.parse_args().mode))
    try:
        asyncio.run(launcher.run())
    except KeyboardInterrupt:
        pass
    except Exception as error:
        logging.error("Fatal error: %s", error)
        sys.exit(1)


if __name__ == "__main__":
    main()
