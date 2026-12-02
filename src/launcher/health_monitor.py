"""Health monitoring and automatic recovery for the Watchtower launcher.

While ``src/launcher/main.py`` runs, every 30 seconds:
- The dashboard answers on its port (in the modes that start one)
- The ETL scripts: one whose last run ended with an error is waiting for a restart
- CPU, memory and the disk that holds the repository
- The files under ``data/``: looked at, never written
- Network connectivity, only when the launcher is asked to (``WATCHTOWER_NETWORK_CHECK=true``)
- The dependencies the ETLs import

Recovery deletes logs older than a week when the disk is above 85 % full. It
never deletes a file under ``data/``: that folder is the platform's history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import psutil
import requests

from src.launcher import project_root

if TYPE_CHECKING:
    from src.launcher.main import ETLScheduler


@dataclass
class HealthMetrics:
    """Health metrics data structure."""

    timestamp: datetime = field(default_factory=datetime.now)
    dashboard_healthy: bool = False
    etl_processes_healthy: bool = False
    system_resources_ok: bool = False
    data_integrity_ok: bool = False
    network_connectivity_ok: bool = False
    external_services_ok: bool = False

    # Detailed metrics
    cpu_percent: float = 0.0
    memory_percent: float = 0.0
    disk_usage_percent: float = 0.0
    active_etl_processes: int = 0
    total_etl_processes: int = 0

    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "dashboard_healthy": self.dashboard_healthy,
            "etl_processes_healthy": self.etl_processes_healthy,
            "system_resources_ok": self.system_resources_ok,
            "data_integrity_ok": self.data_integrity_ok,
            "network_connectivity_ok": self.network_connectivity_ok,
            "external_services_ok": self.external_services_ok,
            "cpu_percent": self.cpu_percent,
            "memory_percent": self.memory_percent,
            "disk_usage_percent": self.disk_usage_percent,
            "active_etl_processes": self.active_etl_processes,
            "total_etl_processes": self.total_etl_processes,
        }


@dataclass
class RecoveryAction:
    """Recovery action to take when health issues are detected."""

    name: str
    description: str
    priority: int  # Lower number = higher priority
    action_func: Callable[..., Any]
    cooldown_seconds: int = 300  # 5 minutes default cooldown


class HealthMonitor:
    """Health checks for what the launcher started, and a recovery for each failure.

    ``config["dashboard"]`` tells whether the launcher runs a dashboard at all
    (it does not in ETL-only mode): with none, there is nothing to check there.
    """

    def __init__(self, config: dict):
        self.config = config
        self.logger = logging.getLogger("HealthMonitor")
        self.metrics_history: list[HealthMetrics] = []
        self.recovery_actions: list[RecoveryAction] = []
        self.last_recovery_actions: dict[str, datetime] = {}
        self.running = False

        # Health check intervals
        self.dashboard_check_interval = 30  # seconds
        self.system_check_interval = 60  # seconds
        self.data_integrity_interval = 300  # seconds (5 minutes)
        self.external_services_interval = 180  # seconds (3 minutes)

        # The network probe asks a third party (a name to resolve, a URL to fetch): off unless asked (T-319)
        self.network_check = bool(config.get("network_check", False))

        self.setup_recovery_actions()

    def setup_recovery_actions(self) -> None:
        """Setup recovery actions for different health issues."""
        self.recovery_actions = [
            RecoveryAction(
                name="restart_dashboard",
                description="Restart the dashboard process",
                priority=1,
                action_func=self.restart_dashboard,
                cooldown_seconds=60,
            ),
            RecoveryAction(
                name="restart_etl_processes",
                description="Restart ETL scripts that ended with an error",
                priority=2,
                action_func=self.restart_etl_processes,
                cooldown_seconds=120,
            ),
            RecoveryAction(
                name="cleanup_disk_space",
                description="Delete logs older than a week",
                priority=3,
                action_func=self.cleanup_disk_space,
                cooldown_seconds=3600,
            ),
            RecoveryAction(
                name="restart_system",
                description="Ask for a launcher restart (last resort)",
                priority=10,
                action_func=self.restart_system,
                cooldown_seconds=7200,  # 2 hours
            ),
        ]

    async def check_dashboard_health(self) -> bool:
        """Whether the dashboard answers on its port; with no dashboard in this mode, there is nothing to check."""
        if not self.config.get("dashboard", True):
            return True
        try:
            port = self.config["dashboard_port"]

            # First check if port is open
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            result = sock.connect_ex(("localhost", port))
            sock.close()

            if result != 0:
                self.logger.warning("Dashboard port not accessible")
                return False

            # Try to get health endpoint
            response = requests.get(f"http://localhost:{port}/health", timeout=5)
            return response.status_code == 200

        except Exception as error:
            self.logger.error("Dashboard health check failed: %s", error)
            return False

    async def check_etl_processes_health(self, etl_scheduler: ETLScheduler | None) -> tuple[bool, int, int]:
        """(healthy, active, total): unhealthy only while a script waits for a restart after an error.

        Between cycles nothing runs, and that is healthy: a script that ended
        with 0 is done until the next cycle, not dead.
        """
        if not etl_scheduler:
            return True, 0, 0  # dashboard-only mode: no ETLs to check
        try:
            infos = list(etl_scheduler.etl_processes.values())
            active = sum(1 for info in infos if info.is_alive())
            return not etl_scheduler.failed(), active, len(infos)

        except Exception as error:
            self.logger.error("ETL processes health check failed: %s", error)
            return False, 0, 0

    async def check_system_resources(self) -> tuple[bool, float, float, float]:
        """Check CPU, memory and the disk that holds the repository."""
        try:
            cpu_percent = psutil.cpu_percent(interval=1)
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage(project_root().anchor)

            # Thresholds
            cpu_threshold = 90.0
            memory_threshold = 85.0
            disk_threshold = 90.0

            is_healthy = cpu_percent < cpu_threshold and memory.percent < memory_threshold and disk.percent < disk_threshold

            return is_healthy, cpu_percent, memory.percent, disk.percent

        except Exception as error:
            self.logger.error("System resources check failed: %s", error)
            return False, 0.0, 0.0, 0.0

    async def check_data_integrity(self) -> bool:
        """Look at ``data/`` without touching it: healthy when it has files; missing is not corruption."""
        try:
            data_dir = project_root() / "data"
            if not data_dir.exists():
                return True  # nothing collected yet

            recent_files = 0
            total_files = 0
            current_time = time.time()

            for file_path in data_dir.rglob("*"):
                if file_path.is_file():
                    total_files += 1
                    if current_time - file_path.stat().st_mtime < 3600:  # 1 hour
                        recent_files += 1

            # Consider healthy if we have recent files or the directory structure exists
            return recent_files > 0 or total_files > 0

        except Exception as error:
            self.logger.error("Data integrity check failed: %s", error)
            return False

    async def check_network_connectivity(self) -> bool:
        """Check basic network connectivity, when the launcher was asked to probe it.

        The probe asks a third party: a name to resolve and a URL to fetch. Nobody asked for that from
        a developer's machine every 30 seconds, so it runs only with ``WATCHTOWER_NETWORK_CHECK=true``
        (T-319). Not probing is not a failure.
        """
        if not self.network_check:
            return True

        try:
            # Test DNS resolution
            socket.gethostbyname("google.com")

            # Test basic connectivity
            response = requests.get("https://httpbin.org/get", timeout=5)
            return response.status_code == 200

        except Exception as error:
            self.logger.warning("Network connectivity check failed: %s", error)
            return False

    async def check_external_services(self) -> bool:
        """Check external service dependencies."""
        try:
            # Check if we can import required modules (indicates dependencies are available)
            import aiohttp
            import pandas
            import psutil
            import requests

            return True

        except ImportError as error:
            self.logger.error("External service check failed - missing dependency: %s", error)
            return False

    async def perform_health_check(self, etl_scheduler: ETLScheduler | None = None) -> HealthMetrics:
        """Perform comprehensive health check."""
        metrics = HealthMetrics()

        # Run all health checks concurrently
        tasks = [
            self.check_dashboard_health(),
            self.check_etl_processes_health(etl_scheduler),
            self.check_system_resources(),
            self.check_data_integrity(),
            self.check_network_connectivity(),
            self.check_external_services(),
        ]

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Process results (gather with return_exceptions=True types them as object)
        dashboard_result = results[0]
        metrics.dashboard_healthy = cast(bool, dashboard_result) if not isinstance(dashboard_result, Exception) else False
        etl_result = results[1] if not isinstance(results[1], Exception) else (False, 0, 0)
        etl_healthy, metrics.active_etl_processes, metrics.total_etl_processes = cast("tuple[bool, int, int]", etl_result)
        metrics.etl_processes_healthy = etl_healthy
        system_result = results[2] if not isinstance(results[2], Exception) else (False, 0.0, 0.0, 0.0)
        (
            system_ok,
            metrics.cpu_percent,
            metrics.memory_percent,
            metrics.disk_usage_percent,
        ) = cast("tuple[bool, float, float, float]", system_result)
        metrics.system_resources_ok = system_ok
        data_integrity_result = results[3]
        metrics.data_integrity_ok = cast(bool, data_integrity_result) if not isinstance(data_integrity_result, Exception) else False
        network_result = results[4]
        metrics.network_connectivity_ok = cast(bool, network_result) if not isinstance(network_result, Exception) else False
        external_services_result = results[5]
        metrics.external_services_ok = cast(bool, external_services_result) if not isinstance(external_services_result, Exception) else False

        # Store in history (keep last 100 checks)
        self.metrics_history.append(metrics)
        if len(self.metrics_history) > 100:
            self.metrics_history.pop(0)

        return metrics

    def is_system_healthy(self, metrics: HealthMetrics) -> bool:
        """Whether every check that applies to this launcher passes.

        The dashboard is one of them only when the launcher runs one: in
        ETL-only mode ``dashboard_healthy`` says nothing about the system.
        """
        critical_checks = [
            metrics.etl_processes_healthy,
            metrics.system_resources_ok,
            metrics.data_integrity_ok,
        ]
        if self.config.get("dashboard", True):
            critical_checks.append(metrics.dashboard_healthy)

        # Consider system healthy if all critical checks pass
        return all(critical_checks)

    async def trigger_recovery_actions(self, metrics: HealthMetrics, etl_scheduler: ETLScheduler | None = None) -> None:
        """Trigger appropriate recovery actions based on health metrics."""
        current_time = datetime.now()

        for action in sorted(self.recovery_actions, key=lambda x: x.priority):
            # Check cooldown period
            last_action = self.last_recovery_actions.get(action.name)
            if last_action and current_time - last_action < timedelta(seconds=action.cooldown_seconds):
                continue

            should_trigger = False

            if (
                (action.name == "restart_dashboard" and not metrics.dashboard_healthy)
                or (action.name == "restart_etl_processes" and not metrics.etl_processes_healthy)
                or (action.name == "cleanup_disk_space" and metrics.disk_usage_percent > 85)
            ):
                should_trigger = True
            elif action.name == "restart_system" and not self.is_system_healthy(metrics):
                # Only trigger system restart if multiple critical issues persist
                recent_healthy = sum(1 for m in self.metrics_history[-10:] if self.is_system_healthy(m))
                if recent_healthy < 3:  # Less than 3 healthy checks in last 10
                    should_trigger = True

            if should_trigger:
                self.logger.warning("Triggering recovery action: %s", action.description)
                try:
                    await action.action_func(etl_scheduler)
                    self.last_recovery_actions[action.name] = current_time
                    self.logger.info("Recovery action %s completed successfully", action.name)
                except Exception as error:
                    self.logger.error("Recovery action %s failed: %s", action.name, error)

    async def restart_dashboard(self, etl_scheduler: ETLScheduler | None = None) -> None:
        """Restart the dashboard process."""
        # This would be implemented in the main launcher
        # For now, just log the action
        self.logger.info("Would restart dashboard process")

    async def restart_etl_processes(self, etl_scheduler: ETLScheduler | None) -> None:
        """Start again the scripts that failed and still have restarts left; nothing else."""
        if etl_scheduler:
            self.logger.info("Restarting failed ETL processes...")
            await etl_scheduler.restart_failed()

    async def cleanup_disk_space(self, etl_scheduler: ETLScheduler | None = None) -> None:
        """Delete the logs older than a week under ``logs/``. Nothing under ``data/`` is ever deleted."""
        try:
            logs_dir = project_root() / "logs"
            cutoff_time = time.time() - (7 * 24 * 3600)  # 7 days ago

            for log_file in logs_dir.glob("*.log"):
                if log_file.is_file() and log_file.stat().st_mtime < cutoff_time:
                    log_file.unlink()
                    self.logger.info("Removed old log file: %s", log_file)

        except Exception as error:
            self.logger.error("Disk cleanup failed: %s", error)

    async def restart_system(self, etl_scheduler: ETLScheduler | None = None) -> None:
        """Ask for a launcher restart (last resort): this process cannot restart itself."""
        self.logger.critical("Persistent health issues: restart the launcher (a service restart does it)")

    async def run_monitoring_loop(self, etl_scheduler: ETLScheduler | None = None) -> None:
        """Main monitoring loop."""
        self.running = True

        while self.running:
            try:
                # Perform health check
                metrics = await self.perform_health_check(etl_scheduler)

                # Log current health status
                if self.is_system_healthy(metrics):
                    self.logger.debug("System health check passed")
                else:
                    self.logger.warning("System health issues detected: %s", self.get_health_summary()["message"])

                    # Trigger recovery actions
                    await self.trigger_recovery_actions(metrics, etl_scheduler)

                # Save metrics to file
                await self.save_metrics(metrics)

                # Wait before next check
                await asyncio.sleep(30)  # Check every 30 seconds

            except Exception as error:
                self.logger.error("Error in health monitoring loop: %s", error)
                await asyncio.sleep(60)  # Wait longer on error

    async def save_metrics(self, metrics: HealthMetrics) -> None:
        """Save health metrics to file."""
        try:
            metrics_file = project_root() / "logs" / "health_metrics.jsonl"
            metrics_file.parent.mkdir(parents=True, exist_ok=True)

            with open(metrics_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(metrics.to_dict()) + "\n")

        except Exception as error:
            self.logger.error("Failed to save health metrics: %s", error)

    def get_health_summary(self) -> dict:
        """Get health summary for API endpoints."""
        if not self.metrics_history:
            return {"status": "unknown", "message": "No health data available"}

        latest = self.metrics_history[-1]

        if self.is_system_healthy(latest):
            status = "healthy"
            message = "All systems operational"
        else:
            status = "degraded"
            issues = []

            if self.config.get("dashboard", True) and not latest.dashboard_healthy:
                issues.append("Dashboard not responding")
            if not latest.etl_processes_healthy:
                issues.append("ETL scripts waiting for a restart")
            if not latest.system_resources_ok:
                issues.append("High resource usage")
            if not latest.data_integrity_ok:
                issues.append("Data integrity issues")
            if not latest.network_connectivity_ok:
                issues.append("Network connectivity issues")
            if not latest.external_services_ok:
                issues.append("External service dependencies failing")

            message = "; ".join(issues)

        return {
            "status": status,
            "message": message,
            "timestamp": latest.timestamp.isoformat(),
            "metrics": latest.to_dict(),
        }
