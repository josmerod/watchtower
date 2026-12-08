# Use Case: Itch.io Trending Games

"""Fetches the top sellers of itch.io and saves them as JSON and CSV.

A run that reads nothing fails: the exit code is 1 and the previous files stay where they are. The line of a
failure names the type of the error, and the HTTP status when there is one: never the message of the exception,
which repeats the address that was asked.
"""

import json
import os
import sys
from datetime import UTC, datetime
from typing import Any, cast

import pandas as pd
import requests
from bs4 import BeautifulSoup

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.games.games_tracker_common import SourceError
from src.exceptions.base import error_text
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole

# Add the project root to the path for imports
from src.utils.logging import get_logger

logger = get_logger("src.etl.games.games_get_itchio_trending")
ITC_URL = "https://itch.io/games/top-sellers"
MAX_GAMES = 20  # the top sellers to record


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


def card_title(item: Any) -> str:
    """The title an item of the page states by itself; "" when it states none.

    A card (``div.game_cell``) states it in its title element, by the words of that element alone (``own_text``).
    A link alone (``a.game_link``, the day the page holds no card) is its own title. The link on the thumbnail of
    a game states none: it is no record.
    """
    if item.name == "a":
        return item.get_text(strip=True)
    return own_text(item.find("div", class_="game_title") or item.find("div", class_="title"), "")


def _count(count: int, noun: str) -> str:
    """``count`` with its noun: "1 card", "2 links"."""
    return f"{count} {noun}{'s' if count != 1 else ''}"


def get_itchio_trending() -> None:
    """Fetches the top sellers of itch.io and saves them as JSON and CSV.

    Extracted values:
    - title: game title, as the card states it
    - author: game developer/creator ("Unknown Author" when the card states none)
    - price: the price tag of the card ("Free" when it has none); null when the page states none (a link alone)
    - link: game URL on itch.io
    - fetched_at: ISO timestamp when the ETL was run

    Raises:
        SourceError: the page could not be read, or nothing in it is a game. Nothing is written then.
    """
    logger.info("Fetching itch.io trending games")

    headers = {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}

    try:
        response = requests.get(ITC_URL, headers=headers, timeout=30)
    except requests.RequestException as exc:
        # The message of the exception repeats the address that was asked: its type says what happened without it.
        # No error of this module names the site: error_text reads a name written with a dot as a host, and would give the class
        # alone. The line that ends a failed run names the site (T-410)
        raise SourceError(f"did not answer ({type(exc).__name__})") from None
    if response.status_code >= 400:
        raise SourceError(f"answered HTTP {response.status_code}")

    soup = BeautifulSoup(response.content, "html.parser")

    # Find the games on the page: one card each. The day the page holds no card, its links name them instead
    # (two per game: the one on the thumbnail and the one on the title).
    cards = soup.find_all("div", class_="game_cell")
    is_card = bool(cards)
    items, what = (cards, "card") if cards else (soup.find_all("a", class_="game_link"), "link")
    logger.debug(f"Found {len(items)} game {what}s on the page")

    records: list[dict[str, Any]] = []
    untitled = 0  # the cards that state no title
    titled = 0  # the items that state one
    fetched_at = datetime.now(UTC).isoformat()

    for item in items:
        if len(records) == MAX_GAMES:
            break  # the top sellers
        try:
            title = card_title(item)
            if not title:
                # The link on a thumbnail is no record by design; a card that states no title is news, counted below
                untitled += is_card
                continue
            titled += 1
            # The author by its own words, not with the tags of the card
            author = own_text(item.find("div", class_="game_author") or item.find("div", class_="game_author_name"), "Unknown Author")

            price_elem = item.find("div", class_="price_value") or item.find("span", class_="price")
            # A card without a price tag is free, the way itch.io lists one; a link alone states no price at all
            price = price_elem.get_text(strip=True) if price_elem else ("Free" if is_card else None)

            # Get the link
            link_elem = item.find("a") if is_card else item
            url = cast("str", link_elem.get("href", "")) if link_elem else ""  # href is never multi-valued; cast drops bs4's AttributeValueList union
            if url and not url.startswith("http"):
                url = f"https://itch.io{url}"

            records.append(
                {
                    "title": title,
                    "author": author,
                    "price": price,
                    "link": url,
                    "fetched_at": fetched_at,
                }
            )

        except Exception as e:  # broad by design: BeautifulSoup DOM extraction from messy external HTML
            logger.warning(f"A game of the page could not be read ({type(e).__name__})")
            continue

    if not records:
        # A record without a title is not a record: items that state none used to be written as "Unknown Title",
        # two per game on a page of links, and the run ended with the exit code 0
        if not items:
            why = "the page lists no game"
        elif not titled:
            why = f"the page holds {_count(len(items), what)} and none states a title"
        else:
            why = f"the page holds {_count(len(items), what)}, {titled} state{'s' if titled == 1 else ''} a title and none could be read"
        raise SourceError(f"read nothing: {why}; nothing was saved and the previous files are kept")
    if untitled:
        logger.warning(f"{_count(untitled, 'card')} on the page state{'s' if untitled == 1 else ''} no title: not recorded")

    df = pd.DataFrame(records).sort_values(by="title")

    output_dir = os.path.join(get_project_root(), "data/games")
    ensure_directories(["data/games"])

    json_path = os.path.join(output_dir, "itchio_trending.json")
    csv_path = os.path.join(output_dir, "itchio_trending.csv")

    # The table goes through the text pandas makes of it, so the file holds what it always held, written whole
    write_json_whole(json_path, json.loads(df.to_json(orient="records")))
    logger.info(f"Itch.io trending games saved to {json_path}")
    df.to_csv(csv_path, index=False, sep="|")
    logger.info(f"Itch.io trending games saved to {csv_path}")


def main() -> None:
    """Read the page once; the exit code tells the scheduler whether the files are fresh."""
    try:
        get_itchio_trending()
    except SourceError as e:
        # What error_text gives: the class of the error, and its message, which names no address and no site (T-410)
        logger.error(f"Itch.io trending ETL failed: {error_text(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
