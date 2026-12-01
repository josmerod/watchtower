"""What the two STL ETLs share (T-152): the listings, the record, the adult blocklist and the file each listing goes to.

A site module (``printables_etl``, ``makerworld_etl``) reads its site and hands its models over in one shape, a
*normalized model*: ``rank`` (position on the listing as the site ordered it), ``title``, ``url``, ``summary``,
``author``, ``author_handle``, ``likes_count``, ``downloads_count``, ``makes_count``, ``remixes_count``,
``collections_count``, ``license``, ``tags``, ``model_published_at``, ``model_id`` and ``nsfw``. This module
turns them into the records of ``StlModel`` and stores them: one file per site and listing under ``data/stl/``,
a timestamped snapshot and the ``_latest`` copy the dashboard, the API and the freshness watcher read.

Every listing's file is rewritten on each run, whatever the cadence the site changes it at, so the freshness
watcher's day-old rule tells a listing that stopped being fetched: a refused, empty or changed answer leaves the
last good file in place.

Adult content stays out of the garden (T-224), on the blocklist the Trendshift ETL keeps: a model the site
flags as NSFW, or whose name or a tag carries a marker of ``ADULT_MARKERS`` or a whole word of ``ADULT_WORDS``,
is left out before anything is stored. Its position stays empty: nothing takes its place. Each run logs how
many were left out of each listing, and their names at DEBUG only.
"""

import json
import logging
import os
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from src.etl.github.trendshift_etl import adult_marker
from src.models.stl import StlList, StlModel, StlSite
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.text import plain_excerpt

logger = logging.getLogger(__name__)

# The name the dashboard shows for each site.
SITE_NAMES: dict[StlSite, str] = {"printables": "Printables", "makerworld": "MakerWorld"}

# The two listings each site gives, and how the log lines call them.
STL_LISTS: tuple[StlList, ...] = ("popular", "newest")
LISTING_LABELS: dict[StlList, str] = {"popular": "most popular", "newest": "newest"}

REQUEST_TIMEOUT_SECONDS = 30
# Between two requests of a run, so a cycle stays polite.
REQUEST_DELAY_SECONDS = 1.0
# A summary is a few lines; the detail pages of MakerWorld carry whole descriptions.
SUMMARY_MAX_CHARS = 500

# Cloudflare's interstitial and its block page. A plain client never passes the first, a headless browser that
# is refused gets the second, so such an answer is not retried.
CHALLENGE_HEADER = "cf-mitigated"
CHALLENGE_VALUE = "challenge"
_REFUSED_TITLES: tuple[str, ...] = ("Just a moment", "Attention Required! | Cloudflare")

# Fields every record gets from Watchtower itself; the others are counted after each run.
_UNCOUNTED_FIELDS = frozenset({"source", "site", "listing", "title", "url", "model_id", "snapshot_at", "first_seen", "content_type"})


def latest_path(output_dir: str | Path, site: StlSite, listing: StlList) -> Path:
    """The file the dashboard reads for one listing of one site."""
    return Path(output_dir) / f"{site}_{listing}_latest.json"


def data_folder() -> Path:
    """``data/stl/`` of the project."""
    return Path(get_project_root()) / "data" / "stl"


