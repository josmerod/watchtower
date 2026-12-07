"""YouTube videos by theme: yt-dlp over the channels of ``channels.json``, one file per theme.

For every key of ``channels.json`` the ETL reads the channel tabs of its channels with yt-dlp (no credentials), fetches
the details of the videos published in the last ``DEFAULT_DAYS_LOOKBACK`` days, and writes
``data/youtube/<theme>/youtube_videos.json`` (and ``.csv``), newest first. The Videos tab and the search read those files.

How often a theme is fetched (T-138, T-174): the main themes, the keys under ``aa-``, on every run; every other theme
once per UTC day. ``data/youtube/etl_state.json`` holds, per theme, when its last fetch that counts ended. A fetch that
failed (YouTube gave nothing for most of the theme) or that the run's time budget cut short is left out of it and fetched
again in the next cycle, and the theme's file stays as the previous fetch wrote it. A video YouTube will not serve to
everyone (a premiere not yet live, members-only, private) and a channel that is gone are answers, not failures: they come
back on every run. A channel is downloaded once per run, whether it sits under two themes or is listed twice under two
spellings, and filed under each of its themes.

The themes are also fetched a group at a time, one process per group (T-174): ``main(topics, state_file, due_only=True)``
takes a group's themes and dates them in the group's own state file, ``data/youtube/etl_state/<group>/etl_state.json``, so
two groups recording at the same time cannot lose what the other dated. ``theme_groups``, next to ``channels.json``, says
which themes form a group. Several groups run at once because one process spends the run on one core: the time goes to
yt-dlp's parsing of each watch page, not to the network, and its threads share that core. A run without ``topics`` is the
single-process path: every theme, one state file.

A theme in ``theme_groups.SHARDS`` is fetched by two processes (T-327): each takes every second channel of the theme,
writes its part under ``data/youtube/etl_state/parts/<theme>/`` and, once every part exists, composes the theme's own
file from them all, a video two parts hold written once. Until every part exists the previous file stays whole: the
first shard to finish after a deploy writes only its part.

Exit code (T-326): 0 when the run ended and at least one theme it attempted counts for the day, or none was attempted;
1 when a crash ended the run or no theme it attempted counts. A theme that was attempted and does not count is in the
log and left undated in the state, and does not fail the run on its own. The orchestrator counts the second as a
failure; the freshness watcher dates the theme by its state file in either case.

yt-dlp and a JavaScript runtime: the image ships no ``deno`` nor ``node``, and yt-dlp warns «No supported JavaScript
runtime» when YouTube's player asks for one to solve a signature. That solving is for the URLs of the streams, which
this ETL never asks for: it reads the listing of a channel and the details of a video (title, date, views, length,
description, thumbnail). Measured on 2026-12-02 in production, the groups' logs of the last cycle hold no such warning
and every error in them is an answer about the content (members-only, unavailable, a channel that is gone). Accepted in
writing (T-326): the day a missing runtime costs videos, ``fetch_failed`` fails the theme, its previous file stays and
the group exits non-zero.
"""

import concurrent.futures
import json
import os
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pandas as pd
import yt_dlp

# Add project root to Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
# channel_topics holds the rule that separates the themes fetched on every run from the rest (T-138), next to
# channels.json, because the Videos tab reads it too.
from src.etl.goldigging import channel_topics
from src.etl.goldigging.channel_topics import load_channel_topics
from src.exceptions.base import error_frames, error_text
from src.utils.file_system import ensure_directories, get_project_root, replace_file
from src.utils.logging import get_logger

# Set up logging
logger = get_logger("src.etl.goldigging.goldigging_youtube_posts")

BASE_OUTPUT_DIR = "data/youtube"

# Performance optimization constants
MAX_VIDEOS_PER_CHANNEL = 50
DEFAULT_DAYS_LOOKBACK = 42  # 6 weeks
# Hard wall-clock budget for the whole ETL run (seconds). The cron fires every
# 4h regardless of whether the previous run exited; a hung run must self-abort
# or processes pile up and eat the host (incident 2026-10-08: two stacked
# goldigging processes held >20GB RSS and pushed the host to load 573).
RUN_DEADLINE_SECONDS = 45 * 60
_RUN_START = time.monotonic()

# Fetch cadence. The state file sits next to the theme directories the ETL
# writes and dates, per theme, the end of its last complete fetch. Its name is
# one that snapshot retention never prunes (``_PROTECTED_NAMES`` in
# ``src/utils/snapshot_retention.py``) and that neither the Videos tab nor the
# search reads as a channel.
STATE_FILE_NAME = "etl_state.json"
# The folder that holds one such file per group of themes (T-174): ``etl_state/<group>/etl_state.json``.
STATE_FOLDER_NAME = "etl_state"
# The parts of a theme fetched in shards (T-327): ``etl_state/parts/<theme>/<shard>.json``, what the last fetch that
# counts of each shard gave. In the state folder, which no tab and no search reads.
PARTS_FOLDER_NAME = "parts"
# Two shards may compose a theme's file together: each makes this empty directory first, and the one that finds it
# waits. A composer that crashes leaves it behind, so the wait ends and the lock is taken over.
_COMPOSE_LOCK = ".compose.lock"
_COMPOSE_WAIT_SECONDS = 30.0

