"""Tests for the cinema sessions ETL: one parser per source, the shared helpers and the pipeline.

No test touches the network. The parsers read trimmed excerpts of the real listing pages from
``Tests/etl/fixtures/cinema_*.html``; the pipeline reads them through a fake page fetcher, and a real
``requests.get`` is replaced by one that fails the test.
"""

import json
import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import requests
from pydantic import ValidationError

from src.config.settings import get_settings
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.cinema import babel, cinema_sessions_etl, exhicine, filmaffinity, filmoteca
from src.etl.cinema import common
from src.etl.cinema.cinema_sessions_etl import OUTPUT_FILE, SOURCES, STATUS_FILE, CinemaSessionsETL
from src.etl.cinema.common import Listing, ListingResult, PageFetcher, SourceUnavailable
from src.models.cinema import CinemaSession, session_id, session_key
from src.watchers.data_freshness_watcher import SOURCE_FILES, assess_freshness
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock

FIXTURES = Path(__file__).parent / "fixtures"
REFERENCE_DAY = date(2026, 11, 28)  # a Saturday: the day the fixture pages were saved
TIVOLI_PAGE = "cinema_exhicine_tivoli.html"
INDEX_PAGE = "cinema_filmaffinity_theaters.html"
RELEASES_PAGE = "cinema_filmaffinity_releases.html"

# Two pages a source must not take for a listing: a bot check, and a cartelera with nothing on.
BLOCKED_PAGE = b"<!doctype html><html><head><title>Just a moment...</title></head><body>Checking your browser before accessing the site.</body></html>"
EMPTY_FILMAFFINITY_PAGE = b'<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Cartelera Abc El Saler - Filmaffinity</title></head><body><h1 id="main-title">Abc El Saler</h1><div class="th-data"><div class="street"><div>Av. del Saler, 16</div>Valencia, <a>Valencia/Val\xc3\xa8ncia</a> (Espa\xc3\xb1a)</div></div></body></html>'


def fixture(name: str) -> bytes:
    """Read a trimmed listing page."""
    return (FIXTURES / name).read_bytes()


