"""The aggregate of the latest run of every ETL: ``data/metrics/etl_runs_latest.json``.

Two rules, each born of a finding of 2026-12-01.

The orchestrator runs four scripts at once, and each ``BaseETL`` reads this file, adds its row and writes the whole
of it back at the end of its run (T-300). Two that end together read the same file, and the one that writes last
loses the row of the other until its next run. The read-modify-write goes under a ``FileLock`` next to the file,
and the file is replaced whole (a temporary file renamed over it), so a reader never sees it half written.

Rows are keyed by ETL name and stay forever once written (T-303), so Metrics showed sources whose script left the
cycle long ago and the health of the dashboard counted their old failures. A row now records the script that wrote
it (``script``, the key form of ``ETL_SCRIPTS``); a row whose script is not registered is dead, and so is a row
without a script (written before the field existed) once it is two days old: every registered script writes a row
every cycle, failed or not, and the daily themes of YouTube are the slowest to come back. The writer drops the dead
rows, so the file cleans itself in the cycles after a script leaves the cycle; the readers drop them too, for the
rows that are dead and still there.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from filelock import FileLock

from src.utils.datetime_utils import utc_now

# The file, under ``data/metrics/``; the lock sits next to it with this suffix.
RUNS_FILE_NAME = "etl_runs_latest.json"
LOCK_SUFFIX = ".lock"

# The root script that holds ETL_SCRIPTS (the registry of what runs in the cycle), imported by its path: it is not
# part of the ``src`` package, and it does nothing at import time beyond importing the standard library.
ORCHESTRATOR = "run_all_etl_orchestrator"

# How long a row without ``script`` survives: the rows written before the field existed, until their ETL runs once
# with this code. A day would do for a cycle of two hours; two cover a cycle cut by a deploy and a day of themes.
LEGACY_GRACE = timedelta(days=2)

LOCK_TIMEOUT_SECONDS = 60

# Windows refuses to rename over a file that a reader has open (a sharing violation); a reader holds it for milliseconds.
REPLACE_ATTEMPTS = 20


def runs_file(project_root: Path) -> Path:
    """The aggregate under ``project_root``."""
    return Path(project_root) / "data" / "metrics" / RUNS_FILE_NAME


def registered_scripts(project_root: Path) -> list[str] | None:
    """``ETL_SCRIPTS`` as ``run_all_etl_orchestrator.py`` holds it right now, or None when it cannot be read.

    Imported by its path on every call, as the launcher does: a source registered while this process runs is picked
    up at its next call. None (an unreadable or missing file) means "the registry is unknown", and nothing is
    dropped on an unknown registry: a test root holds no orchestrator.
    """
    path = Path(project_root) / f"{ORCHESTRATOR}.py"
    try:
        spec = importlib.util.spec_from_file_location(ORCHESTRATOR, path)
        if spec is None or spec.loader is None:
            return None
        orchestrator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(orchestrator)
        scripts = list(orchestrator.ETL_SCRIPTS)
    except (OSError, ImportError, AttributeError):
        return None
    return [str(script).replace(os.sep, "/") for script in scripts]


def entry_script(project_root: Path, argv0: str | None = None) -> str | None:
    """The registered script this process was started as, in the key form of ``ETL_SCRIPTS``.

    The orchestrator starts each script as ``python <script>`` from the project root, so ``sys.argv[0]`` is the
    path as the registry spells it. Under pytest, or started any other way, there is no such script: None.
    """
    if argv0 is None:
        argv0 = sys.argv[0] if sys.argv and sys.argv[0] else ""
    if not argv0:
        return None
    registered = registered_scripts(project_root)
    if not registered:
        return None
    # The registry spells its keys relative to the project root, as the orchestrator starts them; a path given
    # otherwise (absolute, or relative to another working directory) is brought to that form.
    spelled = os.path.normpath(argv0).replace(os.sep, "/")
    if spelled in registered:
        return spelled
    try:
        candidate = os.path.relpath(os.path.abspath(argv0), os.path.abspath(project_root)).replace(os.sep, "/")
    except ValueError:  # a different drive on Windows
        return None
    return candidate if candidate in registered else None


def _naive_utc(moment: datetime) -> datetime:
    """A datetime as naive UTC, the clock of the data files (aware values drop their zone after conversion)."""
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


def _parse_stamp(value: Any) -> datetime | None:
    """A ``last_updated`` stamp as a naive UTC ``datetime`` (the clock of the data files), or None."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _naive_utc(stamp)


def dead_rows(runs: dict[str, Any], registered: list[str] | None, now: datetime | None = None) -> list[str]:
    """The keys of ``runs`` whose script is not registered, or that carry no script and are past the grace.

    A row without ``script`` dates itself by ``last_updated``, or by when its run ended when it carries no stamp.

    Args:
        runs: The ``runs`` object of the aggregate, keyed by ETL name.
        registered: ``ETL_SCRIPTS``, or None when the registry is unknown: then nothing is dead.
        now: The clock to measure the grace with; the current time by default.

    Returns:
        The dead keys, sorted.
    """
    if registered is None:
        return []
    known = set(registered)
    now = _naive_utc(now or utc_now())
    dead = []
    for name, row in runs.items():
        if not isinstance(row, dict):
            dead.append(name)
            continue
        script = row.get("script")
        if isinstance(script, str) and script:
            if script not in known:
                dead.append(name)
            continue
        stamp = _parse_stamp(row.get("last_updated")) or _parse_stamp(row.get("end_time")) or _parse_stamp(row.get("start_time"))
        if stamp is None or now - stamp > LEGACY_GRACE:
            dead.append(name)
    return sorted(dead)


def read_runs(path: Path) -> dict[str, Any]:
    """The ``runs`` object of the aggregate at ``path``, or an empty dict when it is missing or unreadable."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    runs = payload.get("runs")
    return runs if isinstance(runs, dict) else {}


def live_runs(runs: dict[str, Any], registered: list[str] | None, now: datetime | None = None) -> dict[str, Any]:
    """``runs`` without its dead rows (see ``dead_rows``): what the readers show."""
    dead = dead_rows(runs, registered, now)
    if not dead:
        return runs
    return {name: row for name, row in runs.items() if name not in set(dead)}


def record_run(project_root: Path, name: str, run_summary: dict[str, Any], script: str | None) -> dict[str, Any]:
    """Add the run of ``name`` to the aggregate, under the lock, and write the file whole.

    Args:
        project_root: The project root; the file is ``data/metrics/etl_runs_latest.json`` under it.
        name: The ETL name, the key of its row.
        run_summary: The summary of the run, as written to the ETL's own ``run_summary_latest.json``.
        script: The registered script that wrote it (``entry_script``), or None.

    Returns:
        The aggregate as written.
    """
    path = runs_file(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = utc_now()
    with FileLock(str(path) + LOCK_SUFFIX, timeout=LOCK_TIMEOUT_SECONDS):
        runs = read_runs(path)
        dead = dead_rows(runs, registered_scripts(project_root), now)
        if dead:
            runs = {key: row for key, row in runs.items() if key not in set(dead)}
        row = dict(run_summary)
        row["last_updated"] = now.isoformat(timespec="seconds")
        if script:
            row["script"] = script
        runs[name] = row
        aggregate = {"generated_at": now.isoformat(timespec="seconds"), "runs": runs}
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(aggregate, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        _replace(temporary, path)
        return aggregate


def _replace(temporary: Path, path: Path) -> None:
    """Rename ``temporary`` over ``path``; on Windows a reader that holds the file open makes the rename fail, so it is tried again."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
