"""The page of an event (T-265): the place the listing leaves out, read once, with a budget.

The two agendas of Visit València print a title, dates and a link, and no venue: 151 of the 815
events of 2026-12-01 had no coordinates for that reason. The event's own page says where it takes
place («Lugar»), where that is on the map (a pin) and what kind of event it is («Categoría»).

The fixtures are slices of two public pages as they answered on 2026-12-01. No network: ``parse_page``
gets bytes, and ``PageReader`` reads through ``http.fetch_page``, which every test replaces.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import requests
import pytest

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news.valencia_events import http, pages
from src.etl.news.valencia_events.dates import MADRID
from src.etl.news.valencia_events.pages import PAGES_PER_RUN, PageFacts, PageReader, parse_page
from src.etl.news.valencia_events.storage import write_text_atomic

FIXTURES = Path(__file__).parent / "fixtures" / "valencia_events"
T1 = datetime(2026, 12, 1, 10, 0, tzinfo=MADRID)
T1_ISO = "2026-12-01T10:00:00+01:00"
PAGE = "https://www.visitvalencia.com/agenda-valencia/concierto-de-bunbury-en-valencia"
NO_PIN = "https://www.visitvalencia.com/agenda-valencia/disfruta-de-la-programacion-de-otono-e-invierno-de-letno"


def _page(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _event(url: str, **fields) -> dict:
    event = {"title": "Un evento", "url": url, "source": "visitvalencia.com/agenda-mensual", "start_date": "2026-12-05", "end_date": "2026-12-05", "tags": []}
    event.update(fields)
    return event


class _Fetch:
    """Stands in for ``http.fetch_page`` and ``http.pause``: counts the calls, answers per URL."""

    def __init__(self, bodies: dict[str, bytes | Exception], monkeypatch):
        self.bodies, self.urls, self.pauses = bodies, [], 0
        monkeypatch.setattr(pages, "fetch_page", self)
        monkeypatch.setattr(pages, "pause", self._pause)

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        answer = self.bodies[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _pause(self) -> None:
        self.pauses += 1


def _reader(tmp_path: Path, **kwargs) -> PageReader:
    return PageReader(tmp_path / "event_pages.json", now=lambda: T1, **kwargs)


# --- what a page says ------------------------------------------------------------------------------


def test_a_page_gives_the_address_the_venue_the_pin_and_the_category():
    facts = parse_page(_page("visitvalencia_event_page.html"))
    assert facts == PageFacts(
        address="C/ Bomber Ramón Duart, 12, València",
        venue="Roig Arena",
        lat=39.449086,
        lon=-0.364269,
        categories=("música",),
        title="Concierto de Bunbury en València",
    )
    assert facts.placed


def test_a_page_without_a_pin_gives_its_address_and_every_category_term():
    facts = parse_page(_page("visitvalencia_event_page_no_pin.html"))
    assert facts.address == "Calle Corona, 36. 46003 València"
    assert facts.venue == ""
    assert (facts.lat, facts.lon) == (None, None)
    assert facts.categories == ("exposición", "en familia")
    assert facts.title == "Disfruta de la programación de otoño e invierno de L’ETNO"
    assert facts.zone == "Centro histórico"  # the zone is the one Visit València names, not a zone of the ETL


def test_the_venue_is_the_lead_of_the_map_address_only_when_it_is_not_a_street():
    html = f"""<!doctype html><html><head><meta property="og:type" content="article"/><meta property="og:title" content="Una muestra"/></head><body>
    <div class="details-item"><p class="details-item__title">Lugar</p><div class="details-item__text">Carrer d'Eduardo Primo Yúfera, 1, València, España. </div></div>
    <div class="simple-map"><div class="map__address"><p> 1 Carrer d'Eduardo Primo Yúfera, València, 46013 </p></div></div>
    <script type="application/json" data-drupal-selector="drupal-settings-json">{{"vv_components":{{"simple_markers":[{{"lat":39.453044,"lng":-0.347136}}]}}}}</script>
    </body></html>"""
    facts = parse_page(html.encode())
    assert facts.address == "Carrer d'Eduardo Primo Yúfera, 1, València"
    assert facts.venue == ""  # a street leads the map address: the page names no venue
    assert (facts.lat, facts.lon) == (39.453044, -0.347136)
    assert facts.categories == ()


def test_a_pin_out_of_range_is_no_pin():
    html = '<html><head><meta property="og:type" content="article"/></head><body><script type="application/json">{"vv_components":{"simple_markers":[{"lat":999,"lng":-0.3}]}}</script></body></html>'
    assert (parse_page(html.encode()).lat, parse_page(html.encode()).lon) == (None, None)


def test_what_the_page_says_completes_the_record_and_is_never_said_twice():
    """The address and the venue of the page fill what the listing left empty; an address that repeats the venue is dropped; the listing's own words win."""
    event: dict = {}
    assert pages.apply_page_facts(event, PageFacts(address="FINCA EL RENEGADO S/N, 46315 Valencia", venue="Finca El Renegado S/N", lat=39.6, lon=-1.1, zone="Alrededores", categories=("exposición", "en familia"))) == (39.6, -1.1)
    assert (event["venue"], event.get("address", "")) == ("Finca El Renegado S/N", "")  # the map address was a name alone: said once, as the venue
    assert event["metadata"] == {"venue_basis": "page", "page_area": "Alrededores", "page_categories": ["exposición", "en familia"]}
    event = {"address": "C/ Mayor, 1, València", "metadata": {"page_area": "Centro histórico", "page_categories": ["exposición"]}}
    assert pages.apply_page_facts(event, PageFacts(address="C/ Menor, 2, València", venue="Roig Arena")) is None
    assert (event["address"], event["venue"], event["metadata"]) == ("C/ Mayor, 1, València", "Roig Arena", {"venue_basis": "page"})  # the page names no area nor category any more: the old ones go