def stub_response(status: int = 200, content: bytes = b"<html></html>") -> object:
    """An object with what ``PageFetcher`` reads off a ``requests`` response."""

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)

    return type("Response", (), {"status_code": status, "content": content, "raise_for_status": raise_for_status})()


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Keep every write of a real ``run()`` out of the project's ``data/``.

    BaseETL resolves all of its paths from the cached settings singleton: its directories, the circuit
    breaker, the run summaries and the aggregated metrics. Patching ``project_root`` on that singleton
    sends them all to tmp_path.
    """
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """A real HTTP call fails the test: the pages come from fixtures or from the fake fetcher."""

    def refuse(*args, **kwargs):
        raise AssertionError("the test tried to reach the network")

    monkeypatch.setattr(common.requests, "get", refuse)


class FakeFetcher:
    """Stands in for ``PageFetcher``: answers from a dictionary of pages and records what was asked for."""

    def __init__(self, pages: dict[str, bytes] | None = None, default: bytes | None = None, failing: Callable[[str], bool] | None = None):
        self.pages = pages if pages is not None else {}
        self.default = default
        self.failing = failing or (lambda url: False)
        self.urls_requested: list[str] = []

    def get(self, url: str) -> bytes:
        """Answer one page: the one asked for, the default, an error, or a refusal. The errors say what happened and never the address, as ``PageFetcher`` builds them (T-410)."""
        self.urls_requested.append(url)
        if self.failing(url):
            raise SourceUnavailable("HTTP 403, the site refuses automated reads")
        if url in self.pages:
            return self.pages[url]
        if self.default is None:
            raise SourceUnavailable("not a cinema cartelera page")
        return self.default


def listing_of(key: str) -> Listing:
    """A FilmAffinity listing by its theatre id."""
    return next(listing for listing in (*filmaffinity.CITY_LISTINGS, *filmaffinity.RING_LISTINGS) if listing.key == key)


KINEPOLIS, YELMO, ABC_PARK, ABC_EL_SALER = (listing_of(key) for key in ("295", "503", "543", "516"))
# The FilmAffinity pages a run asks for: the index of the province, the city's cinemas less the two read
# first hand, then the ring.
CITY_KEYS, RING_KEYS = ["516", "543", "500", "507", "294", "450", "503"], ["295", "291", "536", "519"]
FILMAFFINITY_URLS = [filmaffinity.INDEX.url, *(listing_of(key).url for key in CITY_KEYS + RING_KEYS)]
EVERY_URL = [filmaffinity.RELEASES.url, exhicine.LISTINGS[0].url, babel.LISTINGS[0].url, filmoteca.LISTINGS[0].url, *FILMAFFINITY_URLS]
# One page per URL of the pipeline: the four trimmed listings, the index and the list of the films on release, and an empty cartelera for the other cinemas.
PAGES = {
    exhicine.LISTINGS[0].url: fixture(TIVOLI_PAGE),
    babel.LISTINGS[0].url: fixture("cinema_babel_cartelera.html"),
    filmoteca.LISTINGS[0].url: fixture("cinema_filmoteca_programacion.html"),
    filmaffinity.RELEASES.url: fixture(RELEASES_PAGE),
    filmaffinity.INDEX.url: fixture(INDEX_PAGE),
    KINEPOLIS.url: fixture("cinema_filmaffinity_kinepolis.html"),
    YELMO.url: fixture("cinema_filmaffinity_yelmo.html"),
}


def stub_pages(monkeypatch, **fetcher_options) -> FakeFetcher:
    """Make the pipeline read the fixture pages through a ``FakeFetcher`` built with ``fetcher_options``."""
    fetcher = FakeFetcher(**({"pages": dict(PAGES), "default": EMPTY_FILMAFFINITY_PAGE} | fetcher_options))

    def build() -> FakeFetcher:
        return fetcher

    monkeypatch.setattr(cinema_sessions_etl, "PageFetcher", build)
    monkeypatch.setattr(cinema_sessions_etl, "today", lambda: REFERENCE_DAY)
    return fetcher


def session(title: str, time: str, **fields) -> dict:
    """A minimal session record for the pipeline, at Cine Tívoli today."""
    return {"title": title, "cinema": "Cine Tívoli", "city": "Burjassot", "date": "2026-11-28", "time": time, "source": "exhicine.es", **fields}


# --- the model -------------------------------------------------------------------------------------


class TestCinemaSession:
    def test_a_session_gets_an_id_derived_from_what_makes_it_one(self):
        first = CinemaSession(**session("EL GATO CON SOMBRERO", "17:00"))
        again = CinemaSession(**session("EL GATO CON SOMBRERO", "17:00"))
        later = CinemaSession(**session("EL GATO CON SOMBRERO", "22:30"))
        assert first.id == again.id
        assert first.id == session_id(session_key(cinema="Cine Tívoli", title="el gato con sombrero", date="2026-11-28", time="17:00"))
        assert later.id != first.id

    def test_the_key_tells_a_plain_an_imax_and_a_dubbed_screening_apart(self):
        plain = session_key(cinema="c", title="t", date="2026-11-28", time="19:00")
        imax = session_key(cinema="c", title="t", date="2026-11-28", time="19:00", format="IMAX")
        dubbed = session_key(cinema="c", title="t", date="2026-11-28", time="19:00", version="DOB")
        assert len({plain, imax, dubbed}) == 3

    def test_the_day_and_the_time_must_be_what_the_watcher_and_the_tab_read(self):
        with pytest.raises(ValidationError):
            CinemaSession(**session("X", "17:00", date="28/11/2026"))
        with pytest.raises(ValidationError):
            CinemaSession(**session("X", "17:00", date="2026-02-30"))
        with pytest.raises(ValidationError):
            CinemaSession(**session("X", "6:30"))
        with pytest.raises(ValidationError):
            CinemaSession(**session("X", "24:10"))
        with pytest.raises(ValidationError):
            CinemaSession(**session("   ", "17:00"))
        with pytest.raises(ValidationError):
            CinemaSession(**session("X", "17:00", cinema=""))

    def test_no_price_and_no_original_title_unless_a_listing_gives_one(self):
        record = CinemaSession(**session("X", "17:00"))
        assert record.price is None
        assert record.original_title == ""
        assert record.release_date == ""
        with pytest.raises(ValidationError):
            CinemaSession(**session("X", "17:00", price=-1))
        assert CinemaSession(**session("X", "17:00", price=7.5)).price == 7.5

    def test_a_release_date_is_a_real_day_or_nothing(self):
        assert CinemaSession(**session("X", "17:00", release_date="2026-11-27")).release_date == "2026-11-27"
        for wrong in ("27/11/2026", "2026-02-30", "2026-11", "20261127", "27 nov."):
            with pytest.raises(ValidationError, match="YYYY-MM-DD or empty"):
                CinemaSession(**session("X", "17:00", release_date=wrong))

    def test_the_stored_fields_come_back_as_json_and_validate_again(self):
        record = CinemaSession(**session("Oro sin ley", "16:00", version="VOSE", format="IMAX", release_date="2026-09-25", first_detected_at=datetime(2026, 11, 28, 6, tzinfo=timezone.utc)))
        stored = record.model_dump(mode="json")
        assert (stored["date"], stored["time"], stored["price"], stored["original_title"], stored["release_date"]) == ("2026-11-28", "16:00", None, "", "2026-09-25")
        assert datetime.fromisoformat(stored["first_detected_at"]) == datetime(2026, 11, 28, 6, tzinfo=timezone.utc)
        assert CinemaSession(**stored) == record


# --- the shared helpers ----------------------------------------------------------------------------


class TestHelpers:
    def test_past_days_are_dropped_and_today_stays(self):
        records = [{"date": "2026-11-27"}, {"date": "2026-11-28"}, {"date": "2026-11-29"}, {"date": "2026-12-30"}, {"date": ""}]
        kept = common.drop_past_days(records, date(2026, 11, 28))
        assert [record["date"] for record in kept] == ["2026-11-28", "2026-11-29", "2026-12-30"]

    def test_a_stray_date_beyond_the_season_is_dropped(self):
        records = [{"date": "2027-03-28"}, {"date": "2027-03-29"}, {"date": "2027-08-30"}]  # the horizon is 120 days out: 2027-03-28
        assert [record["date"] for record in common.drop_past_days(records, date(2026, 11, 28))] == ["2027-03-28"]

    @pytest.mark.parametrize(
        ("label", "expected"),
        [
            ("Sáb 28 Nov", "2026-11-28"),
            ("domingo, 29 de noviembre", "2026-11-29"),
            ("Hoy, 28 de noviembre", "2026-11-28"),
            ("Mar 1 Dic", "2026-12-01"),
            ("Jue 10 Dic", "2026-12-10"),
            ("Viernes 25 Dic", "2026-12-25"),
            ("Sáb 2 Ene", "2027-01-02"),  # the weekday says it is next year's Saturday
            ("Sin sesiones", ""),
        ],
    )
    def test_a_day_printed_without_its_year_is_dated_against_the_reference_day(self, label, expected):
        assert common.day_from_label(label, date(2026, 11, 28)) == expected

    def test_a_day_that_exists_in_neither_nearby_year_is_none(self):
        assert common.resolve_day(29, 2, date(2026, 12, 30)) is None
        assert common.resolve_day(29, 2, date(2027, 12, 30)) == date(2028, 2, 29)

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("VOS español", "VOSE"),
            ("VOSE", "VOSE"),
            ("VOS CASTELLANO", "VOSE"),
            ("V.O.S.ING./CAST.*", "VOSE"),
            ("VOS VALENCIANO", "VOS"),
            ("VOS", "VOS"),
            ("VO", "VO"),
            ("V.O.", "VO"),
            ("sin subtítulos", "VO"),
            ("DOBLADA AL ESPAÑOL", "DOB"),
            ("DOBLADA CAST.", "DOB"),
            ("-", ""),
            ("Color", ""),
            ("Digital HD", ""),
            ("España", ""),
        ],
    )
    def test_every_spelling_of_a_version_folds_into_one_label(self, raw, expected):
        assert common.normalise_version(raw) == expected

    @pytest.mark.parametrize(
        ("audio", "subtitles", "expected"),
        [
            ("Castellano (doblada)", "", "DOB"),
            ("Castellano", "", ""),
            ("Inglés", "Castellano", "VOSE"),
            ("Alemán", "Castellano", "VOSE"),
            ("Japonés", "Inglés", "VOS"),
            ("Inglés", "", "VO"),
            ("Inglés, español", "Español", ""),  # both audios are on offer: the listing does not say which
        ],
    )
    def test_the_version_comes_from_the_audio_and_subtitle_lines(self, audio, subtitles, expected):
        assert common.version_from_language(audio, subtitles) == expected

    @pytest.mark.parametrize(
        ("label", "expected"),
        [
            ("Dune: Parte Tres", ("Dune: Parte Tres", "", "")),
            ("Dune: Parte Tres (VOS español) (IMAX)", ("Dune: Parte Tres", "VOSE", "IMAX")),
            ("Vengadores: Doomsday (Infinity Vision) (ScreenX)", ("Vengadores: Doomsday", "", "Infinity Vision / ScreenX")),
            ("Hechizo: Bienvenidos a Hexe (4DX 3D)", ("Hechizo: Bienvenidos a Hexe", "", "4DX 3D")),
            ("La bola negra (sin subtítulos)", ("La bola negra", "VO", "")),
            ("La Odisea (DOBLADA AL ESPAÑOL)", ("La Odisea", "DOB", "")),
            ("Dune: Parte 3 (Digital) (VOS)", ("Dune: Parte 3", "VOS", "")),
            ("PRIMAVERA (2026)", ("PRIMAVERA (2026)", "", "")),  # a year is part of the title
            ("Los juegos del hambre (iSense) (VOSE)", ("Los juegos del hambre", "VOSE", "iSense")),
            ("VOSE La Profecía (VOS español)", ("La Profecía", "VOSE", "")),
            ("Madoka Magica (Digital)", ("Madoka Magica", "", "")),
        ],
    )
    def test_version_and_format_are_split_off_the_listing_title(self, label, expected):
        assert common.split_title(label) == expected

    @pytest.mark.parametrize(("text", "expected"), [("9:30", "09:30"), (" 20:15 ", "20:15"), ("18:00 h", ""), ("25:00", ""), ("soon", ""), ("", "")])
    def test_a_start_time_is_hh_mm_on_a_24_hour_clock(self, text, expected):
        assert common.clock_time(text) == expected

    def test_every_start_time_of_a_line_is_read(self):
        assert common.clock_times("18:00 y 22:00 h") == ["18:00", "22:00"]
        assert common.clock_times("22:15") == ["22:15"]

    def test_a_record_without_a_day_time_title_cinema_or_city_is_not_a_session(self):
        base = {"title": "X", "cinema": "C", "city": "Y", "day": "2026-11-28", "time": "17:00", "source": "s"}
        assert common.make_session(**base, address="  A  ", room="", price=None) == {"title": "X", "cinema": "C", "city": "Y", "date": "2026-11-28", "time": "17:00", "source": "s", "address": "A"}
        assert common.make_session(**{**base, "day": ""}) is None
        assert common.make_session(**{**base, "time": ""}) is None
        assert common.make_session(**{**base, "title": " "}) is None
        assert common.make_session(**{**base, "city": ""}) is None
        assert common.make_session(**{**base, "city": "Valencia"})["city"] == "València"


# --- the HTTP call ----------------------------------------------------------------------------------


class TestPageFetcher:
    def test_one_request_per_page_a_pause_apart_with_a_real_user_agent(self, monkeypatch):
        calls, pauses = [], []
        response = stub_response()
        monkeypatch.setattr(common.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)
        monkeypatch.setattr(common.time, "sleep", pauses.append)
        fetcher = PageFetcher(delay_seconds=1.5, timeout_seconds=7)

        assert fetcher.get("https://example.test/a") == b"<html></html>"
        assert fetcher.get("https://example.test/b") == b"<html></html>"

        assert [url for url, _ in calls] == ["https://example.test/a", "https://example.test/b"]
        assert calls[0][1]["headers"]["User-Agent"] == SCRAPER_DEFAULT_USER_AGENT
        assert calls[0][1]["timeout"] == 7
        assert pauses == [1.5]  # no pause before the first request, one before every next
        assert fetcher.urls_requested == ["https://example.test/a", "https://example.test/b"]

    @pytest.mark.parametrize("status", [403, 429])
    def test_a_refusal_is_reported_once_and_never_retried(self, monkeypatch, status):
        calls = []
        monkeypatch.setattr(common.requests, "get", lambda url, **kwargs: calls.append(url) or stub_response(status, b"blocked"))
        with pytest.raises(SourceUnavailable) as failed:
            PageFetcher().get("https://example.test/closed")
        assert str(failed.value) == f"HTTP {status}, the site refuses automated reads"  # what happened: the error never says the address of the page (T-410)
        assert len(calls) == 1

    def test_any_other_error_status_and_a_transport_error_are_reported(self, monkeypatch):
        monkeypatch.setattr(common.requests, "get", lambda url, **kwargs: stub_response(404, b"gone"))
        with pytest.raises(SourceUnavailable) as gone:
            PageFetcher().get("https://example.test/gone")
        assert str(gone.value) == "HTTP 404"  # the status alone (T-410)

        def timeout(url, **kwargs):
            raise requests.Timeout("timed out")

        monkeypatch.setattr(common.requests, "get", timeout)
        with pytest.raises(SourceUnavailable) as slow:
            PageFetcher().get("https://example.test/slow")
        assert str(slow.value) == "no answer (Timeout)"  # the class of the error alone: the message of a transport error repeats the address (T-410)


def test_a_listing_that_cannot_be_read_is_reported_and_the_others_are_read():
    pages = {url: b"<html></html>" for url in ("https://example.test/one", "https://example.test/two")}

    def parse(body, listing, reference):
        return [{"title": "T", "cinema": listing.name, "city": "X", "date": "2026-11-28", "time": "17:00"}]

    listings = [Listing(url="https://example.test/one", name="One"), Listing(url="https://example.test/two", name="Two"), Listing(url="https://example.test/three", name="Three")]
    results = common.read_listings(FakeFetcher(pages), listings, parse, date(2026, 11, 28))

    assert [result.ok for result in results] == [True, True, False]
    assert results[0].sessions[0]["cinema"] == "One" and results[1].sessions[0]["cinema"] == "Two"
    assert isinstance(results[2], ListingResult) and results[2].sessions == []
    assert results[2].error == "SourceUnavailable: not a cinema cartelera page"  # the class of the error and its reason: what error_text says (T-410)


def test_a_parser_that_blows_up_on_one_page_does_not_stop_the_next():
    def parse(body, listing, reference):
        if listing.key == "bad":
            raise AttributeError("markup changed")
        return []

    listings = [Listing(url="https://example.test/bad", key="bad"), Listing(url="https://example.test/good", key="good")]
    results = common.read_listings(FakeFetcher({listing.url: b"" for listing in listings}), listings, parse, date(2026, 11, 28))
    assert results[0].error == "parse error (AttributeError)"
    assert results[1].ok


# --- what is said of a page that could not be read ----------------------------------------------------


KEYED_PAGE = "https://example.invalid/page?key=NOT-A-REAL-KEY"  # made up, and so is its key


def no_answer(url: str) -> bytes:
    """A transport error as ``requests`` builds it: its message repeats the address it asked for, the key in it included."""
    raise s.http_error(url, kind=requests.ConnectionError)


# What the site gives in each case: no answer, a refusal, another error status, or a page that is not the one expected.
ANSWERS = {"transport": no_answer, "refusal": lambda url: stub_response(403, b"blocked"), "status": lambda url: stub_response(404, b"gone"), "not the page": lambda url: stub_response(200, BLOCKED_PAGE)}
# What ``PageFetcher`` makes of the first three: the reason it gives, without the address.
REASONS = {"transport": "no answer (ConnectionError)", "refusal": "HTTP 403, the site refuses automated reads", "status": "HTTP 404"}
# The four cases as one list, for the tests that read them all: the error of a request, then a page that is not the listing.
CASES = [*REASONS.items(), ("not the page", "not a cartelera page")]


def _answer_with(monkeypatch, answer: Callable[[str], object]) -> list[str]:
    """Make the real ``PageFetcher`` get every page from ``answer``; returns what was asked for, in order."""
    asked: list[str] = []

    def get(url: str, **kwargs) -> object:
        asked.append(url)
        return answer(url)

    monkeypatch.setattr(common.requests, "get", get)
    return asked


def assert_no_address(*texts: str) -> None:
    """Fail when the address of the page under test, or its key, is in any of ``texts``."""
    assert not [text for text in texts if "example.invalid" in text or "NOT-A-REAL-KEY" in text], texts


class LeakyFetcher:
    """A fetcher that lets a request error through as ``requests`` raised it. ``PageFetcher`` wraps every one of them; this one drives the handler that comes after it."""

    def get(self, url: str) -> bytes:
        """Raise a request error whose message repeats ``url``, as a request's does."""
        raise s.http_error(url, status=503)


