"""XTeink firmware ETL — releases of the third-party firmwares for Xteink readers.

Duet and VCodex publish on GitHub, and its keyless ``releases.atom`` feeds carry
each release with its date and its notes. BookFusion Ink has no repository: its
web installer reads a public build index, so the index is read here and its
newest build becomes the one Ink record, with the build each channel serves.
Feeds the «XTeink» subtab of Knowledge Garden next to the posts of r/xteinkereader,
r/XTEINK and r/xteinkHax (T-133).

Every source has to answer: a run in which one is refused fails (exit 1) and
leaves the previous file as it was, rather than show a subtab without a firmware.

Usage:
    uv run python -m src.etl.news.xteink_firmware_etl

Output:
    data/xteink/xteink_firmware_{timestamp}.json + xteink_firmware_latest.json
"""

import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import unquote

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.exceptions.base import error_text
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry
from src.utils.text import html_to_text, plain_excerpt

logger = get_logger("src.etl.news.xteink_firmware_etl")

OUTPUT_SUBDIR = "data/xteink"
MAX_RELEASES_PER_FIRMWARE = 10  # what a GitHub release feed holds at most
SUMMARY_MAX_CHARS = 500
REQUEST_TIMEOUT = 30
REQUEST_DELAY_SECONDS = 1.0  # polite pacing between the three requests

# Where each GitHub-hosted firmware announces its releases (probed live 2026-11-30).
RELEASE_FEEDS: dict[str, dict[str, str]] = {
    "duet": {"name": "Duet", "url": "https://github.com/lauren-alexandra/duet-xteink/releases.atom"},
    "vcodex": {"name": "VCodex", "url": "https://github.com/franssjz/cpr-vcodex/releases.atom"},
}
BOOKFUSION_INK = "bookfusion_ink"
INK_NAME = "BookFusion Ink"
# The installer reads this index; a build has no page of its own, so the Ink record links to the installer.
BUILD_INDEX_URL = "https://bookfusion.ink/releases/index.json"
INSTALLER_URL = "https://bookfusion.ink/app.html"
# Channels of the index, the widest first; one not listed here follows, in alphabetical order.
_CHANNEL_ORDER = ("stable", "beta", "canary")
# A build is versioned by its day and its number in it: ``20261126.3``.
_BUILD_VERSION = re.compile(r"(\d{8})\.(\d+)")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_LEADING_HEADING = re.compile(r"\s*<h[1-6][^>]*>(.*?)</h[1-6]>", re.DOTALL)