def test_a_page_that_is_not_an_event_page_gives_nothing():
    assert parse_page("<html><head><meta property='og:type' content='website'/></head><body><h1>Página no encontrada</h1></body></html>".encode()) is None
    assert parse_page(b"") is None


def test_an_article_without_its_details_is_an_empty_answer_not_a_missing_page():
    """The link still opens an article but the block of the place is gone: nothing is known, and it is asked again a month later."""
    facts = parse_page('<html><head><meta property="og:type" content="article"/><meta property="og:title" content="Un evento"/></head><body><p>Texto</p></body></html>'.encode())
    assert facts == PageFacts(title="Un evento")


def test_an_event_page_of_valencia_es_gives_the_venue_it_prints():
    """The agenda of the Ayuntamiento prints «LUGAR: Sala Iturbi» on the page of the event, and nothing else of a place: no address, no pin."""
    facts = parse_page(_page("ayuntamiento_event_page.html"))
    assert facts == PageFacts(venue="Sala Iturbi", title="Concierto de la BSMV - 'Ciclo de órgano'")
    assert facts.placed


# --- reading once, with a budget -------------------------------------------------------------------

BSMV = "https://valencia.es/cas/agenda-de-la-ciudad/-/content/concierto-de-la-bsmv-ciclo-de-organo"  # as the file keeps it: canonical, without "www."


def test_a_page_is_asked_at_the_www_host_of_its_link(tmp_path, monkeypatch):
    """The file keeps links without "www." (one form for the same page); the certificate of valencia.es names www.valencia.es alone, so a bare link fails the handshake."""
    fetch = _Fetch({"https://www.valencia.es/cas/agenda-de-la-ciudad/-/content/concierto-de-la-bsmv-ciclo-de-organo": _page("ayuntamiento_event_page.html")}, monkeypatch)
    reader = _reader(tmp_path)
    reader.read([_event(BSMV, source="valencia.es")])
    assert fetch.urls == ["https://www.valencia.es/cas/agenda-de-la-ciudad/-/content/concierto-de-la-bsmv-ciclo-de-organo"]
    assert reader.asked == 1 and reader.facts(BSMV).venue == "Sala Iturbi"


