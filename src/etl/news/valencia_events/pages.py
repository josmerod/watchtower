"""The page of an event: the place its listing leaves out.

The agendas print a title, dates and a link, and often no venue: 189 of the 815 events of 2026-12-01
had no coordinates for that reason, 151 of them on the monthly agenda of Visit València. The event's
own page says where it takes place: on Visit València, «Lugar» (an address), the venue that leads the
address of its map, a pin, which «Categoría» the source files it under and which «Zona»; on the agenda
of the Ayuntamiento, «LUGAR: Sala Iturbi» and nothing else of a place.

Reading it is a second request per event, so a page is read once and remembered:
:class:`PageReader` keeps what it learned in ``event_pages.json`` next to the events and asks at
most :data:`PAGES_PER_RUN` pages a run, a second apart, the events that still need a place
first. A page that gave a place is never asked again; one that gave none is asked again after
:data:`NEGATIVE_TTL_DAYS`; an error or a refusal teaches nothing, is not written, and a refusal
(403, 429) ends the reading for the run.
"""

import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag

from src.etl.news.valencia_events.dates import date_from_iso, iso, madrid_now
from src.etl.news.valencia_events.geocode import clean_address, is_region, is_street
from src.etl.news.valencia_events.http import SourceBlockedError, fetch_page, pause
from src.etl.news.valencia_events.normalise import canonical_url, is_permanent
from src.etl.news.valencia_events.sources import SOURCE_BY_KEY
from src.etl.news.valencia_events.storage import write_text_atomic
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.logging import get_logger

PAGE_CACHE_FILE = "event_pages.json"
CACHE_VERSION = 1
# Pages read per run. The monthly agenda links to about a hundred distinct pages a month; at 40 a
# run (about a minute each, a second apart) the backlog clears in three runs and a run never turns
# into a crawl of the site. A lost cache is rebuilt in an afternoon, not in one burst.
PAGES_PER_RUN = 40
NEGATIVE_TTL_DAYS = 30
# The sources whose records link to an event page, and the host of these pages.
PAGE_HOSTS = {"visitvalencia.com": "visitvalencia.com", "visitvalencia.com/agenda-mensual": "visitvalencia.com", "valencia.es": "valencia.es"}

