#!/usr/bin/env python3
"""Watchtower command-line launcher.

Starts the launcher of ``src/launcher/main.py`` in one of its modes, the
production container through Podman Compose, or the system service, and
shows what is running:

    uv run python src/launcher/cli.py <command>

The environment keeps its meaning. ``WATCHTOWER_ETL_INTERVAL``,
``WATCHTOWER_DASHBOARD_PORT`` and ``WATCHTOWER_LOG_LEVEL`` reach the
launcher as the caller set them, and the launcher supplies its defaults
(7200 s, port 7780, INFO). A command only fills what is relevant to it and
unset: ``dev`` turns on ``WATCHTOWER_HOT_RELOAD`` and DEBUG logs. An
explicit ``--interval``, ``--port`` or ``--log-level`` wins over both.
"""

import argparse
import os
import subprocess
import sys

from src.launcher import project_root
from src.launcher.main import DEFAULT_DASHBOARD_PORT

# What docker-compose.yml publishes on the host: the dashboard (the app itself listens on 7780) and the API.
# Tests/unit/test_launcher_cli.py checks these against the compose file.
COMPOSE_HOST_PORTS = {"dashboard": 7777, "api": 45714}

LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]


class WatchtowerCLI:
    """The commands behind ``uv run python src/launcher/cli.py``."""

    def __init__(self):
        self.project_root = project_root()
        self.launcher_script = self.project_root / "src" / "launcher" / "main.py"
        self.compose_file = self.project_root / "docker-compose.yml"

    # The launcher, in its four modes

    def run_development(self, args):
        """Dashboard and ETLs, with a watcher on ``src/`` and DEBUG logs unless the environment says otherwise."""
        print("Starting Watchtower in Development Mode")
        print(f"Dashboard: http://localhost:{self._dashboard_port()}")
        print("Hot reload: a change under src/ is logged")
        print("Health monitoring: Active")
        print("=" * 60)
        defaults = {"WATCHTOWER_HOT_RELOAD": "true", "WATCHTOWER_LOG_LEVEL": "DEBUG"}
        self._run_launcher(self._environment("development", defaults), args.background)

    def run_production(self, args):
        """Dashboard and ETLs with the launcher's own defaults: INFO logs, no watcher."""
        print("Starting Watchtower in Production Mode")
        print(f"Dashboard: http://localhost:{self._dashboard_port()}")
        print("Health monitoring: Active")
        print("=" * 60)
        self._run_launcher(self._environment("production"), args.background)

    def run_etl_only(self, args):
        """The ETL cycle alone, every ``WATCHTOWER_ETL_INTERVAL`` seconds or ``--interval``."""
        print("Starting Watchtower ETL Only Mode")
        print("Running ETL processes without dashboard")
        print("Health monitoring: Active")
        print("=" * 60)
        explicit = {"WATCHTOWER_ETL_INTERVAL": args.interval, "WATCHTOWER_LOG_LEVEL": args.log_level}
        self._run_launcher(self._environment("etl_only", explicit=explicit), args.background)

    def run_dashboard_only(self, args):
        """The dashboard alone, on ``WATCHTOWER_DASHBOARD_PORT`` or ``--port``."""
        print("Starting Watchtower Dashboard Only Mode")
        explicit = {"WATCHTOWER_DASHBOARD_PORT": args.port, "WATCHTOWER_LOG_LEVEL": args.log_level}
        env = self._environment("dashboard_only", explicit=explicit)
        print(f"Dashboard: http://localhost:{env.get('WATCHTOWER_DASHBOARD_PORT', DEFAULT_DASHBOARD_PORT)}")
        print("Health monitoring: Active")
        print("=" * 60)
        self._run_launcher(env, args.background)

    def _dashboard_port(self) -> int:
        """The port the dashboard will listen on: the launcher and the dashboard script read the same variable."""
        return int(os.environ.get("WATCHTOWER_DASHBOARD_PORT", DEFAULT_DASHBOARD_PORT))

    def _environment(self, mode: str, defaults: dict[str, str] | None = None, explicit: dict[str, int | str | None] | None = None) -> dict[str, str]:
        """The caller's environment for the launcher in ``mode``.

        ``WATCHTOWER_MODE`` is the one variable always set: the command is
        the user's choice. Every other one stays as the caller set it, so
        the documented overrides work. ``defaults`` fills only what is
        unset, and ``explicit`` (a flag on the command line) wins over both.
        """
        env = os.environ.copy()
        env["WATCHTOWER_MODE"] = mode
        for name, value in (defaults or {}).items():
            env.setdefault(name, value)
        for flag, flag_value in (explicit or {}).items():
            if flag_value is not None:
                env[flag] = str(flag_value)
        return env

    def _run_launcher(self, env: dict[str, str], background: bool = False) -> None:
        """Run ``src/launcher/main.py`` from the repository root."""
        if not self.launcher_script.exists():
            print("Launcher script not found")
            sys.exit(1)

        cmd = [sys.executable, str(self.launcher_script)]
        try:
            if background:
                print("Running in background mode...")
                # The launcher writes logs/launcher.log itself, so the console output is dropped here.
                subprocess.Popen(
                    cmd,
                    cwd=self.project_root,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    # os.setsid does not exist on Windows; resolve it defensively
                    preexec_fn=getattr(os, "setsid", None) if os.name != "nt" else None,
                )
                print("Watchtower started in background")
                print("Check logs for status: logs/launcher.log")
            else:
                subprocess.run(cmd, cwd=self.project_root, env=env, check=True)
        except subprocess.CalledProcessError as error:
            print(f"Launcher failed: {error}")
            sys.exit(1)
        except KeyboardInterrupt:
            print("\nShutdown requested by user")
            sys.exit(0)

    # Podman Compose: the production container on this machine

    def run_compose(self, args):
        """Start the production container with Podman Compose: the one recipe, built from the checkout.

        ``docker-compose.yml`` builds ``deployment/Dockerfile``, the image
        ``deployment/deploy.py`` puts on the server, and starts it the same
        way: this is as close to production as a developer's machine gets.
        """
        print("Starting Watchtower with Podman Compose")
        print(f"Recipe: {self.compose_file.name} builds deployment/Dockerfile from the checkout")
        print("=" * 60)
        cmd = ["podman-compose", "-f", str(self.compose_file), "up", "-d"]
        if args.build:
            cmd.append("--build")
        try:
            subprocess.run(cmd, cwd=self.project_root, check=True)
        except subprocess.CalledProcessError as error:
            print(f"Podman Compose failed: {error}")
            sys.exit(1)
        except FileNotFoundError:
            print("podman-compose not found: `docker compose up -d --build` does the same")
            sys.exit(1)
        print("Container started")
        print(f"Dashboard available at: http://localhost:{COMPOSE_HOST_PORTS['dashboard']}")
        print(f"API health: http://localhost:{COMPOSE_HOST_PORTS['api']}/health")
        print("Check status with: podman-compose ps")

    def stop_compose(self, args):
        """Stop the Podman Compose container."""
        print("Stopping Watchtower Podman containers...")
        if self.compose_file.exists():
            try:
                subprocess.run(["podman-compose", "-f", str(self.compose_file), "down"], cwd=self.project_root, check=True)
            except subprocess.CalledProcessError:
                pass  # Ignore errors if containers aren't running
            except FileNotFoundError:
                print("podman-compose not found")
                return
        print("Podman containers stopped")

    # The system service

    def manage_service(self, args):
        """Manage the system service: delegate to ``services/manage_service.py``."""
        print(f"Managing Watchtower service: {args.action}")
        service_script = self.project_root / "services" / "manage_service.py"
        if not service_script.exists():
            print("Service management script not found")
            sys.exit(1)
        try:
            subprocess.run([sys.executable, str(service_script), args.action], check=True)
        except subprocess.CalledProcessError as error:
            print(f"Service management failed: {error}")
            sys.exit(1)

    def show_status(self, args):
        """Show what is running: launcher processes, compose containers, data files, logs."""
        print("Watchtower Status")
        print("=" * 40)

        # Check if processes are running
        try:
            import psutil

            watchtower_processes = []
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    cmdline = proc.info.get("cmdline", [])
                    if cmdline and any("watchtower" in str(cmd).lower() for cmd in cmdline):
                        watchtower_processes.append(proc)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

            if watchtower_processes:
                print(f"Running processes: {len(watchtower_processes)}")
                for proc in watchtower_processes:
                    print(f"   PID {proc.info['pid']}: {' '.join(proc.info.get('cmdline', []))}")
            else:
                print("No Watchtower processes running")
        except ImportError:
            print("psutil not available for process monitoring")

        # Check Podman containers
        try:
            result = subprocess.run(["podman-compose", "ps", "-q"], cwd=self.project_root, capture_output=True, text=True)
            if result.returncode == 0 and result.stdout.strip():
                containers = result.stdout.strip().split("\n")
                print(f"Podman containers: {len(containers)} running")
                status_result = subprocess.run(["podman-compose", "ps"], cwd=self.project_root, capture_output=True, text=True)
                if status_result.returncode == 0:
                    print(status_result.stdout)
            else:
                print("No Podman containers running")
        except (subprocess.CalledProcessError, FileNotFoundError):
            print("Podman Compose not available")

        # Check data directory
        data_dir = self.project_root / "data"
        if data_dir.exists():
            total_files = sum(1 for _, _, files in os.walk(data_dir) for _ in files)
            print(f"Data files: {total_files}")
        else:
            print("Data directory not found")

        # Check logs
        logs_dir = self.project_root / "logs"
        if logs_dir.exists():
            log_files = list(logs_dir.glob("*.log"))
            print(f"Log files: {len(log_files)}")
        else:
            print("Logs directory not found")

    # The command line

    def setup_parser(self) -> argparse.ArgumentParser:
        """The commands and their flags."""
        parser = argparse.ArgumentParser(
            description="Watchtower Intelligence Platform - Unified Launcher",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="""
Examples:
  # Development mode with hot reload
  python src/launcher/cli.py dev

  # Production mode
  python src/launcher/cli.py prod

  # ETL only mode, every 30 minutes
  python src/launcher/cli.py etl --interval 1800

  # Dashboard only mode
  python src/launcher/cli.py dashboard --port 8080

  # The production container on this machine, built from the checkout
  python src/launcher/cli.py podman-prod --build
  python src/launcher/cli.py podman-stop

  # Service management
  python src/launcher/cli.py service install
  python src/launcher/cli.py service start

  # Status check
  python src/launcher/cli.py status

Environment variables:
  WATCHTOWER_ETL_INTERVAL, WATCHTOWER_DASHBOARD_PORT, WATCHTOWER_LOG_LEVEL,
  WATCHTOWER_HOT_RELOAD and WATCHTOWER_NETWORK_CHECK reach the launcher as
  set; an explicit flag wins over them. See
  docs/technical/ADVANCED_DEPLOYMENT_GUIDE.md.
            """,
        )

        subparsers = parser.add_subparsers(dest="command", help="Available commands")

        def launcher_mode(name: str, help_text: str, func, interval: bool = False, port: bool = False) -> None:
            """One launcher mode: ``--background``, plus ``--interval`` or ``--port`` where they apply, plus ``--log-level``."""
            mode_parser = subparsers.add_parser(name, help=help_text)
            if interval:
                mode_parser.add_argument("--interval", "-i", type=int, default=None, help="Seconds between the end of one ETL cycle and the start of the next (default: WATCHTOWER_ETL_INTERVAL, else 7200)")
            if port:
                mode_parser.add_argument("--port", "-p", type=int, default=None, help="Dashboard port (default: WATCHTOWER_DASHBOARD_PORT, else 7780)")
            mode_parser.add_argument("--background", "-b", action="store_true", help="Run in background")
            if interval or port:
                mode_parser.add_argument("--log-level", "-l", choices=LOG_LEVELS, default=None, help="Log level (default: WATCHTOWER_LOG_LEVEL, else the launcher's)")
            mode_parser.set_defaults(func=func)

        launcher_mode("dev", "Dashboard and ETLs, development mode", self.run_development)
        launcher_mode("prod", "Dashboard and ETLs, production mode", self.run_production)
        launcher_mode("etl", "ETL processes only", self.run_etl_only, interval=True)
        launcher_mode("dashboard", "Dashboard only", self.run_dashboard_only, port=True)

        compose_parser = subparsers.add_parser("podman-prod", help="Start the production container with Podman Compose")
        compose_parser.add_argument("--build", action="store_true", help="Build deployment/Dockerfile from the checkout first")
        compose_parser.set_defaults(func=self.run_compose)

        stop_parser = subparsers.add_parser("podman-stop", help="Stop the Podman Compose container")
        stop_parser.set_defaults(func=self.stop_compose)

        service_parser = subparsers.add_parser("service", help="System service management")
        service_parser.add_argument("action", choices=["install", "uninstall", "start", "stop", "status"], help="Service action")
        service_parser.set_defaults(func=self.manage_service)

        status_parser = subparsers.add_parser("status", help="Show what is running")
        status_parser.set_defaults(func=self.show_status)

        return parser

    def run(self, arguments: list[str] | None = None) -> None:
        """Parse the command line (or ``arguments``) and run the command."""
        parser = self.setup_parser()
        args = parser.parse_args(arguments)

        if not hasattr(args, "func"):
            parser.print_help()
            return

        print("Watchtower Intelligence Platform")
        print("Real-time Data Collection & Monitoring")
        print("=" * 60)

        try:
            args.func(args)
        except KeyboardInterrupt:
            print("\nOperation cancelled by user")
        except Exception as error:
            print(f"Error: {error}")
            sys.exit(1)


def main():
    """Entry point."""
    WatchtowerCLI().run()


if __name__ == "__main__":
    main()
