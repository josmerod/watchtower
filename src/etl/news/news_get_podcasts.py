import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT

# Add the project root to the path to ensure imports work correctly
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.text import html_to_text

logger = get_logger("PodcastsETL")

# Define podcast RSS feeds: mapping a name to its URL
PODCAST_FEEDS: dict[str, str] = {
    "Syntax": "https://feed.syntax.fm/",
    "SoftwareEngineeringDaily": "https://softwareengineeringdaily.com/feed/podcast/",
    "Changelog": "https://changelog.fm/rss",
    "TalkPython": "https://talkpython.fm/subscribe/rss",
    "RealPython": "https://realpython.com/podcasts/rpp/feed",
    "PythonBites": "https://pythonbytes.fm/subscribe/rss",
    "AWSPodcast": "https://d3gih7jbfe3jlq.cloudfront.net/aws-podcast.rss",
    "TheCloudPod": "https://feeds.castos.com/kqk1",
    "TheLastWeekInAWS": "https://www.lastweekinaws.com/feed/",
    "TheNewStack": "https://feeds.simplecast.com/IgzWks06?utm_source=the+new+stack&utm_medium=referral&utm_content=inline-mention&utm_campaign=tns+platform",
    "ThePragmaticEngineer": "https://api.substack.com/feed/podcast/458709.rss",
    "ThisWeekInAI": "https://feeds.megaphone.fm/MLN2155636147",
    "PracticalAI": "https://feeds.transistor.fm/practical-ai-machine-learning-data-science-llm",
    "MLOpsCommunity": "https://anchor.fm/s/174cb1b8/podcast/rss",
    "IHaveADHD": "https://ihaveadhd.com/feed/",
    "ADHDExperts": "https://feeds.libsyn.com/44408/rss",
    "LexFridman": "https://lexfridman.com/feed/podcast/",
}
OUTPUT_DIR = os.path.join("data", "podcasts")
LATEST_FILE = "podcasts_latest.json"


def get_podcast_episodes(max_retries: int = 3, retry_delay: int = 5, missing: list[str] | None = None) -> list[dict[str, Any]]:
    """Fetches latest podcast episodes from defined RSS feeds.

    Args:
        max_retries: Maximum number of retry attempts on connection failure.
        retry_delay: Delay in seconds between retry attempts.
        missing: A list the caller owns. The name of each feed that gave no episode in this run, because its request failed
            on every attempt or because it answered with nothing every time, is appended to it, for ``keep_missing_feeds``
            (T-413). Nothing is appended when it is None.

    Returns:
        List of podcast episode dictionaries.
    """
    episodes: list[dict[str, Any]] = []
    for source, rss_url in PODCAST_FEEDS.items():
        logger.info(f"Processing podcast feed {source}: {rss_url}")
        read = len(episodes)
        for attempt in range(max_retries):
            try:
                # Fetch feed via requests with timeout and headers to avoid 403s
                headers = {"User-Agent": WATCHTOWER_USER_AGENT}
                response = requests.get(rss_url, headers=headers, timeout=15)
                response.raise_for_status()
                feed = feedparser.parse(response.content)
                # Validate HTTP status if provided by feedparser
                if hasattr(feed, "status") and feed.status != 200:
                    raise Exception(f"Failed to fetch feed, HTTP status {feed.status}")
                if not feed.entries:
                    # Both lines name the feed by its name, as the lines of a failed request do: never by its address (T-418)
                    logger.warning(f"No entries found in podcast feed {source}, attempt {attempt + 1}/{max_retries}")
                    if attempt < max_retries - 1:
                        logger.info(f"Retrying {rss_url} after {retry_delay}s...")
                        time.sleep(retry_delay)
                        continue
                    else:
                        logger.error(f"Giving up on {source} after {max_retries} attempts with no entries")
                        break
                for entry in feed.entries:
                    episode = {
                        "title": getattr(entry, "title", ""),
                        "url": getattr(entry, "link", ""),
                        "published_at": getattr(entry, "published", ""),
                        "source": source,
                        "episode_id": getattr(entry, "id", "") or getattr(entry, "link", ""),
                        "feed_source": rss_url,
                    }
                    episodes.append(episode)
                break
            except Exception as e:  # broad by design: retry loop deliberately raises bare Exception on HTTP status
                # The type of the error alone: its message may quote an address (T-397). The feed is named, never by its address
                logger.warning(f"Attempt {attempt + 1}/{max_retries} failed for {source}: {type(e).__name__}")
                if attempt < max_retries - 1:
                    time.sleep(retry_delay)
                else:
                    logger.error(f"Error fetching podcast feed {source} after {max_retries} attempts: {type(e).__name__}")
        if len(episodes) == read and missing is not None:
            missing.append(source)  # the feed gave no episode in this run, as the lines above say (T-413)
    # Deduplicate based on episode_id and title
    unique: dict[str, dict[str, Any]] = {}
    seen_titles = set()
    for ep in episodes:
        identifier = ep.get("episode_id")
        title = ep.get("title", "").strip()
        if title and title not in seen_titles and identifier not in unique:
            seen_titles.add(title)
            unique[identifier] = ep  # type: ignore[index]  # episode_id is Any|None to mypy; plain dicts accept it and the fetch step always sets it
    return list(unique.values())


