"""Palau de la Música de València: the programme and its ticket sales on one page.

`https://palauvalencia.com/programacio-i-vendes/` — HTML, one request. One
``#events_grid .card_container.event`` card per session: the date on the card
(``data-date="02/12/2026"``), the hour after «Hora:», the title block in three
languages (``span.es``, ``span.va``, ``span.en``; the Spanish one is read), a
link to the event page and, as CSS classes, the cycles the page's own filters
name (``cicle-cambra``, ``palau-kids``, ``concerts-gratu-ts``...). The first
Spanish line is the title; the lines under it (performers, number in the
cycle) are the description.

No price on the cards. The page still carries a test event (id 1237, dated
2030) whose "title" is a whole page of HTML, 7,500 characters over 292 lines
where a real title block has at most 253 over 10: a block longer than
``MAX_BLOCK_CHARS`` is not a title block, and its card is skipped.

A plain HTTP client gets the data (verified 2026-12-01: 200, 702 KB, 118 cards
of which 116 are events, from 2026-12-01 to November 2027).
"""

import logging
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from src.etl.news.valencia_events.dates import date_from_iso
from src.etl.news.valencia_events.dom import absolute_url, href_str, text_of
from src.etl.news.valencia_events.http import fetch_page, or_page_changed
from src.etl.news.valencia_events.records import CITY_VALENCIA, build_record, clock_text
from src.utils.logging import get_logger

BASE_URL = "https://palauvalencia.com"
LISTING_URL = BASE_URL + "/programacio-i-vendes/"
SOURCE = "palauvalencia.com"
LABEL = "Palau de la Música"
VENUE = "Palau de la Música"
MAX_BLOCK_CHARS = 600
CARD_SELECTOR = "#events_grid .card_container.event"
# The cycles the page filters by that are not music; every other one is a classical-music cycle, and the
# Palau says so by construction: a title with a misleading word ("Teatro de sonidos") is a concert all the same.
CATEGORY_RULES = (("mostra-cinema-del-mediterrani", "cine"), ("palau-kids", "infantil"))
FREE_CYCLE = "concerts-gratu-ts"
_STRUCTURAL_CLASSES = frozenset({"card_container", "event", "d-none", "animate-in"})


def cycles_of(card: Tag) -> list[str]:
    """The card's cycles: its CSS classes without the structural ones (``cicle-cambra``)."""
    return [str(name) for name in card.get("class") or [] if str(name) not in _STRUCTURAL_CLASSES and not str(name).startswith(("event-", "day-"))]


def category_of(cycles: list[str]) -> str:
    """Vocabulary category from the card's cycles; ``música`` for every classical-music cycle."""
    return next((category for cycle, category in CATEGORY_RULES if cycle in cycles), "música")


def title_lines(card: Tag) -> list[str]:
    """Lines of the Spanish title block: one per line break and per paragraph, without the empty ones.

    Inline tags do not split a line (``<strong>Pablo Heras-Casado</strong>, director`` is one line) and a
    run of whitespace, a non-breaking space included, is one space.
    """
    block = card.select_one("h5.card-title span.es")
    if block is None:
        return []
    for br in block.find_all("br"):
        br.replace_with("\n")
    for paragraph in block.find_all("p"):
        paragraph.append("\n")
    return [re.sub(r"\s+", " ", line).strip() for line in block.get_text().split("\n") if line.strip()]


def parse(html: bytes) -> list[dict[str, Any]]:
    """Read the dated event cards.

    Args:
        html: Raw body of the programme page.

    Returns:
        Raw records in page order; a card without a readable date, a title or
        a link, and the test card whose title block runs over
        ``MAX_BLOCK_CHARS``, are skipped.
    """
    soup = BeautifulSoup(html, "html.parser")
    records: list[dict[str, Any]] = []
    for card in soup.select(CARD_SELECTOR):
        start = date_from_iso(str(card.get("data-date") or ""))
        lines = title_lines(card)
        link = card.select_one(".card a[href]")
        if start is None or not lines or link is None or sum(len(line) for line in lines) > MAX_BLOCK_CHARS:
            continue
        cycles = cycles_of(card)
        records.append(
            build_record(
                source=SOURCE,
                title=lines[0],
                url=absolute_url(href_str(link), BASE_URL),
                start_date=start,
                date_text=text_of(card.select_one(".card-features p:nth-of-type(1) span")),
                start_time=clock_text(text_of(card.select_one(".card-features p:nth-of-type(2) span"))),
                category=category_of(cycles),
                description="\n".join(lines[1:]),
                venue=VENUE,
                city=CITY_VALENCIA,
                is_free=True if FREE_CYCLE in cycles else None,
                metadata={"source_category": " ".join(cycles), "cycles": cycles, "show_id": str(card.get("id") or "").removeprefix("event-"), "default_category": "música"},
            )
        )
    return records


def fetch(logger: logging.Logger | None = None) -> list[dict[str, Any]]:
    """Fetch the programme once and return its events."""
    log = logger or get_logger(__name__)
    log.info(f"Fetching the Palau de la Música programme from {LISTING_URL}")
    records = or_page_changed(parse(fetch_page(LISTING_URL)), LISTING_URL, CARD_SELECTOR)
    log.info(f"Retrieved {len(records)} events from the Palau de la Música")
    return records
