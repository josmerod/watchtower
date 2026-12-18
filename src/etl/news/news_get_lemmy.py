"""Lemmy communities ETL — self-hosting and homelab discussion pulse.

Fetches the native RSS feeds of two Lemmy communities on lemmy.world
(!selfhosted and !homelab, both ``?sort=New``) and merges them into a single
output file — a federated sibling to the reddit_unified r/SelfHosted +
r/homelab community pulse with a different (non-overlapping) community.
Feeds the Tech Radar tab's Self-Hosting column (T-082).

Design choice (single merged file, not the multi-file reddit_pulse shape):
both communities land in ONE ``lemmy_latest.json`` so the radar source entry
stays a plain ``file`` source; the merge/dedup happens here at save time and
one feed failing still saves the other. A community whose request fails, or
that answers with no post, costs that community alone: the file of the run
keeps the posts it had in the previous ``lemmy_latest.json``, with their dates
as they are, sorted in among the posts of the run, and a warning says how many
were kept and which community it was, or that the previous file held none of
it (T-519). A run where no community gave a post fails and keeps the previous
file.

Usage:
    uv run python -m src.etl.news.news_get_lemmy

Output:
    data/news/lemmy_latest.json (+ timestamped snapshot)
"""

import calendar
import os
import re
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news._feed import kept_of_missing_feeds
from src.exceptions.base import error_text
from src.utils.datetime_utils import sortable_date, zone_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.news.news_get_lemmy")

# Community key -> native RSS feed (discovered from the community pages; the
# ?sort=New variant is the freshest ordering Lemmy offers).
FEEDS: dict[str, str] = {
    "selfhosted": "https://lemmy.world/feeds/c/selfhosted.xml?sort=New",
    "homelab": "https://lemmy.world/feeds/c/homelab.xml?sort=New",
}
LATEST_FILE = "lemmy_latest.json"

# Per-community cap (feed order is newest-first except pinned posts).
MAX_ITEMS_PER_FEED = 25

# Merged cap: a bit above the radar's 25-per-source render cap so the two
# communities both keep depth in the unified "Todos" feed.
MAX_ITEMS = 30

# How the warning of a community that gave nothing ends, by the way it gave nothing (T-519).
COULD_NOT_BE_READ = "the feed could not be read in this run"
GAVE_NO_ENTRY = "the feed gave no entry in this run"


