"""Where the events take place (T-219): Nominatim asked once per place, cached, with the centre of the zone as the fallback.

``src/etl/news/valencia_events/geocode.py`` and the geocoding step of the composer. No network: the request of the
geocoder (``geocode._get``) and its pause (``geocode._pause``) are replaced, and every file goes to ``tmp_path``.
The candidates look like what Nominatim answers (``format=jsonv2``, with ``addressdetails`` and ``namedetails``).
"""

import json
import logging
from datetime import datetime
from pathlib import Path

import pytest
import requests

from src.etl.news.valencia_events import geocode, zones
from src.etl.news.valencia_events.geocode import GEOCODE_CACHE_FILE, NEGATIVE_TTL_DAYS, PAUSE_SECONDS, USER_AGENT, VIEWBOX, Ask, Geocoder, ask_forms, pick
from src.etl.news.valencia_events.zones import ZONE_CENTROIDS


class _Answer:
    """A Nominatim answer: a status and a list of candidates (``format=jsonv2``)."""

    def __init__(self, status: int = 200, candidates: list | None = None):
        self.status_code, self.candidates = status, candidates or []
        self.headers: dict = {}

    def json(self):
        return self.candidates


def _candidate(lat: str, lon: str, *, name: str, display_name: str, category: str = "amenity", kind: str = "theatre", city: str = "Valencia", names: dict | None = None) -> dict:
    """One candidate as the search returns it; ``names`` are the other languages of its name."""
    return {"lat": lat, "lon": lon, "name": name, "display_name": display_name, "category": category, "type": kind, "address": {"city": city}, "namedetails": {"name": name, **(names or {})}}


_TALIA = dict(lat="39.4765878", lon="-0.3780089", name="Teatro Talía", display_name="Teatro Talía, 31, Calle Caballeros, La Sede, Ciudad Vieja, Valencia, Comarca de Valencia", names={"name:ca": "Teatre Talia"})


class _Asked(list):
    """The requests made (a list of calls); ``answers`` maps a query to the answer to give (else: nothing found), or to the answers to give in turn."""

    def __init__(self):
        super().__init__()
        self.answers: dict[str, _Answer | Exception] = {}
        self.pauses: list[float] = []


@pytest.fixture
def asked(monkeypatch) -> _Asked:
    """Replace the geocoder's request and pause by recorders; Nominatim is never asked for real."""
    made = _Asked()

    def fake_get(url, **kwargs):
        query = kwargs["params"]["q"]
        made.append({"url": url, **kwargs})
        answer = made.answers.get(query, _Answer())
        if isinstance(answer, list):  # in turn; the last one repeats
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(geocode, "_get", fake_get)
    monkeypatch.setattr(geocode, "_pause", made.pauses.append)
    return made


def _queries(calls: list[dict]) -> list[str]:
    return [call["params"]["q"] for call in calls]


# --- what is asked --------------------------------------------------------------------------------------


