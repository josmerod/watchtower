"""Watchtower Launcher Module

Unified launcher for the dashboard and the ETL cycle on a developer's machine
or a plain host, with cross-platform service management. The production
container does not start it: ``deployment/supervisord.conf`` runs the
dashboard, the API and ``deployment/etl_scheduler.py``.
"""

from pathlib import Path

__version__ = "1.0.0"


def project_root() -> Path:
    """The repository root, three levels above this file: where the root scripts, ``data/`` and ``logs/`` live."""
    return Path(__file__).resolve().parents[2]
