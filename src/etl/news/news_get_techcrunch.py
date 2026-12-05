"""TechCrunch RSS ETL Module

This module fetches startup and enterprise technology news from TechCrunch RSS feed.
TechCrunch provides comprehensive coverage of startup funding, enterprise technology,
and Silicon Valley business news.

Usage:
    python src/etl/news/news_get_techcrunch.py

Output:
    - JSON file: data/news/techcrunch_latest.json
    - CSV file: data/news/techcrunch_latest.csv
"""

import json
import os
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, replace_file
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("TechCrunchETL")

# TechCrunch RSS feeds for different categories
RSS_FEEDS: dict[str, str] = {
    "techcrunch_main": "https://techcrunch.com/feed/",
    "techcrunch_startups": "https://techcrunch.com/category/startups/feed/",
    "techcrunch_enterprise": "https://techcrunch.com/category/enterprise/feed/",
    "techcrunch_funding": "https://techcrunch.com/category/venture/feed/",
    "techcrunch_apps": "https://techcrunch.com/category/apps/feed/",
    "techcrunch_ai": "https://techcrunch.com/category/artificial-intelligence/feed/",
}


@with_retry
def fetch_techcrunch_feed(source: str, url: str) -> feedparser.FeedParserDict:
    """Fetches and parses ONE feed of TechCrunch.

    A failed request raises, so ``with_retry`` asks again on a transient error (a connection error, a timeout, a 429, a 5xx).
    The error that remains, and one the policy does not retry, reaches ``fetch_techcrunch_feeds``, which counts the feed as
    lost and goes on with the others. Until T-381 the decorator sat on that function, with the loop of feeds and its own
    ``except`` inside it: no error ever reached the decorator, and a failing feed was asked once.

    Returns:
        The parsed feed.

    Raises:
        requests.RequestException: The feed refused the request, did not answer in time or answered with an error status,
            after the attempts of the retry policy.
        ValueError: The body of the feed cannot be parsed.
        TypeError: The body of the feed cannot be parsed.
    """
    # Use requests with User-Agent to avoid blocking
    headers = {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}
    response = requests.get(url, headers=headers, timeout=30)
    response.raise_for_status()

    feed = feedparser.parse(response.content)

    if feed.bozo:
        logger.warning(f"Error parsing feed from {source}: {feed.bozo_exception}")
        # Continue anyway as bozo often triggers on minor encoding issues but data is usable
    return feed


def fetch_techcrunch_feeds() -> list[dict[str, Any]]:
    """Fetches and parses RSS feeds from TechCrunch.

    A feed that fails after the attempts of ``with_retry`` is said at ERROR and counted. The feeds that answered are saved,
    and the run ends with an error only when none did (see ``main``).

    Returns:
        List of news entries with metadata from TechCrunch RSS feeds.
    """
    entries: list[dict[str, Any]] = []
    failed_feeds = 0

    for source, url in RSS_FEEDS.items():
        logger.info(f"Fetching TechCrunch RSS feed from {source} at {url}")
        try:
            feed = fetch_techcrunch_feed(source, url)
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.error(f"Could not fetch or parse feed from {source}: {e}")
            failed_feeds += 1
            continue

        for entry in feed.entries:
            published_raw = entry.get("published", "")
            try:
                # Try multiple date formats in order of preference
                # 1. ISO 8601 format (used by modern feeds)
                # The "T" sits at index 10, after YYYY-MM-DD: "T" in the string was true for "Tue" and "Thu" too
                if published_raw[10:11] == "T" and ("+" in published_raw or "-" in published_raw[-6:]):
                    try:
                        # Handle ISO 8601 with timezone offset
                        published = datetime.fromisoformat(published_raw).isoformat()
                    except ValueError:
                        raise ValueError(f"Could not parse ISO format: {published_raw}") from None

                # 2. RFC 2822 format (traditional RSS format)
                elif any(day in published_raw for day in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]):
                    try:
                        published = datetime.strptime(published_raw, "%a, %d %b %Y %H:%M:%S %z").isoformat()
                    except ValueError:
                        published = datetime.strptime(published_raw, "%a, %d %b %Y %H:%M:%S %Z").isoformat()

                # 3. Try other common formats
                else:
                    # Try simple ISO format without timezone (a date ending in "Z" takes this branch too: it carries no
                    # offset, and fromisoformat reads the "Z" itself on Python 3.11+)
                    try:
                        published = datetime.fromisoformat(published_raw).isoformat()
                    except ValueError:
                        # Try parsing as timestamp
                        try:
                            published = datetime.fromtimestamp(float(published_raw)).isoformat()
                        except (ValueError, TypeError):
                            raise ValueError(f"Unknown date format: {published_raw}") from None

            except (ValueError, TypeError, OverflowError, OSError) as e:
                logger.warning(f"Could not parse publication date '{published_raw}' for entry '{entry.get('title')}' from {source}: {e}. Using raw value.")
                published = published_raw

            # Extract categories/tags
            categories = []
            if hasattr(entry, "tags") and entry.tags:
                categories = [tag.term for tag in entry.tags if hasattr(tag, "term")]
            elif hasattr(entry, "category") and entry.category:
                categories = [entry.category]

            # Extract author information
            author = ""
            if hasattr(entry, "author") and entry.author:
                author = entry.author
            elif hasattr(entry, "authors") and entry.authors:
                author = ", ".join([a.name if hasattr(a, "name") else str(a) for a in entry.authors])

            # Extract summary/description
            summary = ""
            if hasattr(entry, "summary") and entry.summary:
                summary = entry.summary
            elif hasattr(entry, "description") and entry.description:
                summary = entry.description
            elif hasattr(entry, "content") and entry.content:
                if isinstance(entry.content, list) and entry.content:
                    summary = entry.content[0].get("value", "")
                else:
                    summary = str(entry.content)

            # Remove HTML tags from summary
            import re

            if summary:
                summary = re.sub(r"<[^>]+>", "", summary)
                summary = summary.strip()

            entry_data = {
                "source": source,
                "source_category": _get_category_from_source(source),
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": published,
                "summary": summary,
                "author": author,
                "categories": categories,
                "guid": entry.get("id", entry.get("guid", "")),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "techcrunch",
                "content_type": "news_article",
                "language": "en",
                "region": "global",
                "industry_focus": _determine_industry_focus(entry.get("title", "") + " " + summary),
                "funding_mentioned": _check_funding_mentions(entry.get("title", "") + " " + summary),
                "company_mentioned": _extract_company_mentions(entry.get("title", "") + " " + summary),
            }

            entries.append(entry_data)

    if failed_feeds:
        logger.error(f"Could not read {failed_feeds} of the {len(RSS_FEEDS)} feeds; feeds read: {len(RSS_FEEDS) - failed_feeds}")

    logger.info(f"Retrieved {len(entries)} items from TechCrunch RSS feeds")
    return entries