def test_a_venue_is_asked_by_name_and_city_an_address_as_printed_and_a_hall_by_its_complex() -> None:
    assert ask_forms("Teatre Talia", "", "Ciutat Vella") == Ask("venue", "Ciutat Vella", "Teatre Talia", ("Teatre Talia, València", "Talia, València"))
    assert ask_forms("Heron City", "", "Paterna") == Ask("venue", "Paterna", "Heron City", ("Heron City, Paterna", "Heron City"))  # another municipality names itself
    assert ask_forms("L'ETNO", "", "") == Ask("venue", "", "L'ETNO", ("L'ETNO, València", "L'ETNO"))  # without a zone, València is the city
    assert ask_forms("L'ETNO", "", "").city == "València" and ask_forms("Heron City", "", "Paterna").city == "Paterna"
    # A hall of the Palau is asked by the complex; the second form drops the word that says what the place is, or the city when there is none.
    assert ask_forms("Sala Principal", "", "Quatre Carreres") == Ask("venue", "Quatre Carreres", "Palau de les Arts", ("Palau de les Arts, València", "Palau de les Arts"))
    assert ask_forms("  Vestíbul   principal ", "", "Quatre Carreres").forms[0] == "Palau de les Arts, València"
    assert ask_forms("Edificio Rialto", "", "Ciutat Vella").forms == ("Edificio Rialto, València", "Rialto, València")
    assert ask_forms("Centro Cultural Nau 3 Ribes", "", "").forms == ("Centro Cultural Nau 3 Ribes, València", "Nau 3 Ribes, València")
    assert ask_forms("Centre del Carme", "", "Ciutat Vella").forms == ("Centre del Carme, València", "Centre del Carme")  # "del Carme" would not be a name
    assert ask_forms("La Rambleta", "", "Jesús").forms == ("La Rambleta, València", "Rambleta, València")  # the article goes before the city
    assert ask_forms("La Nau", "", "Ciutat Vella").forms == ("La Nau, València", "Nau, València")
    # A record with both is asked by its address, once, as printed up to the country: a house is more precise than a name.
    assert ask_forms("Book Lovers Valencia", "Carrer del Historiador Chabás 5, Valencia, Valencia", "Ciutat Vella") == Ask("address", "Ciutat Vella", "Carrer del Historiador Chabás 5, Valencia", ("Carrer del Historiador Chabás 5, Valencia",))  # the city once
    assert ask_forms("", "  C/ de Moratín, 15, Ciutat Vella, 46002 València, Valencia, Spain, València, VC, València ", "Ciutat Vella").forms == ("C/ de Moratín, 15, Ciutat Vella, 46002 València, Valencia",)
    assert ask_forms("", "Carrer dels Tomasos, 17, València, Va, València", "Ruzafa").forms == ("Carrer dels Tomasos, 17, València",)  # the region, and the city after it
    assert ask_forms("", "  Plaça   d'Espanya, 6, València ", "Extramurs").forms == ("Plaça d'Espanya, 6, València",)
    assert ask_forms("Feria Valencia", "Av. de les Fires, 4", "Paterna") == Ask("address", "Paterna", "Av. de les Fires, 4", ("Av. de les Fires, 4",))
    assert ask_forms("", "", "Ruzafa") is None and ask_forms("", "  ", "") is None  # nothing to ask: the centre of the zone


# --- what counts as an answer ----------------------------------------------------------------------------


