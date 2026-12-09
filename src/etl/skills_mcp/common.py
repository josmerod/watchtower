"""Shared pieces of the Skills & MCPs ETLs (T-141): one polite GET, the refusal rule, the files, the run loop and the end of a run.

Every ETL of the subpackage reads one or two public rankings (a page, a JSON document or a CSV), one request each,
and writes one file per ranking under ``data/skills_mcp/``: ``<stem>_<timestamp>.json`` (the snapshot) and
``<stem>_latest.json`` (what the dashboard and the API read).

The rules, the same for every source:

- Polite: a User-Agent that says what the tool is (``SCRAPER_BRANDED_USER_AGENT``), one request per ranking, a
  pause of ``REQUEST_DELAY_SECONDS`` between two requests, and no API key.
- Network errors and server errors (5xx) are retried with a backoff; a refusal (403, 429, any other 4xx, a
  Cloudflare challenge, whatever status it comes with) is not retried: the run logs a warning and leaves the last
  good file in place, and the freshness watcher reports the file as stale after a day without a rewrite.
- An answer that carries no usable ranking (a changed page, an empty list) is treated like a refusal.
- Nothing usable is ever overwritten with something empty: a 0 in the run's return means the previous file stayed.
- A run that reads not one ranking fails instead of exiting 0 (``fail_if_nothing_read``): nothing was saved, the
  previous files stay, and a dead source is not taken for a quiet day.
- A record keeps ``first_seen``, the first run that listed its item, read from the previous files before the first
  one is rewritten.

Output:
    data/skills_mcp/<stem>_latest.json (+ a timestamped snapshot per run)
"""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from pydantic import BaseModel

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.previous_file import read_previous
from src.exceptions.base import error_text
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger(__name__)

DATA_DOMAIN = "skills_mcp"
REQUEST_TIMEOUT_SECONDS = 30
# Between two rankings of one run, so a run with several lists stays polite.
REQUEST_DELAY_SECONDS = 1.0
DEFAULT_ACCEPT = "text/html,application/json,application/xml;q=0.9,*/*;q=0.8"

# Cloudflare's interstitial. A plain client never passes it, so such an answer is not retried.
_CHALLENGE_HEADER = "cf-mitigated"
_CHALLENGE_VALUE = "challenge"
_CHALLENGE_TITLE = "<title>just a moment"


# --- HTTP ---


