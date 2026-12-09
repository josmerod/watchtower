"""YouTube Shorts Metadata ETL

This module fetches metadata for YouTube Shorts from specified channels.
It replaces the previous OCR-heavy implementation with a lightweight version that
only fetches titles, thumbnails, and metadata, as the dashboard does not use OCR data.

Usage:
    python src/etl/youtube_shorts_ocr_etl.py [--limit N]

Output:
    - JSON file: data/youtube/{channel_name}/youtube_videos.json

The channel's shorts tab is listed flat, in one read: each short comes with its id, its title and its
address, and without its upload date. yt-dlp applies a date window only to an entry that states that date,
so no window can be honoured on this read and the module asks for none: a run lists the newest ``limit``
shorts, whatever their age. (Until 2026-12-05 the module took a ``--days`` option and passed it to yt-dlp
under a name the library reads on its command line alone: it was never applied.)

A run that reads nothing (yt-dlp answered nothing, raised before the first short, or listed entries of which
none is a video) fails and keeps the previous file. Its error line says which, by the class of the exception
and never by its message: yt-dlp's quote the address of the channel.

The file of the run before keeps the shorts the tab no longer lists. One that is there and cannot be read
whole ends the run before the channel is asked, and nothing is written over it (T-496): until 2026-12-09 it
was replaced by what the run read, and every older short was lost.
"""

import argparse
import os
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import yt_dlp

from src.etl.previous_file import read_previous
from src.utils.datetime_utils import utc_now, utc_stamp
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.youtube_shorts_ocr_etl")

# Configuration
# Default target channel (can be overridden or expanded in variables)
TARGET_CHANNEL_URL = "https://youtube.com/@setupsaitony/shorts"

MAX_SHORTS_TO_PROCESS = 50
NOTHING_READ = "the channel's shorts could not be read; nothing was saved and the previous file is kept"


def get_channel_name(channel_url: str) -> str:
    """Extract suitable directory name from channel URL."""
    try:
        parsed = urlparse(channel_url)
        path_parts = parsed.path.strip("/").split("/")

        # Handle @username format
        for part in path_parts:
            if part.startswith("@"):
                return part[1:]

        # Handle /channel/ID format
        if "channel" in path_parts:
            idx = path_parts.index("channel")
            if idx + 1 < len(path_parts):
                return path_parts[idx + 1]

        # Handle /c/name format
        if "c" in path_parts:
            idx = path_parts.index("c")
            if idx + 1 < len(path_parts):
                return path_parts[idx + 1]

        return "unknown_channel"
    except Exception:  # broad by design: a malformed address names no channel
        return "unknown_channel"


def extractor_options(limit: int) -> dict[str, Any]:
    """What yt-dlp is asked for: the channel's tab listed flat, and its first ``limit`` entries.

    No date window is among the options: the module docstring says why.
    """
    return {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": True,  # Don't download, just list
        "playlistend": limit,
    }


