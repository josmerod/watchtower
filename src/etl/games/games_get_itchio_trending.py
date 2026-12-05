# Use Case: Itch.io Trending Games

"""Fetch trending games from itch.io and save to JSON and CSV."""

import os
from datetime import UTC, datetime
from typing import Any, cast

import pandas as pd
import requests
from bs4 import BeautifulSoup

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root

# Add the project root to the path for imports
from src.utils.logging import get_logger

logger = get_logger("ItchIo_Trending_ETL")
ITC_URL = "https://itch.io/games/top-sellers"  # Changed to use top sellers page


def own_text(element: Any, fallback: str) -> str:
    """The name an element of a card states by itself: the text of its link, or its own when it has none.

    On a card of itch.io the title shares its element with the price tag and the sale tag of the card
    ("Game$19.99-20%", "Game$4.95In bundle"), and the author sits next to the "Verified Account" badge
    ("StudioVerified Account"). The text of the whole element glued them together, so the name is read from
    the link that states it and nothing else.

    Args:
        element: The element that holds the name, or ``None`` when the card has none.
        fallback: What to record when nothing can be read.

    Returns:
        The name without what sits next to it, or ``fallback`` when the card states none.
    """
    if element is None:
        return fallback
    link = element.find("a", class_="title") or element.find("a")
    text = (link if link is not None else element).get_text(strip=True)
    return text or fallback


def get_itchio_trending() -> None:
    """Fetches trending games from itch.io and saves them as JSON and CSV.

    Extracted values:
    - title: game title
    - author: game developer/creator
    - price: game price
    - url: game URL on itch.io
    - fetched_at: ISO timestamp when the ETL was run
    """
    logger.info("Fetching itch.io trending games")

    headers = {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}

    try:
        response = requests.get(ITC_URL, headers=headers, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")

        # Find game items on the page
        game_items = soup.find_all("div", class_="game_cell")

        logger.debug(f"Found {len(game_items)} game items on the page")

        if not game_items:
            # Try alternative selector
            game_items = soup.find_all("a", class_="game_link")
            logger.debug(f"Using alternative selector, found {len(game_items)} items")

    except (requests.RequestException, ValueError, TypeError, AttributeError) as e:
        logger.error(f"Error fetching itch.io trending games: {e}")
        # The run fails: an empty file used to take the place of the last good one, and the cycle said SUCCESS
        raise

    trending_list: list[dict[str, Any]] = []
    fetched_at = datetime.now(UTC).isoformat()

    for item in game_items[:20]:  # Limit to top 20 games
        try:
            # Extract game information: the title and the author by their own words, not with the tags of the card
            title = own_text(item.find("div", class_="game_title") or item.find("div", class_="title"), "Unknown Title")
            author = own_text(item.find("div", class_="game_author") or item.find("div", class_="game_author_name"), "Unknown Author")

            price_elem = item.find("div", class_="price_value") or item.find("span", class_="price")
            price = price_elem.get_text(strip=True) if price_elem else "Free"

            # Get the link
            link_elem = item.find("a") if item.name != "a" else item
            url = cast("str", link_elem.get("href", "")) if link_elem else ""  # href is never multi-valued; cast drops bs4's AttributeValueList union
            if url and not url.startswith("http"):
                url = f"https://itch.io{url}"

            trending_list.append(
                {
                    "title": title,
                    "author": author,
                    "price": price,
                    "link": url,
                    "fetched_at": fetched_at,
                }
            )

        except Exception as e:  # broad by design: BeautifulSoup DOM extraction from messy external HTML
            logger.warning(f"Error processing game item: {e}")
            continue

    if not trending_list:
        logger.warning("No trending games found")
        raise RuntimeError("itch.io trending games ETL read nothing: the page lists no game; nothing was saved and the previous file is kept")

    df = pd.DataFrame(trending_list)

    # Only sort if DataFrame is not empty and has required columns
    if not df.empty and "title" in df.columns:
        df = df.sort_values(by="title")
    else:
        logger.warning("DataFrame is empty or missing 'title' column, skipping sort")

    output_dir = os.path.join(get_project_root(), "data/games")
    ensure_directories(["data/games"])

    json_path = os.path.join(output_dir, "itchio_trending.json")
    csv_path = os.path.join(output_dir, "itchio_trending.csv")

    df.to_json(json_path, orient="records")
    logger.info(f"Itch.io trending games saved to {json_path}")
    df.to_csv(csv_path, index=False, sep="|")
    logger.info(f"Itch.io trending games saved to {csv_path}")


if __name__ == "__main__":
    get_itchio_trending()