def _get_category_from_source(source: str) -> str:
    """Extract category from source name."""
    category_map = {
        "techcrunch_main": "general",
        "techcrunch_startups": "startups",
        "techcrunch_enterprise": "enterprise",
        "techcrunch_funding": "funding",
        "techcrunch_apps": "apps",
        "techcrunch_ai": "ai",
    }
    return category_map.get(source, "general")


def _determine_industry_focus(text: str) -> list[str]:
    """Determine industry focus based on article content."""
    text_lower = text.lower()
    industries = []

    industry_keywords = {
        "ai_ml": [
            "artificial intelligence",
            "machine learning",
            "ai",
            "ml",
            "neural",
            "llm",
            "gpt",
            "openai",
            "anthropic",
        ],
        "fintech": [
            "fintech",
            "cryptocurrency",
            "bitcoin",
            "blockchain",
            "payments",
            "banking",
            "financial",
        ],
        "healthcare": [
            "healthcare",
            "healthtech",
            "medical",
            "pharma",
            "biotech",
            "telemedicine",
        ],
        "enterprise": [
            "enterprise",
            "saas",
            "b2b",
            "business software",
            "productivity",
            "crm",
            "erp",
        ],
        "consumer": [
            "consumer",
            "b2c",
            "social media",
            "entertainment",
            "gaming",
            "e-commerce",
        ],
        "mobility": [
            "autonomous",
            "self-driving",
            "transportation",
            "mobility",
            "automotive",
            "ev",
        ],
        "climate": [
            "climate",
            "clean energy",
            "sustainability",
            "carbon",
            "renewable",
            "green tech",
        ],
        "cybersecurity": [
            "cybersecurity",
            "security",
            "privacy",
            "encryption",
            "cyber",
            "data protection",
        ],
    }

    for industry, keywords in industry_keywords.items():
        if any(keyword in text_lower for keyword in keywords):
            industries.append(industry)

    return industries


def _check_funding_mentions(text: str) -> bool:
    """Check if the article mentions funding/investment."""
    funding_keywords = [
        "funding",
        "investment",
        "raised",
        "series a",
        "series b",
        "series c",
        "seed",
        "venture",
        "vc",
        "valuation",
        "million",
        "billion",
        "round",
        "investors",
        "equity",
        "acquisition",
        "merger",
        "ipo",
        "exit",
    ]
    text_lower = text.lower()
    return any(keyword in text_lower for keyword in funding_keywords)


