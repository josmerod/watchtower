"""FilmAffinity cartelera: every cinema FilmAffinity lists for the city of València, and the ring it adds.

Kinépolis answers 403 to every client but a browser, Cinesa parks requests in a waiting room, and the
ABC, Yelmo and Ocine sites are single-page apps whose sessions only arrive through scripts.
FilmAffinity republishes all of them on one server-rendered page per cinema, with the version and the
format of the cinemas' own feeds, so it is the one plain-HTTP route to those cinemas.

Which cinemas are read is FilmAffinity's say, not a list kept by hand. The index of the province
(``theaters.php?state=ES-V``) groups every cinema under its city; the group of ``CITY`` is read whole,
and nothing of the other groups:

- a cinema the index badges as closed is left out;
- a cinema whose own site is read first hand (``babel``, ``filmoteca``) is left out too: that listing
  wins, and a session read twice would be listed twice;
- the four multiplexes around the city that the first version read (Paterna, Aldaia, Alfafar,
  Xirivella) are kept after the city. Nothing else of the comarca is added.

When the index cannot be read the city is ``CITY_LISTINGS``, the group as the index listed it on
2026-11-30, and the index comes back in the results as a listing that did not answer, so the tab
names it.

One more page is read, ``RELEASES``: the list of the films on release in Spain, where FilmAffinity
prints the day each came out. It is the only page any source publishes that says when a film was
released, and the ETL joins it to the sessions by movie id (``cinema_sessions_etl``).

The cinema page is read for what it is, a second-hand listing:

- ``data-sess-date`` is the session day. The day labels next to it ("Hoy", "Mañana", a bare weekday) are
  printed for the first rows of the feed and are wrong whenever the feed still starts on yesterday: they
  are not read.
- A start-time link may go through an affiliate redirect; the ticketing address it wraps is what gets
  stored.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup, Tag

from src.etl.cinema.common import Listing, ListingResult, SourceUnavailable, attr_of, clock_time, http_url, make_session, read_listings, spanish_month, split_title, text_of
from src.utils.logging import get_logger

logger = get_logger(__name__)

SOURCE = "filmaffinity.com"

_SHOWTIMES = "https://www.filmaffinity.com/es/theater-showtimes.php?id="

# The index of the province, which lists every cinema under its city. It is one of the pages of a run.
INDEX = Listing(url="https://www.filmaffinity.com/es/theaters.php?state=ES-V", key="theaters", name="FilmAffinity · cines de València")

# The city whose cinemas are read, as the index spells it in the heading of their group.
CITY = "Valencia"

# The cinemas of the city whose own site is read first hand, by theatre id: Cines Babel and the
# Filmoteca, which the index lists as Teatro Rialto.
FIRST_PARTY_IDS = frozenset({"296", "825"})

# The city group as the index listed it on 2026-11-30, without the cinema it badges as closed: what is
# read when the index cannot be. The address is the one the index prints.
CITY_LISTINGS: tuple[Listing, ...] = (
    Listing(url=f"{_SHOWTIMES}516", key="516", name="Abc El Saler", city="València", address="Centro Comercial El Saler-av.autopista Del Saler,16"),
    Listing(url=f"{_SHOWTIMES}543", key="543", name="Abc Park", city="València", address="Roger De Lauria,21"),
    Listing(url=f"{_SHOWTIMES}500", key="500", name="Autocine Star", city="València", address="Carretera Del Riu, 407"),
    Listing(url=f"{_SHOWTIMES}296", key="296", name="Cines Babel", city="València", address="Calle Vicente Sancho Tello, 10"),
    Listing(url=f"{_SHOWTIMES}507", key="507", name="Cines Lys", city="València", address="Paseo Ruzafa, 3"),
    Listing(url=f"{_SHOWTIMES}294", key="294", name="Cinestudio D´or", city="València", address="Calle Almirante Cadarso, 31"),
    Listing(url=f"{_SHOWTIMES}450", key="450", name="Ocine Aqua", city="València", address="C. C. Aqua, C/ Menorca Esq. Luis Bolinches, s/n"),
    Listing(url=f"{_SHOWTIMES}825", key="825", name="Teatro Rialto (Filmoteca IVAC)", city="València", address="Plaça de l'Ajuntament, 17"),
    Listing(url=f"{_SHOWTIMES}503", key="503", name="Yelmo Cines Mercado de Campanar", city="València", address="C.c. Mercado Del Campanar Avda. Tirso Molina,16"),
)

# The multiplexes around the city, by theatre id: in no city group of the index that is read. ``name``
# and ``city`` stand in for a page that stops printing its heading or its address. Read since the first
# version and kept; the rest of the comarca is one line each and is not wanted.
RING_LISTINGS: tuple[Listing, ...] = (
    Listing(url=f"{_SHOWTIMES}295", key="295", name="Kinépolis Valencia", city="Paterna"),
    Listing(url=f"{_SHOWTIMES}291", key="291", name="Cinesa Bonaire", city="Aldaia"),
    Listing(url=f"{_SHOWTIMES}536", key="536", name="Cines Mn4", city="Alfafar"),
    Listing(url=f"{_SHOWTIMES}519", key="519", name="ABC Gran Turia", city="Xirivella"),
)

# The films on release in Spain, each under the day it came out: the one page any source publishes
# that says when a film was released. It is one of the pages of a run.
RELEASES = Listing(url="https://www.filmaffinity.com/es/cat_new_th_es.html", key="releases", name="FilmAffinity · fechas de estreno")

_YEAR = re.compile(r"\b(\d{4})\b")
_MINUTES = re.compile(r"(\d{1,3})")
_CUT_OFF = re.compile(r"\s*(?:\.\.\.|…)\s*$")
_RELEASE_DAY = re.compile(r"(\d{1,2})\s+(\S+)")
_FILM_ID = re.compile(r"/film(\d+)\.html")


@dataclass(frozen=True)
class Releases:
    """The release dates of the films on release, by movie id and by title.

    ``by_title`` has a title only while the films on release have one date under it: two films that
    share a title and a date are one film spelled two ways, and two that share a title and nothing
    else name neither.
    """

    by_id: dict[str, str] = field(default_factory=dict)
    by_title: dict[str, str] = field(default_factory=dict)


def _release_day(text: str, reference: date) -> str:
    """Read a release date printed without its year, "27 nov.", against the day the page is read.

    A film on release came out on or before the day the page is read, so of the three years that
    print the same day and month the latest one that is not in the future is the one: "25 dic." read
    in January is last December, not the one eleven months ahead.
    """
    match = _RELEASE_DAY.search(text)
    if not match:
        return ""
    month = spanish_month(match.group(2))
    if not month:
        return ""
    candidates: list[date] = []
    for year in (reference.year - 1, reference.year, reference.year + 1):
        with suppress(ValueError):
            candidates.append(date(year, month, int(match.group(1))))
    if not candidates:
        return ""
    released = [candidate for candidate in candidates if candidate <= reference]
    return (max(released) if released else min(candidates)).isoformat()


def parse_releases(html: str | bytes, reference: date) -> Releases:
    """Read the list of the films on release into their Spanish release dates.

    Args:
        html: The list page.
        reference: The day the page is read; the dates carry no year.

    Returns:
        The release dates by movie id and by title.

    Raises:
        SourceUnavailable: When the page is not the list of the films on release (bot check, error
            page, redesign), or when it gives no date at all: a list that lost its dates is not believed.
    """
    soup = BeautifulSoup(html, "html.parser")
    entries = soup.select("div.col[data-movie-id]")
    if not entries or "filmaffinity" not in text_of(soup.title).lower():
        raise SourceUnavailable(f"{RELEASES.url}: not the list of the films on release")
    by_id: dict[str, str] = {}
    dates_under_title: dict[str, set[str]] = {}
    for entry in entries:
        title = " ".join(text_of(entry.select_one("a.movie-title")).split())
        day = _release_day(text_of(entry.select_one("div.release-corner small.release-text")), reference)
        if title and day:
            by_id[attr_of(entry, "data-movie-id")] = day
            dates_under_title.setdefault(title.casefold(), set()).add(day)
    if not by_id:
        raise SourceUnavailable(f"{RELEASES.url}: no release date on the list")
    return Releases(by_id, {title: next(iter(days)) for title, days in dates_under_title.items() if len(days) == 1})


def read_releases(fetcher: Any, reference: date) -> tuple[Releases, ListingResult]:
    """Read the list of the films on release, once.

    Returns:
        The release dates, empty when the page could not be read, and the result of the page: its
        ``error`` says why it could not.
    """
    result = ListingResult(listing=RELEASES, cinema=RELEASES.name)
    try:
        return parse_releases(fetcher.get(RELEASES.url), reference), result
    except SourceUnavailable as exc:
        result.error = str(exc).removeprefix(RELEASES.url).strip(": ")
    except Exception as exc:  # broad by design: reported like any page that is not the one expected, and the run goes on
        logger.warning("filmaffinity: the list of the films on release could not be parsed: %s: %s", type(exc).__name__, exc)
        result.error = f"parse error ({type(exc).__name__})"
    return Releases(), result


def movie_id_of(film_url: str) -> str:
    """The movie id in the address of a film page, "…/film766877.html" giving "766877"; "" for any other address."""
    match = _FILM_ID.search(film_url or "")
    return match.group(1) if match else ""


def parse_index(html: str | bytes, city: str = CITY) -> list[Listing]:
    """Read the index of the province into the cinemas of one city, in the order the index prints them.

    Args:
        html: The index page.
        city: The city as the index spells it in the heading of its group.

    Returns:
        One listing per cinema of the city that is open, with the name and the address the index prints.

    Raises:
        SourceUnavailable: When the page is not the index of the cinemas (bot check, error page,
            redesign), or when it lists no cinema for ``city``: an index that lost the city is not
            believed, and the caller reads the city it already knows.
    """
    soup = BeautifulSoup(html, "html.parser")
    if not soup.select("div.city-group div.row[data-theater-id]") or "filmaffinity" not in text_of(soup.title).lower():
        raise SourceUnavailable(f"{INDEX.url}: not the index of the cinemas")
    listings: list[Listing] = []
    for group in soup.select("div.city-group"):
        heading = group.select_one(".card-header")
        if heading is None or text_of(heading).casefold() != city.strip().casefold():
            continue
        for row in group.select("div.row[data-theater-id]"):
            link = row.select_one("a.theater-name[href]")
            url = http_url(attr_of(link, "href"))
            if not url or row.select_one(".badge.closed") is not None:
                continue
            listings.append(Listing(url=url, key=attr_of(row, "data-theater-id"), name=text_of(link) or attr_of(link, "title"), city=city.strip(), address=text_of(row.select_one("em"))))
    if not listings:
        raise SourceUnavailable(f"{INDEX.url}: no cinema listed for {city}")
    return listings


def cinema_listings(city: Sequence[Listing]) -> list[Listing]:
    """The cinema pages to read for a city as the index lists it: its cinemas less the ones read first hand, then the ring.

    A cinema of the ring that the index moves into the city is read once, as a cinema of the city.
    """
    pages = [listing for listing in city if listing.key not in FIRST_PARTY_IDS]
    listed = {listing.key for listing in pages}
    pages.extend(listing for listing in RING_LISTINGS if listing.key not in listed)
    return pages


def _where_of(soup: BeautifulSoup, listing: Listing) -> tuple[str, str]:
    """Read the street and the city from the address block, when the page has one."""
    block = soup.select_one("div.th-data div.street")
    if block is None:
        return listing.address, listing.city
    street = text_of(block.find("div"))
    for fragment in block.find_all(string=True, recursive=False):
        city = fragment.strip().strip(",").strip()
        if city:
            return street, city
    return street, listing.city


def _films_of(soup: BeautifulSoup) -> dict[str, dict[str, Any]]:
    """The film cards of the page by movie id: where a showtime block takes its film page, year and director."""
    films: dict[str, dict[str, Any]] = {}
    for card in soup.select("div.fa-content-card.movie[id^=m-]"):
        link = card.select_one(".mc-title a[href]")
        if link is None:
            continue
        year = _YEAR.search(text_of(card.select_one(".mc-year")))
        director = card.select_one(".mc-director")
        names = [text_of(name) for name in director.select("a")] if director is not None else []
        films[attr_of(card, "id")[2:]] = {
            "title": text_of(link),
            "film_url": http_url(attr_of(link, "href")),
            "year": int(year.group(1)) if year else None,
            # The feed cuts a long list short with "Fawn Veerasunthorn ...": the dots are not a name.
            "director": _CUT_OFF.sub("", ", ".join(names) if names else text_of(director)),
        }
    return films


def _direct_url(href: str) -> str:
    """Unwrap the affiliate redirect some start-time links go through, to the ticketing address it hides."""
    parsed = urlparse(href)
    if (parsed.hostname or "").endswith("awin1.com"):
        target = parse_qs(parsed.query).get("ued", [""])[0]
        if target.startswith(("https://", "http://")):
            return target
    return href


def parse(html: str | bytes, listing: Listing, reference: date) -> list[dict[str, Any]]:
    """Read one cinema page into session dictionaries.

    Args:
        html: The cinema's cartelera page.
        listing: The cinema page being read.
        reference: Unused: every row carries its own ISO date.

    Returns:
        The sessions of the page, block by block, each with the version and the format of its block title.

    Raises:
        SourceUnavailable: When the page is not a cinema cartelera (bot check, error page, redesign).
    """
    del reference
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one("h1#main-title")
    if heading is None or "filmaffinity" not in text_of(soup.title).lower():
        raise SourceUnavailable(f"{listing.url}: not a cinema cartelera page")
    cinema = text_of(heading) or listing.name
    street, city = _where_of(soup, listing)
    films = _films_of(soup)

    sessions: list[dict[str, Any]] = []
    for block in soup.select("div.movie-showtimes-n[data-m-id]"):
        try:
            sessions.extend(_sessions_of_block(block, cinema, city, street, films))
        except Exception as exc:  # broad by design: one malformed block must not sink the other films
            logger.warning("filmaffinity: skipped a film block of %s: %s: %s", listing.key, type(exc).__name__, exc)
    return sessions


def _sessions_of_block(block: Tag, cinema: str, city: str, street: str, films: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The sessions of one showtime block: one film in one version and one format."""
    title, version, format_name = split_title(text_of(block.select_one(".mv-title .fs-5")))
    film = films.get(attr_of(block, "data-m-id"), {})
    minutes = _MINUTES.search(text_of(block.select_one(".mv-title .runtime")))

    sessions: list[dict[str, Any]] = []
    for row in block.select("div.row[data-sess-date]"):
        day = attr_of(row, "data-sess-date")
        for link in row.select("div.sess-times a[href]"):
            record = make_session(
                title=title or str(film.get("title", "")),
                cinema=cinema,
                city=city,
                day=day,
                time=clock_time(text_of(link)),
                source=SOURCE,
                version=version,
                format=format_name,
                address=street,
                room=attr_of(link, "title"),
                ticket_url=_direct_url(http_url(attr_of(link, "href"))),
                film_url=str(film.get("film_url", "")),
                duration_min=int(minutes.group(1)) if minutes else None,
                year=film.get("year"),
                director=str(film.get("director", "")),
            )
            if record:
                sessions.append(record)
    return sessions


def fetch(fetcher: Any, reference: date) -> list[ListingResult]:
    """Read the index of the province, then every cinema page, one request each.

    Returns:
        The index as a result of its own, then one result per cinema page in the order they were read.
        When the index could not be read its ``error`` says why and the city is ``CITY_LISTINGS``.
    """
    index = ListingResult(listing=INDEX, cinema=INDEX.name)
    try:
        city = parse_index(fetcher.get(INDEX.url))
    except SourceUnavailable as exc:
        index.error = str(exc).removeprefix(INDEX.url).strip(": ")
    except Exception as exc:  # broad by design: reported like any page that is not the one expected, and the run goes on
        logger.warning("filmaffinity: the index of the cinemas could not be parsed: %s: %s", type(exc).__name__, exc)
        index.error = f"parse error ({type(exc).__name__})"
    if index.error:
        logger.warning("filmaffinity: the index of the cinemas could not be read (%s); the cinemas of %s are the ones it listed on 2026-11-30", index.error, CITY)
        city = list(CITY_LISTINGS)
    return [index, *read_listings(fetcher, cinema_listings(city), parse, reference)]