def test_an_answer_counts_in_the_right_city_only_when_it_names_the_place_or_is_a_house() -> None:
    ask = ask_forms("Teatre Talia", "", "Ciutat Vella")
    assert pick([_candidate(**_TALIA)], ask=ask) == {"lat": 39.4765878, "lon": -0.3780089, "precision": "venue", "label": _TALIA["display_name"]}
    # "Sala Principal" must not land on anything that does not carry its words.
    assert pick([_candidate(**{**_TALIA, "name": "Sala Moon", "display_name": "Sala Moon, Carrer de Sant Vicent Màrtir, Jesús, València"})], ask=Ask("venue", "Jesús", "Sala Russafa", ("Sala Russafa, València",))) is None
    # A same-named place in another town is not the venue, however exact its name: the third candidate is.
    cinctorres = _candidate("40.5807242", "-0.2197932", name="Jardí Botànic", display_name="Jardí Botànic, Cinctorres, Els Ports, Castellón", category="leisure", kind="garden", city="Cinctorres")
    garden = _candidate("39.4768614", "-0.3867241", name="Jardín Botánico de la Universidad de Valencia", display_name="Jardín Botánico de la Universidad de Valencia, 80, Extramurs, Valencia", category="leisure", kind="garden", names={"name:ca": "Jardí Botànic de la Universitat de València"})
    assert pick([cinctorres, garden], ask=ask_forms("Jardí Botànic", "", "Extramurs"))["lat"] == 39.4768614
    # A street or a canal that carries the words is not the venue either.
    street = _candidate("39.3980093", "-0.4004918", name="Calle del Ateneo Mercantil", display_name="Calle del Ateneo Mercantil, Catarroja, L'Horta Sud, Valencia", category="highway", kind="residential", city="Catarroja")
    ateneo = _candidate("39.4708448", "-0.3760130", name="Ateneo Mercantil de Valencia", display_name="Ateneo Mercantil de Valencia, Calle de Moratín, Ciutat Vella, Valencia", kind="community_centre")
    assert pick([street, ateneo], ask=ask_forms("Ateneo Mercantil", "", "Ciutat Vella"))["lat"] == 39.4708448
    canal = _candidate("39.3936723", "-0.3959507", name="la Rambleta", display_name="la Rambleta, Catarroja, L'Horta Sud, Valencia", category="waterway", kind="canal", city="Catarroja")
    assert pick([canal], ask=ask_forms("La Rambleta", "", "L'Olivereta")) is None
    # The words that say what a place is count for nothing ("Edificio"); a place that is only such words keeps them all ("La Nau").
    rialto = _candidate("39.4711053", "-0.3760651", name="Rialto Teatre La Filmoteca", display_name="Rialto Teatre La Filmoteca, Calle de Moratín, Ciutat Vella, Ciudad Vieja, Valencia", kind="cinema")
    assert pick([rialto], ask=Ask("venue", "Ciutat Vella", "Rialto", ("Rialto, València",))) is not None
    assert pick([rialto], ask=Ask("venue", "Ciutat Vella", "Palau de la Música", ("Palau de la Música, València",))) is None
    nau = _candidate("39.4790", "-0.3750", name="La Nau", display_name="La Nau, Calle de la Nave, Ciutat Vella, Valencia", kind="arts_centre")
    assert pick([nau], ask=Ask("venue", "Ciutat Vella", "La Nau", ("La Nau, València",))) is not None
    # A street is fine when the venue is one.
    road = _candidate("39.4620", "-0.3720", name="Carrer de Ruzafa", display_name="Carrer de Ruzafa, Ruzafa, Ensanche, Valencia", category="highway", kind="residential")
    assert pick([road], ask=Ask("venue", "Ciutat Vella", "Carrer de Ruzafa", ("Carrer de Ruzafa, València",))) is not None and pick([road], ask=Ask("venue", "Ciutat Vella", "Ruzafa", ("Ruzafa, València",))) is None
    # A venue that is an area ("Ruzafa", "La Malva-rosa") comes back as a boundary: it counts when its name is the venue's, not when it merely carries it.
    ruzafa = _candidate("39.4622780", "-0.3720713", name="Russafa", display_name="Ruzafa, Ensanche, Valencia, Comarca de Valencia, Valencia", category="boundary", kind="administrative", names={"name:ca": "Russafa", "name:es": "Ruzafa"})
    assert pick([ruzafa], ask=Ask("venue", "Ciutat Vella", "Ruzafa", ("Ruzafa, València",))) is not None
    ensanche = _candidate("39.4650", "-0.3750", name="Ensanche", display_name="Ensanche, Ruzafa, Valencia, Comarca de Valencia, Valencia", category="boundary", kind="administrative")
    assert pick([ensanche], ask=Ask("venue", "Extramurs", "Ruzafa", ("Ruzafa, València",))) is None  # the word is in its address line, not in its name
    # A city counts under every name the municipalities table knows for it: Nominatim says "Alboraya", the zone says Alboraia.
    mar = _candidate("39.4907079", "-0.3271209", name="La Casa de la Mar", display_name="La Casa de la Mar, Avenida de Vicente Blasco Ibáñez, Polígono Industrial número 5 - de Vera, Vera, Alboraya", kind="pub", city="Alboraya")
    assert pick([mar], ask=ask_forms("La Casa de la Mar", "", "Alboraia")) is not None and pick([mar], ask=Ask("venue", "Alzira", "La Casa de la Mar", ("La Casa de la Mar, Alzira",))) is None
    port = _candidate("39.6534353", "-0.2210736", name="Avinguda Alts Forns", display_name="Avinguda Alts Forns, Port de Sagunt, Sagunt, El Camp de Morvedre", category="highway", kind="residential", city="Sagunto", names={"name:es": "Avenida Altos Hornos"})
    assert pick([port], ask=Ask("address", "Port de Sagunt", "86 Avenida Hornos Altos, Puerto de Sagunto", ("86 Avenida Hornos Altos, Puerto de Sagunto",))) is not None  # the port is filed under Sagunt(o)
    # A place within a few kilometres of the centre of its zone counts as in its city: the service files Feria Valencia under Paterna one second and under València the next.
    fair = _candidate("39.5038361", "-0.4284084", name="Fira València", display_name="Feria Valencia, Avenida de las Ferias, Benimàmet, Valencia", kind="exhibition_centre", city="Valencia", names={"name:ca": "Fira València", "name:es": "Feria Valencia"})
    assert pick([fair], ask=Ask("venue", "Paterna", "Feria Valencia", ("Feria Valencia",))) is not None  # 4 km from the centre of Paterna: close enough
    assert pick([fair], ask=Ask("venue", "Sagunt", "Feria Valencia", ("Feria Valencia",))) is None  # 20 km from Sagunt: not Sagunt's
    # Without a structured address, a part of the address line must be the city.
    bare = {"lat": "39.4622", "lon": "-0.3720", "name": "Ruzafa", "display_name": "Ruzafa, Ensanche, Valencia, Comarca de Valencia, Valencia", "category": "place", "type": "quarter"}
    assert pick([bare], ask=Ask("venue", "Extramurs", "Ruzafa", ("Ruzafa, València",))) is not None and pick([bare], ask=Ask("venue", "Paterna", "Ruzafa", ("Ruzafa, Paterna",))) is None