def as_int(value: Any) -> int | None:
    """An integer as the source counts; anything else is an unknown value."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def as_text(value: Any) -> str:
    """A non-empty string from the source; anything else is an empty field."""
    return value.strip() if isinstance(value, str) else ""


def as_strings(items: Iterable[Any]) -> list[str]:
    """The non-empty strings among the values, in order, without repeats."""
    values: list[str] = []
    for item in items:
        text = as_text(item)
        if text and text not in values:
            values.append(text)
    return values


def as_datetime(value: Any) -> datetime | None:
    """A datetime, or an ISO 8601 timestamp of the source parsed; ``None`` when it is missing or is not one.

    A naive value is taken as UTC.
    """
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    raw = as_text(value)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def plain_summary(value: Any) -> str:
    """The summary as plain text: markup out, whitespace collapsed, cut after ``SUMMARY_MAX_CHARS``."""
    return plain_excerpt(as_text(value), SUMMARY_MAX_CHARS)


def load_first_seen(paths: list[Path]) -> dict[str, datetime]:
    """``url -> first_seen`` read from previous files.

    A model on several files keeps its oldest sighting: it is one list of first
    detections per model, not one per listing. A missing file contributes
    nothing. A broken one contributes nothing either, with a warning: its
    models are then dated as detected now.
    """
    stamps: dict[str, datetime] = {}
    for path in paths:
        if not path.exists():
            continue
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning(f"Could not read {path.name} to keep the first-seen dates ({exc})")
            continue
        if not isinstance(previous, list):
            logger.warning(f"{path.name} is not a list of records: its first-seen dates are not kept")
            continue
        for record in previous:
            if not isinstance(record, dict):
                continue
            url, stamp = as_text(record.get("url")), as_datetime(record.get("first_seen"))
            if url and stamp:
                stamps[url] = min(stamps.get(url, stamp), stamp)
    return stamps


def refused_title(title: str) -> bool:
    """Whether a page title is one Cloudflare gives a client it refuses."""
    return title.strip().startswith(_REFUSED_TITLES)


def blocked_reason(response: requests.Response) -> str | None:
    """Why an answer is not the one asked for, or ``None`` when it may be."""
    status = response.status_code
    if response.headers.get(CHALLENGE_HEADER, "").lower() == CHALLENGE_VALUE:
        return f"HTTP {status}, Cloudflare challenge"
    head = response.content[:4000].decode("utf-8", errors="replace")
    if any(f"<title>{title}" in head for title in _REFUSED_TITLES):
        return f"HTTP {status}, Cloudflare challenge"
    if status == 429:
        return "HTTP 429, rate limited"
    if status >= 400:
        return f"HTTP {status}"
    return None


def adult_reason(title: Any, tags: Iterable[Any], nsfw: Any) -> str | None:
    """Why a model is adult content, or ``None`` when nothing of it says so.

    The site's own flag is read first, then the name, then each tag. The
    summary is not: it is prose, and the blocklist is two lists of terms.
    """
    if nsfw is True:
        return "the site flags it as NSFW"
    marker = adult_marker(as_text(title))
    if marker:
        return f"its name carries {marker!r}"
    for tag in tags:
        marker = adult_marker(as_text(tag))
        if marker:
            return f"its tag {as_text(tag)!r} carries {marker!r}"
    return None


def exclude_adult(items: list[dict[str, Any]], site: StlSite, listing: StlList) -> list[dict[str, Any]]:
    """The normalized models that are not adult content, in their order; logs how many went and, at DEBUG, which."""
    reasons = [(item, adult_reason(item.get("title"), item.get("tags") or [], item.get("nsfw"))) for item in items]
    for item, reason in reasons:
        if reason:
            logger.debug(f"Left out of the {SITE_NAMES[site]} {LISTING_LABELS[listing]} listing, {reason}: {item.get('title')}")
    excluded = sum(1 for _, reason in reasons if reason)
    logger.info(f"Excluded {excluded} adult models from the {SITE_NAMES[site]} {LISTING_LABELS[listing]} listing")
    return [item for item, reason in reasons if not reason]


def build_records(items: list[dict[str, Any]], site: StlSite, listing: StlList, *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn normalized models into one stored record per model, in their order.

    Args:
        items: Normalized models as the site module hands them over, ranks included.
        site: The site they come from.
        listing: The listing they were read from.
        snapshot_at: When the listing was read; a naive value is taken as UTC.
        first_seen: ``url -> first_seen`` of the previous files.
            A model missing from it is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out
        stays empty: a blank text, ``None`` or an empty list.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=timezone.utc)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for item in items:
        url = as_text(item.get("url"))
        tags = item.get("tags")
        rank = item.get("rank")
        if not isinstance(rank, int) or isinstance(rank, bool) or rank < 1:
            raise ValueError(f"A model without a rank was handed over to the STL store: {url or item.get('title')!r}")
        records.append(
            StlModel(
                source=SITE_NAMES[site],
                site=site,
                listing=listing,
                title=as_text(item.get("title")),
                url=url,
                summary=as_text(item.get("summary")),
                author=as_text(item.get("author")),
                author_handle=as_text(item.get("author_handle")),
                likes_count=as_int(item.get("likes_count")),
                downloads_count=as_int(item.get("downloads_count")),
                makes_count=as_int(item.get("makes_count")),
                remixes_count=as_int(item.get("remixes_count")),
                collections_count=as_int(item.get("collections_count")),
                rank=rank,
                license=as_text(item.get("license")),
                tags=as_strings(tags) if isinstance(tags, (list, tuple)) else [],
                model_published_at=as_datetime(item.get("model_published_at")),
                model_id=as_text(item.get("model_id")),
                snapshot_at=snapshot_at,
                first_seen=stamps.get(url) or snapshot_at,
            ).model_dump(mode="json")
        )
    return records


def empty_field_counts(records: list[dict[str, Any]]) -> dict[str, int]:
    """How many records leave each source field empty (missing, blank or no list)."""
    fields = [name for name in StlModel.model_fields if name not in _UNCOUNTED_FIELDS]
    return {field: sum(1 for record in records if record.get(field) is None or record.get(field) == "" or record.get(field) == []) for field in fields}


def _write_json(path: Path, data: Any) -> None:
    """Write JSON so a reader never sees half a file: a sibling temporary file, then replaced."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def save_records(records: list[dict[str, Any]], site: StlSite, listing: StlList, output_dir: str | Path | None = None, now: datetime | None = None) -> Path:
    """Persist one listing under ``data/stl/``: a timestamped snapshot and the ``_latest`` copy.

    Args:
        records: Records as ``build_records`` returns them.
        site: The site they come from.
        listing: The listing they were read from.
        output_dir: Where to write; the project's ``data/stl/`` by default.
        now: Time of the snapshot's file name; now by default.

    Returns:
        The path of the ``_latest`` file.
    """
    folder = Path(output_dir) if output_dir is not None else data_folder()
    ensure_directories([str(folder)])
    timestamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    latest = latest_path(folder, site, listing)
    for path in (folder / f"{site}_{listing}_{timestamp}.json", latest):
        _write_json(path, records)
    logger.info(f"Saved {len(records)} {SITE_NAMES[site]} models of the {LISTING_LABELS[listing]} listing to {latest}")
    return latest


