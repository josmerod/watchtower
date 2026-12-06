"""Meetup.com events in València: the JSON-LD the search page embeds, with the static cards as fallback.

Moved from ``valencia_events_etl.py`` (T-143): the URL, the headers, the parsers
and the records are the ones that ran before. One thing changed (T-219): the
page is read through the shared HTTP helper and a failure is no longer
swallowed. The source used to catch every error and return nothing, so a dead
network or a refused host read as "no events published" in the status file.
Now a 403/429 propagates as ``SourceBlockedError``, any other failure as the
exception it is, and a 200 whose page shows neither structured data nor an
event card raises ``PageChangedError``. Nothing is returned as "empty" unless
the page still embeds its data and lists no event. The one header that is not
the one that ran before is the User-Agent: since T-418 the page is asked for
under the project's own agent, which read the same events on 2026-12-06.
"""

import logging
from typing import Any

from bs4 import BeautifulSoup

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news.valencia_events.dates import to_iso_date
from src.etl.news.valencia_events.dom import href_str, is_meetup_date_text
from src.etl.news.valencia_events.http import PageChangedError, fetch_page
from src.etl.news.valencia_events.jsonld import iter_jsonld_items, jsonld_location, jsonld_offers, jsonld_venue
from src.utils.logging import get_logger

FIND_URL = "https://www.meetup.com/es-ES/find/?location=es--Valencia&source=EVENTS"
SOURCE = "meetup.com"
MAX_EVENTS = 20
# The two places the page has always kept its events.
LISTING = "JSON-LD Event or event card"


def _jsonld_events(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """The schema.org Events the page embeds: full ISO startDate/endDate (UTC) plus name/url/description."""
    events: list[dict[str, Any]] = []
    for node in iter_jsonld_items(soup):
        if node.get("@type") != "Event" or not str(node.get("name") or "").strip():
            continue
        title = str(node.get("name")).strip()
        offers = jsonld_offers(node)
        events.append(
            {
                "title": title,
                "url": str(node.get("url") or ""),
                "date_text": str(node.get("startDate") or ""),
                "start_date": to_iso_date(node.get("startDate")),
                "end_date": to_iso_date(node.get("endDate")),
                "category": "meetup",
                "description": str(node.get("description") or "").strip(),
                "source": SOURCE,
                "venue": jsonld_venue(node),
                "price_info": str(offers.get("price_info") or ""),
                "is_free": offers.get("is_free"),
                "metadata": {
                    "location": jsonld_location(node),
                    "offers_availability": str(offers.get("offers_availability") or ""),
                    "offers_url": str(offers.get("offers_url") or ""),
                },
            }
        )
    return events


def _card_events(soup: BeautifulSoup, log: logging.Logger) -> list[dict]:
    """The static event cards, for a page without its structured data. The cards render client-side, so this is a fallback."""
    events: list[dict] = []
    for card in soup.find_all("div", {"data-testid": "event-card"})[:MAX_EVENTS]:
        try:
            title_element = card.find("h3") or card.find("h2")
            title = title_element.text.strip() if title_element else ""
            if not title:
                continue
            date_element = card.find("time") or card.find(  # type: ignore[call-overload]  # bs4 accepts name+string together at runtime; stubs force string=None when name is given
                "span",
                string=is_meetup_date_text,
            )
            date_text = date_element.get("datetime", "") if date_element else ""
            if not date_text and date_element:
                date_text = date_element.text.strip()
            link = card.find("a")
            event_url = ""
            if link and "href" in link.attrs:
                href = href_str(link)
                event_url = f"https://meetup.com{href}" if href.startswith("/") else href
            desc_element = card.find("p")
            description = desc_element.text.strip() if desc_element else ""
            # A hint for the category; the normaliser decides.
            lowered = title.lower()
            category = (
                "tecnología"
                if any(word in lowered for word in ("tech", "tecnología", "programming", "desarrollo"))
                else "música"
                if any(word in lowered for word in ("música", "music", "concierto"))
                else "meetup"
            )
            events.append({"title": title, "url": event_url, "date_text": date_text, "category": category, "description": description, "source": SOURCE})
        except Exception as e:  # broad by design: BeautifulSoup DOM extraction from messy external HTML
            # The type of the error alone: its message may quote an address (T-397).
            log.error(f"Error parsing Meetup event: {type(e).__name__}")
            continue
    return events


def listing_present(soup: BeautifulSoup) -> bool:
    """The page still keeps its events somewhere: a JSON-LD block or an event card."""
    return bool(soup.select('script[type="application/ld+json"]') or soup.select("[data-testid='event-card']"))


def parse(html: bytes, logger: logging.Logger | None = None) -> list[dict]:
    """Read the events of the search page; [] when its structured data is there and lists nothing.

    Raises:
        PageChangedError: The page shows neither structured data nor an event card.
    """
    log = logger or get_logger(__name__)
    soup = BeautifulSoup(html, "html.parser")
    events = _jsonld_events(soup)
    if events:
        log.info(f"Found {len(events)} events from Meetup.com JSON-LD")
        return events[:MAX_EVENTS]
    events = _card_events(soup, log)
    if events or listing_present(soup):
        log.info(f"Found {len(events)} events from Meetup.com")
        return events
    raise PageChangedError(FIND_URL, LISTING)


def fetch_events(logger: logging.Logger | None = None) -> list[dict]:
    """Fetch events from Meetup.com for Valencia.

    Raises:
        SourceBlockedError: The host answered 403 or 429 (or had already): it is left alone.
        requests.RequestException: The page could not be read.
        PageChangedError: The page answered but no longer shows its events.
    """
    log = logger or get_logger(__name__)
    log.info("Fetching events from Meetup.com")
    return parse(fetch_page(FIND_URL, user_agent=WATCHTOWER_USER_AGENT), log)
