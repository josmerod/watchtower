"""16 Toneladas (València): the concerts of its programme.

`https://16toneladas.com/programacion` — HTML, one request (a Next.js page,
read as it is served). One card per concert (``div.group`` with an overlay
link to ``/events/<slug>``): the date line ``DIC · 04 · VIE · 22:00 h`` (the
month, the day, the weekday and the hour; the hour sits in a span that phones
hide), the title, the price as printed (``18€ / 22€``, ``Entrada libre``) and
a status (``Entradas``, ``Sold out``).

The card never prints the year, and the slug of its link is no date either (a
concert that moves keeps its old one). The weekday does say which year it is:
the year is the first of the fetch year and the two after it on which that
weekday falls on that day and month (see :func:`dates.year_of_weekday`), and a
card whose weekday fits none of them is skipped. On the page of 2026-12-01 the
rule dates all 68 cards and the list comes out in ascending order.

A plain HTTP client gets the data (verified 2026-12-01: 200, 543 KB, 68
concerts from 2026-12-01 to November 2027).
"""

import logging
from datetime import date
from typing import Any

from bs4 import BeautifulSoup, Tag

from src.etl.news.valencia_events.dates import month_number, weekday_number, year_of_weekday
from src.etl.news.valencia_events.dom import absolute_url, href_str, text_of
from src.etl.news.valencia_events.http import fetch_page, or_page_changed
from src.etl.news.valencia_events.records import CITY_VALENCIA, build_record, clock_text
from src.utils.logging import get_logger

BASE_URL = "https://16toneladas.com"
LISTING_URL = BASE_URL + "/programacion"
SOURCE = "16toneladas.com"
LABEL = "16 Toneladas"
VENUE = "16 Toneladas"
OVERLAY_SELECTOR = "div.group.relative > a.absolute.inset-0[aria-label]"
FREE_TEXT = "Entrada libre"
SOLD_OUT_TEXT = "Sold out"
_SEPARATOR = "·"


def date_line(card: Tag) -> tuple[str, str, str, str] | None:
    """``DIC · 04 · VIE · 22:00 h`` → ``("DIC", "04", "VIE", "22:00")``.

    Returns:
        Month, day, weekday and hour as the first paragraph of the card prints
        them; the hour is "" when the line has none. None when the card has no
        such line.
    """
    paragraph = card.select_one("p")
    parts = [text for text in paragraph.stripped_strings if text != _SEPARATOR] if paragraph is not None else []
    if len(parts) < 3:
        return None
    return parts[0], parts[1], parts[2], parts[3] if len(parts) > 3 else ""


def price_of(text: str) -> tuple[str, bool | None]:
    """The price as the card prints it; ``Entrada libre`` says free, and no text says nothing."""
    value = text.strip()
    if not value:
        return "", None
    if value.casefold() == FREE_TEXT.casefold():
        return value, True
    return value, False


def parse(html: bytes, fetch_day: date | None = None) -> list[dict[str, Any]]:
    """Read the concert cards, dated by their weekday.

    Args:
        html: Raw body of the programme page.
        fetch_day: The day of the fetch, from which the year is sought; the
            current day when None.

    Returns:
        Raw records in page order; a card with no date line, no title, or a
        weekday that fits no year is skipped.
    """
    soup = BeautifulSoup(html, "html.parser")
    first_year = (fetch_day or date.today()).year
    records: list[dict[str, Any]] = []
    for overlay in soup.select(OVERLAY_SELECTOR):
        card = overlay.parent
        if card is None:
            continue
        line = date_line(card)
        title = text_of(card.select_one("h3"))
        if line is None or not title:
            continue
        month_word, day_text, weekday_word, hour_text = line
        month = month_number(month_word)
        weekday = weekday_number(weekday_word)
        year = year_of_weekday(month, int(day_text), weekday, first_year) if month is not None and weekday is not None and day_text.isdigit() else None
        if year is None or month is None:
            continue
        price_info, is_free = price_of(text_of(card.select_one("h3 ~ p")))
        sold_out = any(text_of(span) == SOLD_OUT_TEXT for span in card.select("span"))
        records.append(
            build_record(
                source=SOURCE,
                title=title,
                url=absolute_url(href_str(overlay), BASE_URL),
                start_date=date(year, month, int(day_text)),
                date_text=f"{month_word} {_SEPARATOR} {day_text} {_SEPARATOR} {weekday_word}" + (f" {_SEPARATOR} {hour_text}" if hour_text else ""),
                start_time=clock_text(hour_text),
                category="música",  # a rock club's programme ("Buscar concierto o artista"), whatever a band's name says
                price_info=price_info,
                is_free=is_free,
                venue=VENUE,
                city=CITY_VALENCIA,
                metadata={"weekday": weekday_word, "status": SOLD_OUT_TEXT if sold_out else "", "default_category": "música"},
            )
        )
    return records


def fetch(logger: logging.Logger | None = None, fetch_day: date | None = None) -> list[dict[str, Any]]:
    """Fetch the programme once and return its concerts."""
    log = logger or get_logger(__name__)
    log.info(f"Fetching the 16 Toneladas programme from {LISTING_URL}")
    records = or_page_changed(parse(fetch_page(LISTING_URL), fetch_day), LISTING_URL, OVERLAY_SELECTOR)
    log.info(f"Retrieved {len(records)} concerts from 16 Toneladas")
    return records