def store_list(items: list[dict[str, Any]], site: StlSite, listing: StlList, *, snapshot_at: datetime, stamps: dict[str, datetime], folder: Path) -> int:
    """Keep the adult content out, then store one listing.

    Args:
        items: Normalized models as the site module hands them over, ranks included.
        site: The site they come from.
        listing: The listing they were read from.
        snapshot_at: When the listing was read.
        stamps: ``url -> first_seen`` of the previous files, as ``load_first_seen`` returns it.
        folder: Where ``data/stl/`` is.

    Returns:
        Models written. A 0 means nothing that is not adult content was left,
        and the previous file was left in place.
    """
    name, label = SITE_NAMES[site], LISTING_LABELS[listing]
    latest = latest_path(folder, site, listing)
    kept = exclude_adult(items, site, listing)
    if not kept:
        left_out = f"Every model of the {name} {label} listing is excluded by the adult blocklist" if items else f"The {name} {label} listing carries no model"
        logger.warning(f"{left_out}: {latest.name} is left as it was")
        return 0
    records = build_records(kept, site, listing, snapshot_at=snapshot_at, first_seen=stamps)
    save_records(records, site, listing, folder, now=snapshot_at)
    empty = empty_field_counts(records)
    logger.info(f"{name} {label}: {len(records)} models. Filled per field: " + ", ".join(f"{field} {len(records) - count}/{len(records)}" for field, count in empty.items()))
    return len(records)