def test_an_address_counts_at_a_house_a_building_or_a_business_never_at_a_whole_town() -> None:
    house = {"lat": "39.4707134", "lon": "-0.3756613", "name": "", "display_name": "15, Calle de Moratín, Ciutat Vella, Ciudad Vieja, Valencia", "category": "place", "type": "house", "address": {"city": "Valencia"}}
    hostal = _candidate("39.4708036", "-0.3756605", name="Hostal Moratin", display_name="Hostal Moratin, 15, Calle de Moratín, Ciutat Vella, Ciudad Vieja, Valencia", category="tourism", kind="hostel")
    moratin = Ask("address", "Ciutat Vella", "C/ de Moratín, 15, Ciutat Vella, 46002 València, Valencia", ("C/ de Moratín, 15, Ciutat Vella, 46002 València, Valencia",))
    assert pick([house, hostal], ask=moratin)["lat"] == 39.4707134 and pick([hostal], ask=moratin)["lat"] == 39.4708036
    town = _candidate("39.4699", "-0.3763", name="València", display_name="València, Comarca de Valencia, València", category="place", kind="city")
    assert pick([town], ask=Ask("address", "Ciutat Vella", "Carrer de Moratín, 15", ("Carrer de Moratín, 15",))) is None
    # The street itself when nothing finer was answered and it is the one printed; not a street of another town.
    travesia = _candidate("39.4569780", "-0.3297874", name="Calle de la Travesía", display_name="Calle de la Travesía, El Grao, Poblados Marítimos, Valencia", category="highway", kind="service")
    assert pick([travesia], ask=Ask("address", "Poblats Marítims", "C/ de la Travesía, Poblados Marítimos, 46024 Valencia", ("C/ de la Travesía, Poblados Marítimos, 46024 Valencia",))) is not None
    montcada = _candidate("38.9891642", "-0.5203746", name="Carrer de Montcada", display_name="Carrer de Montcada, El Carmen, Játiva, La Costera, Valencia", category="highway", kind="residential", city="Xàtiva")
    assert pick([montcada], ask=Ask("address", "Rascanya", "Moncada Rd, 128, Rascaña, Valencia", ("Moncada Rd, 128, Rascaña, Valencia",))) is None
    burjassot = _candidate("39.5161776", "-0.4142518", name="Carrer de Montcada", display_name="Carrer de Montcada, Barri de les 613 Vivendes, Burjasot", category="highway", kind="residential", city="Burjassot")
    assert pick([burjassot], ask=Ask("address", "Rascanya", "Moncada Rd, 128, Rascaña, Valencia", ("Moncada Rd, 128, Rascaña, Valencia",))) is None  # near enough, but not the street printed
    alicante = {**house, "lat": "38.3741607", "lon": "-0.4943566", "address": {"city": "Alicante"}}
    assert pick([alicante], ask=Ask("address", "Ciutat Vella", "Calle Francisco Martínez, 19", ("Calle Francisco Martínez, 19",))) is None
    assert pick([{"lat": "1", "lon": "2"}], ask=Ask("venue", "Ciutat Vella", "Ruzafa", ("Ruzafa, València",))) is None  # no city, far from everything: nothing proves it
    assert pick([_candidate("x", "2", name="Teatre Talia", display_name="x")], ask=ask_forms("Teatre Talia", "", "")) is None  # not a coordinate
    assert pick({"broken": True}, ask=Ask("address", "Ciutat Vella", "x", ("x",))) is None and pick(None, ask=Ask("address", "Ciutat Vella", "x", ("x",))) is None


# --- the geocoder ---------------------------------------------------------------------------------------


