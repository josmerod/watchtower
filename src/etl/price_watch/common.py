"""Shared helpers of the price watch: the HTTP call, the amounts, the paths and the files.

The adapters read pages that their sites serve to any anonymous visitor, one request per address and run, with a
User-Agent that names the tool. ``fetch`` does not retry: when a site refuses (403, 429, any other error status)
the reading is reported and the data of the previous run stays where the tab reads it — the rule of the game
trackers (``src/etl/games/games_tracker_common.py``), kept here on purpose so the two domains stay apart. The
refusal carries its status: the ETL asks no more of a platform that answered 403 or 429 during the run.

Everything is read and written under ``data/price_watch/`` of the project root. The user's list,
``products.json``, is read by the ETL and never written by it.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from src.utils.file_system import get_project_root
from src.utils.logging import get_logger

logger = get_logger("PriceWatch_ETL")

DATA_DIR_NAME = "price_watch"
PRODUCTS_FILE_NAME = "products.json"  # the user's list: read, never written
HISTORY_DIR_NAME = "history"  # one JSON-lines file per product id
STATE_FILE_NAME = "etl_state.json"  # when every product and platform was last read
SNAPSHOT_FILE_NAME = "price_watch_latest.json"  # what the tab reads

USER_AGENT = "Watchtower/1.0 (https://github.com/josmerod/watchtower)"  # the same the games trackers send
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.7",
}
REQUEST_TIMEOUT = 30
PAUSE_SECONDS = 1.0  # between two requests


class SourceError(Exception):
    """A page could not be read: there was no answer."""

    status: int | None = None  # the HTTP status when the site answered with an error one; None when nobody answered


class SourceRefused(SourceError):
    """The site answered with an error status. Asking again is not an option: the reading is reported."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class SourceUnreadable(SourceError):
    """The site answered 200 with another page: a block page, a consent wall, a home page. Nothing in it is an offer of the lookup, so
    the reading is refused instead of read as empty: an empty answer is the site's own page without an offer, nothing else."""


# --- Paths ---


def data_dir() -> Path:
    """``data/price_watch/`` under the project root."""
    return Path(get_project_root()) / "data" / DATA_DIR_NAME


def products_path() -> Path:
    """The user's list: ``data/price_watch/products.json``."""
    return data_dir() / PRODUCTS_FILE_NAME


def history_path(product_id: str) -> Path:
    """The readings of one product: ``data/price_watch/history/<product id>.json``, one JSON line per reading."""
    return data_dir() / HISTORY_DIR_NAME / f"{product_id}.json"


def state_path() -> Path:
    """When every product and platform was last read: ``data/price_watch/etl_state.json``."""
    return data_dir() / STATE_FILE_NAME


def snapshot_path() -> Path:
    """What the tab reads: ``data/price_watch/price_watch_latest.json``."""
    return data_dir() / SNAPSHOT_FILE_NAME


def rules_path() -> Path:
    """The alert-rule store every producer shares: ``data/alerts/rules.json``."""
    return Path(get_project_root()) / "data" / "alerts" / "rules.json"


# --- Files ---


def read_json(path: Path) -> Any | None:
    """What ``path`` holds; None when it does not exist.

    Raises:
        ValueError: The file exists and cannot be read or is not JSON.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(f"{path}: cannot be read ({type(exc).__name__})") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path}: not JSON ({exc})") from exc


def write_json(path: Path, payload: Any) -> None:
    """Write ``payload`` whole: a temporary file next to ``path`` replaces it, so a run that dies mid-write leaves
    the previous file in place.

    Raises:
        OSError: The file or its directory cannot be written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


# --- The HTTP call ---


def fetch(url: str, pause: float = PAUSE_SECONDS) -> str:
    """GET *url* once and return the body as UTF-8 text. Nothing here retries.

    Raises:
        SourceRefused: The status is an error (403 and 429 included); the exception carries it as ``status``.
        SourceError: There was no answer (connection error, timeout); ``status`` is None.
    """
    time.sleep(pause)
    try:
        response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise SourceError(f"{url}: no answer ({type(exc).__name__})") from exc
    if response.status_code >= 400:
        raise SourceRefused(f"{url}: HTTP {response.status_code}", status=response.status_code)
    return response.content.decode("utf-8", errors="replace")


# --- Amounts and moments ---


def to_amount(value: Any) -> float | None:
    """A price as a number: ``79.99``, ``"29,99€"``, ``"$25.59 (Nov 30, 2026)"``, ``"1.234,56"``; None when there
    is no number to read.

    The first number of the text is the price. A lone comma followed by two digits at most is a decimal separator;
    otherwise it groups thousands. A dash, an empty text or a boolean is not a price.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    match = re.search(r"\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?|\d+", str(value).replace("\xa0", ""))
    if match is None:
        return None
    text = match.group(0)
    if "," in text and "." in text:
        decimal_mark = "," if text.rfind(",") > text.rfind(".") else "."
        text = text.replace("." if decimal_mark == "," else ",", "").replace(decimal_mark, ".")
    elif "," in text:
        head, _, tail = text.partition(",")
        text = f"{head}.{tail}" if len(tail) <= 2 else text.replace(",", "")
    return float(text)


def utc_now_iso(now: datetime | None = None) -> str:
    """The moment of the run in ISO 8601, UTC; a naive clock reading is taken as UTC."""
    moment = now if now is not None else datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()