def test_a_page_is_asked_once_and_remembered(tmp_path, monkeypatch):
    fetch = _Fetch({PAGE: _page("visitvalencia_event_page.html"), PAGE + "/": _page("visitvalencia_event_page.html")}, monkeypatch)
    events = [_event(PAGE, title="Sesión uno"), _event(PAGE + "/", title="Sesión dos"), _event(PAGE + "?utm_source=x", title="Sesión tres")]
    reader = _reader(tmp_path)
    reader.read(events)
    assert fetch.urls == [PAGE]  # one page, whatever the link's trailing slash or query
    assert reader.asked == 1
    assert reader.save() is True
    assert fetch.pauses == 1

    again = _reader(tmp_path)
    again.read(events)
    assert again.asked == 0
    assert fetch.urls == [PAGE]
    assert again.facts(PAGE) == PageFacts(address="C/ Bomber Ramón Duart, 12, València", venue="Roig Arena", lat=39.449086, lon=-0.364269, categories=("música",), title="Concierto de Bunbury en València", asked_at=T1_ISO)

    stored = json.loads((tmp_path / "event_pages.json").read_text(encoding="utf-8"))
    assert stored["version"] == 1 and list(stored["pages"]) == [pages.canonical_url(PAGE)]  # remembered in one form, whatever the link


def test_no_more_than_the_budget_is_read_in_a_run_a_second_apart(tmp_path, monkeypatch):
    third = "https://www.visitvalencia.com/agenda-valencia/tercer-evento"
    fetch = _Fetch({PAGE: _page("visitvalencia_event_page.html"), NO_PIN: _page("visitvalencia_event_page_no_pin.html"), third: _page("visitvalencia_event_page.html")}, monkeypatch)
    events = [_event(PAGE), _event(NO_PIN), _event(third)]
    assert PAGES_PER_RUN == 40

    reader = _reader(tmp_path, budget=2)
    reader.read(events)
    assert len(fetch.urls) == 2
    assert fetch.pauses == 2  # a pause before every request, the first one included
    reader.save()

    next_run = _reader(tmp_path, budget=2)
    next_run.read(events)
    assert sorted(fetch.urls) == sorted([PAGE, NO_PIN, third])  # the third page waited for the next run
    assert next_run.save() is True


def test_the_events_without_a_place_come_first_then_the_ones_still_to_come(tmp_path, monkeypatch):
    later = "https://www.visitvalencia.com/agenda-valencia/mas-adelante"
    ended = "https://www.visitvalencia.com/agenda-valencia/ya-paso"
    placed = "https://www.visitvalencia.com/agenda-valencia/con-lugar"
    body = _page("visitvalencia_event_page.html")
    fetch = _Fetch({url: body for url in (PAGE, later, ended, placed)}, monkeypatch)
    events = [
        _event(later, start_date="2027-01-10", end_date="2027-01-10"),
        _event(placed, venue="Palau de la Música", start_date="2026-12-02", end_date="2026-12-02"),
        _event(ended, start_date="2026-11-20", end_date="2026-11-22"),
        _event(PAGE),
    ]
    _reader(tmp_path, budget=3).read(events)
    assert fetch.urls == [PAGE, later, ended]  # the one that already names its venue is asked last


def test_only_the_pages_of_the_three_agendas_with_event_pages_are_read(tmp_path, monkeypatch):
    """The two agendas of Visit València and the agenda of the Ayuntamiento link to event pages; a link is read only for the source it belongs to."""
    fetch = _Fetch({"https://www.visitvalencia.com/agenda-valencia/destacado": _page("visitvalencia_event_page.html")}, monkeypatch)
    events = [
        _event(PAGE, source="valencia.es"),  # a Visit València link under another source: not read
        _event("https://www.meetup.com/valencia-codes/events/123/", source="meetup.com"),
        _event("https://www.visitvalencia.com/agenda-valencia/en-otro-sitio", source="valencia.es"),
        _event("", source="visitvalencia.com/agenda-mensual"),
        _event("https://www.visitvalencia.com/agenda-valencia/destacado", source="visitvalencia.com"),
    ]
    _reader(tmp_path).read(events)
    assert fetch.urls == ["https://www.visitvalencia.com/agenda-valencia/destacado"]