@with_retry
def http_get(url: str, *, accept: str | None = None) -> requests.Response:
    """One GET. Network and server errors are retried with a backoff; a refusal is returned as it is.

    A server error is raised, and the shared retry policy asks again. A Cloudflare challenge that comes with a
    5xx is returned instead of being raised: a plain client never passes it, so asking again only waits for the
    same interstitial. :func:`fetch` then reports it as the refusal it is, and the run fails as after any refusal.
    """
    headers = {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": accept or DEFAULT_ACCEPT}
    response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code >= 500 and not _is_challenge(response):
        response.raise_for_status()
    return response


def _is_challenge(response: requests.Response) -> bool:
    """Whether an answer is Cloudflare's interstitial: its header says so, or its head carries the title."""
    head = response.content[:4000].decode("utf-8", errors="replace").lower()
    return response.headers.get(_CHALLENGE_HEADER, "").lower() == _CHALLENGE_VALUE or _CHALLENGE_TITLE in head


def blocked_reason(response: requests.Response) -> str | None:
    """Why an answer is not the document asked for, or ``None`` when it may be."""
    status = response.status_code
    if _is_challenge(response):
        return f"HTTP {status}, Cloudflare challenge"
    if status == 429:
        return "HTTP 429, rate limited"
    if status >= 400:
        return f"HTTP {status}"
    return None


def fetch(url: str, *, source: str, accept: str | None = None) -> str | None:
    """The body of one answer as text, or ``None`` when the source refused or could not be reached.

    A refusal is logged and left to the caller, who keeps the last good file.
    """
    logger.info(f"Fetching the {source} ranking from {url}")
    try:
        response = http_get(url, accept=accept)
    except requests.RequestException as exc:
        # The ranking by its source and the type of the error, never the address nor the message: both name the address that was asked for (T-410)
        logger.warning(f"Could not fetch the {source} ranking: {error_text(exc)}")
        return None
    reason = blocked_reason(response)
    if reason:
        logger.warning(f"{source} did not answer the ranking ({reason}); not retrying this run")
        return None
    return response.content.decode("utf-8", errors="replace")


# --- Values ---


def int_or_none(value: Any) -> int | None:
    """An integer as the source counts; anything else is an unknown value."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def text(value: Any) -> str:
    """A non-empty string from the source; anything else is an empty field."""
    return value.strip() if isinstance(value, str) else ""


def datetime_or_none(value: Any) -> datetime | None:
    """An ISO 8601 date or timestamp of the source, parsed; ``None`` when it is missing or is not one.

    A naive value is taken as UTC. A bare day is midnight of that day.
    """
    raw = text(value)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def float_or_none(value: Any) -> float | None:
    """A number as the source gives it, as text or as a figure; anything else is an unknown value."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(text(value))
    except ValueError:
        return None


# --- Files ---


def data_dir(output_dir: str | Path | None = None) -> Path:
    """Where the rankings are written: the project's ``data/skills_mcp/`` unless ``output_dir`` says otherwise."""
    return Path(output_dir) if output_dir is not None else Path(get_project_root()) / "data" / DATA_DOMAIN


def latest_path(output_dir: str | Path | None, stem: str) -> Path:
    """The file the dashboard reads for one ranking."""
    return data_dir(output_dir) / f"{stem}_latest.json"


def first_seen_key(url: Any, title: Any = None) -> str:
    """What identifies an item from one run to the next: its ``url``, or ``#`` and its title when the source gives it no address."""
    address = text(url)
    return address or f"#{text(title)}"


def load_first_seen(paths: Iterable[Path]) -> dict[str, datetime]:
    """``first_seen_key(url, title) -> first_seen`` read from previous files.

    An item on several files keeps its oldest sighting. A missing file contributes nothing: the first run of that ranking.

    A file that is there and cannot be read whole ends the reading with ``ETLError``, before any ranking is asked and before any file is
    written again (T-496): every file it reads is written again by the same run, and a sighting is nowhere else. One line at ERROR names the
    file and says how it could not be read. Until 2026-12-09 such a file contributed nothing, with a warning, and its items were dated as
    detected now.

    Raises:
        ETLError: A file is there and cannot be read whole.
    """
    stamps: dict[str, datetime] = {}
    for path in paths:
        previous = read_previous(path, what="list of records", shape=list, each=dict, logger=logger, which=path.name)
        if previous is None:
            continue
        for record in previous:
            key, stamp = first_seen_key(record.get("url"), record.get("title")), datetime_or_none(record.get("first_seen"))
            if not key.endswith("#") and stamp:
                stamps[key] = min(stamps.get(key, stamp), stamp)
    return stamps


def _write_json(path: Path, data: Any) -> None:
    """Write JSON so a reader never sees half a file: a sibling temporary file, then replaced."""
    write_json_whole(path, data)


def save_records(records: list[dict[str, Any]], stem: str, output_dir: str | Path | None = None, now: datetime | None = None) -> Path:
    """Persist one ranking under ``data/skills_mcp/``: a timestamped snapshot and the ``_latest`` copy.

    Args:
        records: Records as a model of ``src.models.skills_mcp`` serializes them.
        stem: Name of the ranking's file before ``_latest.json``.
        output_dir: Where to write; the project's ``data/skills_mcp/`` by default.
        now: Time of the snapshot's file name; now by default.

    Returns:
        The path of the ``_latest`` file.
    """
    folder = data_dir(output_dir)
    ensure_directories([str(folder)])
    timestamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    latest = latest_path(folder, stem)
    for path in (folder / f"{stem}_{timestamp}.json", latest):
        _write_json(path, records)
    logger.info(f"Saved {len(records)} records of the {stem} ranking to {latest}")
    return latest


def empty_field_counts(records: list[dict[str, Any]], model: type[BaseModel], uncounted: Iterable[str] = ()) -> dict[str, int]:
    """How many records leave each model field empty (missing, blank or no list), the Watchtower fields left out."""
    skip = set(uncounted) | {"source", "title", "url", "rank", "snapshot_at", "first_seen"}
    fields = [name for name in model.model_fields if name not in skip]
    return {field: sum(1 for record in records if record.get(field) is None or record.get(field) == "" or record.get(field) == []) for field in fields}


# --- The run loop ---


@dataclass(frozen=True)
class Ranking:
    """One ranking one request answers: where it is read and how it becomes records.

    Attributes:
        stem: Name of the file before ``_latest.json``.
        label: What the log lines call the ranking.
        url: The one request that answers it.
        parse: Body of the answer -> the source's objects, in ranking order (empty when it carries no ranking).
        build: ``(entries, snapshot_at, first_seen)`` -> the records as a model serializes them.
        model: The model the records follow, for the per-field count of the log.
        accept: ``Accept`` header for the request; the default of :data:`DEFAULT_ACCEPT` when empty.
    """

    stem: str
    label: str
    url: str
    parse: Callable[[str], list[dict[str, Any]]]
    build: Callable[..., list[dict[str, Any]]]
    model: type[BaseModel]
    accept: str | None = None


def run_rankings(rankings: tuple[Ranking, ...], *, source: str, now: datetime | None = None, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch every ranking and save it.

    Args:
        rankings: The rankings of one source, fetched in order.
        source: Name of the source, for the log lines.
        now: Time of the snapshot, for the records' dates; now (UTC) by default.
        output_dir: Where to write; the project's ``data/skills_mcp/`` by default.

    Returns:
        Records written per ranking (keyed by file stem). A 0 means the source gave nothing usable, and the
        previous file was left in place.

    Raises:
        ETLError: When a previous file cannot be read whole (``load_first_seen``). No ranking was asked and nothing was saved.
    """
    folder = data_dir(output_dir)
    snapshot_at = now or datetime.now(UTC)
    # Every previous file is read before the first one is rewritten: an item that leaves one ranking for another in
    # this run keeps the sighting of the file that is about to go.
    stamps = load_first_seen(latest_path(folder, ranking.stem) for ranking in rankings)
    written: dict[str, int] = {}
    for index, ranking in enumerate(rankings):
        if index:
            time.sleep(REQUEST_DELAY_SECONDS)
        latest = latest_path(folder, ranking.stem)
        body = fetch(ranking.url, source=source, accept=ranking.accept)
        if body is None:
            logger.warning(f"No answer from {source} for the {ranking.label} ranking: {latest.name} is left as it was")
            written[ranking.stem] = 0
            continue
        try:
            entries = ranking.parse(body)
        except ValueError:
            # A JSON document that does not decode (the parser's own contract is to answer empty on a changed shape).
            entries = []
        if not entries:
            # The address of the ranking has no place at WARNING: the line names it by its label and its file (T-410)
            logger.warning(f"The {ranking.label} ranking of {source} carries no usable list: the page changed or is blocked; {latest.name} is left as it was")
            written[ranking.stem] = 0
            continue
        records = ranking.build(entries, snapshot_at=snapshot_at, first_seen=stamps)
        save_records(records, ranking.stem, folder, now=snapshot_at)
        written[ranking.stem] = len(records)
        empty = empty_field_counts(records, ranking.model)
        logger.info(f"{source} {ranking.label}: {len(records)} records. Filled per field: " + ", ".join(f"{field} {len(records) - count}/{len(records)}" for field, count in empty.items()))
    return written


def report(source: str, written: dict[str, int]) -> None:
    """Log what a run wrote, one line per ranking."""
    for stem, count in written.items():
        logger.info(f"{source}: {count} records written to {stem}_latest.json" if count else f"{source}: nothing usable for {stem}; the previous file is left as it was")


def fail_if_nothing_read(source: str, written: dict[str, int]) -> None:
    """End a run that read nothing: every ranking was refused, unreadable or carried no usable list.

    Such a run used to exit 0, like a quiet day. The run loop wrote nothing (it never saves a ranking it could not
    read), so the previous files stay. A run that read one ranking is left alone: it ends as it always did.

    Args:
        source: Name of the source, for the message.
        written: What :func:`run_rankings` returned.

    Raises:
        RuntimeError: When ``written`` holds nothing but zeros.
    """
    if not any(written.values()):
        raise RuntimeError(f"{source} ETL read nothing: no record from {', '.join(written)}; nothing was saved and the previous file is kept")