# What a theme's fetch may miss and still count as fetched for the day. A handle that is gone (404, no videos tab) gives
# no listing on every run, so a share of the channels may be silent. Videos are another matter: YouTube's answer that it
# will not serve one (``UNAVAILABLE_VIDEO_MARKERS``) is read apart from a fetch that failed, and it is the failures that
# are counted here. An outage, a block or throttling, fails most of a theme.
MAX_UNANSWERED_CHANNEL_SHARE = 0.5
MAX_MISSING_VIDEO_SHARE = 0.25

# What yt-dlp reports for a video YouTube will not serve to everyone: members-only, a premiere that is not live yet,
# private, age-restricted (the ETL signs in to nothing, so that video is never for it). The video exists and is not for
# anonymous viewers, today or in two hours. Anything else a detail fetch raises (a bot check, a rate limit, a timeout) is
# a failure, and counted as one.
UNAVAILABLE_VIDEO_MARKERS = ("members-only", "this channel's members", "premieres in", "private video", "this video is private", "sign in to confirm your age")

# A channel listed by its raw id, as channels.json may list one. yt-dlp resolves it like a handle.
RAW_CHANNEL_ID = re.compile(r"UC[\w-]{22}")

MAX_WORKERS_PER_CHANNEL = 2  # Max concurrent video fetches per channel (reduced from 8 to save memory)
CACHE_TTL = 300  # Cache TTL in seconds (5 minutes)
MAX_CACHE_ENTRIES = 200  # Hard cap per cache: evict oldest beyond this (was unbounded -> leak)
CHANNEL_CACHE: dict[str, tuple[dict, float]] = {}  # Cache for channel info
VIDEO_CACHE: dict[str, tuple[dict, float]] = {}  # Cache for video details

# yt-dlp network limits: without these a stalled connection hangs a thread
# forever (observed: process alive for >24h doing nothing, unkillable load).
YDL_NETWORK_OPTS = {
    "socket_timeout": 30,
    "retries": 3,
    "extractor_retries": 1,
    "fragment_retries": 3,
}


def _cache_put(cache: dict, key: str, value) -> None:
    """Insert into a TTL cache with a hard size cap (FIFO eviction of oldest)."""
    if len(cache) >= MAX_CACHE_ENTRIES:
        # Drop expired entries first, then the oldest inserted key.
        now = time.time()
        expired = [k for k, (_, t) in cache.items() if now - t >= CACHE_TTL]
        for k in expired:
            del cache[k]
        while len(cache) >= MAX_CACHE_ENTRIES:
            cache.pop(next(iter(cache)))
    cache[key] = (value, time.time())


def clear_caches() -> None:
    """Free all cached yt-dlp payloads. Called between topics and on deadline."""
    CHANNEL_CACHE.clear()
    VIDEO_CACHE.clear()


# Channel configurations by topic. channels.json is read through the helper
# next to it, which the Videos tab also asks what a theme is.
CHANNEL_TOPICS = load_channel_topics()


def get_cached_channel_info(channel_handle: str, ydl: yt_dlp.YoutubeDL) -> dict | None:
    """Get cached channel info or fetch fresh data with caching."""
    current_time = time.time()

    # Check cache first
    if channel_handle in CHANNEL_CACHE:
        cached_data, cache_time = CHANNEL_CACHE[channel_handle]
        if current_time - cache_time < CACHE_TTL:
            logger.debug(f"Using cached channel info for {channel_handle}")
            return cached_data

    # Fetch fresh data
    channel_urls = [
        f"https://www.youtube.com/@{channel_handle}/videos",
        f"https://www.youtube.com/c/{channel_handle}/videos",
        f"https://www.youtube.com/channel/{channel_handle}/videos",
    ]
    # A raw channel id is resolved by the last form alone: try it first and skip two requests that cannot answer.
    if RAW_CHANNEL_ID.fullmatch(channel_handle):
        channel_urls.reverse()

    for url in channel_urls:
        try:
            channel_info = ydl.extract_info(url, download=False)
            if channel_info:
                # Cache the result (capped, self-evicting)
                _cache_put(CHANNEL_CACHE, channel_handle, channel_info)
                logger.debug(f"Fetched and cached channel info for {channel_handle}")
                return channel_info
        except Exception as e:  # broad by design: yt-dlp extract_info on external site (failure set spans yt-dlp errors)
            # The class of the error alone when its message names an address (T-410): the message of yt-dlp quotes the address it asked
            logger.debug(f"Failed URL {url} for {channel_handle}: {error_text(e)}")
            continue

    logger.warning(f"No channel info found for {channel_handle}")
    return None


def get_cached_video_info(video_id: str, ydl: yt_dlp.YoutubeDL) -> dict | None:
    """Get cached video info or fetch fresh data with caching."""
    current_time = time.time()

    # Check cache first
    if video_id in VIDEO_CACHE:
        cached_data, cache_time = VIDEO_CACHE[video_id]
        if current_time - cache_time < CACHE_TTL:
            logger.debug(f"Using cached video info for {video_id}")
            return cached_data

    # Fetch fresh data
    try:
        video_info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        if video_info:
            # Cache the result (capped, self-evicting)
            _cache_put(VIDEO_CACHE, video_id, video_info)
            logger.debug(f"Fetched and cached video info for {video_id}")
            return video_info
    except yt_dlp.utils.DownloadError:
        # The details are fetched without ``ignoreerrors`` so that the caller reads why YouTube gave nothing (T-138).
        raise
    except Exception as e:  # broad by design: yt-dlp extract_info on external site
        # The class of the error alone when its message names an address (T-410), as in the line of a channel above
        logger.debug(f"Failed to fetch video info for {video_id}: {error_text(e)}")

    return None