def test_a_refusal_stops_the_reading_for_the_run_and_teaches_nothing(tmp_path, monkeypatch):
    second = "https://www.visitvalencia.com/agenda-valencia/otro-evento"
    fetch = _Fetch({PAGE: http.SourceBlockedError(PAGE, 429, "3600"), second: _page("visitvalencia_event_page.html")}, monkeypatch)
    reader = _reader(tmp_path)
    reader.read([_event(PAGE), _event(second)])
    assert fetch.urls == [PAGE]
    assert reader.asked == 0
    assert "429" in reader.refused and "Retry-After: 3600" in reader.refused
    assert reader.facts(PAGE) is None and reader.facts(second) is None
    assert reader.save() is False
    assert not (tmp_path / "event_pages.json").exists()


def test_an_error_on_one_page_does_not_stop_the_others(tmp_path, monkeypatch):
    second = "https://www.visitvalencia.com/agenda-valencia/otro-evento"
    fetch = _Fetch({PAGE: requests.HTTPError("500 Server Error"), second: _page("visitvalencia_event_page.html")}, monkeypatch)
    reader = _reader(tmp_path)
    reader.read([_event(PAGE), _event(second)])
    assert fetch.urls == [PAGE, second]
    assert reader.asked == 1
    assert reader.failed == [pages.canonical_url(PAGE)]  # the page is named as the cache names it
    assert reader.facts(PAGE) is None and reader.facts(second).venue == "Roig Arena"


def test_a_page_that_gave_no_place_is_asked_again_a_month_later(tmp_path, monkeypatch):
    empty = "https://www.visitvalencia.com/agenda-valencia/sin-lugar"
    fetch = _Fetch({empty: '<html><head><meta property="og:type" content="article"/></head><body></body></html>'.encode()}, monkeypatch)
    reader = _reader(tmp_path)
    reader.read([_event(empty)])
    reader.save()
    assert reader.asked == 1

    still = PageReader(tmp_path / "event_pages.json", now=lambda: datetime(2026, 12, 29, 10, 0, tzinfo=MADRID))
    still.read([_event(empty)])
    assert still.asked == 0  # a negative answer holds for 30 days
    later = PageReader(tmp_path / "event_pages.json", now=lambda: datetime(2027, 1, 5, 10, 0, tzinfo=MADRID))
    later.read([_event(empty)])
    assert later.asked == 1 and fetch.urls == [empty, empty]


# --- how the cache says when a page was asked (T-460) ----------------------------------------------------------------------
# The cache is written with the offset of Madrid; read through read_stamp(), a stamp with Z, with another offset and without a
# zone (which is UTC) is one instant.
ONE = "https://example.invalid/sin-lugar"  # a test address: the domain is never asked
ONE_ASKED = "https://www.example.invalid/sin-lugar"  # the form the reader asks a page in: a test address too
NO_PLACE_PAGE = b'<html><head><meta property="og:type" content="article"/></head><body></body></html>'
ASKED_AT = [pytest.param("2026-12-01T10:00:00Z", id="with Z"), pytest.param("2026-12-01T11:00:00+01:00", id="with +01:00"), pytest.param("2026-12-01T10:00:00", id="without a zone")]


def _asked_on_the_first_of_december(tmp_path: Path, monkeypatch, asked_at: str) -> None:
    """A cache that says the page at ONE gave no place when ``asked_at`` says, under a source whose pages are read."""
    monkeypatch.setattr(pages, "PAGE_HOSTS", {"example.invalid": "example.invalid"})  # the pages of this source are the ones to read
    write_text_atomic(tmp_path / "event_pages.json", json.dumps({"version": 1, "pages": {ONE: {"asked_at": asked_at}}}))


def _read_again(tmp_path: Path, monkeypatch, moment: datetime) -> PageReader:
    """A reader of that cache on ``moment``, the page at ONE answering no place again."""
    _Fetch({ONE_ASKED: NO_PLACE_PAGE}, monkeypatch)
    reader = PageReader(tmp_path / "event_pages.json", now=lambda: moment)
    reader.read([_event(ONE, source="example.invalid")])
    return reader