class TestWhatIsSaidOfAPageThatCouldNotBeRead:
    """A page that could not be read is recorded and logged by what happened: the class of the error and its reason, as ``error_text`` says them. Never by the address that was asked for, whose message a failed request repeats and which can carry a key (T-410)."""

    KEYED = Listing(url=KEYED_PAGE, key="page", name="Cine Prueba")  # a listing whose page's address carries a key: made up, and so is the key

    @pytest.mark.parametrize(("case", "reason"), list(REASONS.items()))
    def test_no_answer_a_refusal_and_an_error_status_are_recorded_by_what_happened(self, monkeypatch, caplog, case, reason):
        asked = _answer_with(monkeypatch, ANSWERS[case])

        with pytest.raises(SourceUnavailable) as failed:
            PageFetcher().get(KEYED_PAGE)
        assert str(failed.value) == reason and failed.value.__cause__ is None  # the error itself says what happened, and nothing of the address
        with caplog.at_level(logging.INFO):
            (result,) = common.read_listings(PageFetcher(), [self.KEYED], exhicine.parse, REFERENCE_DAY)

        assert asked == [KEYED_PAGE] * 2 and result.sessions == []
        assert result.error == f"SourceUnavailable: {reason}"
        assert s.loud(caplog) == []  # nothing loud is said of a page that could not be read
        assert_no_address(result.error)

    @pytest.mark.parametrize(
        ("parser", "reason"),
        [(exhicine.parse, "not a cartelera page"), (babel.parse, "not the Babel cartelera"), (filmoteca.parse, "not the programme page"), (filmaffinity.parse, "not a cinema cartelera page")],
        ids=["exhicine", "babel", "filmoteca", "filmaffinity"],
    )
    def test_a_page_that_is_not_the_listing_is_recorded_by_what_it_is_not(self, monkeypatch, caplog, parser, reason):
        _answer_with(monkeypatch, ANSWERS["not the page"])

        with pytest.raises(SourceUnavailable) as failed:
            parser(BLOCKED_PAGE, self.KEYED, REFERENCE_DAY)
        assert str(failed.value) == reason  # what the page is not, never its address
        with caplog.at_level(logging.INFO):
            (result,) = common.read_listings(PageFetcher(), [self.KEYED], parser, REFERENCE_DAY)

        assert (result.error, result.sessions) == (f"SourceUnavailable: {reason}", [])
        assert s.loud(caplog) == []
        assert_no_address(result.error)

    @pytest.mark.parametrize(("case", "reason"), [*REASONS.items(), ("not the page", "not the index of the cinemas")])
    def test_the_index_of_the_cinemas_is_recorded_and_logged_by_what_happened(self, monkeypatch, caplog, case, reason):
        monkeypatch.setattr(filmaffinity, "INDEX", replace(filmaffinity.INDEX, url=KEYED_PAGE))
        asked = _answer_with(monkeypatch, lambda url: ANSWERS[case](url) if url == KEYED_PAGE else stub_response(200, EMPTY_FILMAFFINITY_PAGE))

        with caplog.at_level(logging.INFO):
            results = filmaffinity.fetch(PageFetcher(delay_seconds=0), REFERENCE_DAY)

        index, *cinemas = results
        assert asked[0] == KEYED_PAGE and len(cinemas) == 11  # the index first, then the city as the snapshot lists it
        assert (index.ok, index.error, index.sessions) == (False, f"SourceUnavailable: {reason}", [])
        # The one loud line said of it carries the record's text, and neither the address nor the key.
        assert s.loud(caplog) == [("WARNING", f"filmaffinity: the index of the cinemas could not be read (SourceUnavailable: {reason}); the cinemas of Valencia are the ones it listed on 2026-11-30", False)]
        assert_no_address(*[item.message for item in s.loud(caplog)], json.dumps([(result.listing.key, result.error) for result in results]))

    @pytest.mark.parametrize(("case", "reason"), [*REASONS.items(), ("not the page", "not the list of the films on release")])
    def test_the_list_of_the_films_on_release_is_recorded_by_what_happened(self, monkeypatch, caplog, case, reason):
        monkeypatch.setattr(filmaffinity, "RELEASES", replace(filmaffinity.RELEASES, url=KEYED_PAGE))
        asked = _answer_with(monkeypatch, ANSWERS[case])

        with caplog.at_level(logging.INFO):
            releases, result = filmaffinity.read_releases(PageFetcher(), REFERENCE_DAY)

        assert asked == [KEYED_PAGE] and releases == filmaffinity.Releases()
        assert result.error == f"SourceUnavailable: {reason}"
        assert s.loud(caplog) == []
        assert_no_address(result.error)

    def test_a_request_error_that_reaches_the_handler_of_a_parse_error_is_logged_by_its_class_and_its_status(self, monkeypatch, caplog):
        """``PageFetcher`` wraps every request error, so none reaches these handlers today. Should one, the line that says so names its class and its status, never the message that repeats the address (T-410)."""
        monkeypatch.setattr(filmaffinity, "CITY_LISTINGS", (YELMO,))
        monkeypatch.setattr(filmaffinity, "RING_LISTINGS", ())

        with caplog.at_level(logging.WARNING):
            (listing,) = common.read_listings(LeakyFetcher(), [self.KEYED], exhicine.parse, REFERENCE_DAY)
            _, page = filmaffinity.read_releases(LeakyFetcher(), REFERENCE_DAY)
            index, *cinemas = filmaffinity.fetch(LeakyFetcher(), REFERENCE_DAY)

        assert [result.error for result in (listing, page, index, cinemas[0])] == ["parse error (HTTPError)"] * 4
        assert s.loud(caplog) == [
            ("WARNING", "cinema: Cine Prueba could not be parsed: HTTPError 503", False),
            ("WARNING", "filmaffinity: the list of the films on release could not be parsed: HTTPError 503", False),
            ("WARNING", "filmaffinity: the index of the cinemas could not be parsed: HTTPError 503", False),
            ("WARNING", "filmaffinity: the index of the cinemas could not be read (parse error (HTTPError)); the cinemas of Valencia are the ones it listed on 2026-11-30", False),
            ("WARNING", "cinema: Yelmo Cines Mercado de Campanar could not be parsed: HTTPError 503", False),
        ]
        assert_no_address(*[item.message for item in s.loud(caplog)])

    def test_a_parse_error_is_logged_as_before_by_its_class_and_its_message(self, monkeypatch, caplog):
        """A markup change is a local error: the line says its class and its message, as it always did. T-410 changes what is said of a request error alone."""

        def blow_up(*args, **kwargs):
            raise AttributeError("markup changed")

        monkeypatch.setattr(filmaffinity, "parse_releases", blow_up)
        monkeypatch.setattr(filmaffinity, "parse_index", blow_up)
        monkeypatch.setattr(filmaffinity, "CITY_LISTINGS", (YELMO,))
        monkeypatch.setattr(filmaffinity, "RING_LISTINGS", ())
        fetcher = FakeFetcher(default=b"<html></html>")

        with caplog.at_level(logging.WARNING):
            (listing,) = common.read_listings(fetcher, [self.KEYED], blow_up, REFERENCE_DAY)
            _, page = filmaffinity.read_releases(fetcher, REFERENCE_DAY)
            filmaffinity.fetch(fetcher, REFERENCE_DAY)

        assert (listing.error, page.error) == ("parse error (AttributeError)", "parse error (AttributeError)")
        assert s.loud(caplog) == [
            ("WARNING", "cinema: Cine Prueba could not be parsed: AttributeError: markup changed", False),
            ("WARNING", "filmaffinity: the list of the films on release could not be parsed: AttributeError: markup changed", False),
            ("WARNING", "filmaffinity: the index of the cinemas could not be parsed: AttributeError: markup changed", False),
            ("WARNING", "filmaffinity: the index of the cinemas could not be read (parse error (AttributeError)); the cinemas of Valencia are the ones it listed on 2026-11-30", False),
        ]

    @pytest.mark.parametrize(("case", "reason"), CASES)
    def test_through_a_run_the_record_says_what_happened_and_the_tab_names_the_cinema(self, monkeypatch, caplog, case, reason):
        """A whole run with one cinema whose page's address carries a key and whose page could not be read: the status file records what happened, every other page is read as before, nothing loud carries the address or the key, and the tab names the cinema (T-410)."""
        monkeypatch.setattr(exhicine, "LISTINGS", (replace(exhicine.LISTINGS[0], url=KEYED_PAGE),))
        monkeypatch.setattr(cinema_sessions_etl, "PageFetcher", lambda: PageFetcher(delay_seconds=0))
        monkeypatch.setattr(cinema_sessions_etl, "today", lambda: REFERENCE_DAY)
        _answer_with(monkeypatch, lambda url: ANSWERS[case](url) if url == KEYED_PAGE else stub_response(200, PAGES.get(url, EMPTY_FILMAFFINITY_PAGE)))
        etl = CinemaSessionsETL()

        with caplog.at_level(logging.INFO):
            metrics = etl.run()

        status = json.loads(etl.status_file.read_text(encoding="utf-8"))
        (entry,) = [entry for entry in status["listings"] if entry["url"] == KEYED_PAGE]
        assert (entry["cinema"], entry["sessions"], entry["error"]) == ("Cine Tívoli", 0, f"SourceUnavailable: {reason}")  # the string the record carries, which is all the tab is given about the failure
        assert len(status["listings"]) == 16 and metrics.records_loaded == 91 - 5  # every other page is read as before
        assert s.loud(caplog) == []
        assert_no_address(entry["error"], *[item.message for item in s.loud(caplog)])

        from src.web.dashboard.components.cinema_tab import unread_note

        note = unread_note(status)
        assert note is not None and note.children[1] == "Cine Tívoli"  # the tab names the cinema: neither the address of its page nor the record's text