def youtube_wont_serve(error: str) -> bool:
    """Whether a detail fetch yt-dlp raised for says that YouTube will not serve the video to everyone.

    Args:
        error: The message of the ``DownloadError``.

    Returns:
        True for a members-only video, a premiere that is not live yet or a private one; False for any other failure,
        which counts against the theme as a fetch that failed.
    """
    lowered = error.lower()
    return any(marker in lowered for marker in UNAVAILABLE_VIDEO_MARKERS)


_SERVED, _UNAVAILABLE, _FAILED = "served", "unavailable", "failed"


def process_video_batch(video_ids: list[str], ydl: yt_dlp.YoutubeDL) -> tuple[list[dict], list[str], list[str], bool]:
    """Process a batch of videos concurrently.

    Args:
        video_ids: The videos whose details are fetched.
        ydl: The client of the detail fetches, built without ``ignoreerrors`` so that a failure raises with its reason.

    Returns:
        The videos whose details were fetched, the ids of the videos whose fetch failed, the ids of the videos YouTube
        will not serve to everyone, and whether the run's deadline ended the batch before every video was done.
    """
    video_data_list = []
    failed_video_ids = []
    unavailable_video_ids = []
    cut = False

    def fetch_video_details(video_id: str) -> tuple[str, dict | None]:
        """Fetch detailed information for a single video: (what became of it, its details when they came)."""
        try:
            video_info = get_cached_video_info(video_id, ydl)
        except yt_dlp.utils.DownloadError as exc:
            return (_UNAVAILABLE if youtube_wont_serve(str(exc)) else _FAILED), None
        if not video_info:
            return _FAILED, None

        # The date of a video is an instant in UTC that names its zone (T-390). Until the change each branch wrote the hour of the clock of
        # the machine behind a "Z": in the container, which runs on Madrid time, a video an hour or two younger than it is. The window of a
        # run is compared with these stamps as text, so it is written in UTC too (``default_window``).
        # Convert timestamp to ISO format
        timestamp = video_info.get("timestamp")
        if timestamp:
            published_at = datetime.fromtimestamp(timestamp, UTC).isoformat()
        else:
            # Fallback to upload_date if timestamp is missing
            upload_date = video_info.get("upload_date")
            if upload_date:
                try:
                    published_at = datetime.strptime(upload_date, "%Y%m%d").isoformat() + "Z"
                except ValueError:
                    published_at = datetime.fromtimestamp(0, UTC).isoformat()
            else:
                published_at = datetime.fromtimestamp(0, UTC).isoformat()

        return _SERVED, {
            "title": video_info.get("title", ""),
            "url": video_info.get("webpage_url", ""),
            "channel": video_info.get("channel", ""),
            "published_at": published_at,
            "description": video_info.get("description", ""),
            "views": video_info.get("view_count", 0),
            "length": video_info.get("duration", 0),
            "thumbnail": video_info.get(
                "thumbnail",
                # Try to get the highest quality thumbnail available
                next(
                    (t["url"] for t in reversed(video_info.get("thumbnails", [])) if "url" in t),
                    "",
                ),
            ),
            "metadata": {
                "api_source": "yt_dlp",
                "processed_at": datetime.now(UTC).isoformat(),
            },
        }

    # Use ThreadPoolExecutor for concurrent video processing
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS_PER_CHANNEL) as executor:
        # Submit all video fetch tasks
        future_to_video_id = {executor.submit(fetch_video_details, video_id): video_id for video_id in video_ids}

        # Collect results as they complete
        for future in concurrent.futures.as_completed(future_to_video_id):
            # Abort the whole run past its wall-clock budget
            if time.monotonic() - _RUN_START > RUN_DEADLINE_SECONDS:
                logger.warning("Run deadline exceeded, cancelling pending video fetches")
                for f in future_to_video_id:
                    f.cancel()
                cut = True
                break
            video_id = future_to_video_id[future]
            try:
                outcome, video_data = future.result()
                if outcome == _SERVED and video_data:
                    video_data_list.append(video_data)
                    logger.debug(f"Processed video: {video_data['title']}")
                elif outcome == _UNAVAILABLE:
                    unavailable_video_ids.append(video_id)
                else:
                    failed_video_ids.append(video_id)
                    logger.debug(f"Failed to process video: {video_id}")
            except Exception as e:  # broad by design: future wraps yt-dlp fetches
                failed_video_ids.append(video_id)
                logger.error(f"Error processing video {video_id}: {e!s}")

    return video_data_list, failed_video_ids, unavailable_video_ids, cut


class ChannelFetch(NamedTuple):
    """What one channel gave to a run.

    Attributes:
        videos: The videos published inside the lookback window, details fetched.
        resolved: Whether YouTube answered with the channel's listing. False means nothing could be read from the channel:
            its videos are missing this run, not absent.
        missing: The ids of the listed videos whose details failed to be fetched.
        unavailable: The ids of the listed videos YouTube will not serve to everyone (members-only, a premiere, private).
        fetched: How many videos gave their details, before the window filter.
        cut: Whether the run's deadline ended the fetch before the channel was done.
        alias_of: The handle this run fetches the channel under, when another entry of ``channels.json`` names the same
            channel (its raw id next to its handle) and claimed it first.
    """

    videos: list[dict]
    resolved: bool = True
    missing: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()
    fetched: int = 0
    cut: bool = False
    alias_of: str | None = None


