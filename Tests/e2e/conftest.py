"""Shared fixtures for browser E2E tests (live dashboard).

Starts the real Dash dashboard once per session over an empty temporary project root, through the temp-root launcher
of the ``dashboard-tab`` skill (T-275): no spec here reads the checkout's ``data/`` (the root gets a copy of
``changelog.json`` alone, the one repo-root file the dashboard reads by name), the server binds 127.0.0.1 only,
and the port is a free one unless ``WATCHTOWER_E2E_PORT`` names one. The server starts in the background as soon as the
collection says a spec needs it, and every wait for the shell gets a budget proportional to the time the server took to
answer (T-321): 30 s on a quiet machine, more on a loaded one. Tests skip cleanly when either ``pytest-playwright`` or
the chromium binaries are unavailable, so CI stays green in environments that skip ``playwright install``.

The 2026-09-10 cleanup deleted the old e2e suite (it tested removed features:
customize-tabs drag&drop, filter presets, recommendations, shortcuts sidebar).
These specs target LIVE tabs only and assert structure (ids, nav, interactions)
so they pass with or without local ``data/``.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import psutil
import pytest
from playwright.sync_api import Page

pytest.importorskip("pytest_playwright")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = PROJECT_ROOT / ".agents" / "skills" / "dashboard-tab" / "scripts" / "run_dashboard_temp_root.py"
SERVER_START_TIMEOUT_SECONDS = 120


# --- the dashboard --------------------------------------------------------------------------------


def _free_port() -> int:
    """A port the OS is not using right now."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop_dashboard(pid: int, port: int) -> None:
    """Stop a dashboard by process id, once its command line says it is ours: the launcher, on our port."""
    try:
        process = psutil.Process(pid)
        command = " ".join(process.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return
    if LAUNCHER.name not in command or f"--port {port}" not in command:
        return  # not ours any more: never signal a process we cannot recognise
    process.terminate()
    try:
        process.wait(timeout=15)
    except psutil.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)


def _copy_changelog(root: Path) -> None:
    """Give the root the one repo-root file the dashboard reads by name: without ``changelog.json`` the header has no 🆕 button."""
    source = PROJECT_ROOT / "changelog.json"
    if source.is_file():
        shutil.copy2(source, root / source.name)


class DashboardServer:
    """The dashboard started by the launcher over a project root of the caller's: 127.0.0.1 only, and how long it took to answer."""

    def __init__(self, root: Path, port: int | None = None) -> None:
        self.root = root
        self.port = port or _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.startup_seconds = 0.0
        _copy_changelog(root)
        self._process = subprocess.Popen(
            [sys.executable, str(LAUNCHER), "--port", str(self.port), "--root", str(root), "--no-copy"],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )

    def wait(self) -> float:
        """Wait until the server answers ``/``: the seconds it took, which ``startup_seconds`` keeps."""
        started = time.monotonic()
        deadline = started + SERVER_START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                pytest.fail(f"the dashboard exited early with code {self._process.returncode}")
            try:
                with urllib.request.urlopen(f"{self.url}/", timeout=2) as response:
                    if response.status == 200:
                        self.startup_seconds = time.monotonic() - started
                        return self.startup_seconds
            except OSError:
                time.sleep(1)
        pytest.fail(f"the dashboard did not answer within {SERVER_START_TIMEOUT_SECONDS}s")

    def stop(self) -> None:
        _stop_dashboard(self._process.pid, self.port)


@dataclass
class ShellBudget:
    """How long a page gets to show its first nav link.

    30 s on a quiet machine, where the first one lands in a second or two. A server that took long to answer is on a
    loaded machine, and its pages render slowly too: the budget grows to six times the startup, 5 minutes at most
    (T-321: with three agents and a suite on the machine, 30 s were not enough).
    """

    FLOOR_MS = 30_000
    LOAD_FACTOR = 6
    CEILING_MS = 300_000

    startup_seconds: float = 0.0

    def record(self, startup_seconds: float) -> None:
        """Take the startup of a server into account: the slowest one seen sets the budget."""
        self.startup_seconds = max(self.startup_seconds, startup_seconds)

    @property
    def ms(self) -> int:
        return int(min(self.CEILING_MS, max(self.FLOOR_MS, self.startup_seconds * 1000 * self.LOAD_FACTOR)))