# --- EXHICINE: Cine Tívoli ---------------------------------------------------------------------------


class TestExhicine:
    def test_every_session_of_the_page_is_read_with_its_room_and_links(self):
        sessions = exhicine.parse(fixture(TIVOLI_PAGE), exhicine.LISTINGS[0], REFERENCE_DAY)

        assert [(s["date"], s["time"], s["title"]) for s in sessions] == [
            ("2026-11-28", "17:00", "EL GATO CON SOMBRERO"),
            ("2026-11-29", "16:30", "EL GATO CON SOMBRERO"),
            ("2026-11-28", "19:30", "ARRIBA TUTTO"),
            ("2026-11-29", "19:30", "ARRIBA TUTTO"),
            ("2026-11-28", "22:30", "LOS JUEGOS DEL HAMBRE: AMANECER EN LA COSECHA"),
        ]
        first = sessions[0]
        assert (first["cinema"], first["city"], first["address"], first["room"], first["source"]) == ("Cine Tívoli", "Burjassot", "Carrer de José Carsí, 50", "1", "exhicine.es")
        # The ticket form only takes a POST: the session links to the cinema page, and the film to its own page.
        assert first["ticket_url"] == "https://exhicine.es/cine/cine-tivoli/"
        assert first["film_url"] == "https://exhicine.es/movie/cine-tivoli-el-gato-con-sombrero/"
        assert not {"version", "format", "price", "director", "duration_min"} & set(first)

    def test_the_cinema_and_its_city_come_from_the_page_not_from_the_listing(self):
        listing = Listing(url="https://exhicine.es/cine/cine-tivoli/", key="cine-tivoli", name="A name that stalled", city="Somewhere else")
        sessions = exhicine.parse(fixture(TIVOLI_PAGE), listing, REFERENCE_DAY)
        assert {(s["cinema"], s["city"], s["address"]) for s in sessions} == {("Cine Tívoli", "Burjassot", "Carrer de José Carsí, 50")}

    def test_a_cinema_with_nothing_on_gives_no_sessions(self):
        listing = Listing(url="https://exhicine.es/cine/cine-museros/", key="cine-museros", name="Cine Museros", city="Museros")
        assert exhicine.parse(fixture("cinema_exhicine_nothing_on.html"), listing, REFERENCE_DAY) == []

    def test_a_page_that_is_not_a_cartelera_is_refused(self):
        with pytest.raises(SourceUnavailable) as failed:
            exhicine.parse(BLOCKED_PAGE, exhicine.LISTINGS[0], REFERENCE_DAY)
        assert str(failed.value) == "not a cartelera page"  # what the page is not, never its address (T-410)

    def test_a_form_without_a_date_is_dated_from_its_day_label(self):
        # No "m_date" in the form, no cinema in the heading, no address block: the label and the listing stand in.
        page = b"""<html><body><h1>Cartelera</h1><div class="movie" id="movie-1"><div class="image"><a href="https://exhicine.es/movie/x/"></a></div>
        <div class="content"><h2 class="title">UNA PELI</h2><div class="sesiones-pelicula"><div class="content-date"><div class="date">domingo, 29 de noviembre</div>
        <div class="content-hours"><div class="hour"><form method="post"><input class="link" type="submit" value="21:15"><input type="hidden" name="m_date_alt" value="x"><input type="hidden" name="m_room" value="2"></form></div></div></div></div></div></div></body></html>"""
        sessions = exhicine.parse(page, exhicine.LISTINGS[0], REFERENCE_DAY)
        assert [(s["date"], s["time"], s["room"], s["cinema"], s["city"], s["film_url"]) for s in sessions] == [("2026-11-29", "21:15", "2", "Cine Tívoli", "Burjassot", "https://exhicine.es/movie/x/")]

    def test_cine_tivoli_is_the_first_listing_and_the_only_one_read(self):
        assert [listing.name for listing in exhicine.LISTINGS] == ["Cine Tívoli"]
        assert exhicine.LISTINGS[0].url == "https://exhicine.es/cine/cine-tivoli/"


# --- Cines Babel -------------------------------------------------------------------------------------


class TestBabel:
    def test_versions_come_from_the_language_lines(self):
        sessions = babel.parse(fixture("cinema_babel_cartelera.html"), babel.LISTINGS[0], REFERENCE_DAY)
        by_title: dict[str, list[dict]] = {}
        for record in sessions:
            by_title.setdefault(record["title"], []).append(record)

        dubbed = by_title["Babelitos – El secreto del herrerillo"]
        assert (dubbed[0]["version"], dubbed[0]["language"], dubbed[0]["director"], dubbed[0]["duration_min"]) == ("DOB", "Castellano (doblada)", "Antoine Lanciaux", 78)
        assert dubbed[0]["ticket_url"] == "https://www.reservaentradas.com/sesiones/valencia/cinesbabel/babelitos---el-secreto-del-herrerillo/2651/"
        assert dubbed[0]["film_url"] == "https://cinesbabel.com/babelitos-el-secreto-del-herrerillo/"

        subtitled = by_title["Oro sin ley"]
        assert len(subtitled) == 19 and {record["version"] for record in subtitled} == {"VOSE"}
        assert subtitled[0]["language"] == "Inglés · subt. Castellano"

        spanish = by_title["El director"]
        assert len(spanish) == 20 and "version" not in spanish[0] and spanish[0]["language"] == "Castellano"

        assert len(sessions) == 50
        assert {record["cinema"] for record in sessions} == {"Cines Babel"} and {record["city"] for record in sessions} == {"València"}

    def test_day_rows_without_a_year_are_dated_against_the_reference_day(self):
        sessions = babel.parse(fixture("cinema_babel_cartelera.html"), babel.LISTINGS[0], REFERENCE_DAY)
        per_day = Counter(record["date"] for record in sessions)
        assert (per_day["2026-11-28"], per_day["2026-11-29"], per_day["2026-11-30"]) == (9, 9, 6)
        assert sorted(per_day) == ["2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28", "2026-12-29", "2026-12-30"]  # six days ahead, then a cycle sold weeks ahead

    def test_the_times_of_one_day_row_link_to_their_own_ticket_page(self):
        sessions = babel.parse(fixture("cinema_babel_cartelera.html"), babel.LISTINGS[0], REFERENCE_DAY)
        monday = sorted((record["time"], record["title"]) for record in sessions if record["date"] == "2026-11-30")
        assert monday == [("16:00", "El director"), ("16:00", "Oro sin ley"), ("18:10", "El director"), ("18:15", "Rose"), ("22:30", "Oro sin ley"), ("22:40", "El director")]

    def test_a_page_that_is_not_the_cartelera_is_refused(self):
        with pytest.raises(SourceUnavailable) as failed:
            babel.parse(BLOCKED_PAGE, babel.LISTINGS[0], REFERENCE_DAY)
        assert str(failed.value) == "not the Babel cartelera"  # what the page is not, never its address (T-410)


# --- Filmoteca ---------------------------------------------------------------------------------------