# The channel id YouTube answered for each entry of this run, and under which entry it is being fetched.
_CLAIMED: dict[str, str] = {}
_CLAIMED_LOCK = threading.Lock()


def claim_channel(entry: str, channel_id) -> str | None:
    """Record that ``entry`` fetches the channel ``channel_id`` names, and say whether another entry already does.

    A channel listed under two spellings, a handle next to its raw channel id, is one channel: the entry that resolved
    first fetches it and the other takes its result.

    Args:
        entry: The handle or raw id as ``channels.json`` lists it.
        channel_id: The channel id the listing answered with.

    Returns:
        The entry that claimed the channel when another did, None when ``entry`` did.
    """
    if not isinstance(channel_id, str) or not channel_id:
        return None
    with _CLAIMED_LOCK:
        owner = _CLAIMED.setdefault(channel_id, entry)
    return None if owner == entry else owner


def default_window() -> str:
    """Where the publish window opens: ``DEFAULT_DAYS_LOOKBACK`` days ago, in UTC like the stamps it is compared with.

    Videos older than this are left out.
    """
    return (datetime.now(UTC) - timedelta(days=DEFAULT_DAYS_LOOKBACK)).isoformat()


def get_channel_videos_by_id(
    channel_handle: str,
    published_after: str | None = None,
) -> ChannelFetch:
    """Fetch videos from a channel using yt-dlp with optimized parallel processing.

    Args:
        channel_handle: The channel's handle or raw id, as ``channels.json`` lists it.
        published_after: Videos older than this ISO date in UTC are left out; ``default_window()`` when None.
    """
    published_after = published_after or default_window()
    try:
        ydl_opts = {
            "extract_flat": True,  # Do not download videos
            "quiet": True,
            "no_warnings": True,
            "ignoreerrors": True,
            "playlist_items": f"1-{MAX_VIDEOS_PER_CHANNEL}",  # Limit number of videos to fetch
            **YDL_NETWORK_OPTS,  # socket_timeout/retries: prevent infinite hangs
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # Get channel info with caching
            channel_info = get_cached_channel_info(channel_handle, ydl)

            if not channel_info:
                logger.error(f"No se pudo encontrar el canal: {channel_handle}")
                return ChannelFetch([], resolved=False)

            # The same channel as an entry that resolved before this one: that entry fetches it for both.
            alias_of = claim_channel(channel_handle, channel_info.get("channel_id") or channel_info.get("id"))
            if alias_of:
                logger.info(f"{channel_handle} es el canal que ya se descarga como {alias_of}: no se repite")
                return ChannelFetch([], alias_of=alias_of)

            # Extract video IDs and filter by date
            video_ids = []
            entries = channel_info.get("entries", [])

            for entry in entries:
                if not entry:
                    continue

                # Convert timestamp to ISO format for comparison: in UTC, on the clock of the window it is compared with
                entry_timestamp = entry.get("timestamp")
                if entry_timestamp:
                    published_at = datetime.fromtimestamp(entry_timestamp, UTC).isoformat()

                    # Skip if video is older than published_after
                    if published_at < published_after:
                        logger.info(f"Reached old content (published {published_at}), stopping fetch for channel")
                        break
                else:
                    # If timestamp is missing, we can't determine age in flat extraction.
                    # Assume it might be new and verify later during detail fetch.
                    logger.debug(f"Timestamp missing for {entry.get('id')}, queuing for detail verification")

                video_ids.append(entry["id"])

            if not video_ids:
                logger.info(f"No recent videos found for {channel_handle}")
                return ChannelFetch([])

            logger.info(f"Processing {len(video_ids)} videos from {channel_handle}")

            # Process videos in parallel batches. The details are asked for without ``ignoreerrors``: a failure raises,
            # and whether YouTube will not serve the video or the fetch failed is read from the reason.
            with yt_dlp.YoutubeDL({**ydl_opts, "ignoreerrors": False}) as details:
                video_data_list, missing, unavailable, cut = process_video_batch(video_ids, details)

            # Filter out videos that are too old (double-check after fetching details)
            filtered_videos = []
            for video_data in video_data_list:
                if video_data and video_data["published_at"] >= published_after:
                    filtered_videos.append(video_data)

            logger.info(f"Successfully processed {len(filtered_videos)} recent videos from {channel_handle}")
            return ChannelFetch(filtered_videos, missing=tuple(missing), unavailable=tuple(unavailable), fetched=len(video_data_list), cut=cut)

    except Exception as e:  # broad by design: whole channel processing incl. yt-dlp fetches
        # The channel by its handle and the type of the error: the message of an error of yt-dlp quotes the channel's address (T-410)
        logger.error(f"Error al obtener videos para {channel_handle}: {error_text(e)}")
        # Nothing is known of the channel: the theme it belongs to must not count it as fetched.
        return ChannelFetch([], resolved=False)


# What each channel gave to this run, by handle. A handle listed under more
# than one theme is downloaded once and its videos filed under each of them.
_FETCHED: dict[str, ChannelFetch] = {}


def fetch_channels(channel_handles: list[str], published_after: str | None = None) -> list[ChannelFetch]:
    """Fetch every channel of a theme, each once per run, three at a time.

    A handle that another theme of this run already fetched is not downloaded again: its result is filed under this
    theme too. A handle listed twice in one theme is read as one channel.

    Args:
        channel_handles: The handles as ``channels.json`` lists them for the theme.
        published_after: Videos older than this ISO date are left out; ``default_window()`` when None.

    Returns:
        One result per distinct handle, in the order of the theme. A channel the deadline kept from being fetched has
        an empty result marked ``cut``. A channel that another entry of this run already fetches (its raw id next to its
        handle) holds that entry's result, marked with the entry in ``alias_of``.
    """
    handles = list(dict.fromkeys(channel_handles))
    pending = [handle for handle in handles if handle not in _FETCHED]

    if pending:
        # One window for the whole theme, whatever the clock does while the channels are fetched
        window = published_after or default_window()
        # Reduce memory usage by limiting max_workers to 3
        max_workers = min(3, os.cpu_count() or 1)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            # Create a future for each channel processing task
            future_to_channel = {executor.submit(get_channel_videos_by_id, handle, window): handle for handle in pending}

            for future in concurrent.futures.as_completed(future_to_channel):
                # Stop launching new channel work past the deadline
                if time.monotonic() - _RUN_START > RUN_DEADLINE_SECONDS:
                    logger.warning("Run deadline exceeded, cancelling pending channel fetches")
                    for f in future_to_channel:
                        f.cancel()
                    break
                handle = future_to_channel[future]
                try:
                    _FETCHED[handle] = future.result()
                except Exception as e:  # broad by design: future wraps channel processing incl. yt-dlp
                    logger.error(f"Error processing channel {handle}: {e!s}")
                    _FETCHED[handle] = ChannelFetch([], resolved=False)
                    continue  # Continue with other channels even if one fails

    results = []
    for handle in handles:
        result = _FETCHED.get(handle)
        if result is None:
            # Its turn never came: the deadline cancelled it before it started.
            result = ChannelFetch([], cut=True)
            _FETCHED[handle] = result
        elif result.alias_of:
            # The same channel under another spelling: what this run fetched for it, and nothing less. The theme files
            # the channel once under the entry that fetched it, and knows this entry for an alias.
            owner = _FETCHED.get(result.alias_of)
            result = owner._replace(alias_of=result.alias_of) if owner is not None else ChannelFetch([], cut=True, alias_of=result.alias_of)
            _FETCHED[handle] = result
        elif result.videos:
            logger.info(f"Processed successfully {len(result.videos)} videos from {handle}")
        results.append(result)
    return results


def fetch_failed(channels: int, unanswered: int, fetched: int, missing: int) -> bool:
    """Whether a theme's fetch failed too much to count for the day.

    A handle that no longer exists gives no listing on every run, so a share of the channels may be silent. What says
    the fetch failed is an outage: more than ``MAX_UNANSWERED_CHANNEL_SHARE`` of the channels without a listing, or more
    than ``MAX_MISSING_VIDEO_SHARE`` of the listed videos whose details failed to come. Videos YouTube will not serve to
    everyone are not among them (``ChannelFetch.unavailable``).

    Args:
        channels: How many channels the theme lists.
        unanswered: How many of them gave no listing.
        fetched: How many videos gave their details.
        missing: How many listed videos gave none because the fetch failed.

    Returns:
        True when the fetch does not count and the theme is to be fetched again next cycle.
    """
    return unanswered > channels * MAX_UNANSWERED_CHANNEL_SHARE or missing > (fetched + missing) * MAX_MISSING_VIDEO_SHARE


def channels_of_shard(channels: list[str], index: int, count: int) -> list[str]:
    """The channels a shard of a theme fetches: every ``count``-th one from ``index``, in the order of the theme.

    Dealt by place in the list, so that the same channel goes to the same shard on every run whatever the others do.
    """
    return channels[index::count]


def part_path(topic: str, shard: int) -> Path:
    """The file of one shard of a theme: ``<project root>/data/youtube/etl_state/parts/<topic>/<shard>.json``."""
    return Path(get_project_root()) / BASE_OUTPUT_DIR / STATE_FOLDER_NAME / PARTS_FOLDER_NAME / topic / f"{shard}.json"


def write_theme_files(output_dir: str, videos: list[dict]) -> list[dict]:
    """Write a theme's JSON file and its CSV, newest first, each through a temporary file: no reader sees half of either.

    Returns:
        The videos in the order they were written.
    """
    ordered = sorted(videos, key=lambda video: video["published_at"], reverse=True)
    os.makedirs(output_dir, exist_ok=True)  # the composer writes here without going through ``process_topic``, which makes the folder
    json_file = os.path.join(output_dir, "youtube_videos.json")
    with open(json_file + ".tmp", "w") as f:
        json.dump(ordered, f, indent=2)
    replace_file(json_file + ".tmp", json_file)
    logger.debug(f"Datos JSON guardados en {json_file}")

    # Also save as CSV for easier viewing (drop description to avoid CSV formatting issues)
    csv_file = os.path.join(output_dir, "youtube_videos.csv")
    pd.DataFrame(ordered).drop(columns=["description"], errors="ignore").to_csv(csv_file + ".tmp", index=False)
    replace_file(csv_file + ".tmp", csv_file)
    logger.debug(f"Datos CSV guardados en {csv_file}")
    return ordered


def compose_theme(topic: str, count: int) -> bool:
    """Write the theme's files from the ``count`` parts of its shards, when every part exists.

    Two shards finish close together, and each composes as soon as its own part is written: the first one composes with
    the other's part of the previous fetch, the last one with both fresh. Under a lock, so that the file ends as the
    last composer wrote it and not as the one that ended writing last. Until every part exists the previous file stays
    whole: after a deploy the first shard to finish finds no other part and writes nothing.

    Args:
        topic: The theme.
        count: How many shards the theme is dealt in.

    Returns:
        Whether the theme's files were written.
    """
    parts = [part_path(topic, shard) for shard in range(count)]
    if not all(path.exists() for path in parts):
        logger.info(f"Tema {topic}: todavía no está la parte de todos sus fragmentos; el fichero sigue como lo dejó la descarga anterior")
        return False
    lock = parts[0].parent / _COMPOSE_LOCK
    deadline = time.monotonic() + _COMPOSE_WAIT_SECONDS
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                logger.warning(f"Tema {topic}: el bloqueo de la composición llevaba más de {_COMPOSE_WAIT_SECONDS:.0f} s; se toma por abandonado")
                lock.rmdir()
                deadline = time.monotonic() + _COMPOSE_WAIT_SECONDS
                continue
            time.sleep(0.2)
    try:
        videos: list[dict] = []
        urls: set[str] = set()
        for path in parts:
            # A channel the theme lists under two spellings may be dealt to two shards, and both then hold its videos:
            # kept once, as one process files the channel once. A record without a URL is kept as it comes.
            for video in json.loads(path.read_text(encoding="utf-8")):
                if video["url"] and video["url"] in urls:
                    continue
                urls.add(video["url"])
                videos.append(video)
        written = write_theme_files(os.path.join(get_project_root(), BASE_OUTPUT_DIR, topic), videos)
    finally:
        if lock.exists():  # ``Path.rmdir`` takes no ``missing_ok`` before Python 3.13, and production runs 3.11
            lock.rmdir()
    logger.info(f"Compuestos {len(written)} videos del tema {topic} desde sus {count} fragmentos en {topic}/youtube_videos.json")
    return True


def process_topic(topic: str, channels: list[str], published_after: str | None = None, shard: tuple[int, int] | None = None) -> bool:
    """Process a specific topic and save its results to separate files.

    Args:
        topic: The theme.
        channels: The theme's channels as ``channels.json`` lists them, whole, or those of its shard.
        published_after: Videos older than this ISO date are left out; the window of the run when None.
        shard: ``(index, how many)`` when this run fetches one shard of the theme (``theme_groups.SHARDS``): the part is
            written when the fetch counts, empty or not, and the theme's files are composed from every part that exists.

    Returns:
        Whether the fetch counts for the day (``fetch_failed`` says when it does not). A theme whose fetch failed, or that
        the run's deadline cut short, writes nothing: the file of the previous fetch stays on disk whole until the theme is
        fetched again, and a half-fetched file never replaces it. A channel that is gone, or a video YouTube will not
        serve, leaves the file as complete as this run could make it, as it always did.
    """
    logger.info(f"Procesando tema: {topic}")
    started = time.monotonic()

    # Create topic-specific output directory
    project_root = get_project_root()
    output_dir = os.path.join(project_root, BASE_OUTPUT_DIR, topic)
    ensure_directories([os.path.join(BASE_OUTPUT_DIR, topic)])

    # Process channels for this topic
    handles = list(dict.fromkeys(channels))
    results = fetch_channels(channels, published_after)
    # One entry per channel the theme names: a channel listed twice, by its handle and by its raw id, is counted and
    # filed once, under the entry this run fetched it.
    filed: dict[str, ChannelFetch] = {}
    for handle, result in zip(handles, results, strict=True):
        filed.setdefault(result.alias_of or handle, result)
    entries = list(filed.items())

    if any(result.cut for _, result in entries):
        logger.warning(f"El presupuesto de tiempo cortó el tema {topic}: se conserva el fichero de la descarga anterior y el tema se repite en el próximo ciclo")
        return False

    unanswered = [handle for handle, result in entries if not result.resolved]
    missing = {handle: result.missing for handle, result in entries if result.missing}
    unavailable = {handle: result.unavailable for handle, result in entries if result.unavailable}
    missing_count = sum(len(ids) for ids in missing.values())
    unavailable_count = sum(len(ids) for ids in unavailable.values())
    fetched = sum(result.fetched for _, result in entries)
    if unanswered:
        logger.warning(f"Tema {topic}: sin respuesta de {len(unanswered)} canal(es) {unanswered}")
    if unavailable_count:
        logger.info(f"Tema {topic}: {unavailable_count} vídeo(s) que YouTube no sirve a todos (solo miembros, estreno, privado o con restricción de edad): {unavailable}")
    if missing_count:
        logger.warning(f"Tema {topic}: sin detalles de {missing_count} vídeo(s) {missing}")

    if fetch_failed(len(entries), len(unanswered), fetched, missing_count):
        logger.warning(
            f"Tema {topic}: YouTube no respondió por la mayor parte del tema (canales sin respuesta {len(unanswered)} de {len(entries)}; vídeos sin detalles {missing_count} de {fetched + missing_count}), no cuenta como descargado y se conserva el fichero anterior"
        )
        return False

    processed_videos = [video for _, result in entries for video in result.videos]

    if shard is not None:
        index, count = shard
        path = part_path(topic, index)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_name(path.name + ".tmp"), "w") as f:
            json.dump(processed_videos, f, indent=2)
        # The other shard may be composing just now, reading the previous part: on Windows the rename waits for that reader.
        replace_file(path.with_name(path.name + ".tmp"), path)
        logger.info(f"Guardada la parte {index + 1} de {count} del tema {topic}: {len(processed_videos)} videos ({time.monotonic() - started:.0f} s)")
        compose_theme(topic, count)
        return True

    if not processed_videos:
        logger.warning(f"No se recuperaron videos para el tema {topic}, el proceso ETL no puede continuar")
        return True

    # Order by published_at descending (newest first)
    processed_videos = write_theme_files(output_dir, processed_videos)

    json_file = os.path.join(output_dir, "youtube_videos.json")
    csv_file = os.path.join(output_dir, "youtube_videos.csv")
    logger.info(f"Guardados {len(processed_videos)} videos del tema {topic} en {json_file} y {csv_file} ({time.monotonic() - started:.0f} s)")
    return True


