import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT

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


def get_podcast_episodes(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetches latest podcast episodes from defined RSS feeds.

    Args:
        max_retries: Maximum number of retry attempts on connection failure.
        retry_delay: Delay in seconds between retry attempts.

    Returns:
        List of podcast episode dictionaries.
    """
    episodes: list[dict[str, Any]] = []
    for source, rss_url in PODCAST_FEEDS.items():
        logger.info(f"Processing podcast feed {source}: {rss_url}")
        for attempt in range(max_retries):
            try:
                # Fetch feed via requests with timeout and headers to avoid 403s
                headers = {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}
                response = requests.get(rss_url, headers=headers, timeout=15)
                response.raise_for_status()
                feed = feedparser.parse(response.content)
                # Validate HTTP status if provided by feedparser
                if hasattr(feed, "status") and feed.status != 200:
                    raise Exception(f"Failed to fetch feed, HTTP status {feed.status}")
                if not feed.entries:
                    logger.warning(f"No entries found in podcast feed {rss_url}, attempt {attempt + 1}/{max_retries}")
                    if attempt < max_retries - 1:
                        logger.info(f"Retrying {rss_url} after {retry_delay}s...")
                        time.sleep(retry_delay)
                        continue
                    else:
                        logger.error(f"Giving up on {rss_url} after {max_retries} attempts with no entries")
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


def main():
    """Main entry point for the podcasts ETL process."""
    logger.info("Starting Podcasts ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data/podcasts")
        ensure_directories(["data/podcasts"])

        episodes = get_podcast_episodes()
        if not episodes:
            logger.warning("No podcast episodes retrieved, ETL process will exit")
            raise RuntimeError("Podcasts ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        processed = process_podcast_episodes(episodes)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_file = os.path.join(output_dir, f"podcasts_{timestamp}.json")
        write_json_whole(json_file, processed)
        latest_json = os.path.join(output_dir, "podcasts_latest.json")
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