class TestFilmoteca:
    def test_only_the_valencia_venue_is_kept(self):
        sessions = filmoteca.parse(fixture("cinema_filmoteca_programacion.html"), filmoteca.LISTINGS[0], REFERENCE_DAY)
        assert len(sessions) == 10
        assert {record["cinema"] for record in sessions} == {"Filmoteca València"}
        assert {record["city"] for record in sessions} == {"València"}
        assert {record["address"] for record in sessions} == {"Edificio Rialto"}
        assert not any(record["title"] == "EL HOMBRE DE LONDRES" for record in sessions)  # Castelló
        assert not any(record["title"] == "ESPEJOS Nº 3" for record in sessions)  # Alicante

    def test_version_year_running_time_and_medium_come_from_the_credit_line(self):
        sessions = filmoteca.parse(fixture("cinema_filmoteca_programacion.html"), filmoteca.LISTINGS[0], REFERENCE_DAY)
        first = sessions[0]
        assert first["title"] == "LA VIDA PRIVADA DE SHERLOCK HOLMES"
        assert (first["version"], first["format"], first["year"], first["duration_min"], first["director"], first["language"]) == ("VOSE", "35 mm", 1970, 125, "Billy Wilder", "VOS CASTELLANO")
        assert (first["date"], first["time"]) == ("2026-11-28", "18:00")
        assert first["ticket_url"] == "https://taquilla.ivc.gva.es/va/entradas/la-vida-privada-de-sherlock-holmes/2026-11-28"
        assert first["film_url"] == "https://ivc.gva.es/es/audiovisuales/pelicula-2278/la-vida-privada-de-sherlock-holmes"

        by_title = {record["title"]: record for record in sessions}
        assert by_title["PRIMERA PLANA"]["version"] == "VOS"  # "VOS VALENCIANO": subtitled, but not in Spanish
        assert by_title["LA BALADA DE NARAYAMA"]["version"] == "VOSE"  # "V.O.S.ING./CAST.*"
        assert by_title["GREMLINS"]["version"] == "DOB"  # "DOBLADA CAST."
        programme = by_title["PROGRAMA PORTABELLA EN EL MUSEO"]  # "España · 1969-2008 · 55'": no director, version or medium
        assert (programme["year"], programme["duration_min"]) == (1969, 55)
        assert not {"director", "version", "format"} & set(programme)

    def test_a_screening_whose_ticket_link_carries_no_date_is_dated_from_its_date_block(self):
        page = b"""<html><body><h1>Programaci\xc3\xb3n por d\xc3\xadas</h1><div class="actividad fondo-gris"><div class="fecha fondo-audiovisuales">
        <span class="dia">09</span><span class="mes">dic</span><span class="nombre-dia">mi\xc3\xa9</span><span class="hora">20:00 h</span></div>
        <div class="cont-actividad"><div class="ficha-peli"><div class="foto-peli"></div><div class="textos-peli"><span class="lugar">Val\xc3\xa8ncia - Edificio Rialto</span>
        <h2><a href="https://ivc.gva.es/es/audiovisuales/pelicula-1/una-peli" title="UNA PELI">UNA PELI</a></h2>
        <p><strong>Alguien</strong> \xc2\xb7 Espa\xc3\xb1a \xc2\xb7 1999 \xc2\xb7 VOS CASTELLANO \xc2\xb7 110' \xc2\xb7 35 mm</p></div></div></div>
        <a class="btn-venta-entradas" href="https://taquilla.ivc.gva.es/va/entradas/una-peli/">COMPRAR</a></div></body></html>"""
        sessions = filmoteca.parse(page, filmoteca.LISTINGS[0], REFERENCE_DAY)
        assert [(s["date"], s["time"], s["version"], s["format"], s["director"], s["ticket_url"]) for s in sessions] == [("2026-12-09", "20:00", "VOSE", "35 mm", "Alguien", "https://taquilla.ivc.gva.es/va/entradas/una-peli/")]

    def test_a_page_that_is_not_the_programme_is_refused(self):
        with pytest.raises(SourceUnavailable) as failed:
            filmoteca.parse(BLOCKED_PAGE, filmoteca.LISTINGS[0], REFERENCE_DAY)
        assert str(failed.value) == "not the programme page"  # what the page is not, never its address (T-410)


# --- FilmAffinity ------------------------------------------------------------------------------------


class TestFilmAffinity:
    def test_the_day_of_a_session_is_the_date_of_its_row_not_the_label_next_to_it(self):
        page = b"""<html><head><title>Cartelera X - Filmaffinity</title></head><body><h1 id="main-title">Cine X</h1>
        <div class="movie-showtimes-n" data-m-id="7" data-t-id="1"><div class="mv-title"><span class="fs-5">Una peli</span></div><div class="sessions-container">
        <div class="row g-0 mb-2" data-sess-date="2026-11-27"><div class="col-3"><span class="wday">Hoy</span><span class="mday">s\xc3\xa1bado 28 de noviembre</span></div>
        <div class="col-9"><div class="sess-times"><a class="btn btn-sm" title="Sala 3" href="https://cine.example/s/1">17:30</a></div></div></div>
        <div class="row g-0 mb-2"><div class="col-3"><span class="wday">Ma\xc3\xb1ana</span></div><div class="col-9 sess-times"></div></div>
        </div></div></body></html>"""
        sessions = filmaffinity.parse(page, KINEPOLIS, REFERENCE_DAY)
        # The feed still starts on yesterday's row and labels it "Hoy": only data-sess-date is believed.
        assert [(s["date"], s["time"], s["room"], s["cinema"], s["city"]) for s in sessions] == [("2026-11-27", "17:30", "Sala 3", "Cine X", "Paterna")]

    def test_version_and_format_come_from_the_block_title(self):
        sessions = filmaffinity.parse(fixture("cinema_filmaffinity_kinepolis.html"), KINEPOLIS, REFERENCE_DAY)
        kinds = Counter((record["title"], record.get("version", ""), record.get("format", "")) for record in sessions)
        assert dict(kinds) == {("Dune: Parte Tres", "", ""): 1, ("Dune: Parte Tres", "", "IMAX"): 10, ("Dune: Parte Tres", "VOSE", ""): 1, ("La bola negra", "VO", ""): 12}

    def test_cinema_address_room_film_page_year_and_running_time_are_read(self):
        sessions = filmaffinity.parse(fixture("cinema_filmaffinity_kinepolis.html"), KINEPOLIS, REFERENCE_DAY)
        first = sessions[0]
        assert (first["cinema"], first["city"], first["address"], first["source"]) == ("Kinépolis Valencia", "Paterna", "C/ Francisco Tomás y Valiente, s/n", "filmaffinity.com")
        assert (first["date"], first["time"], first["room"]) == ("2026-12-15", "19:40", "Sala 9")
        assert first["ticket_url"] == "https://kinepolis.es/program/buy/1/1002183992/files/0/0"
        assert (first["film_url"], first["year"], first["duration_min"], first["director"]) == ("https://www.filmaffinity.com/es/film766877.html", 2026, 152, "Denis Villeneuve")
        assert "price" not in first
        black_ball = next(record for record in sessions if record["title"] == "La bola negra")
        assert black_ball["director"] == "Los Javis"  # the feed prints "Los Javis ...": the dots are not a name

    def test_an_affiliate_redirect_is_unwrapped_to_the_ticketing_address(self):
        sessions = filmaffinity.parse(fixture("cinema_filmaffinity_yelmo.html"), YELMO, REFERENCE_DAY)
        assert len(sessions) == 7
        assert sessions[0]["ticket_url"] == "https://cine.entradas.com/cine/valencia/yelmo-cines-valencia/evento/50236/dune-parte-tres?mode=widget&change=0&language=VOSE"
        assert not any("awin1.com" in record["ticket_url"] for record in sessions)
        assert (sessions[0]["cinema"], sessions[0]["city"], sessions[0]["address"]) == ("Yelmo Cines Mercado de Campanar", "València", "C.c. Mercado Del Campanar Avda. Tirso Molina,16")
        assert (sessions[0]["title"], sessions[0]["version"], sessions[0]["duration_min"]) == ("Dune: Parte 3", "VOS", 140)  # "(Digital) (VOS)": the plain "Digital" is dropped
        plain = [record for record in sessions if record["title"] == "Madoka Magica" and "version" not in record]
        assert [(record["date"], record["time"]) for record in plain] == [("2026-11-30", "18:00")] and "format" not in plain[0] and "room" not in plain[0]
        madoka = [record for record in sessions if record["title"] == "Madoka Magica"]
        assert {record["film_url"] for record in madoka} == {"https://www.filmaffinity.com/es/film316736.html"} and {record["director"] for record in madoka} == {"Akiyuki Shinbo"}

    def test_a_cinema_with_nothing_on_gives_no_sessions(self):
        assert filmaffinity.parse(EMPTY_FILMAFFINITY_PAGE, ABC_EL_SALER, REFERENCE_DAY) == []

    def test_a_page_without_the_cinema_heading_is_refused(self):
        with pytest.raises(SourceUnavailable) as failed:
            filmaffinity.parse(BLOCKED_PAGE, KINEPOLIS, REFERENCE_DAY)
        assert str(failed.value) == "not a cinema cartelera page"  # what the page is not, never its address (T-410)