def test_a_place_is_asked_once_and_its_answer_is_kept(asked, tmp_path: Path) -> None:
    asked.answers["Teatre Talia, València"] = _Answer(candidates=[_candidate(**_TALIA)])
    cache = tmp_path / "data" / "valencia_events" / GEOCODE_CACHE_FILE
    geocoder = Geocoder(cache, logger=logging.getLogger("test"))

    first = geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella")
    again = geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella")  # the records of a place share one answer
    other = geocoder.locate(venue="Sala Moon", address="", zone="Jesús")

    assert (first.lat, first.lon, first.precision) == (39.4765878, -0.3780089, "venue") and again == first
    # The second form only when the first places nothing, and an empty list asked once more: four requests for a place the service does not know.
    assert _queries(asked) == ["Teatre Talia, València", "Sala Moon, València", "Sala Moon, València", "Sala Moon", "Sala Moon"] and geocoder.asked == 5
    assert (other.lat, other.lon, other.precision) == (*ZONE_CENTROIDS["Jesús"], "zone")  # nothing found: the centre of the zone
    assert asked.pauses == [PAUSE_SECONDS] * 4 and PAUSE_SECONDS >= 1.0  # a pause before every request but the first
    (url, params, headers, timeout) = (asked[0]["url"], asked[0]["params"], asked[0]["headers"], asked[0]["timeout"])
    assert url == "https://nominatim.openstreetmap.org/search" and headers == {"User-Agent": USER_AGENT}
    assert "Watchtower/" in USER_AGENT and "github.com/josmerod/watchtower" in USER_AGENT  # says what the tool is and where its code lives
    assert params == {"q": "Teatre Talia, València", "format": "jsonv2", "limit": 5, "accept-language": "es", "countrycodes": "es", "viewbox": VIEWBOX, "bounded": 1, "addressdetails": 1, "namedetails": 1}
    assert timeout == geocode.REQUEST_TIMEOUT_SECONDS
    assert geocoder.refused == ""

    # The answers of the run reach the cache file, the ones that placed nothing included: the next run asks nobody.
    assert geocoder.save() is True and Geocoder(cache, logger=logging.getLogger("test")).save() is False  # nothing new: nothing written
    stored = json.loads(cache.read_text(encoding="utf-8"))
    assert stored["version"] == 1 and sorted(stored["places"]) == ["sala moon, valencia", "teatre talia, valencia"]
    assert stored["places"]["teatre talia, valencia"] == {"lat": 39.4765878, "lon": -0.3780089, "precision": "venue", "label": _TALIA["display_name"], "query": "Teatre Talia, València", "tried": ["Teatre Talia, València"], "asked_at": stored["places"]["teatre talia, valencia"]["asked_at"]}
    assert stored["places"]["sala moon, valencia"] == {"lat": None, "lon": None, "precision": "none", "query": "Sala Moon, València", "tried": ["Sala Moon, València", "Sala Moon"], "asked_at": stored["places"]["sala moon, valencia"]["asked_at"]}
    asked.clear()
    later = Geocoder(cache, logger=logging.getLogger("test"))
    assert later.locate(venue="Teatre Talia", address="", zone="Ciutat Vella") == first and later.locate(venue="Sala Moon", address="", zone="Jesús") == other
    assert asked == [] and len(later) == 2


def test_a_venue_the_first_form_does_not_place_is_asked_again_without_the_word_that_says_what_it_is(asked, tmp_path: Path) -> None:
    rialto = _candidate("39.4711053", "-0.3760651", name="Rialto Teatre La Filmoteca", display_name="Rialto Teatre La Filmoteca, Calle de Moratín, Ciutat Vella, Ciudad Vieja, Valencia", kind="cinema")
    asked.answers["Rialto, València"] = _Answer(candidates=[rialto])
    cache = tmp_path / GEOCODE_CACHE_FILE
    geocoder = Geocoder(cache, logger=logging.getLogger("test"))

    place = geocoder.locate(venue="Edificio Rialto", address="", zone="Ciutat Vella")

    assert (place.lat, place.lon, place.precision) == (39.4711053, -0.3760651, "venue") and _queries(asked) == ["Edificio Rialto, València", "Edificio Rialto, València", "Rialto, València"]
    assert geocoder.asked == 3 and asked.pauses == [PAUSE_SECONDS] * 2
    geocoder.save()
    entry = json.loads(cache.read_text(encoding="utf-8"))["places"]["edificio rialto, valencia"]  # kept under the place, once
    assert entry["tried"] == ["Edificio Rialto, València", "Rialto, València"] and entry["query"] == "Edificio Rialto, València" and entry["lat"] == 39.4711053
    assert Geocoder(cache, logger=logging.getLogger("test")).locate(venue="Edificio Rialto", address="", zone="Ciutat Vella") == place and len(asked) == 3