def process_podcast_episodes(
    episodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Process and transform podcast episodes into a standardized format.

    Args:
        episodes: List of raw episode dictionaries.

    Returns:
        List of processed episode dictionaries.
    """
    logger.info(f"Processing {len(episodes)} podcast episodes")
    processed: list[dict[str, Any]] = []
    for ep in episodes:
        processed_ep: dict[str, Any] = {
            "title": html_to_text(ep.get("title", "")),  # feeds double-escape some titles: "Cat &amp;amp; Dog"
            "url": ep.get("url", ""),
            "source": ep.get("source", ""),
            "published_at": ep.get("published_at", ""),
            "metadata": {
                "api_source": "rss",
                "processed_at": datetime.now(UTC).isoformat(),
                "episode_id": ep.get("episode_id", ""),
                "feed_source": ep.get("feed_source", ""),
            },
        }
        processed.append(processed_ep)
    logger.info(f"Successfully processed {len(processed)} episodes")
    return processed


def keep_missing_feeds(episodes: list[dict[str, Any]], missing: list[str]) -> list[dict[str, Any]]:
    """The episodes of the run with those of the feeds that gave none, kept from the previous file (T-413).

    A feed that gave no episode took its episodes out of the file until it answered again, and the run ended well. Each
    feed of ``missing`` now gives the episodes it has in the previous ``podcasts_latest.json``, as they are there, dates
    and all, in its place: the file goes by feed, in the order of ``PODCAST_FEEDS``, as every run. One warning per feed
    names it and says how many were kept: never the address of the feed. The previous file is not read while ``missing``
    is empty.

    Args:
        episodes: The episodes that were read, processed.
        missing: The names of the feeds that gave no episode in this run.

    Returns:
        ``episodes`` with the kept ones, by feed.
    """
    if not missing:
        return episodes
    previous = _previous_episodes()
    by_feed: dict[str, list[dict[str, Any]]] = {}
    for episode in episodes:
        by_feed.setdefault(str(episode.get("source")), []).append(episode)
    for source in missing:
        by_feed[source] = [episode for episode in previous if episode.get("source") == source]
        count = len(by_feed[source])
        logger.warning(f"Kept {count} {'episode' if count == 1 else 'episodes'} of {source} from the previous file: the feed gave no episode in this run")
    order = [source for source in PODCAST_FEEDS if source in by_feed] + [source for source in by_feed if source not in PODCAST_FEEDS]
    return [episode for source in order for episode in by_feed[source]]


def _previous_episodes() -> list[dict[str, Any]]:
    """The episodes of the previous ``podcasts_latest.json``.

    An empty list when there is no file, and one when it cannot be read, which is said: a run that could read a feed
    does not fail for it, and rewrites the file with what it read.
    """
    path = os.path.join(get_project_root(), OUTPUT_DIR, LATEST_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            previous = json.load(handle)
    except FileNotFoundError:
        return []  # the first run: nothing to keep
    except (OSError, ValueError) as exc:
        # The type of the error alone (T-397).
        logger.warning(f"Could not read the previous file to keep the episodes of a feed that gives none: {type(exc).__name__}")
        return []
    if not isinstance(previous, list):
        logger.warning("Could not read the previous file to keep the episodes of a feed that gives none: the file holds no list of episodes")
        return []
    return [episode for episode in previous if isinstance(episode, dict)]


def main():
    """Main entry point for the podcasts ETL process.

    A feed that gave no episode keeps its episodes of the previous file in the file of the run (T-413).
    """
    logger.info("Starting Podcasts ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, OUTPUT_DIR)
        ensure_directories([OUTPUT_DIR])

        missing: list[str] = []  # the feeds that gave no episode: their episodes of the previous file are kept (T-413)
        episodes = get_podcast_episodes(missing=missing)
        if not episodes:
            logger.warning("No podcast episodes retrieved, ETL process will exit")
            raise RuntimeError("Podcasts ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        processed = process_podcast_episodes(episodes)
        processed = keep_missing_feeds(processed, missing)  # what was read alone decides whether the run fails: a kept episode never saves it

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_file = os.path.join(output_dir, f"podcasts_{timestamp}.json")
        write_json_whole(json_file, processed)
        latest_json = os.path.join(output_dir, LATEST_FILE)
        write_json_whole(latest_json, processed)

        # Also save CSV versions
        import pandas as pd

        df = pd.DataFrame(processed)
        csv_file = os.path.join(output_dir, f"podcasts_{timestamp}.csv")
        df.to_csv(csv_file, index=False)
        latest_csv = os.path.join(output_dir, "podcasts_latest.csv")
        df.to_csv(latest_csv, index=False)

        logger.info(f"Saved {len(processed)} episodes to {json_file} and {csv_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error in Podcasts ETL process: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