class TestFilmAffinityIndex:
    """The list of cinemas is the index's: the city group whole, and nothing else."""

    def test_the_cinemas_of_the_city_come_whole_and_in_the_order_the_index_prints_them(self):
        listings = filmaffinity.parse_index(fixture(INDEX_PAGE))

        # Ten cinemas under "Valencia": the one badged as closed is left out, and so are Burjassot and Paterna.
        assert [listing.key for listing in listings] == ["516", "543", "500", "296", "507", "294", "450", "825", "503"]
        assert listings[0] == Listing(url="https://www.filmaffinity.com/es/theater-showtimes.php?id=516", key="516", name="Abc El Saler", city="Valencia", address="Centro Comercial El Saler-av.autopista Del Saler,16")
        assert [(listing.name, listing.address) for listing in listings[2:4]] == [("Autocine Star", "Carretera Del Riu, 407"), ("Cines Babel", "Calle Vicente Sancho Tello, 10")]

    def test_another_city_is_read_only_when_asked_for(self):
        assert [listing.key for listing in filmaffinity.parse_index(fixture(INDEX_PAGE), "Paterna")] == ["295"]

    def test_a_page_that_is_not_the_index_is_refused(self):
        with pytest.raises(SourceUnavailable) as failed:
            filmaffinity.parse_index(BLOCKED_PAGE)
        assert str(failed.value) == "not the index of the cinemas"  # what the page is not, never its address (T-410)
        without_the_city = fixture(INDEX_PAGE).replace(b'<div class="card-header">Valencia</div>', b'<div class="card-header">Sagunto</div>')
        with pytest.raises(SourceUnavailable) as failed:
            filmaffinity.parse_index(without_the_city)  # an index that lost the city is not believed
        assert str(failed.value) == "no cinema listed for Valencia"

    def test_the_snapshot_is_the_index_as_it_stood_on_2026_11_30(self):
        read = lambda listing: (listing.key, listing.name, listing.url, listing.address)  # noqa: E731
        assert [read(listing) for listing in filmaffinity.CITY_LISTINGS] == [read(listing) for listing in filmaffinity.parse_index(fixture(INDEX_PAGE))]
        assert {listing.city for listing in filmaffinity.CITY_LISTINGS} == {"València"}  # the snapshot spells the city the way the tab does

    def test_the_pages_read_are_the_city_less_the_first_party_ones_then_the_ring(self):
        pages = filmaffinity.cinema_listings(filmaffinity.parse_index(fixture(INDEX_PAGE)))

        assert [listing.key for listing in pages] == ["516", "543", "500", "507", "294", "450", "503", "295", "291", "536", "519"]
        assert not {"296", "825"} & {listing.key for listing in pages}  # Cines Babel and the Filmoteca are read on their own sites
        # A cinema of the ring that the index moves into the city is read once.
        moved = [*filmaffinity.parse_index(fixture(INDEX_PAGE)), listing_of("291")]
        assert [listing.key for listing in filmaffinity.cinema_listings(moved)].count("291") == 1

    def test_a_run_reads_the_index_first_then_every_cinema_page_once(self):
        fetcher = FakeFetcher({filmaffinity.INDEX.url: fixture(INDEX_PAGE), KINEPOLIS.url: fixture("cinema_filmaffinity_kinepolis.html")})

        results = filmaffinity.fetch(fetcher, REFERENCE_DAY)

        assert fetcher.urls_requested == FILMAFFINITY_URLS
        assert (results[0].listing.url, results[0].cinema, results[0].ok) == (filmaffinity.INDEX.url, "FilmAffinity · cines de València", True)
        # A page with nothing on keeps its listing's name.
        assert [result.cinema for result in results[1:]] == ["Abc El Saler", "Abc Park", "Autocine Star", "Cines Lys", "Cinestudio D´or", "Ocine Aqua", "Yelmo Cines Mercado de Campanar", "Kinépolis Valencia", "Cinesa Bonaire", "Cines Mn4", "ABC Gran Turia"]

    def test_when_the_index_cannot_be_read_the_city_is_the_snapshot_and_the_index_is_reported(self, caplog):
        fetcher = FakeFetcher({filmaffinity.INDEX.url: BLOCKED_PAGE, KINEPOLIS.url: fixture("cinema_filmaffinity_kinepolis.html")})

        results = filmaffinity.fetch(fetcher, REFERENCE_DAY)

        assert (results[0].ok, results[0].error) == (False, "SourceUnavailable: not the index of the cinemas")  # the class of the error and its reason: what error_text says (T-410)
        assert fetcher.urls_requested == FILMAFFINITY_URLS  # the same pages as with the index: it listed this city on 2026-11-30
        assert "the index of the cinemas could not be read (SourceUnavailable: not the index of the cinemas)" in caplog.text
        refused = filmaffinity.fetch(FakeFetcher(failing=lambda url: url == filmaffinity.INDEX.url), REFERENCE_DAY)[0]
        assert refused.error == "SourceUnavailable: HTTP 403, the site refuses automated reads"

    def test_a_cinema_the_index_lists_and_the_snapshot_does_not_is_read(self):
        new_cinema = b'<ul class="fa-list-group"><li><div class="row" data-theater-id="9999"><div class="col theater-data"><a class="theater-name fs-6" href="https://www.filmaffinity.com/es/theater-showtimes.php?id=9999" title="Cine Nuevo">Cine Nuevo</a></div></div></li></ul>'
        page = fixture(INDEX_PAGE).replace(b'<div class="card-header">Valencia</div>', b'<div class="card-header">Valencia</div>' + new_cinema)
        assert page != fixture(INDEX_PAGE)
        fetcher = FakeFetcher({filmaffinity.INDEX.url: page})

        results = filmaffinity.fetch(fetcher, REFERENCE_DAY)

        assert fetcher.urls_requested[1:3] == ["https://www.filmaffinity.com/es/theater-showtimes.php?id=9999", ABC_EL_SALER.url]
        assert results[1].cinema == "Cine Nuevo" and "Cine Nuevo" not in [listing.name for listing in filmaffinity.CITY_LISTINGS]


def release_card(movie_id: str, title: str, day: bytes) -> bytes:
    """One film of the list of the films on release, as the page prints it."""
    return b'<div class="col" data-movie-id="' + movie_id.encode() + b'"><div class="release-corner new"><small class="release-text">' + day + b'</small></div><a class="fs-6 movie-title" href="https://www.filmaffinity.com/es/film' + movie_id.encode() + b'.html" title="' + title.encode() + b' ">' + title.encode() + b"</a></div>"


def releases_page(*cards: bytes) -> bytes:
    """A list of the films on release with the given cards."""
    return b'<!doctype html><html><head><title>Cartelera cines Espa\xc3\xb1a - Filmaffinity</title></head><body><div class="row movies-row">' + b"".join(cards) + b"</div></body></html>"


RELEASE_DATES = {"580952": "2026-11-27", "875260": "2026-11-27", "316736": "2026-11-27", "161937": "2026-11-20", "105520": "2026-10-09", "161036": "2026-09-25"}


class TestFilmAffinityReleases:
    """The list of the films on release: the one page any source publishes that says when a film came out."""

    def test_every_film_on_release_is_read_with_the_day_it_came_out(self):
        releases = filmaffinity.parse_releases(fixture(RELEASES_PAGE), REFERENCE_DAY)

        assert releases.by_id == RELEASE_DATES  # "25 sept." and "9 oct." are last September and October: not the year ahead
        assert releases.by_title == {"ahora los suegros son ellos": "2026-11-27", "hermanas": "2026-11-27", "puella magi madoka magica. la película: la noche de walpurgis - el ascenso": "2026-11-27", "los juegos del hambre: amanecer en la cosecha": "2026-11-20", "naza": "2026-10-09", "la bola negra": "2026-09-25"}

    @pytest.mark.parametrize(
        ("day", "reference", "expected"),
        [
            (b"27<br/>nov.", date(2026, 11, 28), "2026-11-27"),  # the day before the page is read
            (b"1<br/>ene.", date(2027, 1, 1), "2027-01-01"),  # the day the page is read
            (b"25<br/>dic.", date(2027, 1, 2), "2026-12-25"),  # last December, not the one eleven months ahead
            (b"29<br/>feb.", date(2028, 3, 1), "2028-02-29"),  # a day that exists in one of the three years
        ],
    )
    def test_a_day_printed_without_its_year_is_the_latest_one_not_ahead_of_the_day_read(self, day, reference, expected):
        releases = filmaffinity.parse_releases(releases_page(release_card("1", "Una peli", day)), reference)
        assert releases.by_id == {"1": expected}

    def test_a_title_two_films_share_names_a_film_only_while_they_share_the_date(self):
        page = releases_page(release_card("1", "Hermanas", b"27<br/>nov."), release_card("2", "HERMANAS", b"27<br/>nov."), release_card("3", "Naza", b"9<br/>oct."), release_card("4", "NAZA", b"16<br/>oct."), release_card("5", "Sin d\xc3\xada", b"pr\xc3\xb3ximamente"))
        releases = filmaffinity.parse_releases(page, REFERENCE_DAY)
        assert releases.by_id == {"1": "2026-11-27", "2": "2026-11-27", "3": "2026-10-09", "4": "2026-10-16"}  # a card without a day gives no date
        assert releases.by_title == {"hermanas": "2026-11-27"}  # the same title under two dates names neither
        with pytest.raises(SourceUnavailable) as failed:
            filmaffinity.parse_releases(releases_page(release_card("5", "Sin d\xc3\xada", b"pr\xc3\xb3ximamente")), REFERENCE_DAY)  # a list where not one film has a date is not believed
        assert str(failed.value) == "no release date on the list"

    def test_a_page_that_is_not_the_list_or_a_list_without_dates_is_refused(self):
        with pytest.raises(SourceUnavailable) as failed:
            filmaffinity.parse_releases(BLOCKED_PAGE, REFERENCE_DAY)
        assert str(failed.value) == "not the list of the films on release"  # what the page is not, never its address (T-410)
        without_dates = fixture(RELEASES_PAGE).replace(b"release-text", b"other-text")
        assert without_dates != fixture(RELEASES_PAGE)
        with pytest.raises(SourceUnavailable, match="no release date on the list"):
            filmaffinity.parse_releases(without_dates, REFERENCE_DAY)  # a list that lost its dates is not believed

    def test_the_page_is_read_once_and_a_page_that_cannot_be_read_is_reported_not_raised(self):
        fetcher = FakeFetcher({filmaffinity.RELEASES.url: fixture(RELEASES_PAGE)})

        releases, result = filmaffinity.read_releases(fetcher, REFERENCE_DAY)

        assert (releases.by_id, result.ok, result.error, result.cinema, result.listing.url, result.sessions) == (RELEASE_DATES, True, "", "FilmAffinity · fechas de estreno", filmaffinity.RELEASES.url, [])
        assert fetcher.urls_requested == [filmaffinity.RELEASES.url]
        errors = []
        for failed in (FakeFetcher(failing=lambda url: True), FakeFetcher()):
            releases, result = filmaffinity.read_releases(failed, REFERENCE_DAY)
            assert (releases.by_id, releases.by_title, result.ok, result.sessions) == ({}, {}, False, [])
            errors.append(result.error)
            assert failed.urls_requested == [filmaffinity.RELEASES.url]
        assert errors == [
            "SourceUnavailable: HTTP 403, the site refuses automated reads",
            "SourceUnavailable: not a cinema cartelera page",
        ]  # the class of the error and its reason: what error_text says (T-410)

    def test_the_movie_id_is_read_off_the_address_of_a_film_page(self):
        assert filmaffinity.movie_id_of("https://www.filmaffinity.com/es/film766877.html") == "766877"
        assert [filmaffinity.movie_id_of(url) for url in ("https://exhicine.es/movie/cine-tivoli-el-gato-con-sombrero/", "https://www.filmaffinity.com/es/films.html", "")] == ["", "", ""]


