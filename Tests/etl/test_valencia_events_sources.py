"""The new sources of Valencia events (T-143): what each listing gives, read from a trimmed copy of its page.

Every fixture under ``fixtures/valencia_events/`` is a slice of the public page as it answered on
2026-11-28: the few cards the parser needs and nothing else. No network: ``parse`` gets bytes.

What these tests pin, per source: the dates are the ones the page prints (nothing is invented, T-193),
the clock and the venue are kept when the page has them and stay empty when it does not, and the
records are in the shape the composer reads (``records.build_record``).
"""

import importlib
import logging
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news.valencia_events import dates, http
from src.etl.news.valencia_events import sources as sources_module
from src.etl.news.valencia_events.records import CITY_VALENCIA
from src.etl.news.valencia_events.sources import LEGACY_SOURCE_KEYS, SOURCE_BY_KEY, SOURCES
from src.etl.news.valencia_events.sources import ayuntamiento, escalante, eventbrite, feriavalencia, filmoteca, ivam, larambleta, lesarts, loco_club, meetup, meetup_tech, palau_musica, teatre_principal, toneladas, upv, visitvalencia, visitvalencia_monthly

FIXTURES = Path(__file__).parent / "fixtures" / "valencia_events"
FETCH_DAY = date(2026, 11, 28)  # the day the fixture pages were read


