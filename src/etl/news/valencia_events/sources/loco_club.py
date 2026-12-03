"""Loco Club (València): the concerts on sale on its home page.

`https://lococlub.es/` — HTML, one request. The agenda is a Modern Events
Calendar grid: one ``article.mec-event-article`` tile per event with the day
and month (``2 Dic``), the time (``19:30``), the title, the link and its labels
(``Pop``, ``Party !``, ``Mercadillos``); and one JSON-LD Event block per event
with the full start, the description and the price text (``Anticipada: 20€``,
``Entrada libre``). A link at the head of a description is dropped (see
:func:`without_head_links`).

The plugin writes the JSON-LD start one zone offset late: ``19:30`` on the
tile is ``20:30:00+01:00`` in the data (two hours in summer), and after
midnight the data says the next day (``24 Dic 23:55`` on the tile,
``2026-12-25T00:55:00+01:00`` in the data), while every description confirms
the tile ("APERTURA/DOORS 19:30 H."). The day, the month and the hour come
from the tile; the year, which the tile does not print, from the JSON-LD date,
accepted only when it is the tile's date or the day after.

The page names no address: the venue is the club. A plain HTTP client gets the
data (verified 2026-12-01: 200, 453 KB, 60 events to May 2027).
"""

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

from bs4 import BeautifulSoup, Tag

from src.etl.news.valencia_events.dates import date_tokens, parse_moment
from src.etl.news.valencia_events.dom import text_of
from src.etl.news.valencia_events.http import fetch_page, or_page_changed
from src.etl.news.valencia_events.jsonld import iter_jsonld_items, parse_amount
from src.etl.news.valencia_events.records import CITY_VALENCIA, build_record, clock_text
from src.utils.logging import get_logger
from src.utils.text import html_to_text

HOME_URL = "https://lococlub.es/"
SOURCE = "lococlub.es"
LABEL = "Loco Club"
VENUE = "Loco Club"
TILE_SELECTOR = "article.mec-event-article[data-href]"
FREE_TEXT = "Entrada libre"
# The labels that say the event is not a concert; every other one is a music genre, and a rock club's
# programme is music by construction: a band called "Talleres Molina" is no talk.
CATEGORY_RULES = (("mercadillos", "ferias"), ("party !", "fiestas"))
# The plugin puts the link of the artist's video between its doors-and-show line and the first word about the
# event, and in the lists the link took most of the excerpt: a link that starts among the first characters of a
# description is dropped (the record carries the page of the event); one further in is part of the text.
HEAD_CHARS = 140
_LINK = re.compile(r"https?://\S+")
_WIDE_SPACE = re.compile(r"[ \t]{2,}")
_SPACE_BEFORE_BREAK = re.compile(r"[ \t]+\n")
_BLANK = re.compile(r"\n{2,}")


def jsonld_events(soup: BeautifulSoup) -> dict[str, dict[str, Any]]:
    """The JSON-LD Events of the page by the URL they name, without its trailing slash."""
    events: dict[str, dict[str, Any]] = {}
    for node in iter_jsonld_items(soup):
        if node.get("@type") == "Event":
            events[str(node.get("url") or "").strip().rstrip("/")] = node
    return events


def tile_day_and_month(tile: Tag) -> tuple[int, int] | None:
    """``2 Dic`` → ``(2, 12)``; None when the label carries no day and month."""
    tokens = date_tokens(text_of(tile.select_one(".mec-start-date-label")))
    return (tokens[0].day, tokens[0].month) if tokens else None


def dated_on(moment: datetime, day: int, month: int) -> date | None:
    """The date of a tile read ``day``/``month`` when the JSON-LD start is ``moment``.

    The JSON-LD start is the tile's time plus the zone offset, so its date is
    the tile's, or the day after when that shift crosses midnight.
    """
    for candidate in (moment.date(), moment.date() - timedelta(days=1)):
        if (candidate.day, candidate.month) == (day, month):
            return candidate
    return None


def price_of(text: str) -> tuple[str, bool | None]:
    """The price text as the page prints it; ``Entrada libre`` and a price of exactly zero say free."""
    value = text.strip()
    if not value:
        return "", None
    if value.casefold() == FREE_TEXT.casefold():
        return value, True
    if parse_amount(value) == 0:
        return "Gratis", True
    return value, False


def category_of(labels: list[str]) -> str:
    """Vocabulary category from the tile's labels; ``música`` for a music genre and for a tile without labels."""
    folded = {label.casefold() for label in labels}
    return next((category for label, category in CATEGORY_RULES if label in folded), "música")


def without_head_links(text: str) -> str:
    """The description without the links that start among its first ``HEAD_CHARS`` characters; the whitespace around a dropped link closes up."""
    pieces: list[str] = []
    kept_from = 0
    for link in _LINK.finditer(text):
        if link.start() >= HEAD_CHARS:
            break
        pieces.append(text[kept_from : link.start()])
        kept_from = link.end()
    pieces.append(text[kept_from:])
    kept = _SPACE_BEFORE_BREAK.sub("\n", "".join(pieces))
    return _WIDE_SPACE.sub(" ", _BLANK.sub("\n", kept)).strip()


def parse(html: bytes) -> list[dict[str, Any]]:
    """Read the agenda tiles, dated with their JSON-LD block.

    Args:
        html: Raw body of the home page.

    Returns:
        Raw records in page order; a tile without a title, without its JSON-LD
        Event, or whose JSON-LD date is neither its date nor the day after is
        skipped (the year cannot be established).
    """
    soup = BeautifulSoup(html, "html.parser")
    events = jsonld_events(soup)
    records: list[dict[str, Any]] = []
    for tile in soup.select(TILE_SELECTOR):
        url = str(tile.get("data-href") or "").strip()
        title = text_of(tile.select_one(".mec-event-title"))
        node = events.get(url.rstrip("/"))
        day_and_month = tile_day_and_month(tile)
        if not url or not title or node is None or day_and_month is None:
            continue
        moment = parse_moment(node.get("startDate"))
        if moment is None:
            continue
        start = dated_on(moment, *day_and_month)
        if start is None:
            continue
        raw_offers = node.get("offers")
        offers: dict[str, Any] = raw_offers if isinstance(raw_offers, dict) else {}
        price_info, is_free = price_of(str(offers.get("price") or ""))
        labels = [text_of(label) for label in tile.select(".mec-label-normal")]
        content = tile.select_one(".mec-event-content[data-event-id]")
        records.append(
            build_record(
                source=SOURCE,
                title=title,
                url=url,
                start_date=start,
                date_text=text_of(tile.select_one(".mec-start-date-label")),
                start_time=clock_text(text_of(tile.select_one(".mec-event-time"))),
                category=category_of(labels),
                description=without_head_links(html_to_text(str(node.get("description") or ""))),
                venue=VENUE,
                city=CITY_VALENCIA,
                price_info=price_info,
                is_free=is_free,
                metadata={"labels": labels, "event_id": str(content.get("data-event-id") or "") if content else "", "jsonld_start": str(node.get("startDate") or ""), "default_category": "música"},
            )
        )
    return records


def fetch(logger: logging.Logger | None = None) -> list[dict[str, Any]]:
    """Fetch the home page once and return its concerts."""
    log = logger or get_logger(__name__)
    log.info(f"Fetching the Loco Club agenda from {HOME_URL}")
    records = or_page_changed(parse(fetch_page(HOME_URL)), HOME_URL, TILE_SELECTOR)
    log.info(f"Retrieved {len(records)} events from Loco Club")
    return records
