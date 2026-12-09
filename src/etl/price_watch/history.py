"""The readings of the price watch, one file per product: ``data/price_watch/history/<product id>.json``.

A file is JSON lines: one line per reading, ``{"date", "platform", "price", "currency"}``, in the order they
happened. A platform gets a line a day, and a second one only when a later reading of the same day is lower — so
the file is the lowest price per day the brief asks for, plus the dips inside a day. A product that leaves the
list keeps its file: the history is never rewritten or deleted.

A history that is there and cannot be read whole ends the reading with ``ETLError`` (T-496): taken as empty, it
makes the lowest price of the brief the price of today. A damaged line is another thing, and is skipped with a
warning.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.etl.previous_file import unreadable
from src.etl.price_watch.common import logger

REQUIRED = ("date", "platform", "price")


def read_history(path: Path) -> list[dict[str, Any]]:
    """The readings of ``path``, in order; a missing file is a product never read.

    A file that is there and cannot be read whole ends the reading with ``ETLError`` (T-496): a history taken as empty
    makes the lowest price of the brief the price of today, and nothing else holds it. One line at ERROR names the file
    and says how it could not be read. Until 2026-12-09 such a file was taken as empty, with a warning.

    A damaged line is not that. The file is appended to and never rewritten, and a line a run that died left half
    written loses nothing else: it is skipped with a warning.

    Raises:
        ETLError: The file is there and cannot be read whole.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:  # not text, or cannot be opened
        raise unreadable(exc, logger, which=path.name) from exc
    readings: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            reading = json.loads(line)
            valid = isinstance(reading, dict) and all(reading.get(key) is not None for key in REQUIRED)
            valid = valid and isinstance(reading["price"], (int, float)) and not isinstance(reading["price"], bool)
        except ValueError:
            valid = False
        if valid:
            readings.append(reading)
        else:
            logger.warning(f"History {path.name}: line {number} is damaged and skipped")
    return readings


def append_reading(path: Path, reading: dict[str, Any]) -> bool:
    """Append ``reading`` unless the platform already has one of that day at a lower or equal price.

    Returns:
        Whether a line was written.

    Raises:
        ETLError: The history is there and cannot be read whole (``read_history``). Nothing is appended.
    """
    same_day = [row for row in read_history(path) if row.get("platform") == reading.get("platform") and row.get("date") == reading.get("date")]
    if same_day and min(float(row["price"]) for row in same_day) <= float(reading["price"]):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(reading, ensure_ascii=False) + "\n")
    return True


def lowest_price(readings: list[dict[str, Any]], platform: str) -> float | None:
    """The smallest price ``platform`` was read at; None when it never was."""
    prices = [float(row["price"]) for row in readings if row.get("platform") == platform and isinstance(row.get("price"), (int, float))]
    return min(prices) if prices else None


def previous_reading(readings: list[dict[str, Any]], platform: str) -> dict[str, Any] | None:
    """The last line of ``platform`` — the reading before the current one; None when there is none."""
    return next((row for row in reversed(readings) if row.get("platform") == platform), None)