def get_video_metadata(channel_url: str, limit: int) -> list[dict[str, Any]] | None:
    """Read the first ``limit`` shorts of the channel's shorts tab, flat: an id, a title and an address each.

    Args:
        channel_url: The address of the channel's shorts tab.
        limit: How many shorts to list at most.

    Returns:
        The shorts that were read; ``[]`` for a tab that holds none (an answer); ``None`` when nothing could
        be read: yt-dlp answered nothing, raised before the first short was read, or listed entries of which
        none is a video. The caller fails the run on ``None`` and keeps the previous file.

    Raises:
        Nothing of yt-dlp's: an exception raised while the tab is read is logged by its class and ends the
        read; the shorts read before it are kept.
    """
    logger.info(f"Fetching video metadata from {channel_url}...")

    videos: list[dict[str, Any]] = []
    listed = 0  # what the tab listed, read or not

    try:
        with yt_dlp.YoutubeDL(extractor_options(limit)) as ydl:
            result = ydl.extract_info(channel_url, download=False)

            if not result:
                logger.warning("No result from yt-dlp")
                return None

            if "entries" in result:
                # A tab that holds no short comes with no entries to go through; the tab itself is not one
                entries = result["entries"] if result["entries"] is not None else []
            else:
                entries = [result] if "id" in result else []  # the address was that of one video

            for entry in entries:
                listed += 1
                if not isinstance(entry, dict) or not entry.get("id"):
                    continue  # no video: what yt-dlp lists for an entry it could not read under ignoreerrors

                video_id = entry["id"]
                title = entry.get("title", "No Title")
                url = entry.get("url") or f"https://www.youtube.com/watch?v={video_id}"

                # Check for shorts URL pattern if not explicit
                if "shorts" in channel_url and "/shorts/" not in url:
                    url = f"https://www.youtube.com/shorts/{video_id}"

                # Calculate published date
                upload_date = entry.get("upload_date")
                published_at = ""
                if upload_date:
                    try:
                        dt = datetime.strptime(upload_date, "%Y%m%d")
                        published_at = dt.isoformat()
                    except ValueError:
                        pass

                video_data = {
                    "id": video_id,
                    "title": title,
                    "url": url,
                    "thumbnail": entry.get("thumbnail"),
                    "published_at": published_at,
                    "description": entry.get("description", ""),
                    "views": entry.get("view_count", 0),
                    "length": entry.get("duration", 0),
                    "channel": result.get("uploader", get_channel_name(channel_url)),
                    "fetched_at": utc_stamp(utc_now()),
                }

                videos.append(video_data)

        logger.info(f"Found {listed} entries and {len(videos)} short(s)")

    except Exception as e:  # broad by design: yt-dlp answers a failed read with exceptions of its own
        # The class says what happened; the message is not repeated: it quotes the address that was being read
        logger.error(f"Error fetching metadata: {type(e).__name__}")
        if not videos:
            return None

    if listed and not videos:
        logger.error(f"The shorts tab listed {listed} entries and none could be read")
        return None
    return videos


def previous_videos(output_file: str) -> list[dict[str, Any]]:
    """The shorts of the file of the run before, among them the ones the tab no longer lists; empty before the first run.

    Raises:
        ETLError: The file is there and cannot be read whole: the run ends here, before the channel is asked, and the
            file is left as it is.
    """
    previous = read_previous(output_file, what="list of shorts", shape=list, each=dict, logger=logger)
    return [] if previous is None else previous


def main(args: argparse.Namespace) -> None:
    """Read the channel's shorts once; the exit code tells the scheduler whether the file is fresh.

    Raises:
        RuntimeError: The channel's shorts could not be read; the previous file is kept.
        ETLError: The previous file is there and cannot be read whole; the channel is not asked.
    """
    logger.info("Starting YouTube Shorts Metadata ETL")

    project_root = get_project_root()
    base_output_dir = os.path.join(project_root, "data", "youtube")

    # Extract channel name for directory
    channel_name = get_channel_name(TARGET_CHANNEL_URL)
    output_dir = os.path.join(base_output_dir, channel_name)
    output_file = os.path.join(output_dir, "youtube_videos.json")

    # The file of the run before is read before the channel is asked: one that cannot be read whole ends the run here
    existing_videos = previous_videos(output_file)

    # Fetch videos
    videos = get_video_metadata(TARGET_CHANNEL_URL, args.limit)

    if videos is None:
        # A failed read leaves its line in the common log, not in the traceback alone; nothing is written
        logger.error(f"YouTube Shorts Metadata ETL failed: {NOTHING_READ}")
        raise RuntimeError(f"YouTube Shorts Metadata ETL read nothing: {NOTHING_READ}")

    if not videos:
        # A tab that holds no short is an answer: there is nothing to record and no folder to make
        logger.warning("No videos found.")
        return

    # Made only once there is something to save
    ensure_directories([output_dir])

    # The shorts the tab no longer lists are kept from the file of the run before; the rest are merged by id
    video_map = {v["id"]: v for v in existing_videos}

    # Update/Add new videos
    for v in videos:
        video_map[v["id"]] = v

    # Convert back to list and sort
    final_list = list(video_map.values())
    final_list.sort(key=lambda x: x.get("published_at", ""), reverse=True)

    # Save
    write_json_whole(output_file, final_list)

    logger.info(f"Saved {len(final_list)} videos to {output_file}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """The command line of the script: ``--limit`` alone.

    ``--days`` was removed on 2026-12-05: it was never applied, and this read cannot apply a window.
    """
    parser = argparse.ArgumentParser(description="YouTube Shorts Metadata ETL")
    parser.add_argument("--limit", type=int, default=MAX_SHORTS_TO_PROCESS, help="Max videos to fetch")
    return parser.parse_args(argv)


if __name__ == "__main__":
    main(parse_args())
