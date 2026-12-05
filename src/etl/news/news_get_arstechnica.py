"""Ars Technica RSS ETL

Parses Ars Technica RSS to collect deep technical analysis articles.
Outputs canonical latest JSON/CSV under data/news/.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, and nothing held a timeout on the socket. A failed
request is logged with its cause (the HTTP status, or the class of the exception:
never the address) and ends the run; the previous file is kept. The fetch had no
retry loop; it has the one of the family now, because a connection error, a
timeout, a 429 and a 5xx are worth another attempt (three attempts, five seconds
apart). Any other 4xx, and an answer that carries a challenge, are not.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import feedparser
import feedparser.http  # type: ignore[import-untyped]  # the override in pyproject names feedparser, not its submodules
import requests

from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger

logger = get_logger("ArsTechnicaETL")

# The request as feedparser makes it: the user agent and the headers it sent while it fetched the feed itself, so
# that the answer does not change (``Accept`` is its own).
HEADERS = {"User-Agent": feedparser.USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
REQUEST_TIMEOUT = 30  # seconds for one request: a feed that hangs no longer holds the script until the orchestrator's limit
# Worth another attempt: the connection fails, the answer does not come in time, or it is cut while it is read.
TRANSIENT_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError)
# Cloudflare's interstitial. A plain client never passes it, so such an answer is never tried again.
CHALLENGE_HEADER = "cf-mitigated"
CHALLENGE_VALUE = "challenge"
CHALLENGE_TITLE = "<title>Just a moment"


FEED_URL = "https://feeds.arstechnica.com/arstechnica/index"
NOTHING_READ_MESSAGE = "Ars Technica ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept"


class ArsTechnicaFeedUnavailable(RuntimeError):
    """The feed could not be read. The message names the host and the cause: never the address."""


def _host(url: str) -> str:
    """The name of the server of ``url``: what a failed request names, never the address."""
    return urlsplit(url).hostname or "?"


def _refusal(response: requests.Response) -> tuple[str, bool] | None:
    """Why an answer is not the feed asked for, and whether another attempt may get it; ``None`` when it may be the feed.

    The retry policy of the family: a 429 and a 5xx are tried again; any other 4xx is not, nor is a challenge.
    """
    status = response.status_code
    head = response.content[:4000].decode("utf-8", errors="replace")
    if response.headers.get(CHALLENGE_HEADER, "").lower() == CHALLENGE_VALUE or CHALLENGE_TITLE in head:
        return f"HTTP {status}, Cloudflare challenge", False
    if status == 429:
        return "HTTP 429, rate limited", True
    if status >= 500:
        return f"HTTP {status}", True
    if status >= 400:
        return f"HTTP {status}", False
    return None


def _parse(response: requests.Response) -> feedparser.FeedParserDict:
    """The document of ``response`` as a feed, with what feedparser keeps when it makes the request itself.

    The headers of the answer settle the character set, and where the document came from completes a relative link.
    Given the bytes alone, feedparser leaves a relative link as it is and may read the document in another encoding.
    """
    headers = {name.lower(): value for name, value in response.headers.items()}
    return feedparser.parse(response.content, response_headers=headers | {"content-location": urljoin(response.url, headers.get("content-location", ""))})


def _fetch_feed(url: str, label: str, max_retries: int, retry_delay: int) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``retry_delay`` seconds between two, ``max_retries`` attempts at most.

    Args:
        url: The address of the feed. It is asked for and never logged.
        label: What names the feed in the log: its host.
        max_retries: Attempts at most.
        retry_delay: Seconds between two attempts.

    Returns:
        The feed, parsed.

    Raises:
        ArsTechnicaFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
            status, or the class of the exception.
    """
    cause = ""
    for attempt in range(1, max(1, max_retries) + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except TRANSIENT_ERRORS as exc:
            cause, again = type(exc).__name__, True
        except requests.RequestException as exc:
            cause, again = type(exc).__name__, False
        else:
            refusal = _refusal(response)
            if refusal is None:
                return _parse(response)
            cause, again = refusal
        if not again or attempt == max_retries:
            break
        logger.warning(f"Attempt {attempt}/{max_retries} failed for {label}: {cause}; trying again in {retry_delay} seconds")
        time.sleep(retry_delay)
    logger.error(f"Error fetching {label} after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise ArsTechnicaFeedUnavailable(f"{label}: {cause}")


def _parse_date(date_str: str | None) -> str | None:
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%a, %d %b %Y %H:%M:%S %z").isoformat()
    except (ValueError, TypeError, OverflowError):
        try:
            return datetime.fromisoformat(date_str.replace("Z", "+00:00")).isoformat()
        except (ValueError, TypeError, OverflowError):
            return date_str


def fetch_arstechnica(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """The posts of the feed, in its order.

    Args:
        max_retries: Attempts at most when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        The posts.

    Raises:
        ArsTechnicaFeedUnavailable: When no attempt gave the feed. The run ends there, and the previous file is kept.
    """
    logger.info(f"Fetching Ars Technica RSS: {FEED_URL}")
    entries: list[dict[str, Any]] = []
    try:
        feed = _fetch_feed(FEED_URL, _host(FEED_URL), max_retries, retry_delay)
    except ArsTechnicaFeedUnavailable as e:  # the message is the host and the cause: never the address
        logger.error(f"Failed to fetch Ars Technica RSS: {e}")
        raise

    for entry in getattr(feed, "entries", []) or []:
        summary = getattr(entry, "summary", "")
        summary_text = re.sub(r"<[^>]+>", "", summary).strip() if summary else ""
        tags = [t.term for t in getattr(entry, "tags", []) if hasattr(t, "term")]
        entries.append(
            {
                "source": "arstechnica",
                "source_category": "tech_news",
                "title": getattr(entry, "title", ""),
                "link": getattr(entry, "link", ""),
                "published": _parse_date(getattr(entry, "published", None)),
                "summary": summary_text,
                "author": getattr(entry, "author", ""),
                "categories": tags,
                "guid": getattr(entry, "id", getattr(entry, "guid", "")),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "arstechnica",
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )

    logger.info(f"Retrieved {len(entries)} Ars Technica posts")
    return entries


def save_arstechnica(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No Ars Technica entries to save")
        return

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "news")
    ensure_directories([output_dir])

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"arstechnica_{ts}.json")
    csv_file = os.path.join(output_dir, f"arstechnica_{ts}.csv")
    latest_json = os.path.join(output_dir, "arstechnica_latest.json")
    latest_csv = os.path.join(output_dir, "arstechnica_latest.csv")

    with open(json_file, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
    with open(latest_json, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)

    if entries:
        import csv

        flat: list[dict[str, Any]] = []
        for e in entries:
            r = e.copy()
            if isinstance(r.get("categories"), list):
                r["categories"] = ", ".join(r["categories"])
            flat.append(r)
        fieldnames = list(flat[0].keys())
        for path in (csv_file, latest_csv):
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fieldnames)
                w.writeheader()
                w.writerows(flat)

    logger.info("Saved Ars Technica latest and timestamped outputs")


def main():
    logger.info("Starting Ars Technica ETL")
    entries = fetch_arstechnica()
    if not entries:
        logger.error(NOTHING_READ_MESSAGE)
        raise RuntimeError(NOTHING_READ_MESSAGE)
    save_arstechnica(entries)
    logger.info("Ars Technica ETL complete")


if __name__ == "__main__":
    main()