def test_a_page_asked_without_its_zone_in_the_cache_does_not_fail_the_run(tmp_path, monkeypatch):
    """A stamp without its zone is UTC: the page is dated at its instant next to the aware clock of the module, and nothing is raised."""
    _asked_on_the_first_of_december(tmp_path, monkeypatch, "2026-12-01T10:00:00")

    reader = _read_again(tmp_path, monkeypatch, datetime(2026, 12, 20, 10, 0, tzinfo=MADRID))

    assert reader.asked == 0  # a negative answer holds for 30 days, counted from the instant of the stamp


@pytest.mark.parametrize("asked_at", ASKED_AT)
def test_a_page_is_asked_again_thirty_days_after_the_instant_of_its_stamp_however_the_cache_wrote_it(tmp_path, monkeypatch, asked_at):
    """The three shapes of one instant end the month at the same second."""
    _asked_on_the_first_of_december(tmp_path, monkeypatch, asked_at)

    just_before = _read_again(tmp_path, monkeypatch, datetime(2026, 12, 31, 9, 59, 59, tzinfo=UTC))
    reader = _read_again(tmp_path, monkeypatch, datetime(2026, 12, 31, 10, 0, tzinfo=UTC))

    assert just_before.asked == 0
    assert reader.asked == 1


def test_an_absent_or_malformed_cache_means_nothing_is_known_yet(tmp_path):
    path = tmp_path / "event_pages.json"
    assert len(_reader(tmp_path)) == 0
    write_text_atomic(path, "{not json")
    assert len(_reader(tmp_path)) == 0
    write_text_atomic(path, json.dumps({"version": 1, "pages": {PAGE: {"venue": "Roig Arena"}, "bad": "x", "nan": {"lat": "39", "lon": -0.3}}}))
    reader = _reader(tmp_path)
    assert len(reader) == 1
    assert reader.facts(PAGE).venue == "Roig Arena"


def test_a_place_is_never_asked_twice_even_when_the_record_lost_its_dates(tmp_path, monkeypatch):
    fetch = _Fetch({PAGE: _page("visitvalencia_event_page.html")}, monkeypatch)
    first = _reader(tmp_path)
    first.read([_event(PAGE)])
    first.save()
    _reader(tmp_path).read([_event(PAGE, start_date="", end_date="")])
    assert fetch.urls == [PAGE]