@with_retry
def _fetch(url: str) -> bytes:
    """Fetch one document, retrying transient network/HTTP errors."""
    response = requests.get(url, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.content


def _tag_from_link(link: str) -> str:
    """The tag of a releases.atom entry, out of ``https://github.com/{owner}/{repo}/releases/tag/{tag}``."""
    match = re.search(r"/releases/tag/([^/?#]+)$", link or "")
    return unquote(match.group(1)) if match else ""


def _iso_from_parsed(parsed: Any, fallback_raw: str) -> str:
    """feedparser's ``updated_parsed`` as ISO UTC; the raw string when there is no struct to convert.

    Atom feeds expose ``<updated>`` instead of ``<published>``, as in ``reddit_unified_etl``.
    """
    if isinstance(parsed, time.struct_time):
        try:
            return datetime(*parsed[:6], tzinfo=UTC).isoformat()
        except (TypeError, IndexError, ValueError):
            return ""
    return fallback_raw or ""


def _notes(notes_html: str, title: str) -> str:
    """Release notes as a plain-text excerpt, without a headline that repeats the title.

    GitHub release notes open with an ``<h1>`` that repeats the entry title;
    the cards of the garden would show the name twice.
    """
    heading = _LEADING_HEADING.match(notes_html or "")
    if heading and html_to_text(heading.group(1)).casefold() == html_to_text(title).casefold():
        notes_html = notes_html[heading.end() :]
    return plain_excerpt(notes_html, SUMMARY_MAX_CHARS)


def parse_release_feed(content: bytes, key: str) -> list[dict[str, Any]]:
    """One GitHub ``releases.atom`` body as records, newest first as the feed lists them."""
    name = RELEASE_FEEDS[key]["name"]
    feed = feedparser.parse(content)
    if not feed.entries:
        # What error_text keeps of the error of the parser, when it left one (T-410): its class, and its message when it quotes
        # no address. A document the parser reads without a fault has none, and the message says that as it did: nothing
        lost = getattr(feed, "bozo_exception", None)
        said = error_text(lost) if lost is not None else ""
        raise ValueError(f"{name}: no release in the answer ({said})")
    records: list[dict[str, Any]] = []
    for entry in feed.entries[:MAX_RELEASES_PER_FIRMWARE]:
        link = entry.get("link", "") or entry.get("id", "")
        tag = _tag_from_link(link)
        parsed_date = getattr(entry, "updated_parsed", None) or getattr(entry, "published_parsed", None)
        records.append(
            {
                "id": f"{key}/{tag}",
                "firmware": name,
                "version": tag,
                "title": html_to_text(entry.get("title", "")) or f"{name} {tag}",
                "url": link,
                "published": _iso_from_parsed(parsed_date, entry.get("updated", "") or entry.get("published", "")),
                "summary": _notes(entry.get("summary", ""), entry.get("title", "")),
                "source": name,
                "author": entry.get("author", ""),
            }
        )
    return records


def _build_order(build: dict[str, Any]) -> tuple[str, int]:
    """Sort key of a build: its date, then its number in that day (``20261126.10`` is newer than ``20261126.9``)."""
    match = _BUILD_VERSION.fullmatch(str(build.get("version", "")))
    return (str(build.get("date", "")), int(match.group(2)) if match else 0)


def _channels_summary(builds: list[dict[str, Any]]) -> str:
    """The build each channel of the index serves: ``stable 20261118.0 (2026-11-18) · beta ...``."""
    newest: dict[str, dict[str, Any]] = {}
    for build in builds:
        for channel in build.get("channels") or []:
            if isinstance(channel, str) and (channel not in newest or _build_order(build) > _build_order(newest[channel])):
                newest[channel] = build
    rank = {name: index for index, name in enumerate(_CHANNEL_ORDER)}
    listed = sorted(newest, key=lambda channel: (rank.get(channel, len(rank)), channel))
    return " · ".join(f"{channel} {newest[channel]['version']} ({newest[channel].get('date', '')})" for channel in listed)


def parse_build_index(content: bytes) -> list[dict[str, Any]]:
    """The build index of BookFusion Ink as one record: its newest build, with the build each channel serves."""
    try:
        payload = json.loads(content)
    except ValueError as exc:  # an error page in place of the index
        # The class of the decoder's error and what it says of the body: a page in place of the index, or an index cut short (T-483)
        raise ValueError(f"BookFusion Ink: no build in the index ({error_text(exc)})") from exc
    builds = payload.get("builds") if isinstance(payload, dict) else None
    if not isinstance(builds, list) or not builds or not all(isinstance(build, dict) and build.get("version") for build in builds):
        raise ValueError("BookFusion Ink: no build in the index")
    newest = max(builds, key=_build_order)
    date = str(newest.get("date", ""))
    facts = [fact for fact in (f"commit {newest['commit']}" if newest.get("commit") else "", "over the air" if newest.get("ota") else "") if fact]
    opening = f"Newest build of the index ({', '.join(facts)})." if facts else "Newest build of the index."
    return [
        {
            "id": f"{BOOKFUSION_INK}/{newest['version']}",
            "firmware": INK_NAME,
            "version": str(newest["version"]),
            "title": f"{INK_NAME} {newest['version']}",
            "url": INSTALLER_URL,
            # The index dates a build by its day.
            "published": f"{date}T00:00:00+00:00" if _DAY.fullmatch(date) else "",
            "summary": f"{opening} Channels: {_channels_summary(builds)}.",
            "source": INK_NAME,
            "author": "BookFusion",
        }
    ]


def fetch_firmware_releases() -> tuple[list[dict[str, Any]], list[str]]:
    """Ask the three sources one after the other: the records newest first, and the names that answered nothing usable.

    A refused or unreadable source is logged and reported; the caller fails the run.
    """
    asks: list[tuple[str, str, Callable[[bytes], list[dict[str, Any]]]]] = [(cfg["name"], cfg["url"], partial(parse_release_feed, key=key)) for key, cfg in RELEASE_FEEDS.items()]
    asks.append((INK_NAME, BUILD_INDEX_URL, parse_build_index))
    records: list[dict[str, Any]] = []
    failed: list[str] = []
    for index, (name, url, parse) in enumerate(asks):
        if index:
            time.sleep(REQUEST_DELAY_SECONDS)
        logger.info(f"Fetching {name} releases from {url}")
        try:
            records.extend(parse(_fetch(url)))
        except (requests.RequestException, ValueError) as exc:  # a refused host, or an answer that holds no release
            # The type of the error alone: its message may quote an address (T-397). The source is named, never by its address
            logger.error(f"Could not read the releases of {name}: {type(exc).__name__}")
            failed.append(name)
    records.sort(key=lambda record: record["published"], reverse=True)
    logger.info(f"Fetched {len(records)} firmware releases from {len(asks) - len(failed)}/{len(asks)} sources")
    return records, failed


def save_firmware_releases(releases: list[dict[str, Any]]) -> None:
    """Persist the records under ``data/xteink/``: a timestamped snapshot and the ``_latest`` copy the garden reads."""
    output_dir = os.path.join(get_project_root(), OUTPUT_SUBDIR)
    ensure_directories([OUTPUT_SUBDIR])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for file_name in (f"xteink_firmware_{timestamp}.json", "xteink_firmware_latest.json"):
        write_json_whole(os.path.join(output_dir, file_name), releases)
    logger.info(f"Saved {len(releases)} firmware releases to {output_dir}")


def main() -> None:
    """Run the XTeink firmware ETL: the three sources answer, or nothing is written."""
    logger.info("Starting XTeink firmware ETL")
    releases, failed = fetch_firmware_releases()
    if failed:
        # The garden keeps its previous file instead of losing a firmware until the next run.
        raise RuntimeError(f"No usable answer from {', '.join(failed)}; the previous file is kept")
    save_firmware_releases(releases)
    logger.info(f"XTeink firmware ETL complete: {len(releases)} records")


if __name__ == "__main__":
    main()