def test_a_session_takes_the_release_date_of_its_film_by_movie_id_then_by_title():
    releases = filmaffinity.Releases(by_id={"316736": "2026-11-27", "161036": "2026-09-25"}, by_title={"la bola negra": "2026-09-25"})
    records = [
        session("Madoka Magica", "18:00", source="filmaffinity.com", film_url="https://www.filmaffinity.com/es/film316736.html"),  # the cinema spells the title short: the id says which film it is
        session("Dune: Parte Tres", "19:40", source="filmaffinity.com", film_url="https://www.filmaffinity.com/es/film766877.html"),  # on sale, not on the list: no date
        session("LA BOLA NEGRA", "20:00", source="cinesbabel.com"),  # a source that publishes no date: the same title, one date under it
        session("LA BOLA NEGRA", "21:00", source="cinesbabel.com", film_url="https://www.filmaffinity.com/es/film316736.html"),  # the id is read for FilmAffinity only: the title says
        session("La bola negra (VO)", "22:00", source="cinesbabel.com"),  # not the same title
    ]

    cinema_sessions_etl.stamp_release_dates(records, releases)

    assert [record["release_date"] for record in records] == ["2026-11-27", "", "2026-09-25", "2026-09-25", ""]
    cinema_sessions_etl.stamp_release_dates(records, filmaffinity.Releases())  # the page could not be read: nobody gets a date
    assert not any(record["release_date"] for record in records)


def test_each_source_reads_its_pages_once_and_reports_the_one_that_failed(monkeypatch):
    monkeypatch.setattr(filmaffinity, "RING_LISTINGS", (KINEPOLIS, listing_of("291")))
    monkeypatch.setattr(filmaffinity, "CITY_LISTINGS", (YELMO,))
    pages = {
        exhicine.LISTINGS[0].url: fixture(TIVOLI_PAGE),
        babel.LISTINGS[0].url: fixture("cinema_babel_cartelera.html"),
        filmoteca.LISTINGS[0].url: BLOCKED_PAGE,
        KINEPOLIS.url: fixture("cinema_filmaffinity_kinepolis.html"),
        YELMO.url: fixture("cinema_filmaffinity_yelmo.html"),
    }  # no index: the city is then the snapshot, and the index comes back like a page that failed
    fetcher = FakeFetcher(pages, default=b"<html></html>")

    results = exhicine.fetch(fetcher, REFERENCE_DAY) + babel.fetch(fetcher, REFERENCE_DAY) + filmoteca.fetch(fetcher, REFERENCE_DAY) + filmaffinity.fetch(fetcher, REFERENCE_DAY)

    assert [len(result.sessions) for result in results] == [5, 50, 0, 0, 7, 24, 0]
    assert [result.ok for result in results] == [True, True, False, False, True, True, False]
    assert (results[2].error, results[3].error, results[6].error) == (
        "SourceUnavailable: not the programme page",
        "SourceUnavailable: not the index of the cinemas",
        "SourceUnavailable: not a cinema cartelera page",
    )
    assert [result.cinema for result in results] == [
        "Cine Tívoli",
        "Cines Babel",
        "Filmoteca València",
        "FilmAffinity · cines de València",
        "Yelmo Cines Mercado de Campanar",
        "Kinépolis Valencia",
        "Cinesa Bonaire",
    ]  # a page that failed keeps its listing's name
    # One request per listing page, each page asked for exactly once.
    assert fetcher.urls_requested == [exhicine.LISTINGS[0].url, babel.LISTINGS[0].url, filmoteca.LISTINGS[0].url, filmaffinity.INDEX.url, YELMO.url, KINEPOLIS.url, listing_of("291").url]


# --- the pipeline ------------------------------------------------------------------------------------