def test_an_empty_list_is_asked_once_more_a_rejected_candidate_never(asked, tmp_path: Path) -> None:
    feria = _candidate("39.5038361", "-0.4284084", name="Fira València", display_name="Feria Valencia, Calle de Alginet, Terramelar, la Coma, Paterna", kind="exhibition_centre", city="Paterna", names={"name:ca": "Fira València", "name:es": "Feria Valencia"})
    asked.answers["Feria Valencia"] = [_Answer(), _Answer(candidates=[feria])]  # the service finds nothing, then the exhibition centre
    canal = _candidate("39.3936723", "-0.3959507", name="la Rambleta", display_name="la Rambleta, Catarroja, L'Horta Sud, Valencia", category="waterway", kind="canal", city="Catarroja")
    asked.answers["La Rambleta, València"] = _Answer(candidates=[canal])
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))

    fair = geocoder.locate(venue="Feria Valencia", address="", zone="Paterna")
    rambleta = geocoder.locate(venue="La Rambleta", address="", zone="Jesús")

    assert (fair.lat, fair.precision) == (39.5038361, "venue")
    assert _queries(asked) == ["Feria Valencia, Paterna", "Feria Valencia, Paterna", "Feria Valencia", "Feria Valencia", "La Rambleta, València", "Rambleta, València", "Rambleta, València"]
    assert (rambleta.lat, rambleta.precision) == (ZONE_CENTROIDS["Jesús"][0], "zone") and geocoder.asked == 7  # a canal is an answer that places nothing: not asked again


def test_an_address_alone_is_placed_at_its_house(asked, tmp_path: Path) -> None:
    house = {"lat": "39.4790", "lon": "-0.3735", "name": "", "display_name": "5, Carrer del Historiador Chabás, Ciutat Vella, Valencia", "category": "place", "type": "house", "address": {"city": "Valencia"}}
    asked.answers["Carrer del Historiador Chabás 5, Valencia"] = _Answer(candidates=[house])
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))

    place = geocoder.locate(venue="Book Lovers Valencia", address="Carrer del Historiador Chabás 5, Valencia, Valencia", zone="Ciutat Vella")

    assert (place.lat, place.lon, place.precision) == (39.479, -0.3735, "address") and _queries(asked) == ["Carrer del Historiador Chabás 5, Valencia"]  # asked once, the city once


def test_without_a_place_or_online_nothing_is_asked(asked, tmp_path: Path) -> None:
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))

    zone = geocoder.locate(venue="", address="", zone="Ruzafa")
    online = geocoder.locate(venue="", address="", zone=zones.ONLINE_ZONE)
    nowhere = geocoder.locate(venue="", address="", zone="")

    assert (zone.lat, zone.lon, zone.precision) == (*ZONE_CENTROIDS["Ruzafa"], "zone")
    assert online.lat is None and online.lon is None and online.precision == "" and nowhere == online
    assert asked == [] and geocoder.asked == 0 and geocoder.save() is False and not (tmp_path / GEOCODE_CACHE_FILE).exists()


def test_a_place_that_could_not_be_placed_is_asked_again_after_a_month_only(asked, tmp_path: Path) -> None:
    cache = tmp_path / GEOCODE_CACHE_FILE
    old, recent = "2026-01-01T06:00:00+01:00", "2026-11-30T06:00:00+01:00"
    cache.write_text(json.dumps({"version": 1, "places": {"teatre talia, valencia": {"lat": None, "lon": None, "precision": "none", "query": "Teatre Talia, València", "tried": ["Teatre Talia, València", "Talia, València"], "asked_at": old}, "sala moon, valencia": {"lat": None, "lon": None, "precision": "none", "asked_at": recent}}}), encoding="utf-8")
    now = datetime.fromisoformat("2026-12-01T06:00:00+01:00")
    asked.answers["Talia, València"] = _Answer(candidates=[_candidate(**_TALIA)])
    geocoder = Geocoder(cache, logger=logging.getLogger("test"), now=lambda: now)

    talia = geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella")
    moon = geocoder.locate(venue="Sala Moon", address="", zone="Jesús")

    assert (talia.lat, talia.precision) == (39.4765878, "venue") and _queries(asked) == ["Teatre Talia, València", "Teatre Talia, València", "Talia, València"]  # the service answers differently on another day
    assert moon.precision == "zone" and len(asked) == 3 and NEGATIVE_TTL_DAYS == 30  # the recent negative is not asked again


# --- how the cache says when a place was asked (T-460) ----------------------------------------------------------------------
# The cache is written with the offset of Madrid; read through read_stamp(), a stamp with Z, with another offset and without a zone (which is
# UTC) is one instant: the first of December at five in UTC.
ASKED_AT = [pytest.param("2026-12-01T05:00:00Z", id="with Z"), pytest.param("2026-12-01T06:00:00+01:00", id="with +01:00"), pytest.param("2026-12-01T05:00:00", id="without a zone")]