def _page(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _assert_well_formed(records, source):
    """Every record carries its source id, a title and an ISO start date; a URL, when there is one, is absolute."""
    assert records, "the fixture must yield records"
    for record in records:
        assert record["source"] == source
        assert record["title"].strip()
        assert record["start_date"] == "" or date.fromisoformat(record["start_date"])
        assert record["url"] == "" or record["url"].startswith("https://")
        assert record["end_date"] == "" or record["end_date"] >= record["start_date"]


# --- the registry ---------------------------------------------------------------------------------


def test_the_registry_lists_seventeen_sources_with_unique_keys():
    keys = [source.key for source in SOURCES]
    assert len(keys) == 17
    assert len(set(keys)) == 17
    assert SOURCE_BY_KEY.keys() == set(keys)


def test_the_three_legacy_sources_come_first_and_are_marked():
    assert [source.key for source in SOURCES[:3]] == ["visitvalencia.com", "meetup.com", "eventbrite.com"]
    assert LEGACY_SOURCE_KEYS == {"visitvalencia.com", "meetup.com", "eventbrite.com"}


@pytest.mark.parametrize("source", SOURCES, ids=lambda source: source.key)
def test_every_source_is_keyless_and_fetchable(source):
    assert source.label
    assert source.urls, "the pages a run reads are listed, for the report"
    assert all(url.startswith("https://") for url in source.urls)
    assert callable(source.fetch)
    assert "key" not in source.key and "@" not in source.key


def test_every_parser_emits_a_registered_source():
    """A record whose source is not in the registry would lose its label in the report."""
    parsed = [
        ayuntamiento.parse(_page("ayuntamiento_agenda.html")),
        visitvalencia_monthly.collect([_page("visitvalencia_monthly.html")]),
        filmoteca.parse(_page("filmoteca.html")),
        lesarts.parse(_page("lesarts.html")),
        teatre_principal.parse(_page("teatre_principal.html")),
        escalante.parse(_page("escalante.html")),
        larambleta.parse(_page("larambleta.html")),
        feriavalencia.parse(_page("feriavalencia.html"), FETCH_DAY),
        ivam.parse_page(_page("ivam_actividades.html"), "activities"),
        ivam.parse_page(_page("ivam_exposiciones.html"), "exhibitions"),
        meetup_tech.parse(_page("meetup_tech.html")),
        palau_musica.parse(_page("palau_musica.html")),
        loco_club.parse(_page("loco_club.html")),
        toneladas.parse(_page("toneladas.html"), FETCH_DAY),
        upv.parse(_page("upv_culture.xml")),
    ]
    for records in parsed:
        assert {record["source"] for record in records} <= SOURCE_BY_KEY.keys()


# --- health: "no events published" is not "the page changed or refused" (T-219, finding 2) ----------------------


SILENT_PAGE = b"<html><body><h1>Mantenimiento</h1></body></html>"
STRUCTURED_BUT_EMPTY = b'<html><body><script type="application/ld+json">[{"@context":"https://schema.org","@type":"ItemList"}]</script></body></html>'


class _Response:
    def __init__(self, status: int, content: bytes = b"", headers: dict | None = None):
        self.status_code, self.content, self.headers = status, content, headers or {}

    def raise_for_status(self):
        return None


def _answer(monkeypatch: pytest.MonkeyPatch, *modules, page: bytes) -> None:
    """Every ``fetch_page`` of ``modules`` returns ``page``; no pause between requests."""
    monkeypatch.setattr(http, "pause", lambda: None)
    for module in modules:
        monkeypatch.setattr(module, "fetch_page", lambda url, **kwargs: page)


@pytest.mark.parametrize("source", SOURCES, ids=lambda source: source.key)
def test_a_page_that_lost_its_listing_is_a_changed_page_not_an_empty_agenda(source, monkeypatch):
    """A 200 whose page no longer holds the listing is a failure of the source, not "nothing on": it must not read as empty."""
    modules = {importlib.import_module(source.fetch.__module__), visitvalencia, visitvalencia_monthly}  # the featured agenda reads through visitvalencia
    _answer(monkeypatch, *(module for module in modules if hasattr(module, "fetch_page")), page=SILENT_PAGE)

    with pytest.raises(http.PageChangedError):
        source.fetch()


def test_a_listing_that_is_there_and_lists_nothing_is_an_empty_agenda(monkeypatch):
    """The Ayuntamiento array and Meetup's structured data are there even with no event: then, and only then, nothing is published."""
    _answer(monkeypatch, ayuntamiento, page=b"<html><script>var eventosInicio = [];\n</script></html>")
    assert ayuntamiento.fetch() == []
    _answer(monkeypatch, meetup, page=STRUCTURED_BUT_EMPTY)
    assert meetup.fetch_events() == []
    _answer(monkeypatch, eventbrite, page=STRUCTURED_BUT_EMPTY)
    assert eventbrite.fetch_events() == []


def test_meetup_and_eventbrite_no_longer_swallow_a_refusal(monkeypatch):
    """A 429 used to come out of the two legacy sources as "no events". It propagates now, and the composer reports it blocked."""
    monkeypatch.setattr(http.requests, "get", lambda url, headers=None, timeout=None: _Response(429, headers={"Retry-After": "3600"}))
    try:
        with pytest.raises(http.SourceBlockedError):
            meetup.fetch_events()
        asked = []
        monkeypatch.setattr(http.requests, "get", lambda url, headers=None, timeout=None: asked.append(url))
        with pytest.raises(http.SourceBlockedError):  # the host is known: no second request
            meetup_tech.fetch()
        assert asked == []
    finally:
        http.reset_blocked_hosts()


def test_the_legacy_sources_read_through_the_shared_http_helper(monkeypatch):
    """The project's User-Agent (T-418), one request each, and the body goes to the parser."""
    seen: list[tuple[str, str]] = []

    def _get(url, headers=None, timeout=None):
        seen.append((url, headers["User-Agent"]))
        return _Response(200, STRUCTURED_BUT_EMPTY)

    monkeypatch.setattr(http.requests, "get", _get)
    assert meetup.fetch_events() == [] and eventbrite.fetch_events() == []
    assert [url for url, _ in seen] == [meetup.FIND_URL, eventbrite.LISTING_URL]
    assert [agent for _, agent in seen] == [WATCHTOWER_USER_AGENT, WATCHTOWER_USER_AGENT]


def test_the_featured_agenda_asks_once_under_the_project_s_agent(monkeypatch):
    """A month of the featured agenda (T-418): one request under the project's User-Agent, and the body goes to the parser."""
    seen: list[tuple[str, str]] = []

    def _get(url, headers=None, timeout=None):
        seen.append((url, headers["User-Agent"]))
        return _Response(200, _page("visitvalencia_monthly.html"))

    monkeypatch.setattr(http.requests, "get", _get)
    assert visitvalencia.fetch_month("2026-12")
    assert [url for url, _ in seen] == [visitvalencia.month_url("2026-12")]
    assert [agent for _, agent in seen] == [WATCHTOWER_USER_AGENT]


# --- Ayuntamiento de València ---------------------------------------------------------------------


def test_ayuntamiento_reads_the_embedded_array_and_maps_its_categories():
    records = ayuntamiento.parse(_page("ayuntamiento_agenda.html"))
    _assert_well_formed(records, ayuntamiento.SOURCE)
    assert len(records) == 5
    by_title = {record["title"]: record for record in records}
    pergola = by_title["Ciclo 'Els concerts de la Pèrgola'"]
    # Epoch milliseconds read as the Valencia calendar day; the page prints no clock, venue or price
    assert pergola["start_date"] == "2026-11-14" and pergola["end_date"] == "2026-12-19"
    assert pergola["category"] == "música"
    assert pergola["start_time"] == "" and pergola["venue"] == "" and pergola["price_info"] == ""
    assert pergola["is_free"] is None
    assert pergola["city"] == CITY_VALENCIA
    assert pergola["url"].startswith(ayuntamiento.DETAIL_URL)
    assert pergola["metadata"]["source_category"] == "MÚSICA"
    assert by_title["Exposición 'Jaume I, regnar el futur' - MuVIM"]["category"] == "arte"
    assert by_title["Feria de atracciones de Navidad"]["category"] == "ferias"


def test_ayuntamiento_leaves_out_programmes():
    """A "programación" or a year-long "actividades" agenda is a container, not an event."""
    titles = {record["title"] for record in ayuntamiento.parse(_page("ayuntamiento_agenda.html"))}
    assert "Museo de Prehistoria de València - Actividades" not in titles
    assert not any("rogramaci" in title for title in titles)
    assert all(record["metadata"]["span_days"] < 180 for record in ayuntamiento.parse(_page("ayuntamiento_agenda.html")))


def test_ayuntamiento_keeps_a_permanent_facility_for_the_tab_to_flag():
    """A museum open all year is an offer, not a container (T-219): the parser keeps it and the normaliser flags it."""
    year = (date(2026, 1, 1), date(2026, 12, 31))
    assert ayuntamiento.is_programme_container("Museo de Història de València", *year) is False
    assert ayuntamiento.is_programme_container("Escalante - Programación", date(2026, 1, 1), date(2026, 1, 2)) is True
    assert ayuntamiento.is_programme_container("Bioparc - Agenda de actividades", date(2026, 1, 1), date(2026, 7, 1)) is True  # 180 days of "actividades"
    assert ayuntamiento.is_programme_container("Taller de fin de semana", date(2026, 1, 1), date(2026, 1, 2)) is False


def test_ayuntamiento_page_without_the_array_is_a_changed_page():
    """No array, or one that no longer parses, is the page having changed (T-219); only ``[]`` says nothing is published."""
    with pytest.raises(http.PageChangedError):
        ayuntamiento.parse(b"<html><body>Mantenimiento</body></html>")
    with pytest.raises(http.PageChangedError):
        ayuntamiento.parse(b"<script>var eventosInicio = [{broken;\n</script>")


# --- Visit València, monthly agenda ----------------------------------------------------------------


def test_monthly_agenda_merges_the_cards_of_one_event_into_one_span():
    records = visitvalencia_monthly.collect([_page("visitvalencia_monthly.html")])
    _assert_well_formed(records, visitvalencia_monthly.SOURCE)
    by_title = {record["title"]: record for record in records}
    assert len(records) == 3
    ruzafa = by_title["Explora Ruzafa y su historia con esta visita cultural"]
    # Three cards of the same event: 16/06/2025–31/12/2026, 23/06/2025–07/01/2027, 30/06/2025–14/01/2027
    assert (ruzafa["start_date"], ruzafa["end_date"]) == ("2025-06-16", "2027-01-14")
    assert ruzafa["metadata"]["sessions"] == 3
    assert ruzafa["url"] == "https://www.visitvalencia.com/agenda-valencia/explora-ruzafa-y-su-historia-con-esta-visita-cultural"
    assert ruzafa["venue"] == "" and ruzafa["category"] == ""  # the listing names neither


def test_monthly_agenda_single_day_and_card_without_date():
    records = visitvalencia_monthly.collect([_page("visitvalencia_monthly.html")])
    single = next(record for record in records if record["title"] == "Ciclo de conciertos de flamenco en Les Arts")
    assert (single["start_date"], single["end_date"], single["date_text"]) == ("2026-11-27", "", "27/11/2026")
    # The fixture holds five dated cards: three of one event, and two of one day each
    assert sum(record["metadata"]["sessions"] for record in records) == 5


def _card(node_id: str, title: str, dates: str | None) -> str:
    date_div = f'<div class="card__date">{dates}</div>' if dates is not None else ""
    return f'<div class="card card--event" data-history-node-id="{node_id}" about="/agenda-valencia/x">{date_div}<h3 class="card__heading">{title}</h3></div>'


def test_monthly_agenda_skips_a_card_without_a_readable_date():
    html = "<html><body>" + _card("1", "Sin fecha", "Próximamente") + _card("2", "Con fecha", "12/12/2026") + _card("3", "Sin dia", None) + "</body></html>"
    records = visitvalencia_monthly.collect([html.encode()])
    assert [(record["title"], record["start_date"], record["end_date"]) for record in records] == [("Con fecha", "2026-12-12", "")]
    assert visitvalencia_monthly.collect([b"<html><body></body></html>"]) == []


def test_monthly_agenda_merges_touching_spans_only():
    merge = visitvalencia_monthly.merge_intervals
    a, b, c = date(2026, 11, 1), date(2026, 11, 10), date(2026, 11, 11)
    # Overlapping spans, whatever the order they come in
    assert merge([(b, c), (a, b)]) == [(a, c)]
    # Touching: the next starts the day after the previous ends
    assert merge([(a, a), (date(2026, 11, 2), date(2026, 11, 4))]) == [(a, date(2026, 11, 4))]
    # A gap of one day keeps two spans
    assert merge([(a, a), (date(2026, 11, 3), date(2026, 11, 3))]) == [(a, a), (date(2026, 11, 3), date(2026, 11, 3))]


def test_monthly_agenda_month_url():
    assert visitvalencia_monthly.month_url("2026-12") == visitvalencia_monthly.AGENDA_URL + "?date=2026-12"


# --- Filmoteca ------------------------------------------------------------------------------------


def test_filmoteca_keeps_the_clock_and_the_hall_and_splits_the_sessions():
    records = filmoteca.parse(_page("filmoteca.html"))
    _assert_well_formed(records, filmoteca.SOURCE)
    sherlock = [record for record in records if record["title"] == "LA VIDA PRIVADA DE SHERLOCK HOLMES"]
    assert [(record["start_date"], record["start_time"]) for record in sherlock] == [("2026-11-28", "18:00"), ("2026-11-29", "20:00")]
    first = sherlock[0]
    assert first["venue"] == "Edificio Rialto" and first["category"] == "cine"
    assert first["all_day"] is False and first["end_time"] == "" and first["price_info"] == ""
    assert first["metadata"]["cycle"] == "BILLY WILDER"
    assert first["metadata"]["ticket_url"].startswith("https://taquilla.ivc.gva.es/")
    assert "Billy Wilder" in first["description"]


# --- Palau de les Arts -----------------------------------------------------------------------------


def test_lesarts_reads_the_date_boxes_and_skips_the_ones_without_a_date():
    records = lesarts.parse(_page("lesarts.html"))
    _assert_well_formed(records, lesarts.SOURCE)
    by_title = {record["title"]: record for record in records}
    assert set(by_title) == {"FRANCO FAGIOLI", "Matins a Les Arts", "LOHENGRIN", "PLEC"}  # the first box of the page has no date box
    fagioli = by_title["FRANCO FAGIOLI"]
    assert (fagioli["start_date"], fagioli["end_date"], fagioli["start_time"]) == ("2026-11-28", "", "19:00")
    assert fagioli["venue"] == "Sala Principal" and fagioli["category"] == "música"
    assert fagioli["description"] == "FARINELLI"


def test_lesarts_resolves_a_range_that_crosses_new_year():
    matins = next(record for record in lesarts.parse(_page("lesarts.html")) if record["title"] == "Matins a Les Arts")
    # "Del DO 29.11.26 al DO 14.02.27"
    assert (matins["start_date"], matins["end_date"], matins["start_time"]) == ("2026-11-29", "2027-02-14", "12:00")


def test_lesarts_keeps_the_hour_the_page_prints_even_when_it_looks_odd():
    """The page says 19:29 h for a preview: the source's text is kept, not corrected (T-193)."""
    lohengrin = next(record for record in lesarts.parse(_page("lesarts.html")) if record["title"] == "LOHENGRIN")
    assert (lohengrin["start_date"], lohengrin["start_time"], lohengrin["venue"]) == ("2026-12-09", "19:29", "Aula Magistral")


# --- Teatre Principal ------------------------------------------------------------------------------


def test_teatre_principal_names_the_hall_the_company_plays_in():
    records = teatre_principal.parse(_page("teatre_principal.html"))
    _assert_well_formed(records, teatre_principal.SOURCE)
    assert len(records) == 4
    assert all(record["category"] == "teatro" for record in records)
    dorian = records[0]
    # "del 28 al 29 noviembre de 2026 · Teatre Principal de València al Teatre Martín i Soler"  # codespell:ignore -- venue name
    assert (dorian["start_date"], dorian["end_date"], dorian["venue"]) == ("2026-11-28", "2026-11-29", "Teatre Martín i Soler")  # codespell:ignore -- venue name
    assert dorian["metadata"]["company"] == "Teatre Principal de València"
    assert dorian["all_day"] is True and dorian["price_info"] == ""


def test_teatre_principal_venue_of():
    assert teatre_principal.venue_of("Teatre Principal de València al Teatre Martín i Soler") == ("Teatre Martín i Soler", "Teatre Principal de València")  # codespell:ignore -- venue name
    assert teatre_principal.venue_of("Teatre Principal de València") == ("Teatre Principal de València", "")
    assert teatre_principal.venue_of("") == (teatre_principal.DEFAULT_VENUE, "")


def test_teatre_principal_skips_the_season_pass_and_an_undated_production():
    html = (
        b'<div class="minificha"><p class="fecha">20 diciembre de 2026</p><h2><a href="https://ivc.gva.es/x">ABONO 2027</a></h2></div>'
        b'<div class="minificha"><p class="fecha">Proximamente</p><h2><a href="https://ivc.gva.es/y">Una obra</a></h2></div>'
        b'<div class="minificha"><p class="fecha">20 diciembre de 2026</p><h2><a href="https://ivc.gva.es/z">Otra obra</a></h2></div>'
    )
    records = teatre_principal.parse(html)
    assert [(record["title"], record["start_date"]) for record in records] == [("Otra obra", "2026-12-20")]


# --- Escalante ------------------------------------------------------------------------------------


def test_escalante_keeps_the_hall_the_audience_and_the_company():
    records = escalante.parse(_page("escalante.html"))
    _assert_well_formed(records, escalante.SOURCE)
    assert len(records) == 4
    eruga = records[0]
    assert eruga["title"] == "Rrrrrr. Història d\u2019una eruga"
    assert (eruga["start_date"], eruga["end_date"], eruga["date_text"]) == ("2026-11-25", "2026-11-30", "25/11/2026 - 30/11/2026")
    assert eruga["category"] == "infantil" and eruga["tags"] == ["teatro"]
    assert eruga["venue"] == "Centro Cultural Nau 3 Ribes" and eruga["description"] == "Príncep Totilau"
    assert eruga["metadata"]["audience"] == "De 2 a 6 años"
    selva = records[1]
    assert (selva["start_date"], selva["end_date"]) == ("2026-12-18", "")  # "18/12/2026 - 18/12/2026" is one day
    assert selva["venue"] == "Teatre Martín i Soler - Palau de les Arts"  # codespell:ignore -- venue name


# --- La Rambleta ----------------------------------------------------------------------------------


def test_larambleta_reads_the_labels_and_the_written_dates():
    records = larambleta.parse(_page("larambleta.html"))
    _assert_well_formed(records, larambleta.SOURCE)
    by_title = {record["title"]: record for record in records}
    assert set(by_title) == {"ECLIPSI TOTAL", "Veladas – Ghibli Tributo", "Muestra de Teatro Emergente – \u2018El gran sarau\u2019", "Concierto Solidario: Carmina Burana de Carl Orff"}
    assert (by_title["ECLIPSI TOTAL"]["start_date"], by_title["ECLIPSI TOTAL"]["end_date"]) == ("2026-11-27", "2026-11-28")
    assert by_title["Veladas – Ghibli Tributo"]["category"] == "música"  # labels: musica, teatro
    assert by_title["Muestra de Teatro Emergente – \u2018El gran sarau\u2019"]["category"] == "teatro"  # labels: escenicas, la-cambra
    assert all(record["venue"] == larambleta.VENUE and record["start_time"] == "" for record in records)


def test_larambleta_drops_blog_cards_and_the_placeholder_date():
    titles = {record["title"] for record in larambleta.parse(_page("larambleta.html"))}
    assert "Ram Sessions 2026" not in titles  # labelled blog
    assert not any("9999" in record["date_text"] for record in larambleta.parse(_page("larambleta.html")))


def test_larambleta_a_title_that_says_what_the_show_is_wins_over_a_wrong_label():
    """The page files a choral concert under ``humor``; "Concierto" in the title is the better evidence."""
    carmina = next(record for record in larambleta.parse(_page("larambleta.html")) if "Carmina" in record["title"])
    assert carmina["category"] == "música"
    assert "humor" in carmina["metadata"]["labels"]
    assert larambleta.category_of(["humor"], "Concierto Solidario") == "música"
    assert larambleta.category_of(["humor"], "Un monologo") == "humor"
    assert larambleta.category_of(["ram-club"], "Ram Session") == ""


# --- Feria Valencia -------------------------------------------------------------------------------


def test_feriavalencia_dates_the_list_from_the_day_of_the_fetch():
    records = feriavalencia.parse(_page("feriavalencia.html"), FETCH_DAY)
    _assert_well_formed(records, feriavalencia.SOURCE)
    assert [(record["start_date"], record["end_date"]) for record in records] == [
        ("2026-11-27", "2026-11-29"),
        ("2026-11-29", ""),
        ("2026-12-03", "2026-12-05"),
        ("2026-12-04", "2026-12-06"),
        ("2026-12-16", "2026-12-17"),
    ]
    assert all(record["venue"] == feriavalencia.VENUE for record in records)
    assert records[0]["date_text"] == "27 Nov / 29 Nov"


def test_feriavalencia_category_comes_from_the_sectors():
    records = feriavalencia.parse(_page("feriavalencia.html"), FETCH_DAY)
    by_title = {record["title"]: record for record in records}
    assert by_title["2 RUEDAS"]["category"] == "ferias"
    assert by_title["EXPO 42K FERIA VALENCIA"]["category"] == "deporte"
    assert by_title["EDOS – Cumbre Europea de Operadores de Drones"]["category"] == "tech"
    assert by_title["EDOS – Cumbre Europea de Operadores de Drones"]["tags"] == ["profesional"]  # codespell:ignore -- Spanish
    assert by_title["Elecciones Seccionales y CPCCS Ecuador 2027"]["category"] == "otro"


def test_feriavalencia_invents_no_year_when_the_list_is_not_the_calendar_it_expects():
    """The page prints "27 Nov" without a year: the year comes from the day of the fetch, or not at all."""
    assert feriavalencia.parse(_page("feriavalencia.html"), date(2027, 6, 1)) == []
    assert feriavalencia.parse(b"<html><body>Sin eventos</body></html>", FETCH_DAY) == []


def test_feriavalencia_crosses_new_year_inside_the_list():
    html = (
        b'<div class="evento sector-feria"><h3 class="elementor-heading-title"><a href="https://feriavalencia.com/a">Feria A</a></h3><ul class="elementor-post-info"><li>28 Dic</li><li>/ 30 Dic</li></ul></div>'
        b'<div class="evento sector-feria"><h3 class="elementor-heading-title"><a href="https://feriavalencia.com/b">Feria B</a></h3><ul class="elementor-post-info"><li>8 Ene</li><li>/ 10 Ene</li></ul></div>'
    )
    records = feriavalencia.parse(html, date(2026, 12, 20))
    assert [(record["title"], record["start_date"], record["end_date"]) for record in records] == [("Feria A", "2026-12-28", "2026-12-30"), ("Feria B", "2027-01-08", "2027-01-10")]


# --- IVAM -----------------------------------------------------------------------------------------


def test_ivam_reads_the_cards_and_categories_from_the_typology():
    activities = ivam.parse_page(_page("ivam_actividades.html"), "activities")
    exhibitions = ivam.parse_page(_page("ivam_exposiciones.html"), "exhibitions")
    for records in (activities, exhibitions):
        _assert_well_formed(records, ivam.SOURCE)
        assert all(record["venue"] == "IVAM" and record["city"] == CITY_VALENCIA for record in records)
    by_title = {record["title"]: record for record in activities}
    assert (by_title["Encuentro con T. J. Demos en 'Pensamiento Anfibio'"]["start_date"], by_title["Encuentro con T. J. Demos en 'Pensamiento Anfibio'"]["category"]) == ("2026-12-01", "charlas y talleres")
    assert by_title["Taller familiar. La veueta del museu"]["category"] == "infantil"
    # "25 ene. 2026 – 08 dic. 2026"
    assert (by_title["Taller familiar. La veueta del museu"]["start_date"], by_title["Taller familiar. La veueta del museu"]["end_date"]) == ("2026-01-25", "2026-12-08")
    shows = {record["title"]: record for record in exhibitions}
    assert shows["Regina de Miguel. Un mundo turbiamente vivo"]["category"] == "arte"
    assert (shows["Regina de Miguel. Un mundo turbiamente vivo"]["start_date"], shows["Regina de Miguel. Un mundo turbiamente vivo"]["end_date"]) == ("2026-10-28", "2027-04-11")


# --- Meetup, technology ---------------------------------------------------------------------------


def test_meetup_tech_keeps_valencia_and_shows_the_local_hour():
    records = meetup_tech.parse(_page("meetup_tech.html"))
    _assert_well_formed(records, meetup_tech.SOURCE)
    assert len(records) == 4  # the fifth event of the fixture is held by another city's group
    assert all(record["category"] == "tech" for record in records)
    codes = records[0]
    assert codes["title"] == "Quality vs. velocity: can you have both?"
    # 17:00Z on 2 December is 18:00 in València
    assert (codes["start_date"], codes["start_time"], codes["date_text"]) == ("2026-12-02", "18:00", "2026-12-02T17:00:00.000Z")
    assert codes["venue"] == "Deutsche Telekom Office" and codes["address"].startswith("Av. del Marqués de Sotelo")
    assert codes["metadata"]["group"] == "valencia-codes"


def test_meetup_tech_is_in_valencia():
    assert meetup_tech.is_in_valencia("Valencia, Valencia", "https://www.meetup.com/some-group/events/1/")
    assert meetup_tech.is_in_valencia("Madrid", "https://www.meetup.com/python-valencia/events/1/")
    assert not meetup_tech.is_in_valencia("Alicante", "https://www.meetup.com/alicante-devs/events/1/")
    assert not meetup_tech.is_in_valencia("", "")


# --- the agendas added with T-219: one plain request each ----------------------------------------------


def test_the_three_new_agendas_make_one_request_each_with_the_identifiable_user_agent(monkeypatch):
    """The listing is read once, with the User-Agent that names the tool, and the body goes to the parser."""
    pages = {palau_musica.LISTING_URL: _page("palau_musica.html"), loco_club.HOME_URL: _page("loco_club.html"), toneladas.LISTING_URL: _page("toneladas.html")}
    seen: list[tuple[str, str]] = []

    def _get(url, headers=None, timeout=None):
        seen.append((url, headers["User-Agent"]))
        return _Response(200, pages[url])

    monkeypatch.setattr(http.requests, "get", _get)
    assert [len(source.fetch(fetch_day=FETCH_DAY) if source is toneladas else source.fetch()) for source in (palau_musica, loco_club, toneladas)] == [5, 5, 7]
    assert [url for url, _ in seen] == [palau_musica.LISTING_URL, loco_club.HOME_URL, toneladas.LISTING_URL]
    assert all(agent == WATCHTOWER_USER_AGENT for _, agent in seen)
    assert (palau_musica.SOURCE, loco_club.SOURCE, toneladas.SOURCE) == ("palauvalencia.com", "lococlub.es", "16toneladas.com")


# --- Palau de la Música -------------------------------------------------------------------------------


def test_palau_musica_reads_the_spanish_title_the_date_and_the_hour():
    records = palau_musica.parse(_page("palau_musica.html"))
    _assert_well_formed(records, palau_musica.SOURCE)
    goldberg = records[0]
    assert goldberg["title"] == "Variaciones Goldberg: el laberinto de la memoria"  # the first Spanish line; the page prints it in three languages
    assert goldberg["description"] == "Xavier Torres, piano\nCambra al Palau (5)"  # the lines under it are the performers
    assert (goldberg["start_date"], goldberg["start_time"], goldberg["end_date"], goldberg["date_text"]) == ("2026-12-02", "19:30", "", "02/12/2026")
    assert goldberg["url"] == "https://palauvalencia.com/event?id=2798&mod=1795167301"
    assert goldberg["venue"] == "Palau de la Música" and goldberg["city"] == CITY_VALENCIA
    assert goldberg["price_info"] == "" and goldberg["is_free"] is None  # the cards print no price
    assert goldberg["category"] == "música" and goldberg["metadata"]["default_category"] == "música"  # a concert hall says so by construction: the words of a title do not decide
    assert goldberg["metadata"]["source_category"] == "cicle-cambra"


def test_palau_musica_takes_its_categories_from_its_own_filters():
    by_title = {record["title"]: record for record in palau_musica.parse(_page("palau_musica.html"))}
    assert by_title["EL CASCANUECES Y EL REY DE LOS RATONES"]["category"] == "infantil"  # Palau Kids
    assert by_title["VISUALS – BETACAM y Espíritu Sagrado"]["category"] == "cine"  # Mostra Cinema del Mediterrani
    concert = by_title["Unión Musical Santa Cecilia de Caudete"]
    assert concert["is_free"] is True and concert["metadata"]["source_category"] == "concerts-gratu-ts"  # the page files it under Conciertos Gratuitos
    schubert = by_title["Sinfonía La Grande de Schubert"]
    assert schubert["description"] == "FREIBURGER BAROCKORCHESTER\nFrancesca Pia Vitale, soprano\nPablo Heras-Casado, director"  # "<strong>Heras-Casado</strong>, director" is one line


def test_palau_musica_skips_the_test_card_and_a_card_it_cannot_date():
    page = _page("palau_musica.html")
    records = palau_musica.parse(page)
    assert [record["metadata"]["show_id"] for record in records] == ["2798", "2680", "2873", "2867", "2572"]  # 1237 is a test event dated 2030 whose "title" is a whole page
    undated = page.replace(b'data-date="02/12/2026"', b'data-date=""')
    assert undated != page and "Variaciones Goldberg: el laberinto de la memoria" not in [record["title"] for record in palau_musica.parse(undated)]


# --- Loco Club ---------------------------------------------------------------------------------------


def test_loco_club_reads_the_tile_and_takes_the_price_from_the_json_ld():
    records = loco_club.parse(_page("loco_club.html"))
    _assert_well_formed(records, loco_club.SOURCE)
    assert [record["title"] for record in records] == ["NUKI", "10ª FERIA DEL DISCO", "CÍRCULO NOCHEBUENA", "FIESTA FIN DE AÑO NUEVOS ECOS: GLUU! + TEEN DWAYNE + LÚMINA + BADALL", "CIRCUIT A-BANDA + LA PREVIA: DUPLA + HOLISTIKS"]
    nuki = records[0]
    # The tile says 19:30 and so does the description ("APERTURA/DOORS 19:30 H."); the plugin's JSON-LD says 20:30:00+01:00
    assert (nuki["start_date"], nuki["start_time"], nuki["date_text"]) == ("2026-12-02", "19:30", "2 Dic")
    assert (nuki["price_info"], nuki["is_free"]) == ("Anticipada: 20€", False)
    assert nuki["url"] == "https://lococlub.es/events/nuki/"
    # The doors-and-show line stays (it says when the concert starts; the tile prints the doors); the link of the video after it goes (see below)
    assert nuki["description"].startswith("APERTURA/DOORS 19:30 H. - CONCIERTO/SHOW 20:00 H. NUKI es un trío")
    assert nuki["venue"] == "Loco Club" and nuki["city"] == CITY_VALENCIA
    assert nuki["category"] == "música" and nuki["metadata"]["default_category"] == "música"  # a rock club's programme: "Talleres Molina" is a band, not a talk
    assert (nuki["metadata"]["event_id"], nuki["metadata"]["jsonld_start"]) == ("6628", "2026-12-02T20:30:00+01:00")


def test_loco_club_drops_a_link_from_the_head_of_a_description_and_keeps_the_rest():
    by_title = {record["title"]: record for record in loco_club.parse(_page("loco_club.html"))}
    # The plugin puts the video's link between its doors-and-show line and the first word about the event: in the lists the link took most of the excerpt
    assert "http" not in by_title["NUKI"]["description"] and "http" not in by_title["CIRCUIT A-BANDA + LA PREVIA: DUPLA + HOLISTIKS"]["description"]
    assert by_title["CIRCUIT A-BANDA + LA PREVIA: DUPLA + HOLISTIKS"]["description"].startswith("APERTURA/DOORS 20:30 H. - CONCIERTO/SHOW 21:00 H. Concierto de DUPLA")
    assert by_title["10ª FERIA DEL DISCO"]["description"] == "APERTURA 10:00 H. - CIERRE 20:00 H. 10ª edición de la FERIA DEL DISCO en Loco Club"  # no link: as the page prints it
    # A link that starts among the first characters goes, whole; one further in is part of the text
    head = "a" * 100 + " https://example.org/x " + "b" * 50
    assert loco_club.without_head_links(head) == "a" * 100 + " " + "b" * 50
    straddling = "a" * 120 + " https://" + "c" * 40 + " b"
    assert loco_club.without_head_links(straddling) == "a" * 120 + " b"
    further_in = "a" * 139 + " https://example.org/x " + "b" * 50
    assert loco_club.without_head_links(further_in) == further_in
    assert loco_club.without_head_links(" https://example.org/x \n NUKI es un trío") == "NUKI es un trío"
    assert loco_club.without_head_links("APERTURA/DOORS 19:30 H.\nhttps://example.org/x\nNUKI es un trío") == "APERTURA/DOORS 19:30 H.\nNUKI es un trío"


def test_loco_club_trusts_the_tile_when_the_json_ld_runs_past_midnight_or_into_summer_time():
    by_title = {record["title"]: record for record in loco_club.parse(_page("loco_club.html"))}
    # The tile says 24 Dic 23:55; the JSON-LD says 2026-12-25T00:55:00+01:00
    nochebuena = by_title["CÍRCULO NOCHEBUENA"]
    assert (nochebuena["start_date"], nochebuena["start_time"], nochebuena["end_date"]) == ("2026-12-24", "23:55", "")
    # 1 Abr 20:30 on the tile, 22:30:00+02:00 in the JSON-LD
    circuit = by_title["CIRCUIT A-BANDA + LA PREVIA: DUPLA + HOLISTIKS"]
    assert (circuit["start_date"], circuit["start_time"], circuit["price_info"]) == ("2027-04-01", "20:30", "Anticipada: 15€")


def test_loco_club_says_free_when_the_page_does_and_files_the_record_fair_under_fairs():
    by_title = {record["title"]: record for record in loco_club.parse(_page("loco_club.html"))}
    fair = by_title["10ª FERIA DEL DISCO"]
    assert (fair["price_info"], fair["is_free"], fair["category"]) == ("Entrada libre", True, "ferias")  # its label says Mercadillos
    assert fair["metadata"]["labels"] == ["Mercadillos"]
    assert (by_title["CÍRCULO NOCHEBUENA"]["price_info"], by_title["CÍRCULO NOCHEBUENA"]["is_free"]) == ("Round 1: 15€ / Round 2: 17,50€ / Round 3: 20€", False)
    party = by_title["FIESTA FIN DE AÑO NUEVOS ECOS: GLUU! + TEEN DWAYNE + LÚMINA + BADALL"]
    assert (party["price_info"], party["is_free"]) == ("Gratis", True)  # a price of exactly zero
    assert by_title["CÍRCULO NOCHEBUENA"]["metadata"]["labels"] == ["Party !"] and by_title["CÍRCULO NOCHEBUENA"]["category"] == "fiestas"  # its label says it is a party


def test_loco_club_skips_a_tile_whose_json_ld_date_disagrees_with_it():
    """The year comes from the JSON-LD date only when it is the tile's date or the day after."""
    page = _page("loco_club.html")
    moved = page.replace(b"2026-12-02T20:30:00+01:00", b"2026-12-20T20:30:00+01:00")
    assert moved != page and "NUKI" not in [record["title"] for record in loco_club.parse(moved)]
    without = page.replace(b'"@type": "Event"', b'"@type": "Exhibition"')
    assert without != page and loco_club.parse(without) == []  # a tile without its block has no year: it is not dated


# --- 16 Toneladas ------------------------------------------------------------------------------------


def test_toneladas_reads_the_cards_and_dates_them_by_their_weekday():
    records = toneladas.parse(_page("toneladas.html"), FETCH_DAY)
    _assert_well_formed(records, toneladas.SOURCE)
    assert [(record["title"], record["start_date"], record["start_time"]) for record in records] == [
        ("THE NEW CLASSICS", "2026-12-01", "20:00"),  # a Tuesday in 2026
        ("THE SADIES + TERRA LIGHTFOOT", "2026-12-02", "20:30"),
        ("CERVATANA + EL DIABLO DE SHANGHAI", "2026-12-04", "22:00"),
        ("#5 BIG DUCKTAIL´S PARTY WEEKEND: SÁBADO", "2026-12-12", ""),  # no hour on the card: all-day
        ("TURIA BLUES RIVER 2ª EDICIÓN", "2027-01-03", "17:30"),  # January after December: the next year
        ("IGNITE", "2027-01-14", ""),
        ("DEA MATRONA", "2027-04-05", "21:00"),
    ]
    assert all(record["all_day"] == (record["start_time"] == "") for record in records)
    assert all(record["venue"] == "16 Toneladas" and record["city"] == CITY_VALENCIA for record in records)
    # whatever a band's name says: "Apartamentos Acapvlco + Talleres Molina" is a concert, not a workshop
    assert all(record["category"] == "música" for record in records)


def test_toneladas_prints_the_price_the_status_and_the_link():
    by_title = {record["title"]: record for record in toneladas.parse(_page("toneladas.html"), FETCH_DAY)}
    sadies = by_title["THE SADIES + TERRA LIGHTFOOT"]
    assert sadies["url"] == "https://16toneladas.com/events/the-sadies-6-02-12-2026"
    assert (sadies["price_info"], sadies["is_free"], sadies["metadata"]["status"]) == ("18€ / 22€", False, "")
    assert (by_title["THE NEW CLASSICS"]["price_info"], by_title["THE NEW CLASSICS"]["is_free"]) == ("Entrada libre", True)
    assert by_title["CERVATANA + EL DIABLO DE SHANGHAI"]["metadata"]["status"] == "Sold out"
    assert (sadies["date_text"], sadies["metadata"]["weekday"]) == ("DIC · 02 · MIÉ · 20:30", "MIÉ")


def test_toneladas_invents_no_year_for_a_weekday_that_fits_none():
    """The card prints no year: it is the first of the fetch year and the two after in which the printed weekday falls on that date."""
    assert dates.year_of_weekday(12, 1, 1, 2026) == 2026  # Tuesday 1 December 2026
    assert dates.year_of_weekday(1, 3, 6, 2026) == 2027  # Sunday 3 January 2027
    assert dates.year_of_weekday(2, 29, 1, 2026) == 2028  # a leap day: Tuesday 29 February 2028 (2026 and 2027 have none)
    assert dates.year_of_weekday(12, 2, 0, 2026) is None  # 2 December is a Monday in none of 2026, 2027, 2028: the weekday printed is wrong
    assert dates.year_of_weekday(2, 30, 0, 2026) is None  # not a date
    assert dates.weekday_number("MAR") == 1 and dates.weekday_number("sáb") == 5 and dates.weekday_number("dic") is None  # a month is not a weekday
    page = _page("toneladas.html").replace("MIÉ".encode(), b"LUN")  # "02 MIÉ" said to be a Monday
    assert page != _page("toneladas.html") and "THE SADIES + TERRA LIGHTFOOT" not in [record["title"] for record in toneladas.parse(page, FETCH_DAY)]
    assert toneladas.parse(b"<html><body>Programaci\xc3\xb3n</body></html>", FETCH_DAY) == []


# --- the culture agenda of the UPV (T-264): one request, the items that are events ---------------------


def test_the_upv_feed_keeps_the_items_that_are_events_and_reads_the_block():
    """The feed mixes articles and events: an item is an event when its body opens with «Cuándo/Dónde» (the fixture is the feed of 2026-12-01)."""
    records = upv.parse(_page("upv_culture.xml"))
    _assert_well_formed(records, upv.SOURCE)
    assert [record["title"] for record in records] == ["Brilla con fuerza para el día luz de la Voyager", "Entrega de Premios XXI Concurso Creación Artística"]  # "Cultura Coreana" is an article
    span, day = records
    # 00:00 on a day to 23:59 on another is a span of whole days: the clocks are not hours of the event
    assert (span["start_date"], span["end_date"], span["start_time"], span["end_time"], span["all_day"]) == ("2026-11-16", "2026-11-18", "", "", True)
    assert span["date_text"] == "16 de noviembre, 00:00 – 18 de noviembre de 2026, 23:59"
    assert (day["start_date"], day["end_date"], day["start_time"], day["end_time"], day["all_day"]) == ("2026-11-09", "", "17:31", "", False)
    assert all(record["venue"] == "Casa del Estudiante" and record["city"] == CITY_VALENCIA for record in records)  # the prefix of the site goes: "UPV-Casa del Estudiante"
    assert span["url"] == "https://calum.upv.es/brilla-con-fuerza-para-el-dia-luz-de-la-voyager/"
    assert span["description"].startswith("El próximo 18 de noviembre, la Casa del Estudiante") and "Cuándo" not in span["description"]  # the block is not the description
    assert span["metadata"] == {"default_category": "arte", "where": "UPV-Casa del Estudiante", "published": "Fri, 13 Nov 2026 17:27:00 +0000", "terms": ["Cultura y exposiciones", "Noticias"]}
    assert day["metadata"]["terms"] == ["Concursos y premios", "Cultura y exposiciones"] and day["category"] == ""  # the feed names no category: the default of the source decides
    assert upv.SOURCE == "calum.upv.es/cultura" and upv.LABEL == "UPV · cultura y exposiciones" and SOURCE_BY_KEY[upv.SOURCE].urls == (upv.FEED_URL,)


def test_the_upv_block_is_read_as_it_is_written():
    """The «Cuándo» of a block: a day with a clock, a span of days, a span with clocks on both sides; nothing is invented."""
    assert upv.split_when("9 de noviembre de 2026, 17:31") == (date(2026, 11, 9), None, "17:31", "")
    assert upv.split_when("3 de diciembre de 2026, 10:00-14:00") == (date(2026, 12, 3), None, "10:00", "14:00")  # a dash inside a clock keeps the text whole
    assert upv.split_when("3 de diciembre de 2026, 10:00 - 14:00") == (date(2026, 12, 3), None, "10:00", "14:00")
    assert upv.split_when("3 – 5 de diciembre de 2026") == (date(2026, 12, 3), date(2026, 12, 5), "", "")
    assert upv.split_when("16–18 de noviembre de 2026") == (date(2026, 11, 16), date(2026, 11, 18), "", "")
    assert upv.split_when("3 de diciembre de 2026, 23:00 – 4 de diciembre de 2026, 01:00") == (date(2026, 12, 3), date(2026, 12, 4), "23:00", "01:00")  # past midnight: the day is printed
    assert upv.split_when("3 de diciembre de 2026, 23:00 – 01:00") == (date(2026, 12, 3), None, "23:00", "")  # past midnight on one printed day: no end clock
    assert upv.split_when("16 de noviembre, 00:00 – 18 de noviembre de 2026, 23:59") == (date(2026, 11, 16), date(2026, 11, 18), "", "")  # not "day 0 and day 18", not 2025
    # T-280: the span is read from the whole text by ``dates`` alone; the block no longer takes the clocks out first.
    assert upv.parse_written_range("16 de noviembre, 00:00 – 18 de noviembre de 2026, 23:59") == (date(2026, 11, 16), date(2026, 11, 18))
    assert upv.split_when("16 de noviembre, 00:00 – 18 de noviembre, 23:59") == (None, None, "", "")  # no year anywhere: no date is invented
    assert upv.split_when("el próximo martes") == (None, None, "", "")
    assert (upv.venue_of("UPV-Casa del Estudiante"), upv.venue_of("Casa del Estudiante"), upv.venue_of("UPV - Aula Magna"), upv.venue_of("")) == ("Casa del Estudiante", "Casa del Estudiante", "Aula Magna", "")


def test_the_upv_feed_without_a_dated_item_is_an_empty_agenda_not_a_changed_page(monkeypatch):
    """A feed shows its items and its items alone: none that is an event means nothing is published, not that the page moved."""
    empty = b'<rss version="2.0"><channel><title>Cultura y exposiciones</title><item><title>An article</title><link>https://calum.upv.es/an-article/</link></item></channel></rss>'
    assert upv.parse(empty) == []
    _answer(monkeypatch, upv, page=empty)
    assert upv.fetch() == []


def test_a_body_that_is_not_the_upv_feed_is_a_changed_page():
    with pytest.raises(http.PageChangedError):
        upv.parse(_page("ayuntamiento_agenda.html"))
    with pytest.raises(http.PageChangedError):
        upv.parse(b"")
    with pytest.raises(http.PageChangedError):
        upv.parse(b"<html><body><h1>Mantenimiento</h1>")  # not even XML


def test_the_upv_feed_is_read_once_with_the_identifiable_user_agent(monkeypatch):
    """One GET of the feed, with the User-Agent that names the tool, and the body goes to the parser."""
    seen: list[tuple[str, str]] = []

    def _get(url, headers=None, timeout=None):
        seen.append((url, headers["User-Agent"]))
        return _Response(200, _page("upv_culture.xml"))

    monkeypatch.setattr(http.requests, "get", _get)
    assert len(upv.fetch()) == 2
    assert seen == [(upv.FEED_URL, WATCHTOWER_USER_AGENT)]


# --- the lines of a card or a month that cannot be read name the type of the error, never its message (T-397) ------

MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


@pytest.mark.parametrize("module, line, card", [(eventbrite, "Error parsing Eventbrite event", 'class="event-card"'), (meetup, "Error parsing Meetup event", 'data-testid="event-card"')], ids=["eventbrite", "meetup"])
def test_the_line_of_a_card_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, module, line: str, card: str) -> None:
    """The static cards, for a page without its structured data: one is left out, as before. The line interpolated the error."""
    def lost(tag: Any) -> str:
        raise TypeError(MARK)

    monkeypatch.setattr(module, "href_str", lost)
    log = logging.getLogger(f"valencia_events.test.{module.SOURCE}")
    page = f'<html><body><div {card}><h3>Un evento</h3><a href="/e/un-evento-1">Ver</a></div></body></html>'.encode()

    assert module.parse(page, log) == []  # the listing is there: nothing published, not a changed page

    assert [record.getMessage() for record in caplog.records if record.name == log.name and record.levelno == logging.ERROR] == [f"{line}: TypeError"]
    assert MARK not in caplog.text