# --- Which themes a run fetches ---
#
# The state is {"themes": {"<theme>": "<ISO 8601, UTC>"}}: when the last complete fetch of each theme ended. Everything
# below takes the clock and the file as arguments, so it runs in a test without a network or a real ``data/``.


def fetch_state_path(state_file: str = STATE_FILE_NAME) -> Path:
    """The state file under ``data/youtube/``: the single-process one by default, a group's own otherwise.

    Args:
        state_file: The file's path relative to ``data/youtube/``.

    Returns:
        ``<project root>/data/youtube/<state_file>``: the state lives with the output it dates.
    """
    return Path(get_project_root()) / BASE_OUTPUT_DIR / state_file


def group_state_file(group: str) -> str:
    """The state file of a group of themes (T-174), relative to ``data/youtube/``: ``etl_state/<group>/etl_state.json``.

    Named like the single-process file, so snapshot retention protects it by name wherever it sits. In a folder of its own,
    so that no two groups write one file, and in a folder nothing else reads: no theme directory for the Videos tab, no
    video file for the search.

    Args:
        group: The group's name, as ``theme_groups.GROUPS`` keys it.

    Returns:
        What to give ``main`` as ``state_file``.
    """
    return f"{STATE_FOLDER_NAME}/{group}/{STATE_FILE_NAME}"


