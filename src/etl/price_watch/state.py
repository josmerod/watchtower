"""When every product and platform of the price watch was last read: ``data/price_watch/etl_state.json``.

The file is a flat dictionary ``{"<product id>/<platform>": "<ISO 8601, UTC>"}``. A platform is read again when its
last reading is of another UTC day — the first run after a deploy reads everything — except the platforms of
``EVERY_CYCLE``, read on every run because their deals last hours and their page is one cheap request.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.etl.price_watch.common import logger, write_json
from src.exceptions.base import error_text

EVERY_CYCLE = frozenset({"chollometro"})  # platforms read on every run whatever the state says


def check_key(product_id: str, platform: str) -> str:
    """The key of a product and platform pair in the state file."""
    return f"{product_id}/{platform}"


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _parse(stamp: Any) -> datetime | None:
    """A stamp of the state file as a UTC moment; None when it is none."""
    try:
        return _utc(datetime.fromisoformat(str(stamp)))
    except (TypeError, ValueError):
        return None


def is_due(platform: str, last: Any, now: datetime) -> bool:
    """Whether ``platform`` is read at ``now``: always for ``EVERY_CYCLE``; otherwise only when its last reading
    (``last``, an ISO stamp) is missing, unreadable or of another UTC day."""
    if platform in EVERY_CYCLE:
        return True
    moment = _parse(last)
    return moment is None or moment.date() < _utc(now).date()


def record(state: dict[str, Any], product_id: str, platform: str, now: datetime) -> dict[str, Any]:
    """A new state with the reading of ``product_id`` on ``platform`` stamped at ``now``; ``state`` is not changed."""
    moment = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return {**state, check_key(product_id, platform): moment.astimezone(UTC).isoformat()}


def read_state(path: Path) -> dict[str, str]:
    """What the state file holds; an empty state when it is missing or damaged, and then everything is read.

    The state only paces the requests: nothing is lost when it is taken as empty, because every product and platform
    is read again in that run. So a damaged one is no error, and one line at WARNING says what happened (T-496);
    until 2026-12-09 it said nothing. A missing file is the first run after a deploy: nothing loud.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:  # not text, or cannot be opened
        logger.warning(f"The state of the price watch could not be read ({error_text(exc)}): every product and platform is read in this run")
        return {}
    if not isinstance(payload, dict):
        logger.warning("The state of the price watch holds no map of readings: every product and platform is read in this run")
        return {}
    return {str(key): value for key, value in payload.items()}


def write_state(path: Path, state: dict[str, Any]) -> None:
    """Write the state file whole: a temporary file replaces it."""
    write_json(path, state)
