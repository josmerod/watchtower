"""The run summary of an ETL that is a plain module with ``main()``, in the shape ``BaseETL.run()`` writes.

``BaseETL.run()`` leaves the summary of each of its runs under its output folder, ``run_summary_<UTC
timestamp>.json`` and ``run_summary_latest.json``, and the Metrics tab reads them there. An ETL that is a plain
module has no ``run()`` to do it: three of them — :mod:`src.etl.github.stack_releases_etl`,
:mod:`src.etl.github.stack_eol_etl` and :mod:`src.etl.analytics.weekly_digest_etl` — wrote theirs each with its own
copy of the same functions (T-392). This is the one copy:

* :func:`build_run_summary`: the fields of the base class, from what the run did. The ETL adds its own figures and
  ``output_dir`` after them.
* :func:`write_run_summaries`: the dated file and its latest twin, the same bytes, each written whole
  (:func:`src.utils.file_system.write_json_whole`): a reader never sees half of one, and a write that fails leaves
  the previous one there.
* :func:`previous_run_summary`: what the run before left, for the streak of empty runs.
* :func:`note_failed_run`: the summary of a run that raised, best-effort: it never replaces the error of the run.

Importing this module configures nothing: no logger, no folder.

The summary of these three ETLs is deliberately not added to the aggregate the Metrics table reads
(:func:`src.utils.etl_runs.record_run`): a partial reading of theirs would count there as a failed source of the
dashboard. That is a decision of the second batch (T-385, T-399 (1)) that waits for the user's answer to T-383.
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from src.exceptions.base import error_text
from src.utils.datetime_utils import naive_utc, utc_now, utc_stamp
from src.utils.file_system import write_json_whole

SUMMARY_SUBDIR = "output"  # under an ETL's data folder: where the Metrics tab reads the run summaries of every ETL
LATEST_SUMMARY_NAME = "run_summary_latest.json"


def build_run_summary(
    *,
    etl_name: str,
    started: datetime,
    ended: datetime,
    status: str,
    records: int,
    records_failed: int,
    errors: list[dict[str, Any]],
    last_records_at: str | None,
    empty_streak: int = 0,
) -> dict[str, Any]:
    """The fields ``BaseETL.run()`` writes of a run, in its order; the ETL adds its own figures and ``output_dir`` after them.

    The three record counts are the same: a plain module counts what it saved, once. ``errors`` goes in as
    ``errors_detail`` and ``error_count`` is its length; ``records_failed`` is the ETL's own figure. Only an ``ok``
    run is a success.

    Args:
        etl_name: The name the Metrics tab knows the ETL by.
        started: When the run began, as the caller keeps its clock: an aware value is brought to UTC. The summary
            names the zone of the instant it says.
        ended: When the run ended, as the caller keeps its clock.
        status: ``ok``, ``empty`` or ``failed``.
        records: What the run saved.
        records_failed: What the run could not save, by the ETL's own count.
        errors: One entry per failure, as ``errors_detail``.
        last_records_at: The end of the last run that saved something, as the summary before carries it: a run that
            saved nothing keeps the one before, with the zone it came with.
        empty_streak: Empty runs in a row.

    Returns:
        The summary: the fifteen fields of the base class, in its order.
    """
    # The two times come as each caller keeps its clock, naive or aware; the summary is written from the naive UTC
    # one, and names the zone (T-409).
    begin = naive_utc(started)
    end = naive_utc(ended)
    return {
        "etl_name": etl_name,
        "start_time": utc_stamp(begin),
        "end_time": utc_stamp(end),
        "duration_seconds": (end - begin).total_seconds(),
        "records_extracted": records,
        "records_transformed": records,
        "records_loaded": records,
        "records_failed": records_failed,
        "error_count": len(errors),
        "errors_detail": errors,
        "checkpoint_status": None,
        "success": status == "ok",
        "status": status,
        "empty_streak": empty_streak,
        "last_records_at": last_records_at,
    }


def the_error_itself(exc: Exception, moment: datetime) -> dict[str, Any]:
    """The entry of ``errors_detail`` for the error that ended a run, when nothing had failed before it.

    The message is what :func:`src.exceptions.base.error_text` says of the error: its class with its HTTP status, and
    its message only when the error is a local one. The message of a request error repeats the address that was asked
    for, key included, and the summary is a file the Metrics tab reads (T-410).

    The moment is written naming its zone, whichever clock the caller keeps (T-409).
    """
    return {"timestamp": utc_stamp(moment), "message": error_text(exc), "type": type(exc).__name__}


def previous_run_summary(output_dir: str | Path) -> dict[str, Any]:
    """The summary of the run before under ``output_dir/output/``, or ``{}`` when there is none or it cannot be read."""
    try:
        previous = json.loads((Path(output_dir) / SUMMARY_SUBDIR / LATEST_SUMMARY_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return previous if isinstance(previous, dict) else {}


def write_run_summaries(output_dir: str | Path, run_summary: dict[str, Any]) -> list[Path]:
    """Write ``run_summary`` where the Metrics tab reads it: under ``output_dir/output/``, a dated file and its latest twin.

    Both hold the same bytes. Each is written whole: a reader never sees half of a summary, and a write that fails
    leaves the previous file as it was. The dated one goes first, so a refused write leaves the latest one saying
    what the run before said.

    Args:
        output_dir: The ETL's data folder; the ``output/`` folder is made under it.
        run_summary: What :func:`build_run_summary` returned, with the ETL's own figures and ``output_dir``.

    Returns:
        The two paths, the dated one first.

    Raises:
        OSError: When a file cannot be written (as ``write_json_whole`` raises it).
        TypeError: When ``run_summary`` cannot be encoded as JSON; the previous file stays.
    """
    folder = Path(output_dir) / SUMMARY_SUBDIR
    folder.mkdir(parents=True, exist_ok=True)
    dated = folder / f"run_summary_{utc_now().strftime('%Y%m%d_%H%M%S')}.json"
    latest = folder / LATEST_SUMMARY_NAME
    for path in (dated, latest):
        write_json_whole(path, run_summary)
    return [dated, latest]


def note_failed_run(logger: logging.Logger, output_dir: str | Path, run_summary: dict[str, Any]) -> None:
    """Leave the summary of a run that raised under ``output_dir/output/``.

    Best-effort: a summary that cannot be written is logged, and never replaces the error of the run.

    Args:
        logger: The ETL's own, for the line that says the summary could not be written. The line says of the error
            what :func:`src.exceptions.base.error_text` says, never its message as it is (T-410).
        output_dir: The ETL's data folder.
        run_summary: The summary of the failed run, as the ETL built it.
    """
    try:
        write_run_summaries(output_dir, run_summary)
    except OSError as failure:
        logger.error(f"Could not write the run summary of the failed run: {error_text(failure)}")
