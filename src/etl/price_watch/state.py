"""When every product and platform of the price watch was last read: ``data/price_watch/etl_state.json``.

The file is a flat dictionary ``{"<product id>/<platform>": "<ISO 8601, UTC>"}``. A platform is read again when its
last reading is of another UTC day — the first run after a deploy reads everything — except the platforms of
``EVERY_CYCLE``, read on every run because their deals last hours and their page is one cheap request.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.etl.price_watch.common import write_json

EVERY_CYCLE = frozenset({"chollometro"})  # platforms read on every run whatever the state says


def check_key(product_id: str, platform: str) -> str:
    """The key of a product and platform pair in the state file."""
    return f"{product_id}/{platform}"


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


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
    moment = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return {**state, check_key(product_id, platform): moment.astimezone(timezone.utc).isoformat()}


def read_state(path: Path) -> dict[str, str]:
    """What the state file holds; an empty state when it is missing or damaged (then everything is read)."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(key): value for key, value in payload.items()}


def write_state(path: Path, state: dict[str, Any]) -> None:
    """Write the state file whole: a temporary file replaces it."""
    write_json(path, state)
