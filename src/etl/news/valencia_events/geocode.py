"""Where an event takes place: ``lat`` and ``lon`` from the public Nominatim service, asked once per place (T-219).

The records carry a venue, an address and a zone, but no coordinates. :class:`Geocoder` asks
Nominatim (the search of OpenStreetMap: public, keyless) once per distinct place and keeps every
answer in a small cache file, ``data/valencia_events/geocode_cache.json``: the first run asks for
the places it meets (63 in the file of 2026-12-01), the next ones only for the new ones. The
policy of the service (https://operations.osmfoundation.org/policies/nominatim/) is kept to the
letter: one request per second at most, a User-Agent that says what the tool is and where its code
lives, a bounded search area, a handful of results per request, and no retry after a refusal (403,
429 or any other error): the run stops asking, the places that remain take the centroid of their
zone, and the next run asks again.

What is asked for a record (:func:`ask_forms`): its address when it has one, as printed up to the
country (Meetup and Eventbrite print ", Spain", the region and the city once more after it); else its venue
by name and city, the municipality when the event is in another one, a hall of a complex by the
name of the complex (:data:`VENUE_PARENTS`). A venue the first form does not place gets a second
("Edificio Rialto, València" then "Rialto, València": OpenStreetMap knows the building as "Rialto
Teatre La Filmoteca"; "La Rambleta, València" then "Rambleta, València": a canal is all the first
names, the park of the name comes with the second; "Feria Valencia, Paterna" then "Feria
Valencia": the service finds nothing behind the first and the exhibition centre behind the
second). A form that gets an empty list is
asked once more, never more: the same query answered nothing three times and the place once on
2026-12-01. Four requests at the most for a place, cached like any answer.

What counts as an answer (:func:`pick`): the candidate must be **in the right city** (the
``address`` of the candidate names it, spelled as the zone or as the municipalities table spells
it: "Alboraya" is Alboraia, "Sagunto" holds the port of Sagunt) or within :data:`NEAR_KM` of the
centre of the zone ("Jardí Botànic" also exists in Cinctorres, "la Rambleta" is a canal in
Catarroja; the service files "Feria Valencia" under Paterna one second and under València the
next); it must be a venue or a place and not a street, a canal or a boundary (an area is the
venue when it carries its name: "Ruzafa", "La Malva-rosa"); and for a venue its names in every
language (``namedetails``) must carry the words that tell one venue from another ("Teatre Talia"
is "Teatro Talía" in Spanish). An address counts at a house, a building or a business, or at the
street itself when nothing finer was answered. What Nominatim does not place, or was not asked
about, takes the centroid of its zone
(:data:`src.etl.news.valencia_events.zones.ZONE_CENTROIDS`); an event without a zone has no
coordinates, and no marker on the map.

A place Nominatim could not place is remembered too, so that it is not asked again in every run;
it is asked again after :data:`NEGATIVE_TTL_DAYS`, because the service does not answer the same
query the same way twice and OpenStreetMap keeps growing.
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from typing import Any

import requests

from src.etl.news.valencia_events.dates import iso, madrid_now
from src.etl.news.valencia_events.storage import write_text_atomic
from src.etl.news.valencia_events.zones import CITY_VALENCIA, MUNICIPALITIES, ONLINE_ZONE, ZONE_CENTROIDS, fold, is_municipality
from src.exceptions.base import error_text
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.logging import get_logger

GEOCODE_CACHE_FILE = "geocode_cache.json"
CACHE_VERSION = 1
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
# The service asks for a User-Agent that identifies the tool: its name, its code and what it does.
USER_AGENT = "Watchtower/1.0 (+https://github.com/josmerod/watchtower; Valencia events agenda; one request per second, cached)"
PAUSE_SECONDS = 1.1  # the policy says one request per second at most
REQUEST_TIMEOUT_SECONDS = 20
# A run that would ask more than this waits for the next one: a lost cache must not turn a run into an hour of requests.
MAX_REQUESTS_PER_RUN = 300
NEGATIVE_TTL_DAYS = 30
# The Valencian Community, as Nominatim takes a viewbox: ``<lon2>,<lat1>,<lon1>,<lat2>``; only answers inside it count.
VIEWBOX = "0.7,38.2,-1.2,40.7"

# A hall that only exists inside a complex (folded) → the complex Nominatim knows.
VENUE_PARENTS = {
    "sala principal": "Palau de les Arts",
    "auditori": "Palau de les Arts",
    "aula magistral": "Palau de les Arts",
    "vestibul principal": "Palau de les Arts",
    "teatre martin i soler": "Palau de les Arts",  # codespell:ignore -- venue name
    "teatre martin i soler - palau de les arts": "Palau de les Arts",  # codespell:ignore -- venue name
    "sala iturbi": "Palau de la Música",  # the hall of the Palau; the agenda of the Ayuntamiento prints "LUGAR: Sala Iturbi"
    "casa del estudiante": "Universitat Politècnica de València",  # the UPV's hall; Nominatim knows the campus alone (asked 2026-12-01)
    "sala mutis": "La Rambleta",
    "sala gran": "La Rambleta",
    "sala altaboix": "La Rambleta",
}
# What a venue is in OpenStreetMap: anything but a street, a canal, a boundary or a land use.
_NOT_A_VENUE = {"highway", "waterway", "boundary", "landuse", "postal_code"}
# ...unless the venue is the area itself ("Ruzafa", "La Malva-rosa"): a boundary or a land use that carries its name is it.
_AN_AREA = {"boundary", "landuse"}
# The categories of houses, buildings, businesses and venues: what an address may resolve to.
_A_PLACE = {"building", "amenity", "tourism", "leisure", "shop", "office", "healthcare", "historic", "craft", "man_made"}
_A_HOUSE = {"house", "building", "plot"}  # the types of ``place`` that are an address
# Words that say what a place is, not which one ("Teatre **Talia**", "Centro **Cultural** Nau 3 Ribes"): left out of the name check.
_GENERIC_WORDS = {
    "teatre",
    "teatro",
    "theatre",
    "museo",
    "museu",
    "museum",
    "centro",
    "centre",
    "centres",
    "cultural",
    "cultura",
    "sala",
    "palau",
    "palacio",
    "edificio",
    "edifici",
    "instituto",
    "institut",
    "auditori",
    "auditorio",
    "cine",
    "cines",
    "espai",
    "espacio",
    "nau",
    "casa",
    "club",
}
# The same, when they come first: dropped for the second form of a venue.
_GENERIC_LEAD = {"edificio", "edifici", "centro", "centre", "cultural", "teatre", "teatro", "museo", "museu", "palau", "palacio", "instituto", "institut", "espai", "espacio"}
# Words that carry nothing ("Teatre **de** la **Mar**"): left out of every check.
_STOP_WORDS = {"de", "del", "la", "el", "les", "els", "las", "los", "i", "et", "y", "and", "en", "al", "the", "of", "at", "on", "es", "in"}
_STREET_WORDS = re.compile(r"\b(carrer|calle|avinguda|avenida|avda|av|plaça|plaza|cami|camino|passeig|paseo|rotonda|glorieta|travesia|rambla|road|street|st|rd|avenue|way|lane|drive|blvd)\b", re.IGNORECASE)
# A place this close to the centre of its zone counts as in its city, whatever name the service gives the city.
NEAR_KM = 5.0
_CITY_KEYS = ("city", "town", "village", "hamlet", "municipality")
_COUNTRIES = {"spain", "espana", "espanya"}
# What Meetup and Eventbrite print after a Valencian address: the region, and the city once more.
_REGIONS = {"spain", "espana", "espanya", "es", "va", "vc", "comunitat valenciana", "comunidad valenciana"}
_ARTICLES = {"la", "el", "les", "els", "the"}
# A zone that is a locality of a municipality ("Port de Sagunt" is in Sagunt): its answers come under the municipality too.
_CITY_PARENTS = {"Port de Sagunt": "Sagunt"}
# How a city is spelled in an answer: its own name and every name the municipalities table knows for it ("Alboraya" for Alboraia).
_CITY_SPELLINGS = {zone: {fold(zone)} | {fold(key) for key, target in MUNICIPALITIES.items() if target == zone} for zone in set(MUNICIPALITIES.values())}

Cache = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Place:
    """Where an event takes place; ``lat`` and ``lon`` are None when nothing places it."""

    lat: float | None
    lon: float | None
    precision: str  # ``venue``, ``address`` or ``zone``: what the coordinates come from; "" without coordinates


@dataclass(frozen=True)
class Ask:
    """What is asked for a record."""

    by: str  # ``address`` or ``venue``: what the answer must prove
    zone: str  # the zone of the record: the city the answer must be in, and the centre it must be near
    name: str  # the address, or the venue name asked; the answer must carry its words
    forms: tuple[str, ...]  # what to ask, in order, until one places the place

    @property
    def city(self) -> str:
        """The city put in a query: the municipality when the event is in another one, València otherwise."""
        return self.zone if is_municipality(self.zone) else CITY_VALENCIA


def _pause(seconds: float) -> None:
    """Wait between two requests, so the service is never hit twice within a second."""
    time.sleep(seconds)


def _get(url: str, **kwargs: Any) -> Any:
    """One GET; ``requests.get`` is looked up when the call is made, so a test that patches it is seen here too."""
    return requests.get(url, **kwargs)


def _words(*texts: Any) -> set[str]:
    return {token for text in texts for token in re.findall(r"[a-z0-9]+", fold(str(text or ""))) if len(token) > 1 and token not in _STOP_WORDS}


def _category(candidate: dict[str, Any]) -> str:
    """The category of a candidate: ``category`` in ``jsonv2``, ``class`` in the older ``json`` format."""
    return str(candidate.get("category") or candidate.get("class") or "")


def _own_names(candidate: dict[str, Any]) -> set[str]:
    """The words of the names of a candidate, in every language OpenStreetMap gives it."""
    details = candidate.get("namedetails")
    return _words(candidate.get("name"), *(details.values() if isinstance(details, dict) else []))


def _shown(candidate: dict[str, Any]) -> set[str]:
    """Every word a candidate shows: its names and its address line."""
    return _own_names(candidate) | _words(candidate.get("display_name"))


def _in_city(candidate: dict[str, Any], zone: str) -> bool:
    """Whether a candidate is in the city of ``zone``: the structured address says so; without one, a part of the address line must."""
    spellings = set() if is_municipality(zone) else {fold(CITY_VALENCIA)}  # a district of València is in València
    spellings |= _CITY_SPELLINGS.get(zone, set()) | _CITY_SPELLINGS.get(_CITY_PARENTS.get(zone, ""), set())
    address = candidate.get("address")
    named = [address.get(key) for key in _CITY_KEYS] if isinstance(address, dict) else []
    if any(named):
        return spellings & {fold(str(name)) for name in named if name} != set()
    return spellings & {fold(part.strip()) for part in str(candidate.get("display_name") or "").split(",")} != set()


def _near_zone(candidate: dict[str, Any], zone: str) -> bool:
    """Whether a candidate lies within :data:`NEAR_KM` of the centre of ``zone``: the service files border places under either city."""
    centre = ZONE_CENTROIDS.get(zone)
    if centre is None:
        return False
    dlat, dlon = radians(float(candidate["lat"]) - centre[0]), radians(float(candidate["lon"]) - centre[1])
    chord = sin(dlat / 2) ** 2 + cos(radians(centre[0])) * cos(radians(float(candidate["lat"]))) * sin(dlon / 2) ** 2
    return 6371.0 * 2 * asin(sqrt(chord)) <= NEAR_KM


def _carries(candidate: dict[str, Any], name: str) -> set[str] | None:
    """The words that tell the place called ``name`` apart, when the candidate shows them all; else None.

    The words that say what a place is ("Teatre Talia") count for nothing; a place that is only
    such words ("La Nau") keeps them all.
    """
    wanted = _words(name)
    needed = wanted - _GENERIC_WORDS or wanted
    if not needed or not needed <= _shown(candidate):
        return None
    return needed


def _coordinates(candidate: dict[str, Any]) -> tuple[float, float] | None:
    try:
        lat, lon = float(candidate["lat"]), float(candidate["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def clean_address(address: str) -> str:
    """An address as Meetup and Eventbrite print it, up to what places it: cut at the country or the region, without the city repeated."""
    kept: list[str] = []
    for part in address.split(","):
        part = " ".join(part.split())
        if not part or fold(part) in _REGIONS:
            break
        if not kept or fold(part) != fold(kept[-1]):
            kept.append(part)
    return ", ".join(kept)


# The abbreviations a street starts with, in the listings and on the map of an event page.
_STREET_LEAD_RE = re.compile(r"^(?:[cv]/|av/|avda\b|cl\b|cr\b|ctra\b|autopista|autovia|ruta\b|(?:n|x|cv|v)-\d)")
_CITY_WORDS = {"valencia", "valència"}


def is_street(text: str) -> bool:
    """Whether a text names a street, a square or a road ("Carrer de la Paz", "C/ Bomber Ramón Duart", "Plaça del Ajuntament", "V-15")."""
    return bool(_STREET_WORDS.search(text)) or bool(_STREET_LEAD_RE.match(fold(text)))


def is_region(text: str) -> bool:
    """Whether a text names the country, the region or the city rather than a place in them."""
    folded = fold(text)
    return folded in _REGIONS or folded in _CITY_WORDS


def _without_lead(name: str) -> str:
    """A venue name without the words that say what it is ("Edificio Rialto" → "Rialto") or its article ("La Rambleta" → "Rambleta"); unchanged when nothing can go."""
    words = name.split()
    while len(words) > 1 and fold(words[0]) in _GENERIC_LEAD and fold(words[1]) not in _STOP_WORDS:
        words = words[1:]
    if len(words) > 1 and fold(words[0]).rstrip("'") in _ARTICLES:
        words = words[1:]
    return " ".join(words)


def ask_forms(venue: str, address: str, zone: str) -> Ask | None:
    """What to ask Nominatim for a record; None without a place (the centre of the zone is the answer).

    A record with both is asked by its address, once. A venue alone is asked by its name and its
    city: the municipality when the event is in another one, València otherwise. A hall that only
    exists inside a complex (:data:`VENUE_PARENTS`) is asked by the complex. When the first form
    places nothing, the second drops the word that says what the place is ("Edificio Rialto" →
    "Rialto") or, when there is none, the city.
    """
    address = clean_address(address)
    if address:
        return Ask("address", zone, address, (address,))
    venue = " ".join(venue.split())
    if not venue:
        return None
    name = VENUE_PARENTS.get(fold(venue), venue)
    city = zone if is_municipality(zone) else CITY_VALENCIA
    first = f"{name}, {city}"
    shorter = _without_lead(name)
    second = f"{shorter}, {city}" if shorter != name else name
    return Ask("venue", zone, name, (first, second) if second != first else (first,))


def pick(candidates: Any, *, ask: Ask) -> dict[str, Any] | None:
    """The first candidate of a Nominatim answer that can be trusted.

    Args:
        candidates: The JSON the search returns (``format=jsonv2``, with ``addressdetails``).
        ask: What was asked: the zone the answer must be in or near, and the words it must carry.

    Returns:
        ``{"lat", "lon", "precision", "label"}`` of the candidate, or None when none can be trusted.
    """
    street = _words(re.sub(r"\d+", " ", ask.name.split(",")[0]))  # the street of an address, for the answer that is only the street
    for candidate in candidates if isinstance(candidates, list) else []:
        if not isinstance(candidate, dict) or (point := _coordinates(candidate)) is None or not (_in_city(candidate, ask.zone) or _near_zone(candidate, ask.zone)):
            continue
        category = _category(candidate)
        if ask.by == "venue":
            needed = _carries(candidate, ask.name)
            if needed is None:
                continue
            # A street is not a venue, unless the venue is one ("Carrer de Ruzafa"); an area is the venue when it carries its name ("Ruzafa", "La Malva-rosa").
            a_street = category == "highway" and _STREET_WORDS.search(ask.name) is not None
            the_area = category in _AN_AREA and needed <= _own_names(candidate)
            trusted = category not in _NOT_A_VENUE or a_street or the_area
        elif category == "place":
            trusted = str(candidate.get("type") or "") in _A_HOUSE
        else:
            trusted = category in _A_PLACE or (category == "highway" and bool(street) and street <= _shown(candidate))
        if trusted:
            return {"lat": point[0], "lon": point[1], "precision": ask.by, "label": str(candidate.get("display_name") or "")[:200]}
    return None


def _expired(entry: dict[str, Any], now: datetime) -> bool:
    """Whether a negative answer is old enough to be asked again.

    The stamp of the cache is read through ``read_stamp()``: one without its zone is UTC, and never counts as old because it met the aware clock as a
    naive value (T-460).
    """
    try:
        asked_at = in_utc(read_stamp(str(entry.get("asked_at") or "")))
        return now - asked_at >= timedelta(days=NEGATIVE_TTL_DAYS)
    except (TypeError, ValueError):
        return True


def load_cache(path: Path) -> Cache:
    """Read the cache; an absent, unreadable or malformed file means nothing is known yet."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    places = data.get("places") if isinstance(data, dict) else None
    if not isinstance(places, dict):
        return {}
    clean: Cache = {}
    for key, entry in places.items():
        if not isinstance(entry, dict):
            continue
        key = fold(str(key))  # as written by this module; a hand-edited file may keep its accents
        asked_at = str(entry.get("asked_at") or "")
        if entry.get("lat") is None and entry.get("lon") is None:
            clean[key] = {
                "lat": None,
                "lon": None,
                "precision": "none",
                "query": str(entry.get("query") or ""),
                "tried": [str(form) for form in entry.get("tried") or []] if isinstance(entry.get("tried"), list) else [],
                "asked_at": asked_at,
            }
        elif isinstance(entry.get("lat"), (int, float)) and isinstance(entry.get("lon"), (int, float)) and entry.get("precision") in ("venue", "address"):
            clean[key] = {**entry, "lat": float(entry["lat"]), "lon": float(entry["lon"])}
    return clean