def _fetch_community_feed(url: str, community: str) -> list[Any]:
    """Fetch and feed-parse one community RSS URL.

    Args:
        url: The address of the feed.
        community: The key of the feed in ``FEEDS``: what names it in the log, never its address (T-446).

    Raises:
        requests.RequestException: propagated for the caller's per-feed
            graceful degradation (and tenacity retries before that).
    """
    response = requests.get(url, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if feed.bozo:
        # The class of the error, and its message when it quotes no address (T-410)
        logger.warning(f"Feed parse warning for the Lemmy {community} feed: {error_text(feed.bozo_exception)}")
    return list(feed.entries)


def _summarize(raw_html: str, community: str) -> str:
    """Build a compact engagement summary from Lemmy's description HTML.

    Lemmy descriptions read ``submitted by <a>user</a> to <a>community</a>
    519 points | 42 comments`` — extract the counters and badge the community
    fediverse-style instead of dumping the stripped markup.
    """
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = re.sub(r"\s+", " ", text).strip()
    score_match = re.search(r"(\d+)\s*points?", text)
    comments_match = re.search(r"(\d+)\s*comments?", text)
    if score_match or comments_match:
        parts = []
        if score_match:
            parts.append(f"⬆ {score_match.group(1)}")
        if comments_match:
            parts.append(f"💬 {comments_match.group(1)}")
        parts.append(f"!{community}@lemmy.world")
        return " · ".join(parts)
    return text


@with_retry
def fetch_lemmy(missing: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Fetch and merge both Lemmy community feeds (newest first, deduped).

    Args:
        missing: A dict the caller owns. Each community that gave no post in this run, because its request failed or
            because it answered with nothing, gets an item: its key in ``FEEDS``, and the words that end its warning, for
            ``keep_missing_feeds`` (T-519). Nothing is written when it is None.

    Returns:
        The posts that were read, newest first, ``MAX_ITEMS`` at most.
    """
    records: list[tuple[float, dict[str, Any]]] = []
    seen_links: set[str] = set()
    for community, url in FEEDS.items():
        logger.info(f"Fetching Lemmy community {community} from {url}")
        try:
            entries = _fetch_community_feed(url, community)
        except requests.RequestException as exc:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Could not fetch the Lemmy {community} feed: {type(exc).__name__}")
            if missing is not None:
                missing[community] = COULD_NOT_BE_READ
            continue
        kept = 0
        for entry in entries[:MAX_ITEMS_PER_FEED]:
            link = entry.get("link", "")
            if not link or link in seen_links:
                continue  # cross-posted/duplicated link, keep once
            seen_links.add(link)
            published_struct = entry.get("published_parsed")
            epoch = calendar.timegm(published_struct) if published_struct else 0.0
            summary_html = entry.get("summary", "") if hasattr(entry, "summary") else ""
            records.append(
                (
                    epoch,
                    {
                        "source": "lemmy",
                        "source_category": "self_hosting",
                        "community": community,
                        "title": entry.get("title", ""),
                        "link": link,
                        "published": _parse_date(entry.get("published", "")),
                        "summary": _summarize(summary_html, community)[:500],
                        "author": entry.get("author", "") if hasattr(entry, "author") else "",
                        "guid": entry.get("id", ""),
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "platform": "lemmy.world",
                        "content_type": "forum_post",
                        "language": "en",
                        "region": "global",
                    },
                )
            )
            kept += 1
        logger.info(f"Retrieved {kept} items from the Lemmy {community} feed")
        if not kept and missing is not None:
            missing[community] = GAVE_NO_ENTRY  # an answer with no post gives none either: until T-519 no line said so
    records.sort(key=lambda pair: pair[0], reverse=True)
    merged = [record for _, record in records[:MAX_ITEMS]]
    logger.info(f"Merged {len(merged)} Lemmy items (newest first, cap {MAX_ITEMS})")
    return merged


def _parse_date(published_raw: str) -> str:
    """Parse an RSS date string to ISO format, falling back to the raw value.

    A date that ends in a zone name of the table (``GMT``, ``UT``, ``CET``) keeps its offset, on every machine (T-390, T-482). One that ends
    in any other zone name stays as it was written, and one line names the zone.
    """
    if not published_raw:
        return ""
    offset_form = zone_name_as_offset(published_raw, logger=logger)
    for fmt in ("%a, %d %b %Y %H:%M:%S %z",):
        try:
            return datetime.strptime(offset_form, fmt).isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()
    except ValueError:
        return published_raw


def keep_missing_feeds(entries: list[dict[str, Any]], missing: dict[str, str]) -> list[dict[str, Any]]:
    """The posts of the run with those of the communities that gave nothing, kept from the previous file (T-519).

    A community that was down, or that answered with no post, took its posts out of the file until it answered again, and
    the run ended well. Each community of ``missing`` now gives the posts it has in the previous ``lemmy_latest.json``, as
    they are there, dates and all, sorted in among the posts of the run: the file goes newest first, as every run. A kept
    post whose link the other community gives again is left out, and is not counted: a cross-post is kept once, as in every
    run. One warning per community names it and says how many were kept, or that the previous file held none of them (T-438):
    never the address of its feed. A previous file that is there and cannot be read whole ends the run with its error before
    anything is written (T-496). The previous file is not read while ``missing`` is empty. The reading and the warnings are
    those of the helper of the family.

    Args:
        entries: The posts that were read.
        missing: The key in ``FEEDS`` of each community that gave nothing in this run, with the words that end its warning.

    Returns:
        ``entries`` with the kept ones, newest first: a post without a readable date sorts last. ``MAX_ITEMS`` caps what the
        run reads, as before, and not what is kept of the previous file.

    Raises:
        ETLError: The previous file is there and cannot be read whole.
    """
    if not missing:
        return entries
    previous_file = os.path.join(get_project_root(), "data", "news", LATEST_FILE)
    links = {entry.get("link") for entry in entries}
    kept = kept_of_missing_feeds(missing, previous_file, by="community", record="entry", records="entries", logger=logger, drop=lambda entry: entry.get("link") in links)
    kept_entries = [entry for its in kept.values() for entry in its]
    if not kept_entries:
        return entries
    # shortcut: the kept posts are not cut by MAX_ITEMS (as in Self-Hosted, T-413), so the file can pass the cap while a community gives
    # nothing. Upgrade if a consumer needs the file to hold MAX_ITEMS at most
    return sorted(entries + kept_entries, key=lambda entry: sortable_date(entry.get("published")), reverse=True)


def save_lemmy_entries(entries: list[dict[str, Any]]) -> None:
    """Persist the Lemmy entries under ``data/news/``."""
    if not entries:
        logger.info("No Lemmy entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, LATEST_FILE)
    snapshot = os.path.join(output_dir, f"lemmy_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} Lemmy entries to {latest}")


def main() -> None:
    """Run the Lemmy communities ETL.

    A community that gave no post keeps its posts of the previous file in the file of the run (T-519).
    """
    logger.info("Starting Lemmy RSS ETL")
    try:
        missing: dict[str, str] = {}  # the communities that gave nothing, and why: their posts of the previous file are kept (T-519)
        entries = fetch_lemmy(missing)
        if not entries:
            raise RuntimeError("Lemmy ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        entries = keep_missing_feeds(entries, missing)  # what was read alone decides whether the run fails: a kept entry never saves it
        save_lemmy_entries(entries)
        logger.info(f"Lemmy ETL complete: {len(entries)} posts.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Lemmy ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
