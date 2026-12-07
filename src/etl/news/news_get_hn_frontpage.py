"""Hacker News front-page ETL via the Algolia API (spec 13 source table).

Fetches the current Hacker News front page through the public, keyless
Algolia Search API — what the community is discussing right now, not just
what outlets are publishing. Feeds the Tech Radar tab's discussion column.
The answer counts the stories of the front page and hands one page of them:
both are read, and a page cut by its size is said in the log (T-397).

Usage:
    uv run python -m src.etl.news.news_get_hn_frontpage

Output:
    data/news/hn_frontpage_latest.json (+ timestamped snapshot)
"""

import os
from datetime import UTC, datetime
from typing import Any

import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.news.news_get_hn_frontpage")

HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search"
HITS_PER_PAGE = 30


def _page_of(answer: Any) -> tuple[list[dict[str, Any]], int | None]:
    """The stories of the page the API hands, and how many it counts on the front page in all.

    The answer holds both: ``hits``, one page of at most ``hitsPerPage`` stories, and ``nbHits``. Read without the count, a
    page cut by its size passed for the whole front page (T-397). An answer that names no count still gives its stories:
    the caller says that the page cannot be told whole.

    Args:
        answer: The JSON of the answer.

    Returns:
        The hits of the page, and the count of the API, or ``None`` when the answer names none.

    Raises:
        ValueError: The answer holds no list of hits: it is not a page of this API.
    """
    if not isinstance(answer, dict) or not isinstance(answer.get("hits"), list):
        raise ValueError("The answer of the API holds no list of hits")
    in_all = answer.get("nbHits")
    return answer["hits"], in_all if isinstance(in_all, int) and not isinstance(in_all, bool) else None


@with_retry
def fetch_hn_frontpage() -> list[dict[str, Any]]:
    """Fetch the current HN front page from the Algolia API."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching HN front page from {HN_ALGOLIA_URL}")
    try:
        params: dict[str, str | int] = {"tags": "front_page", "hitsPerPage": HITS_PER_PAGE}
        response = requests.get(
            HN_ALGOLIA_URL,
            params=params,
            headers={"User-Agent": WATCHTOWER_USER_AGENT},
            timeout=30,
        )
        response.raise_for_status()
        answer = response.json()
    except (requests.RequestException, ValueError) as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch HN front page: {type(exc).__name__}")
        raise

    hits, in_all = _page_of(answer)
    if in_all is None:
        logger.warning("The answer names no count of the stories of the front page: whether the page is whole cannot be told")
    elif len(hits) < in_all:
        logger.warning(f"The answer holds {len(hits)} of the {in_all} stories the API counts on the front page (page of {HITS_PER_PAGE})")

    for hit in hits:
        object_id = hit.get("objectID", "")
        hn_link = f"https://news.ycombinator.com/item?id={object_id}" if object_id else ""
        article_url = hit.get("url", "") or ""
        points = hit.get("points", 0) or 0
        comments = hit.get("num_comments", 0) or 0
        author = hit.get("author", "")
        summary = f"⬆ {points} points · 💬 {comments} comments · by {author}"
        if hit.get("story_text"):
            summary += f" — {hit['story_text'][:200]}"
        entries.append(
            {
                "source": "hn_frontpage",
                "source_category": "tech_discussion",
                "title": hit.get("title", ""),
                "link": article_url or hn_link,
                "hn_link": hn_link,
                "published": hit.get("created_at", ""),
                "summary": summary[:500],
                "author": author,
                "points": points,
                "num_comments": comments,
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "hackernews",
                "content_type": "discussion_thread",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from the HN front page")
    return entries


def save_hn_entries(entries: list[dict[str, Any]]) -> None:
    """Persist the HN front-page entries under ``data/news/``."""
    if not entries:
        logger.info("No HN front-page entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, "hn_frontpage_latest.json")
    snapshot = os.path.join(output_dir, f"hn_frontpage_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} HN front-page entries to {latest}")


def main() -> None:
    """Run the HN front-page ETL."""
    logger.info("Starting HN front-page ETL")
    try:
        entries = fetch_hn_frontpage()
        if not entries:
            logger.warning("No entries fetched from HN front page. Exiting.")
            raise RuntimeError("HN front page ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_hn_entries(entries)
        logger.info(f"HN front-page ETL complete: {len(entries)} stories.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"HN front-page ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