def _extract_company_mentions(text: str) -> list[str]:
    """Extract company mentions from article text."""
    # Simple extraction of capitalized words that might be company names

    # Look for patterns like "Company Name" or common tech company names
    tech_companies = [
        "Google",
        "Apple",
        "Microsoft",
        "Amazon",
        "Meta",
        "Tesla",
        "Netflix",
        "Uber",
        "Airbnb",
        "Stripe",
        "Spotify",
        "Zoom",
        "Slack",
        "Salesforce",
        "Adobe",
        "Oracle",
        "SAP",
        "IBM",
        "Intel",
        "Nvidia",
        "AMD",
        "Qualcomm",
        "OpenAI",
        "Anthropic",
        "Databricks",
        "Snowflake",
        "Palantir",
        "Unity",
    ]

    mentioned_companies = []
    for company in tech_companies:
        if company.lower() in text.lower():
            mentioned_companies.append(company)

    return mentioned_companies


def _write_json(path: str, entries: list[dict[str, Any]]) -> None:
    """Write ``entries`` to ``path`` whole: the text goes to a temporary file next to it that then replaces it.

    ``open(path, "w")`` empties the file before the first byte of the new text is there, so a run that dies mid-write
    (a full disk) leaves the start of the new text in place of the previous file, and a reader can read it half written.
    The temporary file goes when the write fails.

    Raises:
        OSError: The file or its directory cannot be written.
    """
    temporary = f"{path}.tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(entries, f, indent=2, ensure_ascii=False)
        replace_file(temporary, path)
    except BaseException:
        with suppress(OSError):
            os.remove(temporary)
        raise


def save_techcrunch_entries(entries: list[dict[str, Any]]) -> None:
    """Saves TechCrunch RSS feed entries to JSON and CSV in the data/news directory.

    Args:
        entries: List of TechCrunch RSS entry dictionaries.
    """
    if not entries:
        logger.info("No TechCrunch entries to save. Skipping file generation.")
        return

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "news")
    ensure_directories([output_dir])

    # Generate timestamp for unique filenames
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # Save timestamped files
    json_file = os.path.join(output_dir, f"techcrunch_{timestamp}.json")
    csv_file = os.path.join(output_dir, f"techcrunch_{timestamp}.csv")

    # Save latest files (overwrite)
    latest_json = os.path.join(output_dir, "techcrunch_latest.json")
    latest_csv = os.path.join(output_dir, "techcrunch_latest.csv")

    # Save JSON files
    _write_json(json_file, entries)

    _write_json(latest_json, entries)

    # Save CSV files
    if entries:
        import csv

        # Flatten complex fields for CSV
        csv_entries = []
        for entry in entries:
            csv_entry = entry.copy()
            # Convert lists to comma-separated strings
            if isinstance(csv_entry.get("categories"), list):
                csv_entry["categories"] = ", ".join(csv_entry["categories"])
            if isinstance(csv_entry.get("industry_focus"), list):
                csv_entry["industry_focus"] = ", ".join(csv_entry["industry_focus"])
            if isinstance(csv_entry.get("company_mentioned"), list):
                csv_entry["company_mentioned"] = ", ".join(csv_entry["company_mentioned"])
            csv_entries.append(csv_entry)

        fieldnames = csv_entries[0].keys() if csv_entries else []

        # Save both timestamped and latest CSV files
        for csv_path in [csv_file, latest_csv]:
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(csv_entries)

    logger.info(f"Saved {len(entries)} TechCrunch entries to {json_file} and {csv_file}")
    logger.info(f"Latest files updated: {latest_json} and {latest_csv}")


def main():
    """Main function to run the TechCrunch ETL process."""
    logger.info("Starting TechCrunch RSS ETL process")

    try:
        # Fetch articles from TechCrunch RSS feeds
        entries = fetch_techcrunch_feeds()

        if not entries:
            logger.warning("No entries fetched from TechCrunch. Exiting.")
            raise RuntimeError("TechCrunch ETL read nothing: no entries from any of its 6 feeds; nothing was saved and the previous file is kept")

        # Save the entries
        save_techcrunch_entries(entries)

        # Print summary
        funding_articles = sum(1 for entry in entries if entry.get("funding_mentioned", False))
        categories = set()
        for entry in entries:
            categories.update(entry.get("industry_focus", []))

        logger.info("TechCrunch ETL completed successfully!")
        logger.info(f"Total articles: {len(entries)}")
        logger.info(f"Funding-related articles: {funding_articles}")
        logger.info(f"Industry categories covered: {', '.join(sorted(categories))}")

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"TechCrunch ETL failed: {e}")
        raise


if __name__ == "__main__":
    main()
