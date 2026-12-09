"""When each event was first detected, kept across runs in a small state file.

The tab's "Nuevos desde tu última visita" needs to know whether an event is
newer than the visitor's last visit. That cannot be read off the data file: the
whole file is rewritten on every run, so every record looks fresh. The state
file, ``data/valencia_events/detected_at.json``, remembers two moments per
event id: the run that first saw it and the last run that saw it. The first is
never moved; the second lets a record that disappeared and came back be treated
as new again, and prunes entries nobody has seen for :data:`RETENTION_DAYS`.

Both are written with the offset of Madrid and read back with
``parse_stamp()``: a stamp that lost its zone is UTC, as everywhere in the
project, and the entry is not dropped for that (T-485).

The file is read whole, or the reading ends with its error (T-496): it is the
only place that holds when each event was first detected. Until 2026-12-09 an
unreadable or malformed file meant nothing was known yet, with no line, and the
run wrote the state file again: every event took the run's moment as its first
detection.
"""

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from src.etl.news.valencia_events.dates import iso, parse_stamp
from src.etl.news.valencia_events.storage import write_text_atomic
from src.etl.previous_file import read_previous, unreadable

STAMPS_FILE = "detected_at.json"
STAMPS_VERSION = 1
RETENTION_DAYS = 400

Stamps = dict[str, dict[str, str]]


def load_stamps(path: Path, *, logger: logging.Logger, etl_name: str | None = None, phase: str | None = None) -> Stamps:
    """Read the state file, whole; an absent file means nothing is known yet.

    An entry of the map that is no stamp (not a map, or without ``first_detected_at``) is left out, and the rest is read.

    Args:
        path: The state file.
        logger: The logger of the ETL: the line of a file that cannot be read goes out under its name.
        etl_name: The name the base class gives its ETL, for the context of the error.
        phase: The stage that reads the file.

    Returns:
        The stamps by event id.

    Raises:
        ETLError: The file is there and cannot be read whole: not JSON, or no state file (its ``events`` is no map).
    """
    data = read_previous(path, what="state file of stamps", shape=dict, logger=logger, etl_name=etl_name, phase=phase)
    if data is None:  # the file is missing: nothing is known yet
        return {}
    events = data.get("events")
    if not isinstance(events, dict):
        raise unreadable(ValueError("the file holds no state file of stamps"), logger, etl_name, phase)
    clean: Stamps = {}
    for event_id, entry in events.items():
        if not isinstance(entry, dict) or not entry.get("first_detected_at"):
            continue
        first = str(entry["first_detected_at"])
        clean[str(event_id)] = {"first_detected_at": first, "last_seen_at": str(entry.get("last_seen_at") or first)}
    return clean


def update_stamps(stamps: Stamps, event_ids: list[str], now: datetime) -> Stamps:
    """The stamps after a run that saw ``event_ids``.

    Args:
        stamps: The stamps before the run.
        event_ids: Ids of every event of the new file.
        now: The moment of the run, aware.

    Returns:
        A new dict: for each seen id the first detection is kept (or set to
        ``now``) and the last sighting is ``now``; an id not seen in this run
        is kept as it was until it has not been seen for
        :data:`RETENTION_DAYS`, then dropped.
    """
    horizon = now - timedelta(days=RETENTION_DAYS)
    updated: Stamps = {}
    for event_id in event_ids:
        previous = stamps.get(event_id)
        first = previous["first_detected_at"] if previous else iso(now)
        updated[event_id] = {"first_detected_at": first, "last_seen_at": iso(now)}
    for event_id, entry in stamps.items():
        if event_id in updated:
            continue
        last_seen = parse_stamp(entry.get("last_seen_at"))
        if last_seen is not None and last_seen >= horizon:
            updated[event_id] = dict(entry)
    return updated


def save_stamps(path: Path, stamps: Stamps, now: datetime) -> None:
    """Write the state file atomically."""
    payload = {"version": STAMPS_VERSION, "updated_at": iso(now), "events": dict(sorted(stamps.items()))}
    write_text_atomic(path, json.dumps(payload, indent=2, ensure_ascii=False))