# The pin of the page lives in the Drupal settings object, as JSON; the expression reads it without
# parsing the whole object, which is large.
_PIN_RE = re.compile(r'"simple_markers":\s*(\[[^\]]*\])')
_NUMBER = r"-?\d+(?:\.\d+)?"
_LAT_LON_RE = re.compile(rf'"lat"\s*:\s*"?({_NUMBER})"?\s*,\s*"lng"\s*:\s*"?({_NUMBER})"?')
# "LUGAR: Sala Iturbi", the line of the place on an event page of the Ayuntamiento.
_AV_LUGAR_RE = re.compile(r"^\s*LUGAR:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class PageFacts:
    """What an event page says that its listing does not; empty fields mean the page said nothing."""

    address: str = ""
    venue: str = ""
    lat: float | None = None
    lon: float | None = None
    categories: tuple[str, ...] = ()
    title: str = ""
    zone: str = ""
    asked_at: str = ""

    @property
    def placed(self) -> bool:
        """Whether the page gave a place: an address, a venue or a pin."""
        return bool(self.address or self.venue or self.lat is not None)


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _meta(soup: BeautifulSoup, key: str) -> str:
    tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
    return _text(tag.get("content")) if tag else ""


def _details(soup: BeautifulSoup) -> dict[str, Tag]:
    """The «details-item» blocks of the page by their title: ``{"Lugar": block, ...}``."""
    blocks: dict[str, Tag] = {}
    for block in soup.select(".details-item"):
        title = block.select_one(".details-item__title")
        if title is not None:
            blocks.setdefault(_text(title.get_text()), block)
    return blocks


def _detail_text(block: Tag) -> str:
    """The text a «details-item» block prints under its title; "" when the block is empty."""
    text = block.select_one(".details-item__text")
    return _text(text.get_text()) if text is not None else ""


def _pin(html: bytes) -> tuple[float, float] | None:
    match = _PIN_RE.search(html.decode("utf-8", "replace"))
    if match is None:
        return None
    point = _LAT_LON_RE.search(match.group(1))
    if point is None:
        return None
    lat, lon = float(point.group(1)), float(point.group(2))
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def venue_of_map_address(text: str) -> str:
    """The venue that leads the address under the map of a page ("Roig Arena, Calle del Bombero
    Ramon Duart, 12, València"); "" when the address starts with the street or names only a place.

    The page writes the venue first when the place has a name; a street, a number, a city or the
    country are not a venue.
    """
    parts = [part.strip() for part in _text(text).split(",")]
    lead = parts[0]
    if not lead or is_street(lead) or is_region(lead) or re.fullmatch(r"[\d .-]+", lead):
        return ""
    return lead


def parse_page(html: bytes) -> PageFacts | None:
    """Read an event page of Visit València or of the agenda of the Ayuntamiento.

    Args:
        html: The body of the page.

    Returns:
        What the page says. Visit València: the address of «Lugar» cut at the country, the venue
        that leads the address of its map, its pin, its category terms, its own title (``og:title``)
        and its zone. The Ayuntamiento: the venue of «LUGAR:» and the title. None when the page is
        not an event page (the link is gone or leads elsewhere).
    """
    try:
        soup = BeautifulSoup(html or b"", "html.parser")
    except Exception:  # broad by design: a malformed body is a page that says nothing
        return None
    town = soup.select_one(".apartado-fecha-lugar")
    if town is not None:
        lugar = _AV_LUGAR_RE.search(town.get_text("\n"))
        return PageFacts(venue=_text(lugar.group(1)) if lugar else "", title=_meta(soup, "og:title"))
    if not soup.select(".details-item") and _meta(soup, "og:type") != "article":
        return None
    details = _details(soup)
    address = venue = zone = ""
    if "Lugar" in details:
        address = clean_address(_detail_text(details["Lugar"]).rstrip("."))
    map_address = soup.select_one(".simple-map .map__address")
    if map_address is not None:
        venue = venue_of_map_address(map_address.get_text())
    if "Zona" in details:
        zone = _detail_text(details["Zona"])
    categories: tuple[str, ...] = ()
    if "Categoría" in details:
        items = [_text(item.get_text()) for item in details["Categoría"].select(".field__item")]
        categories = tuple(term for term in items if term) or (_detail_text(details["Categoría"]),)
        categories = tuple(term for term in categories if term)
    lat, lon = _pin(html) or (None, None)
    return PageFacts(address=address, venue=venue, lat=lat, lon=lon, categories=categories, title=_meta(soup, "og:title"), zone=zone)


# A part of an address that places nothing new: a number, a postcode, with or without the city.
_NOTHING_NEW = re.compile(r"[\d\s./-]*\s*(?:valencia|valència)?")


def _says_no_more(address: str, venue: str) -> bool:
    """Whether an address says no more than the venue: the venue itself, a number, a postcode, the city ("FINCA EL RENEGADO S/N, 46315 Valencia")."""
    if not venue:
        return False
    return all(part.casefold() == venue.casefold() or bool(_NOTHING_NEW.fullmatch(part.casefold())) or is_region(part) for part in (part.strip() for part in address.split(",")))


def apply_page_facts(event: dict[str, Any], facts: PageFacts) -> tuple[float, float] | None:
    """Complete a raw record with what its page said; the pin of the page, when it has one.

    The listing's own words win: an address or a venue the record already carries is kept. What
    the page adds is marked in the metadata (``address_basis``, ``venue_basis`` = ``page``). An
    address that says no more than the venue ("FINCA EL RENEGADO S/N, 46315 Valencia" for that
    venue) is dropped: once is enough.
    """
    metadata = dict(event.get("metadata") or {})
    if facts.address and not str(event.get("address") or "").strip() and not _says_no_more(facts.address, facts.venue):
        event["address"] = facts.address
        metadata["address_basis"] = "page"
    if facts.venue and not str(event.get("venue") or "").strip():
        event["venue"] = facts.venue
        metadata["venue_basis"] = "page"
    if facts.zone:
        metadata["page_area"] = facts.zone  # the «Zona» of the page; normalise_record reads it when nothing else gives a zone
    else:
        metadata.pop("page_area", None)
    if facts.categories:
        metadata["page_categories"] = list(facts.categories)  # the «Categoría» of the page; normalise_record reads them when nothing else says the kind
    else:
        metadata.pop("page_categories", None)
    event["metadata"] = metadata
    return (facts.lat, facts.lon) if facts.lat is not None and facts.lon is not None else None


# --- the reader --------------------------------------------------------------------------------------

Pages = dict[str, PageFacts]


def page_wanted(event: Mapping[str, Any]) -> bool:
    """Whether an event has a page to read: the two agendas of Visit València and the agenda of the Ayuntamiento link to their own event pages."""
    host = PAGE_HOSTS.get(str(event.get("source") or ""))
    return host is not None and urlsplit(str(event.get("url") or "")).netloc.lower().removeprefix("www.") == host


def page_name(event: Mapping[str, Any], url: str) -> str:
    """What names the page of an event in the log: the title of the event, else the slug of its link; never the address (T-446)."""
    return _text(event.get("title")) or url.rstrip("/").rsplit("/", 1)[-1] or "an event without a title"


def source_label(event: Mapping[str, Any]) -> str:
    """The label of the source of ``event``, as the registry of the sources holds it; its key when the registry does not know it."""
    key = str(event.get("source") or "")
    source = SOURCE_BY_KEY.get(key)
    return source.label if source is not None else key


def asked_url(canonical: str) -> str:
    """The link to ask: the page keeps one form of a link (without ``www.``), and the certificate of valencia.es names ``www.valencia.es`` alone."""
    parts = urlsplit(canonical)
    return urlunsplit((parts.scheme, "www." + parts.netloc, parts.path, "", ""))


def _priority(event: Mapping[str, Any], today: date) -> tuple[int, int, int, str]:
    """What makes an event's page worth reading first: no place yet, still to come, not a permanent offer, soonest."""
    placed = bool(_text(event.get("venue")) or _text(event.get("address")))
    start = date_from_iso(event.get("start_date"))
    last = date_from_iso(event.get("end_date")) or start
    permanent = is_permanent(str(event.get("source") or ""), start, last, _text(event.get("date_text")), _text(event.get("title")))
    return (placed, last is not None and last < today, permanent, str(event.get("start_date") or ""))


def _expired(facts: PageFacts, now: datetime) -> bool:
    """Whether a page that gave no place is old enough to be asked again.

    The stamp of the cache is read through ``read_stamp()``: one without its zone is UTC, and never meets the aware clock as a naive value (T-460).
    """
    try:
        asked_at = in_utc(read_stamp(facts.asked_at))
    except (TypeError, ValueError):
        return True
    return now - asked_at >= timedelta(days=NEGATIVE_TTL_DAYS)


def load_pages(path: Path) -> Pages:
    """Read the cache; an absent, unreadable or malformed file means nothing is known yet."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        return {}
    clean: Pages = {}
    for key, entry in pages.items():
        if not isinstance(entry, dict) or not isinstance(key, str):
            continue
        key = canonical_url(key)  # as written by this module; a hand-edited file may keep "www." or a trailing slash
        lat, lon = entry.get("lat"), entry.get("lon")
        if not (lat is None or isinstance(lat, (int, float))) or not (lon is None or isinstance(lon, (int, float))):
            continue
        categories = entry.get("categories")
        clean[key] = PageFacts(
            address=str(entry.get("address") or ""),
            venue=str(entry.get("venue") or ""),
            lat=float(lat) if lat is not None else None,
            lon=float(lon) if lon is not None else None,
            categories=tuple(str(term) for term in categories) if isinstance(categories, list) else (),
            title=str(entry.get("title") or ""),
            zone=str(entry.get("zone") or ""),
            asked_at=str(entry.get("asked_at") or ""),
        )
    return clean


class PageReader:
    """Reads the pages of the events of a run within a budget, asking no page twice.

    What the run learned is written to the cache file by :meth:`save`.
    """

    def __init__(self, cache_path: Path, *, logger: logging.Logger | None = None, budget: int = PAGES_PER_RUN, now: Callable[[], datetime] | None = None):
        self.cache_path = cache_path
        self.logger = logger or get_logger(__name__)
        self._budget = budget
        self._now = now or madrid_now
        self._pages = load_pages(cache_path)
        self.asked = 0
        self.placed = 0
        self.failed: list[str] = []
        self.refused = ""

    def __len__(self) -> int:
        """The pages the cache knows, the ones that gave no place included."""
        return len(self._pages)

    def facts(self, url: Any) -> PageFacts | None:
        """What the page at ``url`` said when it was read; None when it was not read (yet)."""
        return self._pages.get(canonical_url(url))

    def _refuse(self, why: str) -> None:
        if not self.refused:
            self.refused = f"{why} No page of that host is asked again in this run; the events left take what their record says."
            self.logger.warning(self.refused)

    def _to_ask(self, url: str, now: datetime) -> bool:
        """A page not read yet, or one whose reading gave no place long enough ago."""
        facts = self._pages.get(url)
        return facts is None or (not facts.placed and _expired(facts, now))

    def read(self, events: Iterable[Mapping[str, Any]]) -> None:
        """Read the pages not read yet of ``events``, the most useful first, up to the budget of the run."""
        now = self._now()
        best: dict[str, tuple[tuple[int, int, int, str], Mapping[str, Any]]] = {}  # each page with the rank of its most useful event, and that event
        for event in events:
            if not page_wanted(event):
                continue
            url = canonical_url(event.get("url"))
            rank = _priority(event, now.date())
            if url not in best or rank < best[url][0]:
                best[url] = (rank, event)
        todo = sorted((rank, url) for url, (rank, _) in best.items() if self._to_ask(url, now))
        for _, url in todo[: max(0, self._budget - self.asked)]:
            pause()
            try:
                body = fetch_page(asked_url(url))
            except SourceBlockedError as error:
                detail = f" (Retry-After: {error.retry_after})" if error.retry_after else ""
                self._refuse(f"{urlsplit(url).netloc} answered HTTP {error.status_code or 'with a refusal earlier in this run'}{detail} for an event page.")
                break
            except requests.RequestException as error:
                self.failed.append(url)
                # The type of the error alone: its message may quote an address (T-397). The page by the title of its event and
                # the source by its label: never the address (T-446)
                event = best[url][1]
                self.logger.warning(f"Could not read the event page «{page_name(event, url)}» ({source_label(event)}): {type(error).__name__}")
                continue
            facts = parse_page(body) or PageFacts()
            self._pages[url] = replace(facts, asked_at=iso(now))
            self.asked += 1
            if facts.placed:
                self.placed += 1
            else:
                self.logger.info(f"  {url}: the page names no place")

    def save(self) -> bool:
        """Write what the run learned to the cache file; False when nothing was learned."""
        if not self.asked:
            return False
        payload = {"version": CACHE_VERSION, "updated_at": iso(self._now()), "pages": {url: asdict(facts) for url, facts in sorted(self._pages.items())}}
        write_text_atomic(self.cache_path, json.dumps(payload, indent=2, ensure_ascii=False))
        return True