def test_the_line_of_a_month_whose_page_changed_names_the_month_and_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A month whose page lost its cards is logged and skipped while the other one answers; when neither does, the page is reported as changed.
    The line of a month was the message of the error, which quotes the address of the page."""
    monkeypatch.setattr(sources_module, "months_now_and_next", lambda: ("2026-12", "2027-01"))
    monkeypatch.setattr(sources_module, "pause", lambda: None)

    def lost(month: str, logger: logging.Logger | None = None) -> list[dict]:
        raise http.PageChangedError(MARK + f"?date={month}", "standard-card or dated heading")

    monkeypatch.setattr(visitvalencia, "fetch_month", lost)
    log = logging.getLogger("valencia_events.test.featured")
    caplog.set_level(logging.WARNING, logger=log.name)

    with pytest.raises(http.PageChangedError):
        sources_module._fetch_featured(log)

    assert [record.getMessage() for record in caplog.records if record.name == log.name and record.levelno == logging.WARNING] == ["The agenda of 2026-12: PageChangedError", "The agenda of 2027-01: PageChangedError"]
    assert MARK not in caplog.text


def test_the_lines_of_the_four_parsers_of_the_featured_agenda_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A card whose link cannot be read is left out by the listing parser and then by each fallback parser in turn; a page left without an
    event is reported as changed, as before. The four lines interpolated the error."""
    def lost(tag: Any) -> str:
        raise TypeError(MARK)

    monkeypatch.setattr(visitvalencia, "href_str", lost)
    _answer(monkeypatch, visitvalencia, page=b'<html><body><div class="standard-card"><h3 class="standard-card__heading">Concierto de prueba</h3><p class="standard-card__dates">17/12/2026 - 30/12/2026</p><a class="standard-card__link" href="/agenda-valencia/concierto-de-prueba">Ver</a></div></body></html>')
    log = logging.getLogger("valencia_events.test.visitvalencia")
    caplog.set_level(logging.ERROR, logger=log.name)

    with pytest.raises(http.PageChangedError):
        visitvalencia.fetch_month("2026-12", log)

    lines = [record.getMessage() for record in caplog.records if record.name == log.name and record.levelno == logging.ERROR]
    assert lines[0] == "Error parsing standard-card event: TypeError"  # the listing card first, as the page lists it
    assert set(lines) == {"Error parsing standard-card event: TypeError", "Error in Approach 1 parsing event: TypeError", "Error in Approach 2 parsing event: TypeError", "Error in Approach 3 parsing event: TypeError"}  # then each fallback parser
    assert MARK not in caplog.text


# --- the line of a listing without its cards names the month, never the address of the listing (T-446) ----------------

MADE_UP = "https://example.invalid"  # made up: the host the featured agenda is put under below; no site answers it


def test_the_line_of_a_listing_without_its_cards_names_the_month_and_never_its_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the address of the listing, which carries the month as a parameter. It names the month, as the line of a month that
    cannot be read does."""
    monkeypatch.setattr(visitvalencia, "BASE_URL", MADE_UP)
    _answer(monkeypatch, visitvalencia, page=SILENT_PAGE)
    log = logging.getLogger("valencia_events.test.no_cards")
    caplog.set_level(logging.WARNING, logger=log.name)

    with pytest.raises(http.PageChangedError):  # the fallback parsers find no event in that page either, as before
        visitvalencia.fetch_month("2026-12", log)

    assert [record.getMessage() for record in caplog.records if record.name == log.name and record.levelno == logging.WARNING] == ["No standard-card on the agenda of 2026-12: reading the page with the fallback parsers"]
    assert "example.invalid" not in caplog.text
