"""The culture agenda of the Universitat Politècnica de València: the feed of its Casa del Estudiante (T-264).

`https://calum.upv.es/actividades/tema/cultura-y-exposiciones/feed` — RSS 2.0,
one request. The feed mixes articles and events: an item is an event when its
body opens with the block ``Cuándo: ... Dónde: ...``. The block gives the day or
the span as written (``16 de noviembre, 00:00 - 18 de noviembre de 2026, 23:59``,
with an en dash), a clock when it has one (``9 de noviembre de 2026, 17:31``) and
the place (``UPV-Casa del Estudiante``); the rest of the body is the description.
An item without the block is an article and gives no record. Verified live on
2026-12-01: 200, 140 KB, 10 items, 2 with the block, both over by then (9 and
16 to 18 November); the other 8 carry no date in the feed.

A feed is a listing the parser can see empty: no dated item means "no event
published", reported as empty, not failed (unlike a page of cards, see
``http.or_page_changed``). Only a body that is not an RSS channel is reported
as changed. The feed names no category: its theme is culture and exhibitions,
so a record whose words say nothing else is ``arte``.

A plain HTTP client gets the feed. No API key.
"""

import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, time
from typing import Any

from bs4 import BeautifulSoup, Tag

from src.etl.news.valencia_events.categories import fold
from src.etl.news.valencia_events.dates import parse_clock, parse_written_range
from src.etl.news.valencia_events.dom import text_of
from src.etl.news.valencia_events.http import PageChangedError, fetch_page
from src.etl.news.valencia_events.records import CITY_VALENCIA, build_record
from src.utils.text import html_to_text

FEED_URL = "https://calum.upv.es/actividades/tema/cultura-y-exposiciones/feed"
SOURCE = "calum.upv.es/cultura"
LABEL = "UPV · cultura y exposiciones"
DEFAULT_CATEGORY = "arte"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
_WHEN = "cuando"
_WHERE = "donde"
# The sides of a span, as the block prints them: "16 de noviembre, 00:00 - 18 de noviembre de 2026, 23:59" (an en dash, with
# spaces around it). A dash inside a date ("16-18 de noviembre") or a clock ("10:00-14:00") has no spaces around it and keeps
# the text whole.
_SIDES = re.compile(r"\s+[–—-]\s+")
_CLOCK = re.compile(r"\d{1,2}:\d{2}")
# What the block prints for a span of whole days.
_START_OF_DAY = time(0, 0)
_END_OF_DAY = time(23, 59)
_BLOCKS = frozenset({"br", "p", "div", "ul", "ol", "li", "h1", "h2", "h3", "h4", "table", "blockquote", "hr"})
_UPV_PREFIX = re.compile(r"^\s*upv\s*[-–:]\s*", re.IGNORECASE)


def _after_label(strong: Tag, label: str) -> str:
    """The text that follows ``<strong>Cuándo:</strong>`` (or ``Dónde``) up to the next line or block; "" for another label."""
    if fold(text_of(strong)).rstrip(":").strip() != label:
        return ""
    parts: list[str] = []
    for node in strong.next_siblings:
        if isinstance(node, Tag):
            if node.name in _BLOCKS:
                break
            parts.append(text_of(node))
        else:
            parts.append(str(node))
    return " ".join(" ".join(parts).split())


def split_when(when: str) -> tuple[date | None, date | None, str, str]:
    """Read the «Cuándo» of a block: ``(start, end, start_clock, end_clock)``.

    The clocks go out before the dates are read: ``00:00 - 18 de noviembre`` (an
    en dash between) reads as days 0 and 18 of the month otherwise (the
    shared-month pattern of ``dates``), and the first day takes the year before. A span printed from the
    start of a day to the end of another is a span of whole days: no clock.
    """
    text = " ".join(when.split())
    clocks = [parse_clock(clock) for clock in _CLOCK.findall(text)]
    start, end = parse_written_range(" – ".join(_CLOCK.sub("", side).strip(" ,") for side in _SIDES.split(text)))
    first = next((clock for clock in clocks if clock), None)
    last = next((clock for clock in reversed(clocks) if clock), None)
    if first is None or (len(clocks) > 1 and first == _START_OF_DAY and last == _END_OF_DAY):
        return start, end, "", ""
    start_clock = first.strftime("%H:%M")
    # The end clock is kept when it follows the start on the day, or falls on a later day whatever it is; one before the start on the
    # same day runs past midnight and the block does not say which day it ends: no end clock then.
    later_day = end is not None and start is not None and end > start
    end_clock = last.strftime("%H:%M") if last and len(clocks) > 1 and (last > first or later_day) else ""
    return start, end, start_clock, end_clock


def venue_of(where: str) -> str:
    """The place as the block names it, without the prefix of the site ("UPV-Casa del Estudiante" → "Casa del Estudiante")."""
    return _UPV_PREFIX.sub("", where).strip() or where.strip()


def read_item(item: ET.Element) -> dict[str, Any] | None:
    """One ``item`` of the feed as a raw record; None for an article (no «Cuándo/Dónde» block) or a day it cannot date."""
    title = " ".join(str(item.findtext("title") or "").split())
    content = next((child.text or "" for child in item if child.tag == CONTENT), item.findtext("description") or "")
    soup = BeautifulSoup(content, "html.parser")
    when = where = ""
    for strong in soup.find_all("strong"):
        when = when or _after_label(strong, _WHEN)
        where = where or _after_label(strong, _WHERE)
    if not when:
        return None
    start, end, start_clock, end_clock = split_when(when)
    if start is None:
        return None
    for strong in soup.find_all("strong"):
        if fold(text_of(strong)).rstrip(":").strip() in (_WHEN, _WHERE) and strong.parent is not None:
            strong.parent.decompose()
            break
    return build_record(
        source=SOURCE,
        title=title,
        url=str(item.findtext("link") or "").strip(),
        start_date=start,
        end_date=end,
        date_text=when,
        start_time=start_clock,
        end_time=end_clock,
        venue=venue_of(where),
        city=CITY_VALENCIA,
        description=html_to_text(str(soup)),
        metadata={"default_category": DEFAULT_CATEGORY, "where": where, "published": str(item.findtext("pubDate") or "").strip(), "terms": [str(term.text or "").strip() for term in item.findall("category")]},
    )


def parse(body: bytes) -> list[dict[str, Any]]:
    """Read the items of the feed that are events, in the order of the feed.

    Args:
        body: Raw body of the feed.

    Returns:
        Raw records in the shape the composer reads; empty when the feed has no
        dated item.

    Raises:
        PageChangedError: The body is not an RSS channel.
    """
    try:
        root = ET.fromstring(body or b"")
    except ET.ParseError as error:
        raise PageChangedError(FEED_URL, "an RSS feed") from error
    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        raise PageChangedError(FEED_URL, "an RSS channel")
    records = [record for record in (read_item(item) for item in channel.findall("item")) if record is not None]
    return records


def fetch(logger: logging.Logger | None = None) -> list[dict[str, Any]]:
    """Fetch the feed once and return its events."""
    log = logger or logging.getLogger(__name__)
    log.info(f"Fetching the culture agenda of the UPV from {FEED_URL}")
    records = parse(fetch_page(FEED_URL))
    log.info(f"Retrieved {len(records)} event(s) from the culture feed of the UPV")
    return records
