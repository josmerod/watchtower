"""Unit tests for T-072: Valencia events ETL date extraction.

Covers the three merged sources with fixture HTML/JSON and monkeypatched
``requests.get`` — no network in unit tests:

- visitvalencia.com: structured ``standard-card`` listing with Spanish
  "DD/MM/YYYY - DD/MM/YYYY" date text, plus the legacy heuristic fallback.
- eventbrite.es: schema.org ItemList JSON-LD with ISO startDate/endDate.
- meetup.com: JSON-LD array of schema.org Events with full ISO timestamps,
  plus the static event-card fallback carrying ``<time datetime>`` tags.
"""

import json
from datetime import UTC, datetime

import pytest
import requests

import src.etl.news.valencia_events_etl as valencia_events_etl
from src.config.settings import get_settings
from src.etl.news.valencia_events import geocode, http
from src.etl.news.valencia_events_etl import (
    ValenciaEvent,
    ValenciaEventsETL,
    _jsonld_offers,
    _parse_dates_from_text,
    _to_iso_date,
)
from Tests.etl.clocks import madrid_clock


class _Nothing:
    """What Nominatim answers when it places nothing: a 200 with an empty list."""

    status_code = 200
    headers: dict = {}

    def json(self):
        return []


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """The folders BaseETL creates when it starts go to tmp_path, never to the data/ of the checkout; Nominatim is never asked."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.setattr(geocode, "_pause", lambda seconds: None)
    monkeypatch.setattr(geocode, "_get", lambda url, **kwargs: _Nothing())  # the zone is the fallback of every record


class _BytesResponse:
    """Minimal requests.Response stand-in carrying raw page bytes; a 200 the shared HTTP helper can read."""

    def __init__(self, content: bytes):
        self.content = content
        self.status_code = 200
        self.headers: dict = {}

    def raise_for_status(self):
        return None


_YEAR = datetime.now().year  # fixtures stay valid across year rollovers


def _card(title: str, href: str, dates: str | None) -> str:
    """Build a visitvalencia listing card with the probed BEM structure."""
    dates_p = f'<p class="paragraph standard-card__dates">{dates}</p>' if dates is not None else ""
    return (
        '<div class="standard-card standard-card--horizontal standard-card--featured">'
        '<div class="standard-card__content">'
        f'<a class="link standard-card__link" href="{href}">'
        f'<h3 class="heading heading--mini standard-card__heading">{title}</h3>'
        f"{dates_p}"
        "</a>"
        "</div>"
        "</div>"
    )


VISITVALENCIA_HTML = (
    "<html><body>"
    "<h2>Main navigation</h2>"
    "<h2>EVENTOS EN VALÈNCIA</h2>"
    + _card(f"Cine de verano en València {_YEAR}: cartelera y espacios", "/agenda-valencia/cine-de-verano", f"17/08/{_YEAR} - 30/08/{_YEAR}")
    + _card("Mercado de Navidad", "/agenda-valencia/mercado-navidad", f"25/12/{_YEAR}")
    + _card("Exposición permanente sin fechas", "/agenda-valencia/sin-fechas", None)
    + "</body></html>"
).encode()

EVENTBRITE_HTML = (
    "<html><body>"
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"BreadcrumbList","itemListElement":[{"@type":"ListItem","position":1,"name":"Valencia"}]}'
    "</script>"
    '<script type="application/ld+json">'
    + json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "itemListElement": [
                {
                    "position": 1,
                    "@type": "ListItem",
                    "item": {
                        "startDate": f"{_YEAR}-11-26",
                        "endDate": f"{_YEAR}-11-27",
                        "name": "Valencia Tech Job Fair Autumn",
                        "description": "Connect, recruit and celebrate diversity.",
                        "url": "https://www.eventbrite.co.uk/e/valencia-tech-job-fair",
                        "location": {
                            "name": "Hotel ILUNION Valencia 4",
                            "address": {
                                "streetAddress": "1 Carrer de la Vall d'Aiora",
                                "addressLocality": "València",
                                "addressCountry": "ES",
                            },
                        },
                        "offers": {
                            "@type": "Offer",
                            "price": "0.00",
                            "priceCurrency": "EUR",
                            "availability": "https://schema.org/InStock",
                            "url": "https://www.eventbrite.co.uk/e/valencia-tech-job-fair#tickets",
                        },
                    },
                },
                {
                    "position": 2,
                    "@type": "ListItem",
                    "item": {
                        "startDate": f"{_YEAR}-09-05",
                        "name": "Noche de comedia",
                        "url": "https://www.eventbrite.com/e/noche-de-comedia",
                        "offers": {"@type": "AggregateOffer", "lowPrice": "12.5", "highPrice": "25", "priceCurrency": "EUR"},
                    },
                },
            ],
        }
    )
    + "</script>"
    '<script type="application/ld+json">{"broken": '
    "</body></html>"
).encode()

MEETUP_HTML = (
    "<html><body>"
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Organization","name":"Meetup","url":"https://www.meetup.com"}'
    "</script>"
    '<script type="application/ld+json">'
    + json.dumps(
        [
            {
                "@context": "https://schema.org",
                "@type": "Event",
                "name": "Sunset Beach Party & Dance",
                "url": "https://www.meetup.com/premiumvalencia/events/316214965/",
                "description": "Reggaeton & Latino open air session.",
                "startDate": f"{_YEAR}-08-28T18:30:00.000Z",
                "endDate": f"{_YEAR}-08-28T21:30:00.000Z",
                "location": {"name": "Playa de la Malvarrosa", "address": {"addressLocality": "València"}},
            },
            {
                "@context": "https://schema.org",
                "@type": "Event",
                "name": "Brunch de domingo",
                "url": "https://www.meetup.com/premiumvalencia/events/316214966/",
                "startDate": f"{_YEAR}-09-04T10:00:00+02:00[Europe/Madrid]",
                "endDate": "",
                "location": "Café de las Horas",
            },
            {
                "@context": "https://schema.org",
                "@type": "Event",
                "name": "Charla online",
                "url": "https://www.meetup.com/premiumvalencia/events/316214967/",
                "startDate": f"{_YEAR}-09-12T17:00:00.000Z",
                "location": {"@type": "VirtualLocation", "url": "https://www.meetup.com/premiumvalencia/events/316214967/"},
            },
        ]
    )
    + "</script>"
    "</body></html>"
).encode()

MEETUP_CARDS_HTML = (
    "<html><body>"
    '<div data-testid="event-card">'
    "<h3>Ruta de senderismo</h3>"
    f'<time datetime="{_YEAR}-09-10T19:00:00+02:00">{_YEAR}-09-10 19:00</time>'
    '<a href="https://www.meetup.com/premiumvalencia/events/1/">Ruta de senderismo</a>'
    "<p>Salida desde la plaza.</p>"
    "</div>"
    '<div data-testid="event-card">'
    "<h3>Quedada sin fecha</h3>"
    "</div>"
    "</body></html>"
).encode()


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------


def test_to_iso_date_normalizes_all_source_formats():
    assert _to_iso_date(f"17/08/{_YEAR}") == f"{_YEAR}-08-17"  # Spanish listing text
    assert _to_iso_date(f"7/8/{_YEAR}") == f"{_YEAR}-08-07"  # unpadded Spanish
    assert _to_iso_date(f"{_YEAR}-11-26") == f"{_YEAR}-11-26"  # plain ISO
    assert _to_iso_date(f"{_YEAR}-08-28T18:30:00.000Z") == f"{_YEAR}-08-28"  # meetup UTC timestamp
    assert _to_iso_date(f"{_YEAR}-09-04T10:00:00+02:00[Europe/Madrid]") == f"{_YEAR}-09-04"  # bracketed zone
    assert _to_iso_date(None) == ""
    assert _to_iso_date("") == ""


def test_to_iso_date_reads_a_zoned_timestamp_in_valencia_time():
    """A timestamp with a zone is the day it happens in Spain, not the day of its digits."""
    assert _to_iso_date("2026-11-27T19:30:00.000Z") == "2026-11-27"  # 20:30 in November (UTC+1)
    assert _to_iso_date("2026-11-27T23:30:00.000Z") == "2026-11-28"  # already the next day in Spain
    assert _to_iso_date("2026-08-28T18:30:00.000Z") == "2026-08-28"  # 20:30 in August (UTC+2)
    assert _to_iso_date("2026-08-27T23:30:00+00:00") == "2026-08-28"
    assert _to_iso_date("2026-08-27T23:30:00+00:00[Europe/Madrid]") == "2026-08-28"  # bracketed zone name
    # Without a zone the time is local already: read as it comes
    assert _to_iso_date("2026-11-27T23:30:00") == "2026-11-27"


def test_to_iso_date_rejects_garbage_and_invalid_dates():
    assert _to_iso_date("Cada dos semanas") == ""
    assert _to_iso_date("2026") == ""
    assert _to_iso_date(f"31/02/{_YEAR}") == ""  # impossible calendar date
    assert _to_iso_date(None) == ""


def test_parse_dates_from_text_handles_ranges_and_single_dates():
    assert _parse_dates_from_text(f"17/08/{_YEAR} - 30/08/{_YEAR}") == (f"{_YEAR}-08-17", f"{_YEAR}-08-30")
    assert _parse_dates_from_text(f"Del 17/08/{_YEAR} al 30/08/{_YEAR}") == (f"{_YEAR}-08-17", f"{_YEAR}-08-30")
    assert _parse_dates_from_text(f"Fecha: Del 1/12/{_YEAR} al 6/1/{_YEAR + 1}") == (f"{_YEAR}-12-01", f"{_YEAR + 1}-01-06")
    assert _parse_dates_from_text(f"25/12/{_YEAR}") == (f"{_YEAR}-12-25", "")
    assert _parse_dates_from_text(f"{_YEAR}-11-26 al {_YEAR}-11-27") == (f"{_YEAR}-11-26", f"{_YEAR}-11-27")
    # A repeated identical date is a one-day event, not a range
    assert _parse_dates_from_text(f"17/08/{_YEAR} - 17/08/{_YEAR}") == (f"{_YEAR}-08-17", "")
    # Month names without digits stay unparsed (kept in date_text only)
    assert _parse_dates_from_text("Del 5 de septiembre al 9 de septiembre") == ("", "")
    assert _parse_dates_from_text("") == ("", "")


# ---------------------------------------------------------------------------
# visitvalencia.com
# ---------------------------------------------------------------------------


def test_visitvalencia_standard_cards_extract_iso_dates(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(VISITVALENCIA_HTML))
    etl = ValenciaEventsETL()
    events = etl.get_valencia_events(f"{_YEAR}-09")

    by_title = {e["title"]: e for e in events}
    assert len(events) == 3

    cine = by_title[f"Cine de verano en València {_YEAR}: cartelera y espacios"]
    assert cine["start_date"] == f"{_YEAR}-08-17"
    assert cine["end_date"] == f"{_YEAR}-08-30"
    assert cine["date_text"] == f"17/08/{_YEAR} - 30/08/{_YEAR}"
    assert cine["url"] == "https://www.visitvalencia.com/agenda-valencia/cine-de-verano"
    assert cine["source"] == "visitvalencia.com"

    # Single-day event: end stays empty
    mercado = by_title["Mercado de Navidad"]
    assert mercado["start_date"] == f"{_YEAR}-12-25"
    assert mercado["end_date"] == ""

    # Undated event stays gracefully undated
    sin_fecha = by_title["Exposición permanente sin fechas"]
    assert sin_fecha["start_date"] == ""
    assert sin_fecha["end_date"] == ""


def test_visitvalencia_falls_back_to_heuristics_without_cards(monkeypatch):
    html = (f'<html><body><div><h3>Exposición de arte moderno</h3>Del 17/08/{_YEAR} al 30/08/{_YEAR}<a href="/agenda-valencia/arte">más</a></div></body></html>').encode()
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(html))
    etl = ValenciaEventsETL()
    events = etl.get_valencia_events(f"{_YEAR}-08")
    assert len(events) >= 1
    arte = next(e for e in events if e["title"] == "Exposición de arte moderno")
    assert "17/08" in arte["date_text"]


# ---------------------------------------------------------------------------
# eventbrite.es
# ---------------------------------------------------------------------------


def test_eventbrite_jsonld_items_carry_iso_dates(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(EVENTBRITE_HTML))
    etl = ValenciaEventsETL()
    events = etl.get_eventbrite_events()

    assert len(events) == 2
    job_fair = events[0]
    assert job_fair["title"] == "Valencia Tech Job Fair Autumn"
    assert job_fair["start_date"] == f"{_YEAR}-11-26"
    assert job_fair["end_date"] == f"{_YEAR}-11-27"
    assert job_fair["url"] == "https://www.eventbrite.co.uk/e/valencia-tech-job-fair"
    assert job_fair["source"] == "eventbrite.com"
    assert job_fair["metadata"]["location"] == "1 Carrer de la Vall d'Aiora, València"

    # Missing endDate stays empty, malformed JSON-LD block is skipped
    comedia = events[1]
    assert comedia["start_date"] == f"{_YEAR}-09-05"
    assert comedia["end_date"] == ""


# ---------------------------------------------------------------------------
# meetup.com
# ---------------------------------------------------------------------------


def test_meetup_jsonld_events_normalize_timestamps_to_dates(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(MEETUP_HTML))
    etl = ValenciaEventsETL()
    events = etl.get_meetup_events()

    assert len(events) == 3
    beach = events[0]
    assert beach["title"] == "Sunset Beach Party & Dance"
    assert beach["start_date"] == f"{_YEAR}-08-28"  # 18:30Z collapses to its calendar date
    assert beach["end_date"] == f"{_YEAR}-08-28"
    assert beach["url"] == "https://www.meetup.com/premiumvalencia/events/316214965/"
    assert beach["source"] == "meetup.com"
    assert beach["metadata"]["location"] == "València"

    brunch = events[1]
    assert brunch["start_date"] == f"{_YEAR}-09-04"  # +02:00[Europe/Madrid] zone ignored
    assert brunch["end_date"] == ""  # empty endDate passes through
    assert brunch["metadata"]["location"] == "Café de las Horas"


def test_meetup_card_fallback_parses_time_datetime(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(MEETUP_CARDS_HTML))
    etl = ValenciaEventsETL()
    events = etl.get_meetup_events()

    assert len(events) == 2
    ruta = events[0]
    assert ruta["title"] == "Ruta de senderismo"
    assert ruta["date_text"] == f"{_YEAR}-09-10T19:00:00+02:00"
    quedada = events[1]
    assert quedada["date_text"] == ""


def test_meetup_raises_on_total_failure_instead_of_reading_as_empty(monkeypatch):
    """A dead network is a failure of the source (T-219): it used to come back as [] and read as "no events published"."""
    def _boom(url, **kw):
        raise requests.ConnectionError("network down")

    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", _boom)
    etl = ValenciaEventsETL()
    with pytest.raises(requests.ConnectionError, match="network down"):
        etl.get_meetup_events()


def test_a_visitvalencia_page_without_its_cards_is_a_changed_page(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(b"<html><body><h1>En obras</h1></body></html>"))
    with pytest.raises(http.PageChangedError):
        ValenciaEventsETL().get_valencia_events(f"{_YEAR}-08")


# ---------------------------------------------------------------------------
# transform pipeline + model round-trip
# ---------------------------------------------------------------------------


def test_process_prefers_preset_iso_dates_over_date_text():
    etl = ValenciaEventsETL()
    processed = etl.process_valencia_events(
        [
            {
                "title": "Preset ISO wins",
                "url": "https://example.com/1",
                "source": "eventbrite.com",
                "date_text": "junk without dates",
                "start_date": f"{_YEAR}-11-26",
                "end_date": f"{_YEAR}-11-27",
            }
        ]
    )
    assert processed[0]["start_date"] == f"{_YEAR}-11-26"
    assert processed[0]["end_date"] == f"{_YEAR}-11-27"


def test_process_parses_spanish_text_dates_when_not_preset():
    etl = ValenciaEventsETL()
    processed = etl.process_valencia_events(
        [
            {
                "title": "Fiesta grande",
                "url": "https://example.com/2",
                "source": "visitvalencia.com",
                "date_text": f"Del 17/08/{_YEAR} al 30/08/{_YEAR}",
            },
            {
                "title": "Sin fecha",
                "url": "https://example.com/3",
                "source": "visitvalencia.com",
                "date_text": "Próximamente",
            },
        ]
    )
    fiesta = processed[0]
    assert fiesta["start_date"] == f"{_YEAR}-08-17"  # normalized to ISO, not DD/MM/YYYY
    assert fiesta["end_date"] == f"{_YEAR}-08-30"
    assert processed[1]["start_date"] == ""  # undated stays empty
    assert processed[1]["end_date"] == ""


def test_transform_yields_models_with_round_tripped_dates():
    etl = ValenciaEventsETL()
    models = etl.transform(
        [
            {
                "title": "Evento con fecha",
                "url": "https://example.com/1",
                "source": "visitvalencia.com",
                "date_text": f"17/08/{_YEAR} - 30/08/{_YEAR}",
                "start_date": "",
                "end_date": "",
            },
            {
                "title": "Evento sin fecha",
                "url": "https://example.com/2",
                "source": "meetup.com",
                "date_text": "",
                "start_date": "",
                "end_date": "",
                "metadata": {"location": "Café de las Horas"},
            },
        ]
    )
    assert all(isinstance(m, ValenciaEvent) for m in models)
    dated = next(m for m in models if m.title == "Evento con fecha")
    assert dated.start_date == f"{_YEAR}-08-17"
    assert dated.end_date == f"{_YEAR}-08-30"
    undated = next(m for m in models if m.title == "Evento sin fecha")
    assert undated.start_date == ""

    # Pydantic round-trip keeps the ISO strings the tab expects
    dumped = dated.model_dump()
    assert dumped["start_date"] == f"{_YEAR}-08-17"
    restored = ValenciaEvent.model_validate(dumped)
    assert restored.start_date == dated.start_date
    assert restored.end_date == dated.end_date

    # Extractor metadata survives processing (ics exporter reads it)
    assert undated.metadata.get("location") == "Café de las Horas"
    assert undated.metadata.get("api_source") == "valencia_scraper"


def test_remove_duplicates_prefers_dated_record():
    etl = ValenciaEventsETL()
    merged = etl.remove_duplicates(
        [
            {"title": "Duplicado", "url": "", "source": "visitvalencia.com", "date_text": "", "start_date": "", "end_date": ""},
            {"title": "Duplicado", "url": "https://example.com/1", "source": "visitvalencia.com", "date_text": f"25/12/{_YEAR}", "start_date": f"{_YEAR}-12-25", "end_date": ""},
        ]
    )
    assert len(merged) == 1
    assert merged[0]["start_date"] == f"{_YEAR}-12-25"
    assert merged[0]["url"] == "https://example.com/1"


# ---------------------------------------------------------------------------
# venue + price extraction (T-080)
# ---------------------------------------------------------------------------


def test_eventbrite_jsonld_extracts_venue_and_price(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(EVENTBRITE_HTML))
    etl = ValenciaEventsETL()
    events = etl.get_eventbrite_events()

    job_fair = events[0]
    assert job_fair["venue"] == "Hotel ILUNION Valencia 4"  # Place name, previously dropped
    assert job_fair["price_info"] == "Gratis"
    assert job_fair["is_free"] is True
    assert job_fair["metadata"]["offers_availability"] == "InStock"  # schema.org URL shortened
    assert job_fair["metadata"]["offers_url"].endswith("#tickets")
    # Address-based location keeps flowing alongside the named venue
    assert job_fair["metadata"]["location"] == "1 Carrer de la Vall d'Aiora, València"

    comedia = events[1]
    assert comedia["venue"] == ""  # no Place name on this item
    assert comedia["price_info"] == "12,50 – 25 €"
    assert comedia["is_free"] is False


def test_meetup_jsonld_extracts_venue_names(monkeypatch):
    monkeypatch.setattr("src.etl.news.valencia_events_etl.requests.get", lambda url, **kw: _BytesResponse(MEETUP_HTML))
    etl = ValenciaEventsETL()
    events = etl.get_meetup_events()

    beach = events[0]
    assert beach["venue"] == "Playa de la Malvarrosa"  # Place name wins for the venue
    assert beach["metadata"]["location"] == "València"  # address-based location unchanged
    assert beach["price_info"] == ""  # meetup exposes no offers
    assert beach["is_free"] is None

    brunch = events[1]
    assert brunch["venue"] == "Café de las Horas"  # bare string location is its own venue

    online = events[2]
    assert online["venue"] == ""  # VirtualLocation has no venue name
    assert online["metadata"]["location"] == ""


def test_jsonld_offers_price_shapes():
    # Plain Offer with comma decimals, Spanish formatting
    assert _jsonld_offers({"offers": {"price": "12,50", "priceCurrency": "EUR"}}) == {"price_info": "12,50 €", "is_free": False}
    # Zero price means free, with no currency suffix
    assert _jsonld_offers({"offers": {"price": 0}}) == {"price_info": "Gratis", "is_free": True}
    # AggregateOffer range collapses when low == high; availability/url captured
    agg = _jsonld_offers(
        {"offers": {"@type": "AggregateOffer", "lowPrice": "5", "highPrice": "5", "priceCurrency": "EUR", "availability": "https://schema.org/SoldOut", "url": "https://www.eventbrite.com/e/x#tickets"}}
    )
    assert agg["price_info"] == "5 €"
    assert agg["is_free"] is False
    assert agg["offers_availability"] == "SoldOut"
    assert agg["offers_url"] == "https://www.eventbrite.com/e/x#tickets"
    # Nested priceSpecification min/max (currency read from the spec)
    spec = _jsonld_offers({"offers": {"priceSpecification": {"@type": "PriceSpecification", "minPrice": "0", "maxPrice": "10", "priceCurrency": "EUR"}}})
    assert spec["price_info"] == "0 – 10 €"
    assert spec["is_free"] is False  # a range starting at 0 still has paid tiers
    # Offers as a list: first offer with a usable price wins
    assert _jsonld_offers({"offers": [{"price": "0"}, {"price": "20"}]}) == {"price_info": "Gratis", "is_free": True}
    # Non-EUR currency keeps its code instead of a fake euro symbol
    assert _jsonld_offers({"offers": {"price": "10", "priceCurrency": "USD"}}) == {"price_info": "10 USD", "is_free": False}
    # Only a low price → "Desde"
    assert _jsonld_offers({"offers": {"lowPrice": "3"}}) == {"price_info": "Desde 3 €", "is_free": False}


def test_jsonld_offers_stays_empty_without_usable_prices():
    # Absent / non-dict / garbage offers stay honestly unknown — never a fake price
    assert _jsonld_offers({}) == {}
    assert _jsonld_offers({"offers": "gratis"}) == {}
    assert _jsonld_offers({"offers": 42}) == {}
    assert _jsonld_offers({"offers": {"price": "consultar"}}) == {}
    assert _jsonld_offers({"offers": {"price": "-5"}}) == {}
    assert _jsonld_offers({"offers": []}) == {}


def test_transform_carries_venue_and_price_to_models():
    etl = ValenciaEventsETL()
    models = etl.transform(
        [
            {
                "title": "Evento con precio",
                "url": "https://example.com/1",
                "source": "eventbrite.com",
                "start_date": f"{_YEAR}-11-26",
                "venue": "Teatro El Musical",
                "price_info": "12,50 €",
                "is_free": False,
            },
            {
                "title": "Evento sin datos",
                "url": "https://example.com/2",
                "source": "visitvalencia.com",
            },
        ]
    )
    priced = next(m for m in models if m.title == "Evento con precio")
    assert priced.venue == "Teatro El Musical"
    assert priced.price_info == "12,50 €"
    assert priced.is_free is False

    # Sources without venue/price keep the honest defaults, also through a dump
    bare = next(m for m in models if m.title == "Evento sin datos")
    assert bare.venue == ""
    assert bare.price_info == ""
    assert bare.is_free is None
    dumped = bare.model_dump()
    assert dumped["venue"] == "" and dumped["price_info"] == "" and dumped["is_free"] is None


def test_process_sanitizes_junk_venue_price_values():
    etl = ValenciaEventsETL()
    processed = etl.process_valencia_events(
        [
            {
                "title": "Datos sucios",
                "source": "eventbrite.com",
                "venue": "  Hotel Ilusion  ",
                "price_info": None,
                "is_free": "yes",  # non-bool junk must not leak in as truthy
            }
        ]
    )
    assert processed[0]["venue"] == "Hotel Ilusion"
    assert processed[0]["price_info"] == ""
    assert processed[0]["is_free"] is None


def test_remove_duplicates_merges_venue_and_price():
    etl = ValenciaEventsETL()
    merged = etl.remove_duplicates(
        [
            {"title": "Feria", "url": "", "source": "eventbrite.com", "date_text": "", "start_date": "", "end_date": "", "venue": "", "price_info": "", "is_free": None},
            {
                "title": "Feria",
                "url": "https://example.com/1",
                "source": "eventbrite.com",
                "date_text": f"26/11/{_YEAR}",
                "start_date": f"{_YEAR}-11-26",
                "end_date": "",
                "venue": "Feria de València",
                "price_info": "Gratis",
                "is_free": True,
            },
        ]
    )
    assert len(merged) == 1
    assert merged[0]["venue"] == "Feria de València"
    assert merged[0]["price_info"] == "Gratis"
    assert merged[0]["is_free"] is True


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch):
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    monkeypatch.setattr(valencia_events_etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    (event,) = ValenciaEventsETL().process_valencia_events([{"title": "Feria", "url": "https://example.com/1", "source": "eventbrite.com", "start_date": "2026-12-05"}])

    assert event["metadata"]["processed_at"] == "2026-12-05T12:00:00+00:00"


# ---------------------------------------------------------------------------
# output file (T-178): by start date
# ---------------------------------------------------------------------------


def test_output_dir_is_the_etl_data_dir():
    """The file lands under the project root, whatever the working directory is."""
    etl = ValenciaEventsETL()
    assert etl.output_dir == etl.data_dir


def test_load_sorts_the_file_by_start_date(tmp_path, monkeypatch):
    """The saved file goes by start date; events without a date keep their order at the end."""
    etl = ValenciaEventsETL()
    monkeypatch.setattr(etl, "output_dir", tmp_path)

    etl.load(
        etl.transform(
            [
                {"title": "Más tarde", "url": "https://example.com/3", "source": "eventbrite.com", "start_date": "2026-12-07"},
                {"title": "Sin fecha", "url": "https://example.com/4", "source": "visitvalencia.com"},
                {"title": "Sin fecha tampoco", "url": "https://example.com/5", "source": "visitvalencia.com"},
                {"title": "Esta noche", "url": "https://example.com/6", "source": "meetup.com", "date_text": "2026-11-27T19:30:00.000Z"},
                {"title": "Todo el fin de semana", "url": "https://example.com/7", "source": "visitvalencia.com", "date_text": "27/11/2026 - 29/11/2026"},
            ]
        )
    )

    saved = json.loads((tmp_path / "valencia_events.json").read_text(encoding="utf-8"))
    assert [event["title"] for event in saved] == ["Esta noche", "Todo el fin de semana", "Más tarde", "Sin fecha", "Sin fecha tampoco"]
    assert saved[0]["start_date"] == "2026-11-27"  # the timestamp became an ISO date
    assert (saved[1]["start_date"], saved[1]["end_date"]) == ("2026-11-27", "2026-11-29")