class Geocoder:
    """Places records, asking Nominatim once per place and never twice.

    The answers of the run are kept in memory and written to the cache file by :meth:`save`.
    After a refusal, an error or :data:`MAX_REQUESTS_PER_RUN` requests, nothing more is asked in
    the run: :attr:`refused` says why, and the places left take the centroid of their zone.
    """

    def __init__(self, cache_path: Path, *, logger: logging.Logger | None = None, user_agent: str = USER_AGENT, now: Callable[[], datetime] | None = None):
        self.cache_path = cache_path
        self.logger = logger or get_logger(__name__)
        self._user_agent = user_agent
        self._now = now or madrid_now
        self._cache = load_cache(cache_path)
        self.asked = 0
        self.refused = ""

    def __len__(self) -> int:
        """The places the cache knows, the ones Nominatim could not place included."""
        return len(self._cache)

    def _stop(self, why: str) -> None:
        if not self.refused:
            self.refused = f"Nominatim {why}. No place is asked again in this run; the places left take the centroid of their zone."
            self.logger.warning(self.refused)

    def _request(self, form: str, ask: Ask) -> tuple[dict[str, Any] | None, int]:
        """One request for ``form``: its entry (negative when it placed nothing) and how many candidates came back.

        ``(None, 0)`` when the service was not asked or did not answer.
        """
        if self.refused:
            return None, 0
        if self.asked >= MAX_REQUESTS_PER_RUN:
            self._stop(f"was asked {MAX_REQUESTS_PER_RUN} times in this run already")
            return None, 0
        if self.asked:
            _pause(PAUSE_SECONDS)
        self.asked += 1
        params = {"q": form, "format": "jsonv2", "limit": 5, "accept-language": "es", "countrycodes": "es", "viewbox": VIEWBOX, "bounded": 1, "addressdetails": 1, "namedetails": 1}
        try:
            response = _get(NOMINATIM_SEARCH_URL, params=params, headers={"User-Agent": self._user_agent}, timeout=REQUEST_TIMEOUT_SECONDS)
            status = int(response.status_code)
            candidates = response.json() if status == 200 else []
        except Exception as error:  # broad by design: the geocoder must never take a run down, and a stub may raise anything
            # What the error says without the address of the request: the reason is logged and a request error repeats it (T-410)
            self._stop(f"could not be reached ({error_text(error)})")
            return None, 0
        if status != 200:
            retry_after = str(response.headers.get("Retry-After") or "") if getattr(response, "headers", None) else ""
            self._stop(f"answered HTTP {status}" + (f" (Retry-After: {retry_after})" if retry_after else ""))
            return None, 0
        return pick(candidates, ask=ask) or {"lat": None, "lon": None, "precision": "none"}, len(candidates) if isinstance(candidates, list) else 0

    def _resolve(self, key: str, ask: Ask) -> dict[str, Any] | None:
        """Ask form after form until one places the place; the cache entry, or None when the service stopped answering."""
        tried: list[str] = []
        for form in ask.forms:
            entry, found = self._request(form, ask)
            if entry is None:
                return None  # not asked or not answered: nothing is learned, the next run asks again
            if found == 0:  # an empty list is hardly an answer: the service gives one to a query it answers a second later; one more try, never more
                entry, found = self._request(form, ask)
                if entry is None:
                    return None
            if entry.get("lat") is not None:
                entry = {**entry, "query": ask.forms[0], "tried": [*tried, form], "asked_at": iso(self._now())}
                break
            tried.append(form)
        else:
            entry = {"lat": None, "lon": None, "precision": "none", "query": ask.forms[0], "tried": tried, "asked_at": iso(self._now())}
        self._cache[key] = entry
        return entry

    def locate(self, *, venue: str, address: str, zone: str) -> Place:
        """Where a record takes place.

        Args:
            venue: Venue name as the record carries it.
            address: Address text as the record carries it.
            zone: The zone of the record.

        Returns:
            The place: at the venue or the address when Nominatim placed it (now or in an earlier
            run), else at the centroid of the zone, else without coordinates.
        """
        if zone == ONLINE_ZONE:
            return Place(None, None, "")
        ask = ask_forms(venue, address, zone)
        if ask is not None:
            key = fold(ask.forms[0])
            entry = self._cache.get(key)
            if entry is None or (entry.get("lat") is None and _expired(entry, self._now())):
                entry = self._resolve(key, ask)
            if entry is not None and entry.get("lat") is not None:
                return Place(float(entry["lat"]), float(entry["lon"]), str(entry["precision"]))
        centroid = ZONE_CENTROIDS.get(zone)
        return Place(centroid[0], centroid[1], "zone") if centroid else Place(None, None, "")

    def save(self) -> bool:
        """Write the answers of the run to the cache file; False when nothing new was learned."""
        if not self.asked:
            return False
        payload = {"version": CACHE_VERSION, "updated_at": iso(self._now()), "places": dict(sorted(self._cache.items()))}
        write_text_atomic(self.cache_path, json.dumps(payload, indent=2, ensure_ascii=False))
        return True


def geocode_fields(fields: dict[str, Any], geocoder: Geocoder, pin: tuple[float, float] | None = None) -> str:
    """Set ``lat``, ``lon`` and ``metadata["geo_basis"]`` on the fields of one normalised record; return the basis.

    An event online has no coordinates. Returns ``venue``, ``address``, ``zone`` or ``none`` — or
    ``page`` when the event's own page gave its pin (``pin``), which is used as it is: the source
    says where the event is, so Nominatim is not asked.
    """
    metadata = dict(fields.get("metadata") or {})
    metadata.pop("geo_basis", None)
    if pin is not None:
        place = Place(float(pin[0]), float(pin[1]), "page")
    else:
        place = geocoder.locate(venue=str(fields.get("venue") or ""), address=str(fields.get("address") or ""), zone=str(fields.get("zone") or ""))
    fields["lat"], fields["lon"] = place.lat, place.lon
    if place.precision:
        metadata["geo_basis"] = place.precision
    fields["metadata"] = metadata
    return place.precision or "none"