class TestCinemaSessionsETL:
    @pytest.fixture()
    def etl(self) -> CinemaSessionsETL:
        return CinemaSessionsETL()

    def test_extract_reads_each_listing_once_and_keeps_today_onward(self, etl, monkeypatch):
        fetcher = stub_pages(monkeypatch)

        records = etl.extract()

        assert fetcher.urls_requested == EVERY_URL and len(EVERY_URL) == 16
        assert min(record["date"] for record in records) >= "2026-11-28"
        assert len(records) == 5 + 50 + 10 + (24 - 4) + (7 - 1)  # the yesterday rows of the feeds are gone
        assert [result.cinema for _, _, result in etl.listing_results][:6] == ["FilmAffinity · fechas de estreno", "Cine Tívoli", "Cines Babel", "Filmoteca València", "FilmAffinity · cines de València", "Abc El Saler"]
        assert all(result.ok for _, _, result in etl.listing_results)
        assert [source for source, _, _ in etl.listing_results] == ["filmaffinity", "exhicine", "babel", "filmoteca"] + ["filmaffinity"] * 12  # the release dates first, then the index, seven cinemas of the city, four of the ring
        dated = {(record["title"], record["cinema"]): record["release_date"] for record in records}
        assert {record["title"] for record in records if record["release_date"]} == {"La bola negra", "Madoka Magica", "LOS JUEGOS DEL HAMBRE: AMANECER EN LA COSECHA"}
        assert dated[("La bola negra", "Kinépolis Valencia")] == "2026-09-25"  # by the movie id of its film page
        assert dated[("Madoka Magica", "Yelmo Cines Mercado de Campanar")] == "2026-11-27"  # the cinema spells the title short: the id still says which film it is
        assert dated[("LOS JUEGOS DEL HAMBRE: AMANECER EN LA COSECHA", "Cine Tívoli")] == "2026-11-20"  # a source without dates: the same title, one date under it
        assert dated[("Dune: Parte Tres", "Kinépolis Valencia")] == "" and dated[("El director", "Cines Babel")] == ""  # on sale but not on the list; not on the list at all

    def test_a_source_that_refuses_every_page_does_not_sink_the_others(self, etl, monkeypatch):
        fetcher = stub_pages(monkeypatch, failing=lambda url: "filmaffinity" in url)

        records = etl.extract()

        assert {record["source"] for record in records} == {"exhicine.es", "cinesbabel.com", "ivc.gva.es"}
        failed = [result for _, _, result in etl.listing_results if not result.ok]
        assert len(failed) == 13 and all(result.error == "SourceUnavailable: HTTP 403, the site refuses automated reads" for result in failed)
        assert not any(record["release_date"] for record in records)  # no release dates without the page that publishes them
        assert len(fetcher.urls_requested) == 16  # a refused page is not asked for twice

    def test_the_run_fails_when_not_one_listing_could_be_read(self, etl, monkeypatch):
        stub_pages(monkeypatch, failing=lambda url: True)
        with pytest.raises(RuntimeError, match="none of the 16 cinema listing pages could be read"):
            etl.extract()

    def test_the_run_fails_when_pages_are_read_but_nothing_is_parsed(self, etl, monkeypatch):
        stub_pages(monkeypatch, pages={})  # the aggregator answers eleven empty carteleras and no index; the first-party pages are not found
        with pytest.raises(RuntimeError, match="11 cinema listing pages read and not one session parsed"):
            etl.extract()

    def test_sessions_are_deduplicated_on_cinema_film_day_time_version_and_format(self, etl):
        records = [
            session("A", "17:00"),
            session("A", "17:00", room="1"),  # the same screening, printed with its room: the room is not part of the key
            session("A", "17:00", format="IMAX"),  # another screening at the same minute
            session("A", "17:00", version="DOB"),  # and another
            session("A", "17:00", version="VOSE"),
            session("A", "19:00"),
        ]

        sessions = etl.transform(records)

        assert sorted((s.time, s.version, s.format) for s in sessions) == [("17:00", "", ""), ("17:00", "", "IMAX"), ("17:00", "DOB", ""), ("17:00", "VOSE", ""), ("19:00", "", "")]
        assert etl.metrics.duplicates_removed == 1
        assert len({s.id for s in sessions}) == 5

    def test_sessions_are_listed_in_the_order_the_cinemas_were_read_then_by_day(self, etl):
        etl.listing_results = [("exhicine", "exhicine.es", ListingResult(Listing(url="u"), cinema=name)) for name in ("Cine Tívoli", "Kinépolis Valencia", "Cines Babel")]
        # Cine Tívoli has nothing on the first published day: it still comes first
        records = [session("B", "19:00", cinema="Cines Babel"), session("A", "17:00", cinema="Kinépolis Valencia"), session("Z", "16:00", date="2026-11-29"), session("A", "20:00", date="2026-11-29")]

        sessions = etl.transform(records)

        assert [(s.date, s.cinema, s.time) for s in sessions] == [("2026-11-29", "Cine Tívoli", "16:00"), ("2026-11-29", "Cine Tívoli", "20:00"), ("2026-11-28", "Kinépolis Valencia", "17:00"), ("2026-11-28", "Cines Babel", "19:00")]

    def test_a_record_that_does_not_validate_is_dropped_and_counted(self, etl):
        sessions = etl.transform([session("A", "17:00"), session("B", "17:00", date="mañana"), session("C", "25:00")])
        assert [s.title for s in sessions] == ["A"]
        assert etl.metrics.records_failed == 2

    def test_first_detected_at_is_kept_for_a_known_session_and_set_for_a_new_one(self, etl, monkeypatch):
        clock = {"now": datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)}

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock["now"]

        monkeypatch.setattr(cinema_sessions_etl, "datetime", FrozenDatetime)
        monkeypatch.setattr(cinema_sessions_etl, "today", lambda: date(2026, 11, 28))
        page = fixture(TIVOLI_PAGE)
        fetcher = FakeFetcher({exhicine.LISTINGS[0].url: page})  # only Cine Tívoli answers; the other pages fail
        monkeypatch.setattr(cinema_sessions_etl, "PageFetcher", lambda: fetcher)
        first_seen = datetime(2026, 11, 28, 6, tzinfo=timezone.utc)
        second_seen = datetime(2026, 11, 29, 6, tzinfo=timezone.utc)

        etl.run()
        stored = json.loads(etl.output_file.read_text(encoding="utf-8"))
        assert len(stored) == 5
        assert {datetime.fromisoformat(record["first_detected_at"]) for record in stored} == {first_seen}
        created_first_run = {(record["title"], record["date"], record["time"]): record["created_at"] for record in stored}

        # Next day: the same page, with the sessions of the 28th moved to the 30th.
        clock["now"] = second_seen
        monkeypatch.setattr(cinema_sessions_etl, "today", lambda: date(2026, 11, 29))
        fetcher.pages[exhicine.LISTINGS[0].url] = page.replace(b'name="m_date" type="hidden" value="2026-11-28"', b'name="m_date" type="hidden" value="2026-11-30"')

        etl.run()
        stored = json.loads(etl.output_file.read_text(encoding="utf-8"))
        by_key = {(record["title"], record["date"], record["time"]): record for record in stored}
        assert sorted(by_key) == [
            ("ARRIBA TUTTO", "2026-11-29", "19:30"),
            ("ARRIBA TUTTO", "2026-11-30", "19:30"),
            ("EL GATO CON SOMBRERO", "2026-11-29", "16:30"),
            ("EL GATO CON SOMBRERO", "2026-11-30", "17:00"),
            ("LOS JUEGOS DEL HAMBRE: AMANECER EN LA COSECHA", "2026-11-30", "22:30"),
        ]
        kept = by_key[("EL GATO CON SOMBRERO", "2026-11-29", "16:30")]
        assert datetime.fromisoformat(kept["first_detected_at"]) == first_seen
        assert kept["created_at"] == created_first_run[("EL GATO CON SOMBRERO", "2026-11-29", "16:30")]
        moved = by_key[("ARRIBA TUTTO", "2026-11-30", "19:30")]
        assert datetime.fromisoformat(moved["first_detected_at"]) == second_seen
        assert not any(record["date"] == "2026-11-28" for record in stored)

    def test_load_writes_a_list_of_sessions_and_the_status_of_every_listing(self, etl, monkeypatch):
        stub_pages(monkeypatch)

        metrics = etl.run()

        stored = json.loads(etl.output_file.read_text(encoding="utf-8"))
        assert isinstance(stored, list) and len(stored) == metrics.records_loaded == 91
        required = {"id", "title", "cinema", "city", "date", "time", "version", "format", "price", "ticket_url", "film_url", "source", "first_detected_at", "created_at", "updated_at", "original_title", "address", "room", "duration_min", "year", "director", "language", "release_date"}
        assert required <= set(stored[0])
        assert all(record["price"] is None and record["original_title"] == "" for record in stored)
        assert all(record["release_date"] in ("", "2026-09-25", "2026-11-27", "2026-11-20") for record in stored)
        assert all(datetime.fromisoformat(record["first_detected_at"]).tzinfo is not None for record in stored)
        assert all(record["created_at"] and record["updated_at"] for record in stored)
        assert CinemaSession(**stored[0]).date == "2026-11-28"

        status = json.loads(etl.status_file.read_text(encoding="utf-8"))
        assert (status["sessions"], status["reference_day"]) == (91, "2026-11-28")
        assert [entry["cinema"] for entry in status["listings"]] == ["FilmAffinity · fechas de estreno", "Cine Tívoli", "Cines Babel", "Filmoteca València", "FilmAffinity · cines de València", "Abc El Saler", "Abc Park", "Autocine Star", "Cines Lys", "Cinestudio D´or", "Ocine Aqua", "Yelmo Cines Mercado de Campanar", "Kinépolis Valencia", "Cinesa Bonaire", "Cines Mn4", "ABC Gran Turia"]
        assert [(entry["source"], entry["sessions"], entry["error"]) for entry in status["listings"]] == [("filmaffinity", 0, "")] + [("exhicine", 5, ""), ("babel", 50, ""), ("filmoteca", 10, "")] + [("filmaffinity", 0, "")] * 7 + [("filmaffinity", 7, ""), ("filmaffinity", 24, "")] + [("filmaffinity", 0, "")] * 3
        assert (status["listings"][0]["url"], status["listings"][1]["url"], status["listings"][1]["host"]) == (filmaffinity.RELEASES.url, exhicine.LISTINGS[0].url, "exhicine.es")
        assert all(entry["url"].startswith("https://") for entry in status["listings"])

        assert (etl.output_file.name, etl.status_file.name, etl.data_dir.name) == (OUTPUT_FILE, STATUS_FILE, "cinema")
        assert not etl.output_file.with_name(OUTPUT_FILE + ".tmp").exists() and not etl.status_file.with_name(STATUS_FILE + ".tmp").exists()
        assert (metrics.records_extracted, metrics.records_transformed, metrics.records_loaded, metrics.error_count) == (91, 91, 91, 0)
        assert not (etl.data_dir / "checkpoints" / "latest.json").exists()

    def test_the_freshness_watcher_dates_what_the_run_wrote(self, etl, monkeypatch):
        written = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return written

        monkeypatch.setattr(cinema_sessions_etl, "datetime", FrozenDatetime)
        stub_pages(monkeypatch)
        etl.run()
        (entry,) = [source for source in SOURCE_FILES if source["key"] == "cinema"]
        data_root = etl.data_dir.parent  # the watcher resolves its paths under the data root

        def verdict_at(now: float) -> dict:
            """What the watcher says when the file was last written at ``now``."""
            os.utime(etl.output_file, (now, now))
            return assess_freshness([entry], data_dir=data_root, now=now)["sources"][0]

        fresh = verdict_at(written.timestamp() + 2 * 3600)
        assert (fresh["status"], fresh["age_hours"], fresh["content_age_hours"]) == ("fresh", 0.0, 2.0)

        # The ETL keeps rewriting its file, but no session nobody had seen came for a week: the content is stale.
        frozen = verdict_at(written.timestamp() + 7 * 86400)
        assert (frozen["status"], frozen["content_age_hours"]) == ("stale", 168.0)

        # The ETL stopped writing a day and a quarter ago: the file's own age says so.
        os.utime(etl.output_file, (written.timestamp(), written.timestamp()))
        stalled = assess_freshness([entry], data_dir=data_root, now=written.timestamp() + 30 * 3600)["sources"][0]
        assert (stalled["status"], stalled["age_hours"]) == ("stale", 30.0)

    def test_the_sources_are_the_four_modules_and_nothing_is_retried(self, etl):
        assert [source for source, _, _ in SOURCES] == ["exhicine", "babel", "filmoteca", "filmaffinity"]
        assert [host for _, host, _ in SOURCES] == ["exhicine.es", "cinesbabel.com", "ivc.gva.es", "filmaffinity.com"]
        assert (etl.name, etl.max_retries, etl.enable_checkpointing, etl.enable_deduplication) == ("cinema", 0, False, False)

    @pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["under Madrid's clock", "under UTC's clock"])
    def test_sessions_known_from_a_file_of_every_kind_of_stamp_are_written_again_with_the_zone(self, etl, monkeypatch, clock):
        """The merge path (T-409): the previous file carries ``first_detected_at`` and ``created_at`` as the runs wrote them
        before the models named the zone, and as they write them now. A session kept comes out with the zone, at its own
        instant; a new one takes the clock, and it names its zone too."""
        monkeypatch.setattr(cinema_sessions_etl, "datetime", clock(datetime(2026, 12, 6, 17, 5, tzinfo=timezone.utc)))
        seen = datetime(2026, 11, 28, 6, 0, 0, 123456, tzinfo=timezone.utc)
        as_written = {"A": "2026-11-28T06:00:00.123456+00:00", "B": "2026-11-28T06:00:00.123456Z", "C": "2026-11-28 06:00:00.123456", "D": "2026-11-28T06:00:00.123456"}  # one instant, as four files could write it
        records = [session(title, "17:00") for title in as_written] + [session("E", "17:00")]
        previous = [{"id": session_id(cinema_sessions_etl.sessions_key_of(record)), "first_detected_at": as_written[record["title"]], "created_at": as_written[record["title"]]} for record in records[:-1]]
        etl.output_file.parent.mkdir(parents=True, exist_ok=True)
        etl.output_file.write_text(json.dumps(previous), encoding="utf-8")

        etl.load(etl.transform(records))

        stored = {record["title"]: record for record in json.loads(etl.output_file.read_text(encoding="utf-8"))}
        for title in as_written:
            assert (stored[title]["first_detected_at"], stored[title]["created_at"]) == ("2026-11-28T06:00:00.123456+00:00", "2026-11-28T06:00:00.123456+00:00")
            assert datetime.fromisoformat(stored[title]["first_detected_at"]) == seen
        assert stored["E"]["first_detected_at"] == "2026-12-06T17:05:00+00:00"  # the clock of the run
        assert stored["E"]["created_at"].endswith("+00:00")  # the model's own stamp: the real clock, and it names its zone
        assert all(record["updated_at"].endswith("+00:00") for record in stored.values())


@pytest.mark.parametrize(("token", "month"), [("ene", 1), ("ENE.", 1), ("enero", 1), ("Enero", 1), ("mar", 3), ("març", 3), ("Maig", 5), ("SET", 9), ("des", 12), ("Desembre", 12)])
def test_spanish_month_reads_the_page_and_the_valencian_forms(token: str, month: int) -> None:
    """The twelve names of the page and the Valencian forms of its public sites, abbreviated or in full, with or without a full stop (T-488)."""
    assert common.spanish_month(token) == month


@pytest.mark.parametrize("token", ["", "  ", "xyz", ". mise"])
def test_spanish_month_reads_nothing_else(token: str) -> None:
    assert common.spanish_month(token) is None