def read_fetch_state(path: Path) -> dict[str, str]:
    """The themes the state file dates, and when each was last fetched completely.

    A file that is missing, cannot be read or is not shaped as expected dates nothing, so every theme is due: that is
    the first run after a deploy, and the safe reading of a damaged file (one more fetch, never one fewer).

    Args:
        path: The state file.

    Returns:
        Theme key -> the stamp it holds, for every theme with a stamp. Empty when there is none.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning(f"No se pudo leer el estado de descargas {path} ({exc!s}): se descargan todos los temas")
        return {}
    themes = raw.get("themes") if isinstance(raw, dict) else None
    if not isinstance(themes, dict):
        return {}
    return {str(theme): when for theme, when in themes.items() if isinstance(when, str)}


def write_fetch_state(path: Path, state: dict[str, str]) -> None:
    """Write the state file whole, themes in key order.

    The text goes to a temporary file next to it that then replaces it, so a run that dies mid-write leaves the previous
    state in place rather than half a file.

    Raises:
        OSError: The file or its directory cannot be written.
    """
    payload = json.dumps({"themes": dict(sorted(state.items()))}, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(payload, encoding="utf-8")
    replace_file(temporary, path)


def _utc_moment(stamp: str | None) -> datetime | None:
    """The moment an ISO 8601 stamp names, in UTC; one without a zone is read as UTC. None when it cannot be read."""
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    try:
        moment = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _as_utc(now: datetime) -> datetime:
    """A clock reading in UTC; a naive one is taken as UTC, the clock the state is kept on."""
    return (now if now.tzinfo is not None else now.replace(tzinfo=UTC)).astimezone(UTC)


def theme_is_due(theme: str, state: dict[str, str], now: datetime) -> bool:
    """Whether a run that starts at ``now`` fetches ``theme``.

    A main theme (a key under ``aa-``) on every run. Any other theme once per UTC day: it is due when the state does
    not date it, does not date it to a readable moment, or dates it to an earlier UTC day than ``now``'s.

    Args:
        theme: A key of ``channels.json``.
        state: What ``read_fetch_state`` returned.
        now: The start of the run. Naive means UTC.

    Returns:
        True when the theme is to be fetched, False when it may be skipped.
    """
    if channel_topics.is_main_theme(theme):
        return True
    last = _utc_moment(state.get(theme))
    return last is None or last.date() < _as_utc(now).date()


def record_fetch(state: dict[str, str], theme: str, now: datetime) -> dict[str, str]:
    """A copy of ``state`` with ``theme`` dated at ``now``: the state of a run is rebuilt, never edited in place."""
    return {**state, theme: _as_utc(now).isoformat(timespec="seconds")}


def run_order(themes: list[str], state: dict[str, str]) -> list[str]:
    """The themes of a run in the order it takes them: the main themes as the file lists them, then the rest, longest-waiting first.

    The budget is a ceiling and the main themes are what the Videos tab opens on, so they go first. Among the others, the
    one whose last fetch is oldest goes first: a run the budget cuts short then leaves the most recently fetched themes for
    the next one, instead of always the same last ones.

    Args:
        themes: The themes the run may fetch.
        state: What ``read_fetch_state`` returned.

    Returns:
        ``themes`` in the order to fetch them.
    """
    never = datetime.min.replace(tzinfo=UTC)
    waiting = sorted((theme for theme in themes if not channel_topics.is_main_theme(theme)), key=lambda theme: _utc_moment(state.get(theme)) or never)
    return [theme for theme in themes if channel_topics.is_main_theme(theme)] + waiting


def main(topics: list[str] | None = None, state_file: str = STATE_FILE_NAME, *, due_only: bool = False, shards: dict[str, tuple[int, int]] | None = None) -> int:
    """Main function to fetch and process YouTube channel videos by topic.

    Without ``topics`` every theme of ``channels.json`` is considered and each decides by its last complete fetch: the
    main themes are fetched, a theme fetched earlier the same UTC day is skipped and keeps the file it has. Themes
    named in ``topics`` are fetched whatever the state says, in the order given: naming one is asking for it. With
    ``due_only`` the named themes decide by their last fetch instead, as in a run without ``topics``: that is a group's
    run, over the group's own ``state_file`` (T-174).

    Args:
        topics: The themes this run may fetch; every theme of ``channels.json`` when None or empty.
        state_file: The state file that dates the themes of this run, relative to ``data/youtube/``.
        due_only: Fetch each named theme only when it is due by its last complete fetch.
        shards: The themes of ``topics`` this run fetches as one of their shards, ``{theme: (index, how many)}`` as
            ``theme_groups.shard_requests`` gives it (T-327); a theme absent from it is fetched whole.

    Returns:
        0 when the run ended and at least one theme it attempted counts for the day, or none was attempted; 1 when a
        crash ended the run or no theme it attempted counts (T-326): the orchestrator counts the script as failed.
    """
    logger.info("Iniciando proceso ETL de canales de YouTube")
    started = time.monotonic()

    try:
        # Each run starts with no channel fetched or claimed: what a previous call left in this process belongs to that run.
        _FETCHED.clear()
        _CLAIMED.clear()
        # Ensure base output directory exists
        ensure_directories([BASE_OUTPUT_DIR])

        # Define date range for videos: in UTC, like the stamps (``default_window``)
        published_after = (datetime.now(UTC) - timedelta(days=DEFAULT_DAYS_LOOKBACK)).isoformat()

        # A theme named by name is asked for, unless the run only wants what is due (a group's run); no name means every theme
        force = bool(topics) and not due_only
        requested = list(dict.fromkeys(topics or [])) if topics else list(CHANNEL_TOPICS)

        state_path = fetch_state_path(state_file)
        # A theme the file no longer lists is dropped from the state as soon as the file is written again.
        state = {theme: when for theme, when in read_fetch_state(state_path).items() if theme in CHANNEL_TOPICS}
        order = requested if force else run_order(requested, state)
        fetched, complete_count, skipped = 0, 0, 0

        # Process each theme in turn
        for topic in order:
            if topic not in CHANNEL_TOPICS:
                logger.warning(f"Tema no reconocido: {topic}")
                continue
            if not force and not theme_is_due(topic, state, datetime.now(UTC)):
                skipped += 1
                logger.info(f"Tema {topic}: descargado por última vez el {state[topic]} UTC, al día, se omite")
                continue
            if time.monotonic() - _RUN_START > RUN_DEADLINE_SECONDS:
                logger.warning("Run deadline exceeded before topic %s, aborting", topic)
                break

            shard = (shards or {}).get(topic)
            theme_channels = CHANNEL_TOPICS[topic]["channels"]
            if shard is None:  # a whole theme: the call as it always was
                complete = process_topic(topic, theme_channels, published_after)
            else:
                complete = process_topic(topic, channels_of_shard(theme_channels, *shard), published_after, shard=shard)
            fetched += 1
            # Caches are per-run only; free memory between topics.
            clear_caches()
            if not complete:
                logger.warning(f"Tema {topic}: la descarga no está completa, no se anota y el tema se repite en el próximo ciclo")
                continue
            state = record_fetch(state, topic, datetime.now(UTC))
            complete_count += 1
            # Written after each theme, not at the end: a theme fetched is a theme kept for the day even if the
            # budget or a crash ends the run before the next one.
            try:
                write_fetch_state(state_path, state)
            except OSError as exc:
                logger.error(f"No se pudo escribir el estado de descargas {state_path} ({exc!s}): el próximo ciclo repetirá los temas que no consten")

        logger.info(f"Temas descargados: {fetched} ({complete_count} completos, {fetched - complete_count} incompletos); omitidos por estar al día: {skipped}; {time.monotonic() - started:.0f} s")
        if fetched and not complete_count:
            logger.error(f"Ninguno de los {fetched} tema(s) que se intentaron cuenta como descargado: la ejecución sale con 1")
            return 1
        return 0

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The run ends here without raising the error again: its frames stay, where its traceback used to be printed (T-410)
        logger.error(f"Error en el proceso ETL de YouTube: {error_text(e)}\n{error_frames(e)}")
        return 1


if __name__ == "__main__":
    logger.info("Script ETL de YouTube iniciado")

    # Parse command line arguments for topics if provided
    import argparse

    parser = argparse.ArgumentParser(description="Process YouTube channel videos by topic")
    parser.add_argument("--topics", nargs="+", help="Themes to fetch in this run whatever the state says (default: every theme, and each decides by its last complete fetch)")
    args = parser.parse_args()

    code = main(args.topics)
    logger.info("Script ETL de YouTube completado" if code == 0 else "Script ETL de YouTube terminado con fallos")
    raise SystemExit(code)