def _geocoder_with_a_negative_answer(tmp_path: Path, asked_at: str, moment: datetime) -> Geocoder:
    """A geocoder whose cache says the service could not place Sala Moon when ``asked_at`` says, on the clock ``moment``."""
    cache = tmp_path / GEOCODE_CACHE_FILE
    cache.write_text(json.dumps({"version": 1, "places": {"sala moon, valencia": {"lat": None, "lon": None, "precision": "none", "asked_at": asked_at}}}), encoding="utf-8")
    return Geocoder(cache, logger=logging.getLogger("test"), now=lambda: moment)


def test_a_negative_answer_asked_without_its_zone_in_the_cache_is_not_asked_again_before_its_month(asked, tmp_path: Path) -> None:
    """A stamp without its zone is UTC: the negative answer holds for its month, counted from the instant of the stamp."""
    geocoder = _geocoder_with_a_negative_answer(tmp_path, "2026-12-01T05:00:00", datetime.fromisoformat("2026-12-20T06:00:00+01:00"))

    place = geocoder.locate(venue="Sala Moon", address="", zone="Jesús")

    assert place.precision == "zone" and len(asked) == 0  # asked on the first of December: not again before January


@pytest.mark.parametrize("asked_at", ASKED_AT)
def test_a_negative_answer_ends_its_month_at_the_instant_of_its_stamp_however_the_cache_wrote_it(asked, tmp_path: Path, asked_at) -> None:
    """The three shapes of one instant: the place is asked again at the same second for each."""
    just_before = _geocoder_with_a_negative_answer(tmp_path, asked_at, datetime.fromisoformat("2026-12-31T04:59:59+00:00")).locate(venue="Sala Moon", address="", zone="Jesús")
    assert just_before.precision == "zone" and len(asked) == 0  # a second is left
    again = _geocoder_with_a_negative_answer(tmp_path, asked_at, datetime.fromisoformat("2026-12-31T05:00:00+00:00")).locate(venue="Sala Moon", address="", zone="Jesús")

    assert again.precision == "zone" and len(asked) == 4  # asked again: two forms, an empty list once more each


def test_a_refusal_stops_the_asking_for_the_run_and_caches_what_was_answered(asked, tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    asked.answers["Teatre Talia, València"] = _Answer(candidates=[_candidate(**_TALIA)])
    asked.answers["Sala Moon, València"] = _Answer(status=429)
    cache = tmp_path / GEOCODE_CACHE_FILE
    geocoder = Geocoder(cache, logger=logging.getLogger("test"))

    placed = geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella")
    refused = geocoder.locate(venue="Sala Moon", address="", zone="Jesús")
    left = geocoder.locate(venue="Loco Club", address="", zone="Extramurs")  # not asked: the service said no

    assert (placed.precision, refused.precision, left.precision) == ("venue", "zone", "zone") and (refused.lat, refused.lon) == ZONE_CENTROIDS["Jesús"]
    assert _queries(asked) == ["Teatre Talia, València", "Sala Moon, València"] and geocoder.asked == 2
    assert "Nominatim answered HTTP 429. No place is asked again in this run" in geocoder.refused and geocoder.refused in caplog.text
    geocoder.save()
    assert sorted(json.loads(cache.read_text(encoding="utf-8"))["places"]) == ["teatre talia, valencia"]  # the refusal is not an answer: asked again next run


def test_a_refusal_on_the_second_form_keeps_the_run_polite_and_the_place_for_the_next_run(asked, tmp_path: Path) -> None:
    asked.answers["Edificio Rialto, València"] = _Answer(candidates=[_candidate("39.4700", "-0.3760", name="Carrer del Rialto", display_name="Carrer del Rialto, Ciutat Vella, Valencia", category="highway", kind="residential")])  # rejected: no retry
    asked.answers["Rialto, València"] = _Answer(status=403)
    cache = tmp_path / GEOCODE_CACHE_FILE
    geocoder = Geocoder(cache, logger=logging.getLogger("test"))

    assert geocoder.locate(venue="Edificio Rialto", address="", zone="Ciutat Vella").precision == "zone" and geocoder.asked == 2
    geocoder.save()
    assert json.loads(cache.read_text(encoding="utf-8"))["places"] == {}  # nothing learned: both forms asked again next run


def test_an_unreachable_service_is_not_retried_either(asked, tmp_path: Path) -> None:
    asked.answers["Teatre Talia, València"] = ConnectionError("no route")
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))

    assert geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella").precision == "zone"
    assert geocoder.locate(venue="Sala Moon", address="", zone="Jesús").precision == "zone" and _queries(asked) == ["Teatre Talia, València"]
    assert "could not be reached (ConnectionError: no route)" in geocoder.refused
    assert geocoder.save() is True and json.loads((tmp_path / GEOCODE_CACHE_FILE).read_text(encoding="utf-8"))["places"] == {}