_shared: DashboardServer | None = None
_shared_root: Path | None = None
_started: list[DashboardServer] = []
_chromium: bool | None = None


def _browser_available() -> bool:
    """Probe whether chromium can actually launch (binaries installed), once per session."""
    global _chromium
    if _chromium is None:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                browser.close()
            _chromium = True
        except Exception:
            _chromium = False
    return _chromium


def _current_changelog_version() -> str:
    """The deployed changelog version, so e2e pages look like returning visitors.

    The 🆕 Novedades modal auto-opens once per unseen version (T-089); without
    this seed its backdrop would nondeterministically cover the nav mid-test.
    """
    try:
        return str(json.loads((PROJECT_ROOT / "changelog.json").read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError):
        return "e2e-no-changelog"


def _new_shared_server() -> DashboardServer:
    """Start the shared dashboard over a fresh empty root; ``WATCHTOWER_E2E_PORT`` names the port when it is set."""
    global _shared, _shared_root
    _shared_root = Path(tempfile.mkdtemp(prefix="watchtower-e2e-"))
    _shared = DashboardServer(_shared_root, int(os.getenv("WATCHTOWER_E2E_PORT", "0")) or None)
    return _shared


def pytest_collection_finish(session):
    """Start the shared dashboard before the first spec runs: the server imports while the session sets up (T-321)."""
    if session.config.option.collectonly or _shared is not None or not _browser_available():
        return
    if any("dashboard_url" in item.fixturenames for item in session.items):
        _new_shared_server()


def pytest_sessionfinish(session, exitstatus):
    """Stop every dashboard, started by a fixture or before one ran (a skipped or interrupted session)."""
    global _shared, _shared_root
    if _shared is not None:
        _shared.stop()
        _shared = None
    if _shared_root is not None:
        shutil.rmtree(_shared_root, ignore_errors=True)
        _shared_root = None
    for server in _started:
        server.stop()
    _started.clear()


# --- the fixtures ---------------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def _require_chromium():
    """Skip the whole e2e session when the browser binary is missing."""
    if not _browser_available():
        pytest.skip("playwright chromium not installed (run: playwright install chromium)")


@pytest.fixture(scope="session")
def shell_budget() -> ShellBudget:
    """The budget of the waits for the shell, from the startup times recorded as the servers answer."""
    return ShellBudget()


@pytest.fixture(scope="session")
def dashboard_url(shell_budget: ShellBudget) -> Iterator[str]:
    """The dashboard over an empty temporary root: started at the end of the collection, or here; its base URL."""
    global _shared
    if _shared is None:
        _new_shared_server()
    shell_budget.record(_shared.wait())
    yield _shared.url


@pytest.fixture(scope="session")
def dashboard_factory(shell_budget: ShellBudget) -> Iterator[Callable[[Path], DashboardServer]]:
    """Start a dashboard over a root of the spec's own, seeded by it (the browser engines); stopped at the end of the session."""

    def start(root: Path) -> DashboardServer:
        server = DashboardServer(root)
        shell_budget.record(server.wait())
        _started.append(server)
        return server

    yield start


@pytest.fixture()
def wait_for_shell(dashboard_url: str, shell_budget: ShellBudget) -> Callable[[Page], None]:
    """Wait for the first nav link of a page just opened, within the budget of this session."""

    def wait(page: Page) -> None:
        page.wait_for_selector(".nav-link", timeout=shell_budget.ms)

    return wait


@pytest.fixture()
def dashboard_page(page, dashboard_url, wait_for_shell):
    """A playwright page already loaded on the dashboard home."""
    # Returning-visitor baseline: pre-seen changelog version so the modal
    # never auto-opens over the tests (see _current_changelog_version).
    page.add_init_script("try { localStorage.setItem('wt_changelog_version', %s); } catch (e) {}" % json.dumps(_current_changelog_version()))
    page.goto(dashboard_url, wait_until="domcontentloaded")
    wait_for_shell(page)  # Dash's renderer mounts the layout after the load: alone in a second or two
    return page