def test_the_request_carries_the_identifiable_user_agent(tmp_path, monkeypatch):
    calls: list[dict] = []

    class _Response:
        status_code = 200
        content = _page("visitvalencia_event_page.html")
        headers: dict = {}

        def raise_for_status(self) -> None:
            return None

    def get(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return _Response()

    monkeypatch.setattr(http.requests, "get", get)
    monkeypatch.setattr(pages, "pause", lambda: None)
    _reader(tmp_path).read([_event(PAGE)])
    assert calls[0]["headers"] == {"User-Agent": WATCHTOWER_USER_AGENT}
    assert calls[0]["timeout"] == http.REQUEST_TIMEOUT_SECONDS


# --- the line of a page that could not be read (T-397) -------------------------------------------------


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_line_of_a_page_that_cannot_be_read_names_the_type_of_the_error_and_never_its_message(tmp_path, monkeypatch, caplog):
    """The message of the error quoted an address. The line names the type of the error, and the page by what it is (T-446): never an address."""
    fetch = _Fetch({PAGE: requests.HTTPError(f"500 Server Error for url: {MARK}")}, monkeypatch)
    reader = _reader(tmp_path)
    caplog.set_level(logging.WARNING, logger=reader.logger.name)

    reader.read([_event(PAGE)])

    assert fetch.urls == [PAGE] and reader.asked == 0  # asked once: the error of a page is not retried
    assert reader.failed == [pages.canonical_url(PAGE)]  # the page is remembered as the cache names it
    assert [record.getMessage() for record in caplog.records if record.name == reader.logger.name and record.levelno == logging.WARNING] == ["Could not read the event page «Un evento» (Visit València · agenda mensual): HTTPError"]
    assert MARK not in caplog.text


# --- the line names the page by what it is and the source by its label, never by an address (T-446) -----------------

MADE_UP = "https://www.example.invalid/agenda-valencia/un-evento"  # made up: the link of the event below; no site answers it
# A logger of the test. The one the reader takes by default is the first of the process to configure the root logger when this test runs
# alone, and that configuration drops the handler of ``caplog``: nothing would be captured.
LOG = logging.getLogger("valencia_events.test.pages")
THE_AGENDAS = [  # (the key of each source whose records link to event pages, the label the registry holds for it)
    ("visitvalencia.com", "Visit València"),
    ("visitvalencia.com/agenda-mensual", "Visit València · agenda mensual"),
    ("valencia.es", "Ayuntamiento de València"),
]


def _read_a_page_that_cannot_be_read(tmp_path: Path, monkeypatch, caplog, source: str, **fields) -> tuple[_Fetch, PageReader]:
    """An event of ``source`` whose link is the made-up address, whose page cannot be read; the line of it is left in ``caplog``."""
    monkeypatch.setitem(pages.PAGE_HOSTS, source, "example.invalid")  # the pages of the source live at the made-up host
    fetch = _Fetch({MADE_UP: requests.ConnectionError(f"the wire was cut for {MADE_UP}")}, monkeypatch)
    reader = _reader(tmp_path, logger=LOG)
    caplog.set_level(logging.WARNING, logger=LOG.name)

    reader.read([_event(MADE_UP, source=source, **fields)])

    assert fetch.urls == [MADE_UP] and reader.asked == 0  # asked once: the error of a page is not retried
    return fetch, reader


def _warnings(caplog, reader: PageReader) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == reader.logger.name and record.levelno == logging.WARNING]


@pytest.mark.parametrize("source, label", THE_AGENDAS)
def test_the_line_of_a_page_that_cannot_be_read_names_the_event_and_its_source_and_never_the_address(tmp_path, monkeypatch, caplog, source: str, label: str):
    """The line printed the address of the page. It names the page by the title of its event and the source by the label of the registry."""
    fetch, reader = _read_a_page_that_cannot_be_read(tmp_path, monkeypatch, caplog, source, title="Concierto de prueba")

    assert reader.failed == [pages.canonical_url(MADE_UP)]  # remembered as failed under the address, as before: only the line changes
    assert _warnings(caplog, reader) == [f"Could not read the event page «Concierto de prueba» ({label}): ConnectionError"]
    assert "example.invalid" not in caplog.text


def test_the_line_of_a_page_that_cannot_be_read_names_the_page_by_its_slug_when_the_event_has_no_title(tmp_path, monkeypatch, caplog):
    fetch, reader = _read_a_page_that_cannot_be_read(tmp_path, monkeypatch, caplog, "visitvalencia.com/agenda-mensual", title="")

    assert _warnings(caplog, reader) == ["Could not read the event page «un-evento» (Visit València · agenda mensual): ConnectionError"]  # the slug of the link, never the address
    assert "example.invalid" not in caplog.text


def test_the_page_that_cannot_be_read_is_the_one_of_the_event_the_line_names(tmp_path, monkeypatch, caplog):
    """Two events link to two pages: each line names the event of the page that could not be read."""
    monkeypatch.setitem(pages.PAGE_HOSTS, "visitvalencia.com/agenda-mensual", "example.invalid")
    first = MADE_UP.replace("un-evento", "primer-evento")  # made up as well
    fetch = _Fetch({first: _page("visitvalencia_event_page.html"), MADE_UP: requests.ConnectionError("the wire was cut")}, monkeypatch)
    reader = _reader(tmp_path, logger=LOG)
    caplog.set_level(logging.WARNING, logger=LOG.name)

    reader.read([_event(MADE_UP, title="Segundo evento"), _event(first, title="Primer evento")])

    assert fetch.urls == [first, MADE_UP] and reader.facts(first).venue == "Roig Arena"
    assert _warnings(caplog, reader) == ["Could not read the event page «Segundo evento» (Visit València · agenda mensual): ConnectionError"]