def test_an_error_whose_message_quotes_an_address_leaves_the_address_out_of_the_reason(asked, tmp_path: Path, caplog) -> None:
    """The reason of the geocoder is logged and kept for the run: it names what happened, never the address a request error repeats (T-410)."""
    caplog.set_level(logging.WARNING)
    address = "https://nominatim.example.invalid/search?q=Teatre+Talia"  # made up, as is the whole message
    asked.answers["Teatre Talia, València"] = requests.exceptions.ConnectionError(f"connection refused for url: {address}")
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))

    assert geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella").precision == "zone"
    assert _queries(asked) == ["Teatre Talia, València"] and geocoder.asked == 1  # not asked again in this run

    assert "Nominatim could not be reached (ConnectionError). No place is asked again in this run" in geocoder.refused
    assert geocoder.refused in caplog.text and "example.invalid" not in caplog.text and "connection refused" not in caplog.text


def test_a_run_asks_at_most_the_quota(asked, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(geocode, "MAX_REQUESTS_PER_RUN", 1)
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))

    assert geocoder.locate(venue="Teatre Talia", address="", zone="Ciutat Vella").precision == "zone"
    assert geocoder.locate(venue="Sala Moon", address="", zone="Jesús").precision == "zone"

    assert _queries(asked) == ["Teatre Talia, València"] and "asked 1 times in this run already" in geocoder.refused


def test_a_cache_that_cannot_be_read_is_simply_empty(asked, tmp_path: Path) -> None:
    cache = tmp_path / GEOCODE_CACHE_FILE
    cache.write_text("{not json", encoding="utf-8")
    assert Geocoder(cache, logger=logging.getLogger("test")).locate(venue="Teatre Talia", address="", zone="Ciutat Vella").precision == "zone"
    cache.write_text(json.dumps({"version": 1, "places": {"teatre talia, valencia": "nonsense", "sala moon, valencia": {"lat": "x", "lon": 1, "precision": "venue"}}}), encoding="utf-8")
    assert len(Geocoder(cache, logger=logging.getLogger("test"))) == 0
    cache.write_text(json.dumps({"places": {"teatre talia, valència": {"lat": 39.4, "lon": -0.3, "precision": "venue", "query": "Teatre Talia, València"}}}), encoding="utf-8")
    assert len(asked) == 4  # both forms, each empty list once more, for the unreadable file only
    assert Geocoder(cache, logger=logging.getLogger("test")).locate(venue="Teatre Talia", address="", zone="Ciutat Vella").precision == "venue" and len(asked) == 4  # a good file is read, accents or not, and nothing is asked


# --- the step of the composer --------------------------------------------------------------------------


def test_every_zone_the_etl_can_name_has_a_centre() -> None:
    named = set(zones.ZONES.values()) | set(zones.VENUE_ZONES.values()) | set(zones.MUNICIPALITIES.values())
    assert named <= set(ZONE_CENTROIDS) and all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in ZONE_CENTROIDS.values())
    assert zones.is_municipality("Paterna") and zones.is_municipality("Sagunt") and not zones.is_municipality("Ruzafa") and not zones.is_municipality("")


def test_the_fields_of_a_record_get_their_coordinates_and_their_basis(asked, tmp_path: Path) -> None:
    asked.answers["Teatre Talia, València"] = _Answer(candidates=[_candidate(**_TALIA)])
    geocoder = Geocoder(tmp_path / GEOCODE_CACHE_FILE, logger=logging.getLogger("test"))
    fields = {"venue": "Teatre Talia", "address": "", "zone": "Ciutat Vella", "metadata": {"geo_basis": "stale", "source_label": "x"}}

    assert geocode.geocode_fields(fields, geocoder) == "venue" and fields["lat"] == 39.4765878 and fields["lon"] == -0.3780089
    assert fields["metadata"] == {"source_label": "x", "geo_basis": "venue"}
    bare = {"venue": "", "address": "", "zone": "", "metadata": {}}
    assert geocode.geocode_fields(bare, geocoder) == "none" and (bare["lat"], bare["lon"], bare["metadata"]) == (None, None, {})
